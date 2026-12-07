"""Alertes Django -> n8n 

Deux evenements sortants :
  - anomaly.critical : anomalie CRITICAL enregistree (excursion thermique, detournement...)
  - receipt.anchored : recu OnChainZKReceipt ancre (tx_hash envoye a l'auditeur)
Quand une anomalie CRITICAL est enregistree,
Django envoie a n8n un evenement signe HMAC ; n8n previent le pharmacien (Telegram).
L'envoi se fait apres le commit, pour ne jamais alerter sur une donnee annulee.
"""
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AnomalyAndForecastEvent, OnChainZKReceipt
from .n8n_notify import send_event


@receiver(post_save, sender=AnomalyAndForecastEvent)
def alert_on_critical_anomaly(sender, instance, created, **kwargs):
    if not created or instance.severity != AnomalyAndForecastEvent.Severity.CRITICAL:
        return
    node = instance.node
    data = {
        "anomaly_id": instance.id,
        "anomaly_type": instance.anomaly_type,
        "severity": instance.severity,
        "score": instance.isolation_forest_score,
        "node_code": node.node_code,
        "facility": node.facility.name,
        "governorate": node.facility.governorate,
        "lot_number": instance.batch.lot_number if instance.batch_id else None,
        "detected_at": instance.detected_at,
    }
    transaction.on_commit(lambda: send_event("anomaly.critical", data))

@receiver(post_save, sender=OnChainZKReceipt)
def alert_on_anchored_receipt(sender, instance, created, **kwargs):
    """Recu ancre on-chain : n8n envoie le tx_hash a l'auditeur regional (preuve d'audit)."""
    if not created:
        return
    pub = instance.public_inputs_json or {}
    transfer = pub.get("transfer") or {}
    data = {
        "receipt_id": instance.id,
        "thread_id": instance.agent_execution.thread_id,
        "tx_hash": instance.tx_hash,
        "block_number": instance.block_number,
        "network": instance.network_name,
        "governorate": pub.get("governorate"),
        "units": pub.get("units"),
        "max_units": pub.get("max_units"),
        "lot_number": transfer.get("lot_number"),
        # jamais le sel ni le commitment complet dans une alerte : seulement le tx_hash public
    }
    transaction.on_commit(lambda: send_event("receipt.anchored", data))
