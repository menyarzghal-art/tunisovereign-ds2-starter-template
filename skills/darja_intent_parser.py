"""DarjaIntentParserSkill: Darja/French command -> intent JSON (LLM first, keyword fallback)."""
import json
import logging
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel

from skills.base import BaseAgentSkill

logger = logging.getLogger(__name__)

Action = Literal["VERIFY_LOT", "CHECK_STOCK", "REBALANCE", "COLD_CHAIN", "UNKNOWN"]

GOVERNORATES = [
    "Tunis", "Sfax", "Jendouba", "Tataouine", "Ariana", "Ben Arous", "Manouba", "Nabeul",
    "Zaghouan", "Bizerte", "Beja", "Kef", "Siliana", "Sousse", "Monastir", "Mahdia",
    "Kairouan", "Kasserine", "Sidi Bouzid", "Gabes", "Medenine", "Tozeur", "Kebili", "Gafsa",
]

# Order matters: the first group that matches wins.
KEYWORDS: dict[str, list[str]] = {
    "REBALANCE": ["transfer", "transfert", "nbaath", "nba3ath", "ba3ath", "equilibr", "équilibr", "rebalanc"],
    "VERIFY_LOT": ["verifi", "vérifi", "verif", "check lot", "controle", "contrôle"],
    "COLD_CHAIN": ["froid", "frigo", "temperature", "température", "skhana", "skhouna"],
    "CHECK_STOCK": ["stock", "kadech", "9adech", "qadech", "disponible", "famma", "rupture"],
}

SYSTEM_PROMPT = (
    "Tu analyses une commande d'un pharmacien tunisien, écrite en darija (alphabet latin) "
    "ou en français. Réponds UNIQUEMENT avec un objet JSON ayant les clés : "
    "action (VERIFY_LOT, CHECK_STOCK, REBALANCE, COLD_CHAIN ou UNKNOWN), "
    "gtin (8, 12, 13 ou 14 chiffres, ou null), lot_number (ou null), governorate (ou null), "
    "quantity (entier ou null). N'invente rien : mets null si l'info est absente."
)


class DarjaIntent(BaseModel):
    """Validated intent. Anything outside this schema is rejected."""
    action: Action = "UNKNOWN"
    gtin: Optional[str] = None
    lot_number: Optional[str] = None
    governorate: Optional[str] = None
    quantity: Optional[int] = None


def keyword_parse(text: str) -> DarjaIntent:
    """Deterministic fallback: keywords and regex, no network."""
    low = text.lower()
    action: Action = "UNKNOWN"
    for name, words in KEYWORDS.items():
        if any(w in low for w in words):
            action = name  # type: ignore[assignment]
            break
    gtin = re.search(r"\b(\d{14}|\d{13}|\d{12}|\d{8})\b", text)   # GTIN-14/13/12/8
    lot = re.search(r"\blot\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9\-_]*)", text, re.IGNORECASE)
    qty = (re.search(r"\b(\d{1,6})\s*(?:boites?|boîtes?|unites?|unités?|units?|pieces?|pièces?)\b", text, re.IGNORECASE)
           or re.search(r"(?:qty|quantite|quantité)\s*[:=]?\s*(\d{1,6})", text, re.IGNORECASE))
    gov = next((g for g in GOVERNORATES if g.lower() in low), None)
    return DarjaIntent(
        action=action,
        gtin=gtin.group(1) if gtin else None,
        lot_number=lot.group(1).upper() if lot else None,
        governorate=gov,
        quantity=int(qty.group(1)) if qty else None,
    )


class DarjaIntentParserSkill(BaseAgentSkill):
    """Parse a text command (Darja/French) into a structured intent."""

    name = "darja_intent_parser"
    skill_name = "DarjaIntentParserSkill"

    def __init__(self, use_llm: bool = True, llm: Any = None) -> None:
        self.use_llm = use_llm
        self.llm = llm  # injectable, so tests never call the network

    def _llm_parse(self, text: str) -> DarjaIntent:
        llm = self.llm
        if llm is None:
            from agent.llm import get_llm  # lazy: only needed when the LLM is really used
            llm = get_llm()
        reply = llm.invoke([("system", SYSTEM_PROMPT), ("human", text)])
        content = reply.content if isinstance(reply.content, str) else str(reply.content)
        start, end = content.find("{"), content.rfind("}")
        return DarjaIntent.model_validate(json.loads(content[start:end + 1]))

    def run(self, data: dict[str, Any]) -> dict[str, Any]:
        text = str(data.get("text", "")).strip()
        if not text:
            return {"ok": True, "skill": self.skill_name, "source": "keywords",
                    "intent": DarjaIntent().model_dump()}
        if self.use_llm:
            try:
                intent = self._llm_parse(text)
                return {"ok": True, "skill": self.skill_name, "source": "llm",
                        "intent": intent.model_dump()}
            except Exception:  # frontier: network, invalid JSON, schema violation
                logger.exception("LLM parsing failed, using keyword fallback")
        return {"ok": True, "skill": self.skill_name, "source": "keywords",
                "intent": keyword_parse(text).model_dump()}