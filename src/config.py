"""Application configuration — single source of truth, loaded from environment.

All Foundry, model, and storage settings are read from .env (local) or injected
by the platform (hosted). No secrets or model names are hardcoded.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # --- Microsoft Foundry / Azure AI Projects ---
    foundry_project_endpoint: str = ""
    azure_ai_model_deployment_name: str = "gpt-5.4"

    # --- Azure Blob Storage ---
    storage_account_url: str = ""
    storage_input_container: str = "workflow-input"
    storage_output_container: str = "workflow-output"
    storage_connection_string: str = ""  # dev-only fallback; prefer Managed Identity

    # --- Sandbox execution ---
    script_timeout_seconds: int = 60
    sandbox_memory_mb: int = 512
    sandbox_cpu_seconds: int = 60
    sandbox_fsize_mb: int = 32
    sandbox_nproc: int = 16
    sandbox_nofile: int = 64

    # --- Agent lifecycle ---
    reuse_persistent_agents: bool = True

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
