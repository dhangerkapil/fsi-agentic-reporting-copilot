"""TransformerAgent — generates a Python script that honours the I/O contract.

CRITICAL: the prompt for this agent (prompts/transformer.md) explicitly tells the
model that input files live in ./input and output goes to ./output/result.json,
and that it must NOT reference storage, containers, or credentials. That is how we
"instruct the TransformerAgent on how the file(s) will be accessed" — via a fixed
LOCAL contract, decoupled from where the data physically lives.
"""

from __future__ import annotations

import json

from src.agents.foundry import PersistentAgent
from src.agents.prompts import load_prompt
from src.models import DataRequest, TransformPlan


class TransformerAgent:
    def __init__(self):
        self.agent = PersistentAgent("wf-transformer", load_prompt("transformer"), temperature=0, seed=0)

    def build(
        self,
        user_prompt: str,
        data_request: DataRequest,
        output_schema: dict | None = None,
    ) -> TransformPlan:
        input_blobs = [f.blob_name for f in data_request.input_files]
        content = (
            f"USER PROMPT:\n{user_prompt}\n\n"
            f"REQUESTED VARIABLES:\n{json.dumps(data_request.variables)}\n\n"
            f"INPUT FILE NAMES (these will appear in ./input/):\n{json.dumps(input_blobs)}\n\n"
            f"TARGET OUTPUT SCHEMA (may be empty — infer if so):\n"
            f"{json.dumps(output_schema or {}, indent=2)}"
        )
        data = self.agent.run_json(content)
        return TransformPlan(
            python_script=data.get("python_script", ""),
            output_schema=data.get("output_schema", {}),
            assumptions=data.get("assumptions", []),
        )
