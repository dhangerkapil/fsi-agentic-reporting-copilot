"""Sandboxed execution of the LLM-generated transformation script.

The ExecuterAgent calls ``run_script`` with a script body and a working
directory that already contains ``input/`` (populated from blob storage). The
script is executed as a separate Python subprocess with:

  * a working directory it cannot escape (relative paths only),
  * a wall-clock timeout,
  * captured stdout/stderr,
  * the I/O contract passed as CLI args (house CLI convention):
    ``--input-data ./input``  (folder of input JSON files) and
    ``--output ./output/result.json`` (the single output file to write).

Passing the paths as ``--input-data`` / ``--output`` matches the script style
the supplied reference script uses (argparse-based). Generated scripts are statically validated for
that contract before execution.

This keeps generated code isolated from the host process, credentials, and the
network. For stronger isolation beyond this PoC, swap this subprocess runner for a
container/ACI/Foundry code-interpreter execution with the same interface.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass

from src.config import settings
from src.models import INPUT_DIR, OUTPUT_DIR, OUTPUT_FILENAME
from src.script_guard import validate_generated_script


@dataclass
class SandboxResult:
    success: bool
    stdout: str
    stderr: str
    output_path: str | None
    error: str | None = None


def run_script(
    script_body: str,
    work_dir: str,
    *,
    validate_script: bool = True,
    require_highcharts: bool = True,
) -> SandboxResult:
    """Execute ``script_body`` inside ``work_dir`` honouring the I/O contract."""
    work_dir = os.path.abspath(work_dir)
    if validate_script:
        try:
            validate_generated_script(script_body)
        except ValueError as exc:
            return SandboxResult(
                success=False,
                stdout="",
                stderr="",
                output_path=None,
                error=f"Script did not produce {OUTPUT_DIR}/{OUTPUT_FILENAME}: {exc}",
            )

    input_dir = os.path.join(work_dir, INPUT_DIR)
    output_dir = os.path.join(work_dir, OUTPUT_DIR)
    os.makedirs(input_dir, exist_ok=True)
    os.makedirs(output_dir, exist_ok=True)

    script_path = os.path.join(work_dir, "_transform.py")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script_body)

    output_rel = os.path.join(OUTPUT_DIR, OUTPUT_FILENAME)
    try:
        proc = subprocess.run(
            # -I: isolated mode, ignore env/user site. The I/O paths are passed as
            # CLI args (house CLI convention) after the static contract check above.
            [sys.executable, "-I", script_path,
             "--input-data", INPUT_DIR,
             "--output", output_rel],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=settings.script_timeout_seconds,
            env=_clean_subprocess_env(),
            preexec_fn=_resource_limiter(),
        )
    except subprocess.TimeoutExpired as exc:
        return SandboxResult(
            success=False,
            stdout=exc.stdout or "",
            stderr=exc.stderr or "",
            output_path=None,
            error=f"Script exceeded {settings.script_timeout_seconds}s timeout",
        )

    output_path = os.path.join(output_dir, OUTPUT_FILENAME)
    if proc.returncode != 0:
        return SandboxResult(False, proc.stdout, proc.stderr, None,
                             error=f"Script exited with code {proc.returncode}")
    if not os.path.isfile(output_path):
        return SandboxResult(False, proc.stdout, proc.stderr, None,
                             error=f"Script did not produce {OUTPUT_DIR}/{OUTPUT_FILENAME}")

    try:
        payload = validate_output_json(output_path, require_highcharts=require_highcharts)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except ValueError as exc:
        return SandboxResult(False, proc.stdout, proc.stderr, None, error=str(exc))

    return SandboxResult(True, proc.stdout, proc.stderr, output_path)


def _clean_subprocess_env() -> dict[str, str]:
    env = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    if os.name == "nt":
        for key in ("SystemRoot", "WINDIR"):
            value = os.environ.get(key)
            if value:
                env[key] = value
    else:
        env["LANG"] = "C.UTF-8"
    env["PATH"] = os.defpath
    return env


def _resource_limiter():
    if os.name != "posix":
        return None
    try:
        import resource
    except ImportError:
        return None

    def apply_limits() -> None:
        _set_limit(resource, "RLIMIT_AS", settings.sandbox_memory_mb * 1024 * 1024)
        _set_limit(resource, "RLIMIT_CPU", settings.sandbox_cpu_seconds)
        _set_limit(resource, "RLIMIT_FSIZE", settings.sandbox_fsize_mb * 1024 * 1024)
        _set_limit(resource, "RLIMIT_NPROC", settings.sandbox_nproc)
        _set_limit(resource, "RLIMIT_NOFILE", settings.sandbox_nofile)

    return apply_limits


def _set_limit(resource_module, name: str, soft_value: int) -> None:
    limit = getattr(resource_module, name, None)
    if limit is None:
        return
    try:
        current_soft, current_hard = resource_module.getrlimit(limit)
        hard_value = current_hard
        if current_hard != resource_module.RLIM_INFINITY:
            soft_value = min(soft_value, current_hard)
        resource_module.setrlimit(limit, (soft_value, hard_value))
    except (OSError, ValueError):
        return


def validate_output_json(output_path: str, *, require_highcharts: bool = True):
    """Parse and validate generated output before it can be treated as success."""
    try:
        with open(output_path, encoding="utf-8") as f:
            payload = json.loads(
                f.read(),
                parse_constant=lambda value: (_ for _ in ()).throw(
                    ValueError(f"Invalid non-finite JSON number: {value}")
                ),
            )
    except json.JSONDecodeError as exc:
        raise ValueError(f"Output JSON is invalid: {exc}") from exc

    _reject_non_finite(payload)
    if require_highcharts or _looks_like_highcharts(payload):
        _validate_highcharts(payload)
    return payload


def _looks_like_highcharts(payload) -> bool:
    return isinstance(payload, dict) and any(key in payload for key in ("chart", "xAxis", "series"))


def _reject_non_finite(value, path: str = "$") -> None:
    if isinstance(value, bool) or value is None or isinstance(value, str) or isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Output JSON contains non-finite number at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _reject_non_finite(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_non_finite(item, f"{path}.{key}")


def _validate_highcharts(payload) -> None:
    if not isinstance(payload, dict):
        raise ValueError("Output must be a JSON object")
    for key in ("chart", "xAxis", "series"):
        if key not in payload:
            raise ValueError(f"Output Highcharts JSON missing required key: {key}")
    series = payload["series"]
    if not isinstance(series, list) or not series:
        raise ValueError("Output Highcharts JSON must contain a non-empty series array")
    first = series[0]
    if not isinstance(first, dict):
        raise ValueError("Output Highcharts JSON series[0] must be an object")
    data = first.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError("Output Highcharts JSON series[0].data must be non-empty")
    for index, point in enumerate(data):
        if (
            not isinstance(point, list)
            or len(point) < 2
            or isinstance(point[0], bool)
            or not isinstance(point[0], (int, float))
            or not math.isfinite(point[0])
        ):
            raise ValueError(f"Output Highcharts JSON series[0].data[{index}] must start with epoch milliseconds")
