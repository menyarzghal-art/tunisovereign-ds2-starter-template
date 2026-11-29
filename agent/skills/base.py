"""Base class shared by all agent Skills."""
import logging
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)


class BaseAgentSkill(ABC):
    """Every Skill takes a dict and returns a dict."""

    skill_name: str = "BaseAgentSkill"

    @abstractmethod
    def run(self, input: dict[str, Any]) -> dict[str, Any]:
        """Execute the skill. Must be implemented by each subclass."""
        raise NotImplementedError

    def safe_run(self, input: dict[str, Any]) -> dict[str, Any]:
        """Run the skill and never crash the agent: errors are returned in the output."""
        try:
            return self.run(input)
        except Exception as exc:  # frontier between the skill and the agent
            logger.exception("Skill %s failed", self.skill_name)
            return {"ok": False, "error": str(exc), "skill": self.skill_name}