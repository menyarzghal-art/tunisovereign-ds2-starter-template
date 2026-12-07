"""PharmaSovereign-TN gRPC server (Track 2).

Implements TelemetryIngestService from protos/tunisovereign.proto:
  - StreamTelemetry (client-streaming): HMAC check, node lookup, storage.
  - TriggerUrgentAudit (unary): runs the LangGraph agent on one node, returns status + tx_hash.

Rules agreed with A (Django models owner):
  - metric_type is exactly "TEMP" or "SCAN".
  - TEMP: value = temperature in C, stored with bulk_create.
  - SCAN: never trust the sent value. Run GS1BarcodeAndLotVerifierSkill with the
    governorate of the node's facility, store value 1.0 if valid else 0.0,
    scan_payload = {"gtin", "lot_number", **verdict}. Saved one by one.
  - Unknown node or bad signature: reject the packet, never crash the stream.
  - gtin and lot_number are part of the signed string.
"""
import hashlib
import hmac
import logging
import os
import sys
import time
from concurrent import futures
from datetime import datetime, timezone

# --- paths and Django setup (must happen before importing models) -------------
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "backend"), os.path.dirname(os.path.abspath(__file__))):
    if p not in sys.path:
        sys.path.insert(0, p)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

import grpc  # noqa: E402
from django.db import close_old_connections  # noqa: E402

import tunisovereign_pb2 as pb2  # noqa: E402
import tunisovereign_pb2_grpc as pb2_grpc  # noqa: E402
from skills.gs1_verifier import GS1BarcodeAndLotVerifierSkill  # noqa: E402
from tunisovereign_core import agent_trigger  # noqa: E402
from tunisovereign_core.detection_service import run_detection  # noqa: E402
from tunisovereign_core.models import PharmacyNode, TelemetryReading  # noqa: E402

logger = logging.getLogger("grpc_service")

HMAC_SECRET = os.environ.get("GRPC_HMAC_SECRET", "dev-hmac-secret")
BULK_SIZE = 500
VALID_METRICS = ("TEMP", "SCAN")


def expected_signature(p) -> str:
    """Same string as simulator/simulator.py, gtin and lot_number included."""
    payload = (f"{p.node_code}|{p.governorate}|{p.metric_type}|{p.value:.2f}|"
               f"{p.iso_timestamp}|{p.gtin}|{p.lot_number}")
    return hmac.new(HMAC_SECRET.encode("utf-8"), payload.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def parse_timestamp(iso: str) -> datetime:
    ts = datetime.fromisoformat(iso)
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


class TelemetryIngestServicer(pb2_grpc.TelemetryIngestServiceServicer):
    """Contract-first binary ingestion of cold-chain temperatures and GS1 scans."""

    def __init__(self):
        self.gs1 = GS1BarcodeAndLotVerifierSkill()

    def StreamTelemetry(self, request_iterator, context):
        close_old_connections()
        nodes = {}          # node_code -> PharmacyNode (cache for the stream)
        buffer = []         # TEMP readings waiting for bulk_create
        accepted = 0
        rejected = 0
        anomaly = False
        detection_failed = False
        agent_thread_id = ""

        def flush():
            if buffer:
                TelemetryReading.objects.bulk_create(buffer)
                buffer.clear()

        for p in request_iterator:
            try:
                if p.metric_type not in VALID_METRICS:
                    raise ValueError(f"bad metric_type {p.metric_type!r}")
                if not hmac.compare_digest(p.signature_hmac, expected_signature(p)):
                    raise ValueError("bad HMAC signature")

                node = nodes.get(p.node_code)
                if node is None:
                    node = (PharmacyNode.objects.select_related("facility")
                            .filter(node_code=p.node_code).first())
                    if node is None:
                        raise ValueError(f"unknown node {p.node_code!r}")
                    nodes[p.node_code] = node

                ts = parse_timestamp(p.iso_timestamp)

                if p.metric_type == "TEMP":
                    buffer.append(TelemetryReading(
                        node=node, timestamp=ts, metric_type="TEMP",
                        value=p.value, ingestion_protocol="gRPC"))
                    if len(buffer) >= BULK_SIZE:
                        flush()
                else:  # SCAN: do not trust p.value, run the skill instead
                    verdict = self.gs1.run({
                        "gtin": p.gtin,
                        "lot_number": p.lot_number,
                        "scanned_governorate": node.facility.governorate,
                    })
                    TelemetryReading.objects.create(
                        node=node, timestamp=ts, metric_type="SCAN",
                        value=1.0 if verdict.get("valid") else 0.0,
                        scan_payload={"gtin": p.gtin, "lot_number": p.lot_number, **verdict},
                        ingestion_protocol="gRPC")
                accepted += 1
            except Exception as exc:  # reject this packet, keep the stream alive
                rejected += 1
                logger.warning("packet rejected: %s", exc)

        flush()
        try:  # detection must never break the stream
            summary = run_detection(set(nodes))
            anomaly = summary["critical"] > 0   # only CRITICAL events count as a trigger
            if agent_trigger.autorun_enabled():   # one thread per CRITICAL event, comma separated
                agent_thread_id = ",".join(f"anomaly-{i}" for i in summary["critical_event_ids"])
            logger.info("detection: %s", summary)
        except Exception:
            logger.exception("anomaly detection failed")
            detection_failed = True
        logger.info("stream done: accepted=%d rejected=%d anomaly=%s", accepted, rejected, anomaly)
        return pb2.IngestAck(accepted_count=accepted, anomaly_triggered=anomaly,
                             agent_thread_id=agent_thread_id, detection_failed=detection_failed)

    def TriggerUrgentAudit(self, request, context):
        """Unary RPC: run the LangGraph agent now on one node and return its status + tx_hash.

        Uses the latest anomaly of the node (same payload as the automatic trigger), or a
        cold-chain check when the node has none. A CRITICAL case returns PAUSED: an auditor
        then approves it with POST /api/v1/agent/approve/ {"thread_id": ...}."""
        close_old_connections()
        logger.info("urgent audit requested for %s: %s", request.node_code, request.reason)
        node = (PharmacyNode.objects.select_related("facility")
                .filter(node_code=request.node_code).first())
        if node is None:
            context.set_code(grpc.StatusCode.NOT_FOUND)
            context.set_details(f"unknown node {request.node_code!r}")
            return pb2.AuditResponse(status="UNKNOWN_NODE", tx_hash="")
        event = node.anomalies.order_by("-detected_at").first()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        if event is not None:
            payload = agent_trigger.build_payload(event)
        else:
            payload = {"node_code": node.node_code, "governorate": node.facility.governorate,
                       "anomaly_type": "THERMAL_EXCURSION", "severity": "MEDIUM", "score": 0.0}
        payload.update(thread_id=f"audit-{node.node_code}-{stamp}", reason=request.reason)
        try:
            result = agent_trigger.call_agent("GRPC_URGENT_AUDIT", payload)
        except Exception as exc:  # frontier: the agent never raises, but stay safe
            logger.exception("urgent audit failed")
            return pb2.AuditResponse(status=f"FAILED: {type(exc).__name__}", tx_hash="")
        finally:
            close_old_connections()
        return pb2.AuditResponse(status=f"{result.get('status')} thread={result.get('thread_id')}",
                                 tx_hash=result.get("tx_hash") or "")


def serve(port: int = int(os.environ.get("GRPC_PORT", "50051"))):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
    pb2_grpc.add_TelemetryIngestServiceServicer_to_server(TelemetryIngestServicer(), server)
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    logger.info("PharmaSovereign gRPC server listening on port %d", port)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.stop(0)


if __name__ == "__main__":
    serve()
