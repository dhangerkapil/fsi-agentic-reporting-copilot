"""Pydantic contracts shared across the agent pipeline.

These models define the hand-off payloads between agents. Keeping them explicit
makes the workflow deterministic and testable, and documents the
I/O CONTRACT that the TransformerAgent must honour (read ./input, write ./output).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


# --- I/O contract constants (the heart of the storage-injection decision) ---
# The generated script NEVER talks to Blob Storage. It reads input JSON files
# from INPUT_DIR and writes a single output JSON file to OUTPUT_DIR. The
# ExecuterAgent is solely responsible for downloading inputs into INPUT_DIR and
# uploading OUTPUT_DIR/OUTPUT_FILENAME back to the storage container.
INPUT_DIR = "input"
OUTPUT_DIR = "output"
OUTPUT_FILENAME = "result.json"


class FileRef(BaseModel):
    """A reference to a JSON file in the input/output blob container."""

    blob_name: str                      # name/path of the blob in the container
    container: str = ""                 # must match configured input container if present
    description: str = ""               # human note about what the file holds


class DataRequest(BaseModel):
    """DataAgent output: what the user is actually asking for."""

    variables: list[str] = Field(default_factory=list)   # requested fields/metrics
    input_files: list[FileRef] = Field(default_factory=list)
    needs_clarification: bool = False
    clarifying_questions: list[str] = Field(default_factory=list)
    notes: str = ""


class TransformPlan(BaseModel):
    """TransformerAgent output: the generated script + the schema it targets."""

    python_script: str = ""             # self-contained script honouring the I/O contract
    output_schema: dict = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)


class ExecutionResult(BaseModel):
    """ExecuterAgent output: result of running the script in the sandbox."""

    success: bool = False
    output_file: FileRef | None = None  # uploaded result blob
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


class WorkflowResult(BaseModel):
    """Final payload returned to the user by the ResponseAgent."""

    workflow: str = "data_transform"
    success: bool = False
    output_file: FileRef | None = None
    commentary: str = ""
    clarifying_questions: list[str] = Field(default_factory=list)
    error: str | None = None
    # A small preview of the generated output JSON (e.g. the Highcharts config),
    # so callers/UIs can render the result without a second blob fetch.
    output_preview: dict | None = None
