import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AnomalyAndForecastEvent, OnChainZKReceipt

log = logging.getLogger(__name__)


def broadcast(event: dict):
    """Envoie l'événement au groupe 'alerts'. Ne casse jamais l'enregistrement si Redis est arrêté."""
    layer = get_channel_layer()
    if layer is None:
        return
    try:
        async_to_sync(layer.group_send)("alerts", {"type": "alert.message", "event": event})
    except Exception:
        log.exception("Diffusion temps réel impossible (Redis arrêté ?)")


@receiver(post_save, sender=AnomalyAndForecastEvent)
def push_anomaly(sender, instance, created, **kwargs):
    if not created:
        return
    node = instance.node
    broadcast({
        "kind": "anomaly",
        "id": instance.id,
        "node_code": node.node_code,
        "governorate": node.facility.governorate,
        "anomaly_type": instance.anomaly_type,
        "severity": instance.severity,
        "score": instance.isolation_forest_score,
        "detected_at": instance.detected_at.isoformat(),
    })


@receiver(post_save, sender=OnChainZKReceipt)
def push_receipt(sender, instance, created, **kwargs):
    if not created:
        return
    broadcast({
        "kind": "receipt",
        "id": instance.id,
        "tx_hash": instance.tx_hash,
        "block_number": instance.block_number,
        "network_name": instance.network_name,
        "thread_id": instance.agent_execution.thread_id,
        "governorate": instance.public_inputs_json.get("governorate", "ALL"),
    })