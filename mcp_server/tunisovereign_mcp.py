"""PCT Inventory MCP server (PharmaSovereign-TN). Mock data for now."""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("PCTInventoryMCP")

# --- Mock data: to be replaced by A's API later ---
STOCK = {
    "06191234567890": {"Tunis": 9000, "Sfax": 1200, "Jendouba": 150, "Tataouine": 80},
    "06199876543210": {"Tunis": 500, "Sfax": 400, "Jendouba": 300, "Tataouine": 250},
}
DAILY_USE = {"Tunis": 100, "Sfax": 60, "Jendouba": 30, "Tataouine": 20}
POLICY = {"min_runway_days": 5, "cold_chain_max_c": 8.0}


@mcp.resource("pct://medicines/critical-shortages")
def critical_shortages() -> list[dict]:
    """Medicines whose stock is below the minimum runway in some governorate."""
    result = []
    for gtin, by_gov in STOCK.items():
        for gov, units in by_gov.items():
            runway = units / DAILY_USE[gov]
            if runway < POLICY["min_runway_days"]:
                result.append({"gtin": gtin, "governorate": gov, "units": units,
                               "runway_days": round(runway, 1)})
    return result


@mcp.resource("pct://governorate/{gov}/stock-policy")
def stock_policy(gov: str) -> dict:
    """Stock and cold-chain policy for one governorate."""
    return {"governorate": gov, **POLICY, "daily_use": DAILY_USE.get(gov)}


@mcp.tool()
def query_national_stock(gtin: str) -> dict:
    """Stock per governorate for a given GTIN."""
    by_gov = STOCK.get(gtin)
    if by_gov is None:
        return {"gtin": gtin, "found": False, "stock": {}}
    return {"gtin": gtin, "found": True, "stock": by_gov, "total": sum(by_gov.values())}


@mcp.tool()
def plan_emergency_rebalancing(gtin: str, from_gov: str, qty: int) -> dict:
    """Deterministic transfer plan: quantity <= available surplus of from_gov."""
    by_gov = STOCK.get(gtin)
    if by_gov is None or from_gov not in by_gov:
        return {"ok": False, "reason": "unknown gtin or governorate"}
    reserve = DAILY_USE[from_gov] * POLICY["min_runway_days"]
    surplus = max(0, by_gov[from_gov] - reserve)
    approved = min(qty, surplus)
    to_gov = min((g for g in by_gov if g != from_gov),
                 key=lambda g: by_gov[g] / DAILY_USE[g])
    return {"ok": approved > 0, "gtin": gtin, "from_gov": from_gov, "to_gov": to_gov,
            "requested": qty, "approved": approved, "surplus": surplus}


if __name__ == "__main__":
    mcp.run()