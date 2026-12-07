"""Stock data for the MCP server: mock by default, Django database when MCP_DATA_SOURCE=db."""
import asyncio
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
T = TypeVar("T")

# Mock data (MCP_DATA_SOURCE=mock): the two demo GTINs of the tests + the GTINs of seed_data,
# so that the agent also works on the real lots when the database is not used.
MOCK_STOCK = {
    "06191234567890": {"Tunis": 9000, "Sfax": 1200, "Jendouba": 150, "Tataouine": 80},
    "06199876543210": {"Tunis": 500, "Sfax": 400, "Jendouba": 300, "Tataouine": 250},
    "6199010000118": {"Tunis": 5000, "Sfax": 1200},          # insuline (LOT-INS-2026A / S)
    "6199010000286": {"Tunis": 3000, "Jendouba": 100},        # vaccin (LOT-VAC-2026B)
    "6199010000354": {"Tunis": 2000, "Sfax": 300},            # oncologie (LOT-ONC-2026C)
    "6199010000422": {"Tunis": 1500, "Tataouine": 60},        # diabete (LOT-DIA-2026D)
}
MOCK_DAILY_USE = {"Tunis": 100, "Sfax": 60, "Jendouba": 30, "Tataouine": 20}
DEFAULT_DAILY_USE = 50  # no consumption field in the models: constant for other governorates
POLICY = {"min_runway_days": 5, "cold_chain_max_c": 8.0}


def use_database() -> bool:
    return os.environ.get("MCP_DATA_SOURCE", "mock").strip().lower() == "db"


def daily_use(governorate: str) -> int:
    return MOCK_DAILY_USE.get(governorate, DEFAULT_DAILY_USE)


def _run_sync(fn: Callable[[], T]) -> T:
    """Run a blocking ORM call; in a worker thread if an event loop is running (FastMCP)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result()


def _db_stock() -> dict[str, dict[str, int]]:
    """Total quantity per GTIN and governorate of the facility holding the batch."""
    def query() -> dict[str, dict[str, int]]:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from agent.recorder import _setup_django
        _setup_django()
        from django.db.models import Sum
        from tunisovereign_core.models import MedicineBatch
        rows = (MedicineBatch.objects
                .values("gtin", "current_facility__governorate")
                .annotate(total=Sum("quantity")))
        stock: dict[str, dict[str, int]] = {}
        for row in rows:
            stock.setdefault(row["gtin"], {})[row["current_facility__governorate"]] = int(row["total"])
        return stock

    return _run_sync(query)


def load_stock() -> tuple[dict[str, dict[str, int]], str]:
    """Return (stock, source). Falls back to the mock data if the database is unavailable."""
    if use_database():
        try:
            return _db_stock(), "database"
        except Exception:  # frontier: Django / database
            logger.exception("MCP database unavailable, using mock data")
    return MOCK_STOCK, "mock"


def critical_shortages() -> list[dict]:
    """Every (gtin, governorate) whose runway is below the minimum."""
    stock, _ = load_stock()
    result = []
    for gtin, by_gov in stock.items():
        for gov, units in by_gov.items():
            runway = units / daily_use(gov)
            if runway < POLICY["min_runway_days"]:
                result.append({"gtin": gtin, "governorate": gov, "units": units,
                               "runway_days": round(runway, 1)})
    return result