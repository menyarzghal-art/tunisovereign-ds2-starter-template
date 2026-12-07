"""LLM helper: ReAct loop over the MCP tools, with a deterministic fallback."""
import json
import logging
import os

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from pydantic import BaseModel, Field

from mcp_server import tunisovereign_mcp as mcp_tools

load_dotenv()
logger = logging.getLogger(__name__)
MAX_STEPS = 4  # hard limit on the ReAct loop

SYSTEM_PROMPT = (
    "You are the PharmaSovereign-TN logistics agent for the Tunisian Central Pharmacy. "
    "Use the tools to check the national stock, then plan an emergency transfer. "
    "Never invent numbers: use only tool results. "
    "When done, answer with ONLY a JSON object with the keys: "
    "gtin, from_gov, to_gov, qty (integer), rationale (one short sentence)."
)


class RebalancePlan(BaseModel):
    """Validated plan produced by the LLM."""
    gtin: str
    from_gov: str
    to_gov: str
    qty: int = Field(ge=0)
    rationale: str


@tool
def query_national_stock(gtin: str) -> dict:
    """Get the national stock per governorate for a GTIN."""
    return mcp_tools.query_national_stock(gtin)


@tool
def plan_emergency_rebalancing(gtin: str, from_gov: str, qty: int) -> dict:
    """Plan an emergency transfer of qty units of a GTIN out of from_gov."""
    return mcp_tools.plan_emergency_rebalancing(gtin, from_gov, qty)


TOOLS = {t.name: t for t in (query_national_stock, plan_emergency_rebalancing)}


def get_llm():
    """LLM choisi dans .env, sans toucher au code :
    LLM_PROVIDER=groq (defaut, GROQ_MODEL) ou LLM_PROVIDER=ollama (local, OLLAMA_MODEL).
    En cas d'echec du LLM, le planner et la Skill Darja ont un repli deterministe."""
    provider = os.environ.get("LLM_PROVIDER", "groq").strip().lower()
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=os.environ.get("OLLAMA_MODEL", "llama3.2:3b"),
                          base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                          temperature=0)
    return ChatGroq(model=os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
                    temperature=0, timeout=30, max_retries=2)


def log_llm_failure(exc: Exception, what: str) -> None:
    """One readable warning when the LLM is unavailable (the traceback only appears at DEBUG)."""
    status = getattr(exc, "status_code", None)
    if status == 401:
        logger.warning("%s: Groq rejected the API key (401). Put your own key in GROQ_API_KEY "
                       "(.env). Using the deterministic fallback.", what)
    elif status == 404:
        logger.warning("%s: Groq does not know the model %r (404). Check GROQ_MODEL in .env. "
                       "Using the deterministic fallback.", what, os.environ.get("GROQ_MODEL"))
    elif status == 429:
        logger.warning("%s: Groq rate limit reached (429). Using the deterministic fallback.", what)
    else:
        logger.warning("%s: LLM unavailable (%s: %s). Using the deterministic fallback.",
                       what, type(exc).__name__, str(exc)[:200])
    logger.debug("%s: LLM failure details", what, exc_info=True)


def _fallback_plan(gtin: str, from_gov: str, qty: int) -> dict:
    """Deterministic plan used when the LLM fails."""
    plan = mcp_tools.plan_emergency_rebalancing(gtin, from_gov, qty)
    return {"gtin": gtin, "from_gov": from_gov, "to_gov": plan.get("to_gov", ""),
            "qty": int(plan.get("approved", 0)),
            "rationale": "Deterministic fallback (LLM unavailable)", "source": "fallback",
            "tools_used": ["plan_emergency_rebalancing"]}


def react_plan(gtin: str, from_gov: str, qty: int) -> dict:
    """Run the ReAct loop. Always returns a plan, never raises."""
    tools_used: list[str] = []
    try:
        llm = get_llm().bind_tools(list(TOOLS.values()))
        messages = [SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(content=f"Anomaly on GTIN {gtin} in {from_gov}. "
                                         f"Plan the transfer of {qty} units.")]
        ai = None
        for step in range(MAX_STEPS):
            ai = llm.invoke(messages)
            messages.append(ai)
            if not ai.tool_calls:          # the LLM is done reasoning
                break
            for call in ai.tool_calls:     # Act: run each requested tool
                logger.info("ReAct step %d: tool %s %s", step, call["name"], call["args"])
                tools_used.append(call["name"])
                result = TOOLS[call["name"]].invoke(call["args"])
                messages.append(ToolMessage(content=json.dumps(result),
                                            tool_call_id=call["id"]))
        text = ai.content if isinstance(ai.content, str) else str(ai.content)
        start, end = text.find("{"), text.rfind("}")
        plan = RebalancePlan.model_validate_json(text[start:end + 1])
        return {**plan.model_dump(), "source": "llm", "tools_used": tools_used}
    except Exception as exc:  # frontier: LLM / network / invalid JSON
        log_llm_failure(exc, "Planner")
        return _fallback_plan(gtin, from_gov, qty)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(react_plan("06191234567890", "Tunis", 3000))