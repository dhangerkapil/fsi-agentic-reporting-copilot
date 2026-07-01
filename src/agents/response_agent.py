"""ResponseAgent — adds commentary to the final file and replies to the user."""

from __future__ import annotations

import json
import os

from src.agents.foundry import PersistentAgent
from src.agents.prompts import load_prompt
from src.models import DataRequest, ExecutionResult


class ResponseAgent:
    def __init__(self):
        self.agent = PersistentAgent("wf-response", load_prompt("response"))

    def respond(
        self,
        user_prompt: str,
        data_request: DataRequest,
        execution: ExecutionResult,
        output_preview: dict | None = None,
    ) -> str:
        preview = output_preview if output_preview is not None else {}
        out_name = execution.output_file.blob_name if execution.output_file else "(none)"
        content = (
            f"USER PROMPT:\n{user_prompt}\n\n"
            f"REQUESTED VARIABLES:\n{json.dumps(data_request.variables)}\n\n"
            f"OUTPUT FILE NAME:\n{out_name}\n\n"
            f"OUTPUT PREVIEW (first part of the JSON):\n"
            f"{json.dumps(preview, indent=2)[:2000]}"
        )
        return self.agent.run(content)


def load_preview(local_path: str, max_chars: int = 2000) -> dict:
    """Best-effort load of a JSON file for previewing in the response."""
    if not local_path or not os.path.isfile(local_path):
        return {}
    try:
        with open(local_path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
