"""POST /api/v1/external-weather/ : n8n -> Django (meteo Open-Meteo). Membre D.

n8n n'a pas de JWT : il s'authentifie avec un secret partage
(en-tete X-Webhook-Secret = WEBHOOK_SHARED_SECRET du fichier .env).
"""
import hmac
import os

from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import ExternalWeatherContext


class WeatherSerializer(serializers.Serializer):
    governorate = serializers.CharField(max_length=64)
    date = serializers.DateField()
    temp_max_c = serializers.FloatField(min_value=-30, max_value=60)
    excursion_risk = serializers.ChoiceField(choices=ExternalWeatherContext.Risk.choices)
    source = serializers.CharField(max_length=32, required=False, default="open-meteo")


def _secret_ok(request) -> bool:
    expected = os.getenv("WEBHOOK_SHARED_SECRET", "change-me")
    received = request.headers.get("X-Webhook-Secret", "")
    return hmac.compare_digest(received.encode(), expected.encode())


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def external_weather(request):
    """Recoit un objet ou une liste d'objets meteo (cle unique : gouvernorat + date)."""
    if not _secret_ok(request):
        return Response({"detail": "Secret de webhook invalide."}, status=status.HTTP_403_FORBIDDEN)
    items = request.data if isinstance(request.data, list) else [request.data]
    ser = WeatherSerializer(data=items, many=True)
    ser.is_valid(raise_exception=True)
    saved = []
    for row in ser.validated_data:
        obj, _ = ExternalWeatherContext.objects.update_or_create(
            governorate=row["governorate"], date=row["date"],
            defaults={k: row[k] for k in ("temp_max_c", "excursion_risk", "source")},
        )
        saved.append({"governorate": obj.governorate, "date": obj.date, "excursion_risk": obj.excursion_risk})
    return Response({"saved": saved}, status=status.HTTP_201_CREATED)