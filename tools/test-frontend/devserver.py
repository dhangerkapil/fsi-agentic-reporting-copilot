"""Local-only dev backend for the browser SSE tester.

This binds to 127.0.0.1, uses the developer's own Azure CLI/DefaultAzureCredential
identity, and stores no secrets. It is not intended for deployment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

DEFAULT_INVOKE_ENDPOINT = (
    "https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>/agents/"
    "data-workflow-agents/endpoint/protocols/invocations?api-version=v1"
)
DEFAULT_STORAGE_ACCOUNT = "<STORAGE_ACCOUNT>"
DEFAULT_INPUT_CONTAINER = "workflow-input"
AI_SCOPE = "https://ai.azure.com/.default"

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"

app = FastAPI(title="Data workflow tester local dev backend")


def env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def invoke_endpoint() -> str:
    return env("FOUNDRY_INVOKE_ENDPOINT", DEFAULT_INVOKE_ENDPOINT)


def storage_account_name() -> str:
    account_url = os.environ.get("STORAGE_ACCOUNT_URL", "").strip()
    if account_url and "://" in account_url:
        return account_url.split("://", 1)[1].split(".", 1)[0]
    return env("STORAGE_ACCOUNT_NAME", DEFAULT_STORAGE_ACCOUNT)


def input_container() -> str:
    return env("STORAGE_INPUT_CONTAINER", DEFAULT_INPUT_CONTAINER)


def sse_error(message: str, **extra: object) -> bytes:
    payload = {"type": "error", "message": message, **extra}
    return f"event: error\ndata: {json.dumps(payload)}\n\n".encode("utf-8")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(INDEX_HTML, media_type="text/html")


@app.get("/api/health")
def health() -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "mode": "local-dev",
            "auth": "DefaultAzureCredential",
            "endpoint": invoke_endpoint(),
            "storage_account": storage_account_name(),
            "input_container": input_container(),
        }
    )


@app.post("/api/invoke")
def invoke(body: dict) -> StreamingResponse:
    def stream() -> Iterator[bytes]:
        try:
            from azure.identity import DefaultAzureCredential

            token = DefaultAzureCredential().get_token(AI_SCOPE).token
            request = UrlRequest(
                invoke_endpoint(),
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Foundry-Features": "HostedAgents=V1Preview",
                },
                method="POST",
            )
            with urlopen(request, timeout=300) as response:
                while True:
                    chunk = response.read(8192)
                    if not chunk:
                        break
                    yield chunk
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            yield sse_error("Foundry invoke failed", status=exc.code, body=detail[:2000])
        except URLError as exc:
            yield sse_error("Foundry invoke network error", detail=str(exc.reason))
        except Exception as exc:  # Keep browser diagnostics in the SSE stream.
            yield sse_error("Local dev backend invoke failed", detail=str(exc))

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/upload")
def upload(file: UploadFile = File(...)) -> JSONResponse:
    blob_name = Path(file.filename or "upload.json").name
    if not blob_name.lower().endswith(".json"):
        raise HTTPException(status_code=400, detail="Only .json files are accepted.")
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient, ContentSettings

        account = storage_account_name()
        client = BlobServiceClient(
            account_url=f"https://{account}.blob.core.windows.net",
            credential=DefaultAzureCredential(),
        )
        client.get_container_client(input_container()).upload_blob(
            name=blob_name,
            data=file.file,
            overwrite=True,
            content_settings=ContentSettings(content_type=file.content_type or "application/json"),
        )
        return JSONResponse({"blob_name": blob_name, "status": "uploaded"})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


if __name__ == "__main__":
    import uvicorn

    host = "127.0.0.1"
    port = int(env("TEST_FRONTEND_PORT", "8099"))
    print(f"Data workflow test frontend dev backend: http://localhost:{port} (binds {host}; uses az login identity)")
    uvicorn.run(app, host=host, port=port, log_level="info")
