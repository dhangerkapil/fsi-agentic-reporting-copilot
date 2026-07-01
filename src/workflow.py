"""Workflow orchestration.

Drives the persistent Foundry agents in sequence:

  User Prompt
      -> OrchestratorAgent  (choose workflow)
      -> DataAgent          (variables + files, may ask clarifying questions)
      -> TransformerAgent   (generate storage-agnostic Python script)
      -> ExecuterAgent      (download inputs, run script, upload output)
      -> ResponseAgent      (commentary + reply)
      -> response to user

This orchestration runs inside the hosted Foundry agent container (driven by
``src/host.py``). The five agents are persistent (created once, reused by name).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable

from src.agents.data_agent import DataAgent
from src.agents.executer_agent import ExecuterAgent
from src.agents.orchestrator_agent import OrchestratorAgent
from src.agents.response_agent import ResponseAgent, load_preview
from src.agents.transformer_agent import TransformerAgent
from src.models import (
    OUTPUT_DIR,
    OUTPUT_FILENAME,
    FileRef,
    WorkflowResult,
)

ProgressCallback = Callable[[str, str, str], None]


class DataTransformWorkflow:
    """The single supported workflow: many input JSON files -> one output file."""

    def __init__(self):
        self.orchestrator = OrchestratorAgent()
        self.data = DataAgent()
        self.transformer = TransformerAgent()
        self.executer = ExecuterAgent()
        self.response = ResponseAgent()

    def run(
        self,
        user_prompt: str,
        available_files: list[FileRef],
        output_schema: dict | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> WorkflowResult:
        def progress(stage: str, status: str, detail: str = "") -> None:
            if on_progress is not None:
                on_progress(stage, status, detail)

        # 1. Orchestrator: route
        progress("orchestrator", "start", "Routing request")
        workflow = self.orchestrator.route(user_prompt)
        progress("orchestrator", "complete", f"Selected workflow: {workflow}")
        if workflow != "data_transform":
            return WorkflowResult(
                workflow=workflow,
                success=False,
                error="Request is not a supported data-transformation workflow.",
            )

        # 2. Data: resolve variables + files (clarify if needed)
        progress("data", "start", "Resolving input files and variables")
        data_request = self.data.resolve(user_prompt, available_files)
        progress("data", "complete", f"Selected {len(data_request.input_files)} input file(s)")
        if data_request.needs_clarification:
            return WorkflowResult(
                workflow=workflow,
                success=False,
                clarifying_questions=data_request.clarifying_questions,
                commentary="More information is needed before I can continue.",
            )
        if not data_request.input_files:
            return WorkflowResult(
                workflow=workflow, success=False,
                error="No matching input files were identified for this request.",
            )

        # 3. Transformer: generate the storage-agnostic script
        progress("transformer", "start", "Generating storage-agnostic transform script")
        plan = self.transformer.build(user_prompt, data_request, output_schema)
        progress("transformer", "complete", "Generated transform script")
        if not plan.python_script:
            return WorkflowResult(
                workflow=workflow, success=False,
                error="TransformerAgent did not produce a script.",
            )

        # 4. Executer: download -> run -> upload (owns storage)
        progress("executer", "start", "Running transform and publishing output")
        work_dir = tempfile.mkdtemp(prefix="wf_run_")
        try:
            execution = self.executer.execute(plan, data_request, work_dir=work_dir)
            progress("executer", "complete", "Execution completed" if execution.success else "Execution failed")
            if not execution.success:
                return WorkflowResult(
                    workflow=workflow, success=False,
                    error=execution.error or "Execution failed.",
                    commentary=execution.stderr[:1000] if execution.stderr else "",
                )

            # 5. Response: commentary
            progress("response", "start", "Preparing response")
            local_output = os.path.join(work_dir, OUTPUT_DIR, OUTPUT_FILENAME)
            preview = load_preview(local_output)
            commentary = self.response.respond(user_prompt, data_request, execution, preview)
            progress("response", "complete", "Response ready")

            return WorkflowResult(
                workflow=workflow,
                success=True,
                output_file=execution.output_file,
                commentary=commentary,
                output_preview=preview if isinstance(preview, dict) else None,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
