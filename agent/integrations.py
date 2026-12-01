"""Adapters between the graph and the other members' real components (safe failure modes)."""
import logging
from typing import Any

logger = logging.getLogger(__name__)


def verify_scan(anomaly: dict[str, Any]) -> dict[str, Any]:
    """Run A's GS1 skill when the event carries a scan. {} means nothing to verify."""
    if not (anomaly.get("gtin") and anomaly.get("lot_number")):
        return {}
    scanned = anomaly.get("scanned_governorate")
    if scanned is None and anomaly.get("anomaly_type") == "DIVERSION":
        # assumption to confirm with B: the governorate of a DIVERSION event is where the box was scanned
        scanned = anomaly.get("governorate")
    try:
        from agent.recorder import _setup_django
        _setup_django()  # the GS1 skill reads MedicineBatch through the Django ORM
        from skills.gs1_verifier import GS1BarcodeAndLotVerifierSkill
        return GS1BarcodeAndLotVerifierSkill().run({
            "gtin": anomaly["gtin"],
            "lot_number": anomaly["lot_number"],
            "scanned_governorate": scanned,
        })
    except Exception:  # frontier: Django / database
        logger.exception("GS1 skill failed: rejecting the scan to be safe")
        return {"valid": False, "reasons": ["GS1_UNAVAILABLE"],
                "diversion_suspected": False, "batch_id": None}


def check_cold_chain(anomaly: dict[str, Any]) -> dict[str, Any]:
    """Run B's ColdChain skill on the last readings of the fridge. {} means not applicable.

    Only THERMAL_EXCURSION events with a node_code are checked. A failure returns
    {"ok": False, ...}: the caller must treat it as "not verified", never as OK."""
    if anomaly.get("anomaly_type") != "THERMAL_EXCURSION" or not anomaly.get("node_code"):
        return {}
    node_code = anomaly["node_code"]
    try:
        from agent.recorder import _setup_django
        _setup_django()  # load_recent_readings reads TelemetryReading through the ORM
        from skills.coldchain_thermal_drift import ColdChainThermalDriftSkill, load_recent_readings
        return ColdChainThermalDriftSkill().run({
            "readings": load_recent_readings(node_code),
            "node_code": node_code,
        })
    except Exception:  # frontier: Django / database
        logger.exception("ColdChain skill failed: the excursion stays unverified")
        return {"ok": False, "reasons": ["COLDCHAIN_UNAVAILABLE"]}


def make_commitment(state: dict[str, Any]) -> dict[str, Any]:
    """Run D's ZK skill on the approved transfer. Returns {"ok": ..., ...}.

    On success the result also carries "transfer": the exact fields that were committed."""
    plan = state.get("plan", {})
    anomaly = state.get("anomaly", {})
    stock = state.get("stock_info", {}).get("stock", {})
    quantity = plan.get("approved", 0)
    data = {
        "mode": "commit",
        "batch_id": anomaly.get("batch_id") or plan.get("gtin", ""),
        "lot_number": anomaly.get("lot_number") or "UNKNOWN",
        "from_facility": plan.get("from_gov", ""),
        "to_facility": plan.get("to_gov", ""),
        "quantity": quantity,
        "manifest_quantity": anomaly.get("manifest_quantity")
        or stock.get(plan.get("from_gov"), quantity),
    }
    try:
        from skills.zk_custody_prover import ZKBatchCustodyProverSkill
        result = ZKBatchCustodyProverSkill().run(data)
        if result.get("ok"):
            transfer = {key: data[key] for key in
                        ("batch_id", "lot_number", "from_facility", "to_facility", "quantity")}
            transfer["quantity"] = int(transfer["quantity"])
            result = {**result, "transfer": transfer}
        return result
    except Exception:
        logger.exception("ZK skill failed")
        return {"ok": False, "reasons": ["ZK_SKILL_ERROR"]}


def anchor_on_chain(commitment: str, governorate: str, thread_id: str,
                    units: int, max_units: int) -> dict[str, Any]:
    """Call D's anchor_commitment. Never raises, never invents a tx_hash."""
    try:
        from chain.client import anchor_commitment
        return {"ok": True, **anchor_commitment(commitment, governorate, thread_id,
                                                units, max_units)}
    except Exception as exc:  # AnchorRejected, Anvil unreachable, missing env var or ABI
        logger.exception("On-chain anchoring failed")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}