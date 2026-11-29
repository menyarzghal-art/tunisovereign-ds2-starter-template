"""Temps réel : WebSocket (Channels) + SSE, protégés par JWT."""
import asyncio
import json
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.layers import get_channel_layer
from django.http import JsonResponse, StreamingHttpResponse
from rest_framework_simplejwt.tokens import AccessToken

from .models import StakeholderUser

GROUP = "alerts"


def visible_to(user, event: dict) -> bool:
    """Un PHARMACIST ne voit que les événements de son gouvernorat."""
    if user.role != "PHARMACIST":
        return True
    return event.get("governorate") in (None, "ALL", user.governorate)


@database_sync_to_async
def user_from_token(raw):
    if not raw:
        return None
    try:
        token = AccessToken(raw)  # vérifie signature et expiration
        return StakeholderUser.objects.get(id=token["user_id"])
    except Exception:
        return None


# ---------------------------- WebSocket ----------------------------
class AlertsConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        raw = parse_qs(self.scope["query_string"].decode()).get("token", [None])[0]
        self.user = await user_from_token(raw)
        if self.user is None:
            await self.close(code=4401)
            return
        await self.channel_layer.group_add(GROUP, self.channel_name)
        await self.accept()
        await self.send_json({"kind": "connected", "user": self.user.username, "role": self.user.role})

    async def disconnect(self, code):
        if getattr(self, "user", None) is not None:
            await self.channel_layer.group_discard(GROUP, self.channel_name)

    async def alert_message(self, message):
        """Appelé par group_send avec {"type": "alert.message", "event": {...}}."""
        event = message["event"]
        if visible_to(self.user, event):
            await self.send_json(event)


# ------------------------------- SSE --------------------------------
async def alerts_sse(request):
    """GET /api/v1/stream/alerts/ : flux Server-Sent Events (JWT en header ou ?token=)."""
    header = request.headers.get("Authorization", "")
    raw = header[7:] if header.startswith("Bearer ") else request.GET.get("token")
    user = await user_from_token(raw)
    if user is None:
        return JsonResponse({"detail": "Authentification requise."}, status=401)

    layer = get_channel_layer()
    channel = await layer.new_channel()
    await layer.group_add(GROUP, channel)

    async def stream():
        try:
            yield "retry: 3000\n\n"
            yield f"data: {json.dumps({'kind': 'connected', 'user': user.username})}\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(layer.receive(channel), timeout=5)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"  # garde la connexion ouverte
                    continue
                except Exception:
                    # Timeout ou coupure Redis : on ne tue pas le flux, on réessaie
                    yield ": reconnecting\n\n"
                    await asyncio.sleep(1)
                    continue
                event = message["event"]
                if visible_to(user, event):
                    yield f"data: {json.dumps(event)}\n\n"
        finally:
            await layer.group_discard(GROUP, channel)

    response = StreamingHttpResponse(stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response