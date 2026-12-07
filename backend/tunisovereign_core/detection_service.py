"""Django side of the anomaly detection (Track 2).

Reads TEMP readings from the database, runs the detectors from ml_anomaly.py and
stores the resulting events with the ORM.

Rules agreed with A:
  - AnomalyAndForecastEvent.objects.create(...), never bulk_create: the dashboard
    alert is sent by a post_save signal, which bulk_create does not trigger.
  - drift = THERMAL_EXCURSION + MEDIUM; > 8.5 C for 30+ min = THERMAL_EXCURSION + CRITICAL;
    wrong-governorate scan = DIVERSION + CRITICAL with `batch` filled in.
  - isolation_forest_score: real IsolationForest score_samples (negative = more abnormal);
    Z value for Z-score-only events (see "score_source" in ml_anomaly.build_events).
    For DIVERSION there is no ML score: 0.0 is stored (the verdict comes from the GS1 skill).
  - Only CRITICAL events should trigger the agent and the n8n webhook; that is done
    by the post_save signal on A's side, not here.
"""
import logging
import os

import pandas as pd

from .ml_anomaly import build_events, detect_all
from .models import AnomalyAndForecastEvent, MedicineBatch, PharmacyNode, TelemetryReading

logger = logging.getLogger(__name__)

CONTAMINATION = float(os.getenv("IFOREST_CONTAMINATION", "0.04"))  # voir docs/ML_REPORT.md


def load_temperature_frame(node_codes=None) -> pd.DataFrame:
    """TEMP readings as a DataFrame (node_code, iso_timestamp, value), one row per node/time."""
    qs = TelemetryReading.objects.filter(metric_type="TEMP")
    if node_codes:
        qs = qs.filter(node__node_code__in=list(node_codes))
    rows = qs.values_list("node__node_code", "timestamp", "value")
    df = pd.DataFrame(list(rows), columns=["node_code", "timestamp", "value"])
    if df.empty:
        return df
    df["iso_timestamp"] = df["timestamp"].map(lambda t: t.isoformat())
    return (df.drop(columns="timestamp")
              .drop_duplicates(["node_code", "iso_timestamp"])
              .reset_index(drop=True))


def _create_thermal_events(df, nodes, contamination):
    """Create THERMAL_EXCURSION events (MEDIUM or CRITICAL).
    Returns (ids of the new CRITICAL events, number of new MEDIUM events)."""
    res = detect_all(df, contamination=contamination)
    existing = {(e.node_id, e.severity, round(e.isolation_forest_score, 4))
                for e in AnomalyAndForecastEvent.objects.filter(
                    anomaly_type="THERMAL_EXCURSION", node__in=list(nodes.values()))}
    critical_ids, medium = [], 0
    for ev in build_events(res):
        node = nodes[ev["node_code"]]
        key = (node.id, ev["severity"], round(ev["score"], 4))
        if key in existing:      # same episode already stored by a previous run
            continue
        created = AnomalyAndForecastEvent.objects.create(      # ORM create: fires post_save
            node=node, anomaly_type="THERMAL_EXCURSION", severity=ev["severity"],
            isolation_forest_score=ev["score"])
        existing.add(key)
        if ev["severity"] == "CRITICAL":
            critical_ids.append(created.id)
        else:
            medium += 1
        logger.info("event %s %s node=%s %s..%s max=%.2f", ev["anomaly_type"], ev["severity"],
                    ev["node_code"], ev["start"], ev["end"], ev["max_temp"])
    return critical_ids, medium


def _create_diversion_events(nodes):
    """One DIVERSION + CRITICAL event per (node, lot) with a wrong-governorate scan.
    Returns the ids of the new events."""
    created = []
    scans = TelemetryReading.objects.filter(
        metric_type="SCAN", node__in=list(nodes.values()),
        scan_payload__diversion_suspected=True).order_by("timestamp")
    seen = {(e.node_id, e.batch_id) for e in AnomalyAndForecastEvent.objects.filter(
        anomaly_type="DIVERSION", node__in=list(nodes.values()))}
    for scan in scans:
        batch = MedicineBatch.objects.filter(pk=scan.scan_payload.get("batch_id")).first()
        key = (scan.node_id, batch.pk if batch else None)
        if key in seen:
            continue
        event = AnomalyAndForecastEvent.objects.create(
            node=scan.node, batch=batch, anomaly_type="DIVERSION", severity="CRITICAL",
            isolation_forest_score=0.0)   # 0.0 = not an ML detection, rule-based GS1 verdict
        seen.add(key)
        created.append(event.id)
    return created


def run_detection(node_codes=None, contamination=CONTAMINATION) -> dict:
    """Detect anomalies for the given nodes (all nodes if None) and store the events.

    Returns {"critical": n, "medium": n, "diversion": n, "critical_event_ids": [ids]}:
    numbers of NEW events, and the ids of the new CRITICAL ones (thermal and diversion).
    """
    summary = {"critical": 0, "medium": 0, "diversion": 0, "critical_event_ids": []}
    qs = PharmacyNode.objects.all()
    if node_codes:
        qs = qs.filter(node_code__in=list(node_codes))
    nodes = {n.node_code: n for n in qs}
    if not nodes:
        return summary

    df = load_temperature_frame(nodes.keys())
    if len(df) >= 20:   # not enough history to say anything meaningful
        thermal_ids, summary["medium"] = _create_thermal_events(df, nodes, contamination)
        summary["critical_event_ids"] += thermal_ids
    diversion_ids = _create_diversion_events(nodes)
    summary["diversion"] = len(diversion_ids)
    summary["critical_event_ids"] += diversion_ids     # DIVERSION is always CRITICAL
    summary["critical"] = len(summary["critical_event_ids"])
    return summary
