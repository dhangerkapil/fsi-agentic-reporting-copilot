"""DataAgent — resolves requested variables and input file(s) from the prompt."""

from __future__ import annotations

import json

from src.agents.foundry import PersistentAgent
from src.agents.prompts import load_prompt
from src.models import DataRequest, FileRef


class DataAgent:
    def __init__(self):
        self.agent = PersistentAgent("wf-data", load_prompt("data"))

    def resolve(self, user_prompt: str, available_files: list[FileRef]) -> DataRequest:
        """Decide which variables + files are needed; may request clarification.

        ``available_files`` is a catalog of blob names + descriptions only —
        no credentials or container URLs are exposed to the model.
        """
        catalog = [{"blob_name": f.blob_name, "description": f.description} for f in available_files]
        content = (
            f"USER PROMPT:\n{user_prompt}\n\n"
            f"AVAILABLE INPUT FILES (blob names + descriptions):\n"
            f"{json.dumps(catalog, indent=2)}"
        )
        data = self.agent.run_json(content)
        return DataRequest(
            variables=data.get("variables", []),
            input_files=[FileRef(**f) for f in data.get("input_files", [])],
            needs_clarification=data.get("needs_clarification", False),
            clarifying_questions=data.get("clarifying_questions", []),
            notes=data.get("notes", ""),
        )
