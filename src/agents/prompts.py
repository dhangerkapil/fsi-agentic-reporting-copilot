"""Shared helpers for loading agent prompt files."""

from __future__ import annotations

from pathlib import Path

_PROMPT_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"


def load_prompt(name: str) -> str:
    """Load a prompt markdown file by stem (e.g. 'orchestrator')."""
    return (_PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")
