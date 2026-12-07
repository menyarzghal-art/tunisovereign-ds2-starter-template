"""Classe de base commune a toutes les Skills de l'agent (contrat d'interface, docs/CONTRACTS.md)."""
import logging
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)


class BaseAgentSkill(ABC):
    """Une Skill recoit un dict et renvoie un dict. Elle est testee seule (pytest)."""

    name: str = "base_skill"

    @abstractmethod
    def run(self, data: dict[str, Any]) -> dict[str, Any]:
        """Execute la Skill. A implementer dans chaque sous-classe."""
        raise NotImplementedError

    def safe_run(self, data: dict[str, Any]) -> dict[str, Any]:
        """Comme run(), mais ne leve jamais : l'erreur est renvoyee dans la sortie."""
        try:
            return self.run(data)
        except Exception as exc:  # frontiere entre la Skill et l'agent
            logger.exception("Skill %s en echec", self.name)
            return {"ok": False, "error": str(exc), "skill": self.name}
