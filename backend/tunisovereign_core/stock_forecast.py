"""Prévision simple de rupture de stock (membre B, guide J4).

Idée : moyenne mobile de la sortie quotidienne d'un établissement sur les `WINDOW_DAYS`
derniers jours, comparée au stock actuel.

    couverture (jours) = stock actuel / moyenne mobile des sorties par jour

Si la couverture est de HORIZON_DAYS jours ou moins, on crée un événement STOCKOUT_FORECAST.

Hypothèses à connaître (le modèle ne contient pas de consommation réelle) :
  - stock actuel  = somme de MedicineBatch.quantity des lots présents dans l'établissement
  - sorties       = transferts de custody COMPLETED partant de l'établissement
    (un transfert n'est pas une dispensation : c'est une approximation de la demande)
  - gravité MEDIUM seulement : une prévision ne déclenche ni l'agent ni n8n (réservés au CRITICAL)
  - isolation_forest_score = 0.0 : ce n'est pas une détection ML
  - forecasted_deficit_24h = unités qui manqueraient d'ici 24 h : max(0, sortie moyenne - stock)
  - un seul événement par établissement et par période de 24 h
"""
import logging
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from .models import AnomalyAndForecastEvent, CustodyTransfer, MedicalFacility

logger = logging.getLogger(__name__)

WINDOW_DAYS = 7      # taille de la moyenne mobile
HORIZON_DAYS = 3     # alerte si le stock couvre 3 jours ou moins


def daily_outflow(transfers, now, window_days=WINDOW_DAYS):
    """Sorties par jour sur les `window_days` derniers jours, du plus ancien au plus récent.

    transfers : paires (timestamp, quantité). Un jour = 24 h glissantes avant `now`.
    """
    daily = [0] * window_days
    for ts, qty in transfers:
        age = int((now - ts).total_seconds() // 86400)
        if 0 <= age < window_days:
            daily[window_days - 1 - age] += qty
    return daily


def moving_average(values) -> float:
    return sum(values) / len(values) if values else 0.0


def days_of_cover(stock, daily):
    """Jours de stock restants au rythme de la moyenne mobile ; None si aucune sortie."""
    average = moving_average(daily)
    if average <= 0:
        return None
    return stock / average


def run_stock_forecast(now=None, window_days=WINDOW_DAYS, horizon_days=HORIZON_DAYS) -> list:
    """Crée les événements STOCKOUT_FORECAST (MEDIUM) ; renvoie la liste des nouveaux événements.

    Chaque élément : {"event_id", "facility", "stock", "avg_daily_outflow", "cover_days"}.
    """
    now = now or timezone.now()
    created = []
    for facility in MedicalFacility.objects.all():
        node = facility.nodes.order_by("id").first()
        if node is None:               # un événement a besoin d'un nœud
            continue
        stock = facility.batches.aggregate(total=Sum("quantity"))["total"] or 0
        rows = CustodyTransfer.objects.filter(
            from_facility=facility, status=CustodyTransfer.Status.COMPLETED,
            timestamp__gte=now - timedelta(days=window_days)).values_list("timestamp", "quantity")
        daily = daily_outflow(list(rows), now, window_days)
        cover = days_of_cover(stock, daily)
        if cover is None or cover > horizon_days:
            continue
        if AnomalyAndForecastEvent.objects.filter(
                node=node, anomaly_type="STOCKOUT_FORECAST",
                detected_at__gte=now - timedelta(hours=24)).exists():
            continue
        average = moving_average(daily)
        event = AnomalyAndForecastEvent.objects.create(      # ORM create: fires post_save
            node=node, anomaly_type="STOCKOUT_FORECAST", severity="MEDIUM",
            isolation_forest_score=0.0, forecasted_deficit_24h=max(0.0, average - stock))
        logger.info("stock-out forecast %s: stock=%s avg=%.1f/day cover=%.1f days",
                    facility.name, stock, average, cover)
        created.append({"event_id": event.id, "facility": facility.name, "stock": stock,
                        "avg_daily_outflow": round(average, 1), "cover_days": round(cover, 1)})
    return created
