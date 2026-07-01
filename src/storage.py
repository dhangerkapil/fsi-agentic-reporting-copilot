"""Blob Storage access — owned exclusively by the ExecuterAgent.

DESIGN DECISION:
The LLM-generated transformation script NEVER receives storage credentials or
container names. Storage is injected HERE, at execution time, not into the
TransformerAgent's prompt. This module downloads input blobs into a local
working directory and uploads the produced output blob back to the container.

Why this is the right boundary:
  * Security  — credentials/SAS never appear in model-generated code or logs.
  * Stability — the generated script depends only on a fixed local I/O contract
                (read ./input/*.json, write ./output/result.json), so it works
                identically across dev, test, and deployment regardless of storage config.
  * Testability — scripts can be executed against local folders with no Azure.
  * Least privilege — only the Executer's Managed Identity touches storage.
"""

from __future__ import annotations

import os

from src.config import settings


def _service_client():
    """Build a BlobServiceClient using Managed Identity (preferred) or a
    connection string (local dev fallback).

    Azure SDK imports are deferred so the module can be imported (and the
    local-mode Executer/sandbox tested) without the azure packages installed.
    """
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    if settings.storage_connection_string:
        return BlobServiceClient.from_connection_string(settings.storage_connection_string)
    if not settings.storage_account_url:
        raise ValueError("STORAGE_ACCOUNT_URL (or STORAGE_CONNECTION_STRING) is required")
    return BlobServiceClient(
        account_url=settings.storage_account_url,
        credential=DefaultAzureCredential(),
    )


def download_inputs(blob_names: list[str], dest_dir: str, container: str | None = None) -> list[str]:
    """Download input blobs into ``dest_dir``. Returns local file paths."""
    container = container or settings.storage_input_container
    os.makedirs(dest_dir, exist_ok=True)
    svc = _service_client()
    container_client = svc.get_container_client(container)

    local_paths: list[str] = []
    for blob_name in blob_names:
        local_name = os.path.basename(blob_name)
        local_path = os.path.join(dest_dir, local_name)
        with open(local_path, "wb") as f:
            f.write(container_client.download_blob(blob_name).readall())
        local_paths.append(local_path)
    return local_paths


def upload_output(local_path: str, blob_name: str, container: str | None = None) -> str:
    """Upload the produced output file. Returns the destination blob name."""
    container = container or settings.storage_output_container
    svc = _service_client()
    container_client = svc.get_container_client(container)
    with open(local_path, "rb") as f:
        container_client.upload_blob(name=blob_name, data=f, overwrite=True)
    return blob_name
