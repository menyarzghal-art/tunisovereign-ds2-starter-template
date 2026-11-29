"""Unit tests for DarjaIntentParserSkill (no network: the LLM is faked)."""
from types import SimpleNamespace

from skills.darja_intent_parser import DarjaIntentParserSkill


class FakeLLM:
    def __init__(self, content: str) -> None:
        self.content = content

    def invoke(self, messages):
        return SimpleNamespace(content=self.content)


class BrokenLLM:
    def invoke(self, messages):
        raise RuntimeError("Groq is down")


def kw(text: str) -> dict:
    return DarjaIntentParserSkill(use_llm=False).run({"text": text})


def test_verify_lot_darja():
    out = kw("nheb nverifi lot a123 fi Tunis")
    assert out["source"] == "keywords"
    assert out["intent"]["action"] == "VERIFY_LOT"
    assert out["intent"]["lot_number"] == "A123"
    assert out["intent"]["governorate"] == "Tunis"


def test_check_stock_with_gtin_and_governorate():
    out = kw("kadech stock mta3 06191234567890 fi Sfax")
    assert out["intent"]["action"] == "CHECK_STOCK"
    assert out["intent"]["gtin"] == "06191234567890"
    assert out["intent"]["governorate"] == "Sfax"


def test_rebalance_with_quantity():
    out = kw("nbaath 500 boites men Tunis")
    assert out["intent"]["action"] == "REBALANCE"
    assert out["intent"]["quantity"] == 500


def test_unknown_and_empty_text_never_crash():
    assert kw("bonjour")["intent"]["action"] == "UNKNOWN"
    assert kw("")["intent"]["action"] == "UNKNOWN"


def test_valid_llm_answer_is_used():
    fake = FakeLLM('{"action": "CHECK_STOCK", "gtin": "06191234567890", "governorate": "Sfax"}')
    out = DarjaIntentParserSkill(llm=fake).run({"text": "kadech stock fi Sfax"})
    assert out["source"] == "llm"
    assert out["intent"]["action"] == "CHECK_STOCK"


def test_llm_failure_or_invalid_answer_falls_back_to_keywords():
    broken = DarjaIntentParserSkill(llm=BrokenLLM()).run({"text": "nheb nverifi lot A123"})
    assert broken["source"] == "keywords"
    assert broken["intent"]["action"] == "VERIFY_LOT"

    hacked = DarjaIntentParserSkill(llm=FakeLLM('{"action": "DELETE_EVERYTHING"}'))
    out = hacked.run({"text": "nheb nverifi lot A123"})
    assert out["source"] == "keywords"
    assert out["intent"]["action"] == "VERIFY_LOT"