"""Alertes Django -> n8n 

Quand une anomalie CRITICAL est enregistree (excursion thermique, detournement...),
Django envoie a n8n un evenement signe HMAC ; n8n previent le pharmacien (Telegram).
L'envoi se fait apres le commit, pour ne jamais alerter sur une donnee annulee.
"""
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AnomalyAndForecastEvent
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