"""ExecuterAgent — the ONLY component that touches blob storage.

Responsibilities (deterministic; no LLM):
  1. Download the selected input blobs into a temp ``work_dir/input``.
  2. Write the generated script and run it in the sandbox (reads ./input,
     writes ./output/result.json).
  3. Upload ``output/result.json`` to the output container.

This is where the storage container info is injected — NOT in the generated
script. The TransformerAgent's script stays storage-agnostic; the Executer maps
the fixed local I/O contract onto the real containers using Managed Identity.
"""

from __future__ import annotations

import os
import tempfile
import uuid

from src import storage
from src.config import settings
from src.models import (
    OUTPUT_DIR,
    OUTPUT_FILENAME,
    DataRequest,
    ExecutionResult,
    FileRef,
    TransformPlan,
)
from src.sandbox import run_script


class ExecuterAgent:
    def __init__(self, local_mode: bool = False):
        # local_mode=True lets you run against local folders without Azure
        # (used by tests). In that mode, inputs are expected to already be
        # present in work_dir/input and the output is not uploaded.
        self.local_mode = local_mode

    def execute(
        self,
        plan: TransformPlan,
        data_request: DataRequest,
        work_dir: str | None = None,
        output_blob_name: str | None = None,
    ) -> ExecutionResult:
        work_dir = work_dir or tempfile.mkdtemp(prefix="wf_run_")
        input_dir = os.path.join(work_dir, "input")
        os.makedirs(input_dir, exist_ok=True)

        # 1. Download inputs from blob storage (skipped in local_mode)
        if not self.local_mode:
            # DataAgent output may describe files, but it cannot redirect storage.
            # The Executer always uses the configured workflow input container.
            for file_ref in data_request.input_files:
                if file_ref.container and file_ref.container != settings.storage_input_container:
                    return ExecutionResult(
                        success=False,
                        error=(
                            "Input download failed: file container override "
                            f"'{file_ref.container}' does not match configured container "
                            f"'{settings.storage_input_container}'"
                        ),
                    )
            blob_names = [f.blob_name for f in data_request.input_files]
            try:
                storage.download_inputs(blob_names, input_dir, container=settings.storage_input_container)
            except Exception as exc:  # noqa: BLE001
                return ExecutionResult(success=False, error=f"Input download failed: {exc}")

        # 2. Run the generated script in the sandbox
        result = run_script(
            plan.python_script,
            work_dir,
            validate_script=not self.local_mode,
            require_highcharts=not self.local_mode,
        )
        if not result.success:
            return ExecutionResult(
                success=False,
                stdout=result.stdout,
                stderr=result.stderr,
                error=result.error,
            )

        # 3. Upload the output (skipped in local_mode)
        output_path = os.path.join(work_dir, OUTPUT_DIR, OUTPUT_FILENAME)
        out_ref: FileRef | None = None
        if self.local_mode:
            out_ref = FileRef(blob_name=output_path, description="local output")
        else:
            blob_name = output_blob_name or f"result-{uuid.uuid4().hex[:8]}.json"
            try:
                storage.upload_output(output_path, blob_name)
                out_ref = FileRef(blob_name=blob_name, description="generated output")
            except Exception as exc:  # noqa: BLE001
                return ExecutionResult(
                    success=False, stdout=result.stdout, stderr=result.stderr,
                    error=f"Output upload failed: {exc}",
                )

        return ExecutionResult(
            success=True,
            output_file=out_ref,
            stdout=result.stdout,
            stderr=result.stderr,
        )
