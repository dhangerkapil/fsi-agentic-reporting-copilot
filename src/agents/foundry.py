"""Foundry persistent-agent helper (Microsoft Agent Framework / Azure AI Agents).

Wraps the Azure AI Agents SDK (the Foundry Agent Service client) to:
  * create (or reuse) a PERSISTENT agent backed by the configured GPT-5.4 deployment,
  * run a single prompt and return the assistant's text.

All five workflow agents are persistent: they are created once (by name) and
reused across workflow runs when REUSE_PERSISTENT_AGENTS=True. The persistent
agents live in the Foundry project; this module drives the thread/run hand-offs
from inside the hosted agent container.

SDK note: ``azure-ai-projects`` 2.x removed ``AIProjectClient.agents``. The
persistent-agent operations now live on ``azure.ai.agents.AgentsClient``, which
is constructed directly from the project endpoint.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache

from azure.ai.agents import AgentsClient
from azure.ai.agents.models import ListSortOrder
from azure.identity import DefaultAzureCredential

from src.config import settings


@lru_cache(maxsize=1)
def get_agents_client() -> AgentsClient:
    """Singleton AgentsClient using Managed Identity / DefaultAzureCredential.

    The Foundry project endpoint is injected by the platform (hosted) or read
    from .env (local validation).
    """
    if not settings.foundry_project_endpoint:
        raise ValueError("FOUNDRY_PROJECT_ENDPOINT is required")
    return AgentsClient(
        endpoint=settings.foundry_project_endpoint,
        credential=DefaultAzureCredential(),
    )


class PersistentAgent:
    """A thin wrapper around a Foundry persistent agent.

    The agent NAME is versioned with a short hash of its instructions
    (``<base>-<hash8>``). This means:
      * within one prompt version, the agent is created once and reused across
        container cold starts (the persistence benefit), but
      * when the prompt changes (a new image is deployed), a DIFFERENT name is
        used, so a fresh agent is created with the new instructions instead of
        silently reusing a stale agent. Old agents become unused (orphaned) and
        can be cleaned up out of band.
    """

    def __init__(self, name: str, instructions: str, *, temperature: float | None = None, seed: int | None = None):
        self.base_name = name
        self.instructions = instructions
        self.temperature = temperature
        self.seed = seed
        digest = hashlib.sha256(instructions.encode("utf-8")).hexdigest()[:8]
        self.name = f"{name}-{digest}"
        self._agent = None

    def _ensure(self):
        if self._agent is not None:
            return
        client = get_agents_client()

        if settings.reuse_persistent_agents:
            for existing in client.list_agents():
                if existing.name == self.name:
                    self._agent = existing
                    return

        create_kwargs = {
            "model": settings.azure_ai_model_deployment_name,
            "name": self.name,
            "instructions": self.instructions,
        }
        if self.temperature is not None:
            create_kwargs["temperature"] = self.temperature
        self._agent = _call_sdk(client.create_agent, create_kwargs)

    def run(self, user_content: str) -> str:
        """Run one prompt on a fresh thread; return the assistant's text reply."""
        self._ensure()
        client = get_agents_client()

        thread = client.threads.create()
        client.messages.create(thread_id=thread.id, role="user", content=user_content)
        run_kwargs = {"thread_id": thread.id, "agent_id": self._agent.id}
        if self.temperature is not None:
            run_kwargs["temperature"] = self.temperature
        if self.seed is not None:
            run_kwargs["seed"] = self.seed
        run = _call_sdk(client.runs.create_and_process, run_kwargs)
        if run.status == "failed":
            raise RuntimeError(f"Agent '{self.name}' run failed: {run.last_error}")

        # Newest assistant message first
        for msg in client.messages.list(thread_id=thread.id, order=ListSortOrder.DESCENDING):
            if msg.role == "assistant" and msg.text_messages:
                return msg.text_messages[-1].text.value
        return ""

    def run_json(self, user_content: str) -> dict:
        """Run a prompt and parse a JSON object from the reply (tolerant of fences)."""
        raw = self.run(user_content)
        return _extract_json(raw)


def _extract_json(raw: str) -> dict:
    """Pull the first JSON object out of a model reply, tolerating ```json fences."""
    if not raw:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    candidate = fenced.group(1) if fenced else raw
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        brace = re.search(r"\{.*\}", candidate, re.DOTALL)
        if brace:
            try:
                return json.loads(brace.group(0))
            except json.JSONDecodeError:
                pass
    return {}


def _call_sdk(func, kwargs: dict):
    try:
        return func(**kwargs)
    except TypeError:
        supported = dict(kwargs)
        supported.pop("temperature", None)
        supported.pop("seed", None)
        return func(**supported)
