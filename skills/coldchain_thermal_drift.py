"""ColdChainThermalDriftSkill (membre B).

Lit une courte série de températures d'un frigo et dit si la chaîne du froid
est OK, en WARNING ou CRITICAL. Python pur : pas de Django, pas de base de données.
Pour partir d'un frigo plutôt que d'une liste, voir load_recent_readings().
"""
import os
from datetime import datetime, timedelta

from .base import BaseAgentSkill

# Modifiables en direct dans .env (COLD_CHAIN_MAX_C, EXCURSION_MIN_MINUTES), sans toucher au code
MAX_TEMP_C = float(os.getenv("COLD_CHAIN_MAX_C", "8.5"))            # limite de la chaîne du froid
CRITICAL_MIN_MINUTES = float(os.getenv("EXCURSION_MIN_MINUTES", "30"))  # CRITICAL : PLUS de 30 min
SLOPE_WARN_C = 0.5          # WARNING : montée d'au moins 0.5 °C en 30 min ...
WARN_NEAR_LIMIT_C = 7.0     # ... si la température est déjà à 7 °C ou plus
SLOPE_WINDOW_MIN = 30


class ColdChainThermalDriftSkill(BaseAgentSkill):
    """
    Évalue une série de températures :
      1) durée de la plus longue excursion au-dessus de 8.5 °C
      2) pente sur les 30 dernières minutes
      3) statut : OK, WARNING ou CRITICAL

    Règles (les mêmes que le module ML, accord avec A) :
      CRITICAL : au-dessus de 8.5 °C pendant plus de 30 minutes
      WARNING  : excursion de 30 minutes ou moins, OU température qui monte vite
                 (pente >= 0.5 °C / 30 min) à 7 °C ou plus, encore sous la limite
      OK       : sinon

    Entrée  : {"readings": [{"timestamp": iso8601, "value": float}, ...],
               "node_code": str (optionnel), "max_temp_c": float (optionnel)}
              (la clé "iso_timestamp" est aussi acceptée à la place de "timestamp")
    Sortie  : {"ok": True, "status": "OK"|"WARNING"|"CRITICAL", "excursion_minutes": float,
               "ongoing": bool, "max_temp": float, "last_temp": float,
               "slope_30m": float, "reasons": [codes], "node_code": str|None}
              ou {"ok": False, "reasons": [codes d'erreur]} si l'entrée est inutilisable.
    """

    name = "cold_chain_thermal_drift"

    @staticmethod
    def _parse(readings):
        """Renvoie (liste triée de (datetime, float), None) ou (None, code d'erreur)."""
        if not isinstance(readings, (list, tuple)):
            return None, "MISSING_READINGS"
        points = []
        for r in readings:
            try:
                raw_ts = r.get("timestamp") or r.get("iso_timestamp")
                ts = datetime.fromisoformat(str(raw_ts))
                value = float(r["value"])
            except (AttributeError, KeyError, TypeError, ValueError):
                return None, "INVALID_READING"
            if value != value:  # NaN
                return None, "INVALID_READING"
            points.append((ts, value))
        if len(points) < 2:
            return None, "NOT_ENOUGH_READINGS"
        points.sort(key=lambda p: p[0])
        return points, None

    @staticmethod
    def _longest_excursion(points, max_c, gap_min):
        """Plus longue suite de lectures > max_c : (minutes, début, fin_incluse) ou (0.0, None, None).

        Deux lectures au-dessus de la limite séparées par plus de gap_min minutes
        ne font pas une seule excursion (capteur muet entre les deux).
        """
        best = (0.0, None, None)
        run = []
        for i, (ts, v) in enumerate(points):
            if v > max_c and (not run or (ts - points[run[-1]][0]) <= timedelta(minutes=gap_min)):
                run.append(i)
            elif v > max_c:
                run = [i]
            else:
                run = []
            if run:
                minutes = (ts - points[run[0]][0]).total_seconds() / 60.0
                if minutes > best[0] or best[1] is None:
                    best = (minutes, run[0], run[-1])
        return best

    def run(self, data: dict) -> dict:
        max_c = float(data.get("max_temp_c", MAX_TEMP_C))
        points, error = self._parse(data.get("readings"))
        if error:
            return {"ok": False, "reasons": [error]}

        # pas d'échantillonnage typique = écart médian entre lectures (sert à tolérer un trou)
        gaps = sorted((b[0] - a[0]).total_seconds() / 60.0 for a, b in zip(points, points[1:]))
        step = gaps[len(gaps) // 2] or 5.0
        minutes, start, end = self._longest_excursion(points, max_c, gap_min=3 * step)
        has_excursion = start is not None
        ongoing = has_excursion and end == len(points) - 1

        last_ts, last_temp = points[-1]
        window = [p for p in points if p[0] >= last_ts - timedelta(minutes=SLOPE_WINDOW_MIN)]
        slope = round(window[-1][1] - window[0][1], 2) if len(window) >= 2 else 0.0

        reasons = []
        if has_excursion and minutes > CRITICAL_MIN_MINUTES:
            status, reasons = "CRITICAL", ["EXCURSION_OVER_30_MIN"]
        elif has_excursion:
            status, reasons = "WARNING", ["EXCURSION_UNDER_30_MIN"]
        elif slope >= SLOPE_WARN_C and last_temp >= WARN_NEAR_LIMIT_C:
            status, reasons = "WARNING", ["RISING_NEAR_LIMIT"]
        else:
            status = "OK"

        return {
            "ok": True, "status": status, "reasons": reasons,
            "excursion_minutes": round(minutes, 1) if has_excursion else 0.0,
            "ongoing": bool(ongoing),
            "max_temp": round(max(v for _, v in points), 2),
            "last_temp": round(last_temp, 2),
            "slope_30m": slope,
            "node_code": data.get("node_code"),
        }


def load_recent_readings(node_code: str, count: int = 48) -> list:
    """Les `count` dernières lectures TEMP d'un frigo (48 x 5 min = 4 h), du plus ancien au plus récent.

    Import tardif : Django doit être prêt (comme pour la Skill GS1).
    """
    from tunisovereign_core.models import TelemetryReading

    rows = (TelemetryReading.objects.filter(node__node_code=node_code, metric_type="TEMP")
            .order_by("-timestamp").values_list("timestamp", "value")[:count])
    return [{"timestamp": ts.isoformat(), "value": v} for ts, v in reversed(list(rows))]
