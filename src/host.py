"""Foundry Hosted Agent entry point — Invocations protocol.

This is the deployment entry point. The multi-agent workflow is packaged as a
Microsoft Foundry HOSTED agent, using the repository's hosted-agent pattern (InvocationAgentServerHost + ``POST /invocations`` + SSE response).

When deployed, the agent runs INSIDE Foundry as a container — not locally. The
platform injects FOUNDRY_PROJECT_ENDPOINT; the GPT-5.4 persistent agents and the
storage-injection design are owned by the workflow code.

Run the container and POST a request body (JSON):
    {
      "prompt": "<user request>",
      "available_files": [{"blob_name": "...", "description": "..."}],
      "output_schema": { ... }            # optional
    }

Response: SSE events ({"type": "status"|"done"|"error", ...}) plus named
`progress` events for workflow stages.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback

from starlette.requests import Request
from starlette.responses import StreamingResponse

from azure.ai.agentserver.invocations import InvocationAgentServerHost

from src.models import FileRef
from src.workflow import DataTransformWorkflow

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = InvocationAgentServerHost()

# Workflow (and its persistent agents) is created lazily on first request so the
# container becomes healthy quickly and Foundry env vars are available.
_workflow: DataTransformWorkflow | None = None


def _get_workflow() -> DataTransformWorkflow:
    global _workflow
    if _workflow is None:
        _workflow = DataTransformWorkflow()
    return _workflow


@app.invoke_handler
async def handle_invoke(request: Request):
    """Handle a workflow invocation; always returns 200 with an SSE body."""
    try:
        body = await request.body()
        data = json.loads(body.decode("utf-8")) if body else {}
    except json.JSONDecodeError:
        data = {}

    # Unwrap Foundry invocations protocol {"input": {...}} envelope if present
    if isinstance(data.get("input"), dict):
        data = data["input"]

    prompt = data.get("prompt") or data.get("message", "")
    raw_files = data.get("available_files", [])
    output_schema = data.get("output_schema")

    if not prompt:
        async def err_gen():
            yield f"data: {json.dumps({'type': 'error', 'message': 'prompt is required'})}\n\n"
        return StreamingResponse(err_gen(), media_type="text/event-stream")

    available_files = [FileRef(**f) for f in raw_files if isinstance(f, dict)]

    async def event_generator():
        try:
            yield f"data: {json.dumps({'type': 'status', 'message': 'Running data-transform workflow...'})}\n\n"
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[str] = asyncio.Queue()

            # SSE progress contract consumed by the frontend:
            # event: progress
            # data: {"stage":"orchestrator|data|transformer|executer|response",
            #        "status":"start|complete","detail":"<short human text>"}
            def on_progress(stage: str, status: str, detail: str = "") -> None:
                payload = {"stage": stage, "status": status, "detail": detail}
                event = f"event: progress\ndata: {json.dumps(payload)}\n\n"
                loop.call_soon_threadsafe(queue.put_nowait, event)

            task = asyncio.create_task(
                asyncio.to_thread(
                    _get_workflow().run,
                    prompt,
                    available_files,
                    output_schema,
                    on_progress=on_progress,
                )
            )
            while not task.done() or not queue.empty():
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=0.1)
                except TimeoutError:
                    continue
            result = await task
            yield f"data: {json.dumps({'type': 'done', 'result': result.model_dump()})}\n\n"
        except Exception as exc:  # noqa: BLE001
            logger.error("Workflow error: %s", exc, exc_info=True)
            yield (
                "data: "
                + json.dumps({
                    "type": "error",
                    "message": str(exc),
                    "error_type": type(exc).__name__,
                    "traceback": traceback.format_exc(),
                })
                + "\n\n"
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


if __name__ == "__main__":
    app.run()
