"""OrchestratorAgent — routes the user prompt to a workflow."""

from __future__ import annotations

from src.agents.foundry import PersistentAgent
from src.agents.prompts import load_prompt


class OrchestratorAgent:
    def __init__(self):
        self.agent = PersistentAgent("wf-orchestrator", load_prompt("orchestrator"))

    def route(self, user_prompt: str) -> str:
        """Return the chosen workflow id (e.g. 'data_transform')."""
        result = self.agent.run_json(f"USER PROMPT:\n{user_prompt}")
        return result.get("workflow", "unsupported")
