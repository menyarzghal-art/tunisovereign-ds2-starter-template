"""PCT Inventory MCP server (PharmaSovereign-TN).

Exposes (JSON-RPC 2.0, official mcp SDK / FastMCP):
  - 2 resources : pct://medicines/critical-shortages, pct://governorate/{gov}/stock-policy
  - 2 tools     : query_national_stock(gtin), plan_emergency_rebalancing(gtin, from_gov, qty)
  - 1 prompt    : emergency_rebalancing_prompt(gtin, governorate, anomaly_type)
Data: mock by default, Django database when MCP_DATA_SOURCE=db (see inventory.py).
Test: npx @modelcontextprotocol/inspector python mcp_server/tunisovereign_mcp.py"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # so that it also runs as a script (MCP Inspector)
    sys.path.insert(0, str(ROOT))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from mcp_server import inventory  # noqa: E402

mcp = FastMCP("PCTInventoryMCP")


@mcp.resource("pct://medicines/critical-shortages")
def critical_shortages() -> list[dict]:
    """Medicines whose stock is below the minimum runway in some governorate."""
    return inventory.critical_shortages()


@mcp.resource("pct://governorate/{gov}/stock-policy")
def stock_policy(gov: str) -> dict:
    """Stock and cold-chain policy for one governorate."""
    return {"governorate": gov, **inventory.POLICY, "daily_use": inventory.daily_use(gov)}


@mcp.tool()
def query_national_stock(gtin: str) -> dict:
    """Stock per governorate for a given GTIN."""
    stock, source = inventory.load_stock()
    by_gov = stock.get(gtin)
    if not by_gov:
        return {"gtin": gtin, "found": False, "stock": {}, "source": source}
    return {"gtin": gtin, "found": True, "stock": by_gov,
            "total": sum(by_gov.values()), "source": source}


@mcp.tool()
def plan_emergency_rebalancing(gtin: str, from_gov: str, qty: int) -> dict:
    """Deterministic transfer plan: quantity <= available surplus of from_gov."""
    stock, source = inventory.load_stock()
    by_gov = stock.get(gtin)
    if not by_gov or from_gov not in by_gov:
        return {"ok": False, "reason": "unknown gtin or governorate", "source": source}
    others = [g for g in by_gov if g != from_gov]
    if not others:
        return {"ok": False, "reason": "no other governorate holds this gtin", "source": source}
    reserve = inventory.daily_use(from_gov) * inventory.POLICY["min_runway_days"]
    surplus = max(0, by_gov[from_gov] - reserve)
    approved = min(qty, surplus)
    to_gov = min(others, key=lambda g: by_gov[g] / inventory.daily_use(g))
    return {"ok": approved > 0, "gtin": gtin, "from_gov": from_gov, "to_gov": to_gov,
            "requested": qty, "approved": approved, "surplus": surplus, "source": source}


@mcp.prompt()
def emergency_rebalancing_prompt(gtin: str, governorate: str, anomaly_type: str = "THERMAL_EXCURSION") -> str:
    """Prompt template given to the LLM planner (ReAct) when an anomaly is detected."""
    return (
        "You are the PharmaSovereign-TN logistics agent of the Pharmacie Centrale de Tunisie. "
        f"A {anomaly_type} anomaly was detected in {governorate} for GTIN {gtin}. "
        "1) Call query_national_stock to read the stock per governorate. "
        "2) Call plan_emergency_rebalancing to get a deterministic, policy-compliant transfer. "
        "Never invent quantities: use only tool results. "
        "Answer with ONLY a JSON object: gtin, from_gov, to_gov, qty, rationale."
    )


if __name__ == "__main__":
    # stdio by default (MCP Inspector). In Docker: MCP_TRANSPORT=sse
    # exposes the server over HTTP (port 8765) so that it stays up as a service.
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "sse":
        mcp.settings.host = os.environ.get("MCP_HOST", "0.0.0.0")
        mcp.settings.port = int(os.environ.get("MCP_PORT", "8765"))
    mcp.run(transport=transport)