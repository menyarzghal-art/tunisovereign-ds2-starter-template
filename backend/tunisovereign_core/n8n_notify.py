"""Webhooks sortants Django -> n8n, signes HMAC-SHA256 (membre D).

Corps envoye : {"payload": "<texte JSON>", "signature": "<hex>"}
  signature = HMAC-SHA256(WEBHOOK_SHARED_SECRET, payload)
n8n recalcule la signature sur le texte `payload` avant de faire confiance au message.

n8n reste a la frontiere : si n8n est arrete, Django continue de fonctionner (on journalise seulement).
"""
import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)


def sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def build_body(event: str, data: dict, secret: str) -> dict:
    payload = json.dumps({
        "event": event,
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }, ensure_ascii=False, default=str)
    return {"payload": payload, "signature": sign(payload, secret)}


def send_event(event: str, data: dict) -> bool:
    """Envoie l'evenement a n8n. Renvoie True si n8n a repondu 2xx."""
    url = os.getenv("N8N_WEBHOOK_URL", "")
    if not url:
        return False
    body = build_body(event, data, os.getenv("WEBHOOK_SHARED_SECRET", "change-me"))
    try:
        r = requests.post(url, json=body, timeout=3)
        if r.ok:
            return True
        log.warning("n8n a repondu %s pour %s", r.status_code, event)
    except requests.RequestException as exc:
        log.warning("n8n injoignable pour %s : %s", event, exc)
    return False