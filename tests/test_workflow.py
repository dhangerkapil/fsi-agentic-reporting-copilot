"""Offline tests — exercise the sandbox + Executer I/O contract and business
rules without Azure.

These prove:
  * the storage-injection design: a storage-agnostic generated script runs via the
    Executer in ``local_mode`` (no Foundry / Blob calls), reading the input folder
    and writing one output file;
  * the chart business rules: the golden chart script (argparse
    ``--input-data`` / ``--output``) selects the plan + metric, filters the date
    range INCLUSIVELY, builds epoch-millis points, and emits a Highcharts config;
  * multi-file merge, plan/metric selection, and fail-loud behaviour.

Run:  python -m pytest tests/ -v
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agents.executer_agent import ExecuterAgent
from src.config import settings
from src.models import DataRequest, ExecutionResult, FileRef, TransformPlan
from src.sandbox import _clean_subprocess_env, _resource_limiter, run_script
from src.script_guard import validate_generated_script

EXAMPLES_DIR = os.path.join(os.path.dirname(__file__), "..", "examples")
SAMPLE_DIR = os.path.join(os.path.dirname(__file__), "..", "sample_data")

with open(os.path.join(EXAMPLES_DIR, "chart_script_reference.py"), encoding="utf-8") as _f:
    CHART_SCRIPT = _f.read()


def _seed(work_dir: str, *names: str) -> None:
    input_dir = os.path.join(work_dir, "input")
    os.makedirs(input_dir, exist_ok=True)
    for name in names:
        shutil.copy(os.path.join(SAMPLE_DIR, name), os.path.join(input_dir, name))


def _run(work_dir: str, script: str, files):
    plan = TransformPlan(python_script=script)
    data_request = DataRequest(input_files=[FileRef(blob_name=n) for n in files])
    return ExecuterAgent(local_mode=True).execute(plan, data_request, work_dir=work_dir)


def _read_output(work_dir: str) -> dict:
    out_path = os.path.join(work_dir, "output", "result.json")
    assert os.path.isfile(out_path), "script did not write output/result.json"
    with open(out_path, encoding="utf-8") as f:
        return json.load(f)


def _read_output_bytes(work_dir: str) -> bytes:
    out_path = os.path.join(work_dir, "output", "result.json")
    assert os.path.isfile(out_path), "script did not write output/result.json"
    with open(out_path, "rb") as f:
        return f.read()


def _epoch_ms(date_text: str) -> int:
    from datetime import datetime, timezone

    return int(datetime.strptime(date_text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


# --- Chart business rules ---------------------------------------------

def test_chart_default_testplan_cash_return(tmp_path):
    """Default plan/metric/range (TestPlan, cash_return, Jan 1-7) -> Highcharts."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json", "plan_timeseries_week2.json")
    result = _run(work_dir, CHART_SCRIPT, ["plan_timeseries_week1.json", "plan_timeseries_week2.json"])
    assert result.success, result.error

    cfg = _read_output(work_dir)
    assert cfg["chart"]["type"] == "line"
    assert cfg["xAxis"]["type"] == "datetime"
    assert cfg["legend"]["enabled"] is False
    assert cfg["credits"]["enabled"] is False
    assert cfg["colors"] == ["#FFB92A", "#B68600", "#F8E19A", "#F19D00"]

    series = cfg["series"][0]
    assert series["name"] == "Cash Return"
    assert series["color"] == "#FFB92A"
    # 7 inclusive points Jan 1-7 (Jan 8-14 from week2 excluded by range)
    assert len(series["data"]) == 7
    xs = [p[0] for p in series["data"]]
    assert xs == sorted(xs)                      # ascending by time
    assert series["data"][0] == [1767225600000, 1010.5]   # 2026-01-01 UTC epoch ms
    assert series["data"][-1][1] == 1062.45               # 2026-01-07 value


def test_chart_inclusive_end_and_extended_range(tmp_path):
    """An extended range pulls points from BOTH files (multi-file merge)."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json", "plan_timeseries_week2.json")
    script = CHART_SCRIPT.replace('DEFAULT_END = "2026-01-07"', 'DEFAULT_END = "2026-01-14"')
    result = _run(work_dir, script, ["plan_timeseries_week1.json", "plan_timeseries_week2.json"])
    assert result.success, result.error
    data = _read_output(work_dir)["series"][0]["data"]
    assert len(data) == 14
    assert [_epoch_ms(f"2026-01-{day:02d}") for day in range(8, 15)] == [point[0] for point in data[7:]]
    assert data[-1] == [_epoch_ms("2026-01-14"), 1110.6]


def test_reference_script_output_is_byte_deterministic(tmp_path):
    """The same input and script produce byte-identical canonical JSON."""
    work_a = str(tmp_path / "run_a")
    work_b = str(tmp_path / "run_b")
    for work_dir in (work_a, work_b):
        _seed(work_dir, "plan_timeseries_week1.json", "plan_timeseries_week2.json")
        result = _run(work_dir, CHART_SCRIPT, ["plan_timeseries_week1.json", "plan_timeseries_week2.json"])
        assert result.success, result.error

    assert _read_output_bytes(work_a) == _read_output_bytes(work_b)


def test_full_highcharts_schema_for_reference_output(tmp_path):
    """Reference output contains the complete expected Highcharts line-chart shape."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    result = _run(work_dir, CHART_SCRIPT, ["plan_timeseries_week1.json"])
    assert result.success, result.error

    cfg = _read_output(work_dir)
    assert cfg["chart"]["type"] == "line"
    assert cfg["xAxis"] == {"type": "datetime", "title": {"text": "Date"}}
    assert cfg["yAxis"]["title"]["text"] == "Cash Return"
    assert cfg["yAxis"]["labels"]["format"] == "${value}"
    assert cfg["title"]["text"] == "Cash Return for TestPlan (Jan 1-7, 2026)"
    assert cfg["tooltip"] == {
        "shared": True,
        "xDateFormat": "%b %e, %Y",
        "valuePrefix": "$",
        "valueDecimals": 2,
    }
    assert cfg["series"][0]["name"] == "Cash Return"
    assert all(isinstance(point[0], int) and point[0] > 1_700_000_000_000 for point in cfg["series"][0]["data"])


def test_custom_inclusive_date_range_includes_boundaries_only(tmp_path):
    """Explicit start/end include both boundary dates and exclude outside points."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json", "plan_timeseries_week2.json")
    wrapper = (
        CHART_SCRIPT
        .replace('DEFAULT_START = "2026-01-01"', 'DEFAULT_START = "2026-01-03"')
        .replace('DEFAULT_END = "2026-01-07"', 'DEFAULT_END = "2026-01-08"')
    )
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json", "plan_timeseries_week2.json"])
    assert result.success, result.error

    xs = [point[0] for point in _read_output(work_dir)["series"][0]["data"]]
    assert xs == [_epoch_ms(f"2026-01-{day:02d}") for day in range(3, 9)]
    assert _epoch_ms("2026-01-02") not in xs
    assert _epoch_ms("2026-01-09") not in xs


def test_title_uses_human_date_range_format(tmp_path):
    """The default title uses the human date-range format."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    result = _run(work_dir, CHART_SCRIPT, ["plan_timeseries_week1.json"])
    assert result.success, result.error

    assert _read_output(work_dir)["title"]["text"] == "Cash Return for TestPlan (Jan 1-7, 2026)"


def test_chart_growthplan_selection(tmp_path):
    """Selecting a different plan via a generated script that sets --plan."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    # Emulate a TransformerAgent-generated wrapper that targets GrowthPlan by
    # invoking the reference logic with overridden defaults.
    wrapper = CHART_SCRIPT.replace('DEFAULT_PLAN = "TestPlan"', 'DEFAULT_PLAN = "GrowthPlan"')
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json"])
    assert result.success, result.error
    series = _read_output(work_dir)["series"][0]
    assert series["data"][0][1] == 2050.0          # GrowthPlan Jan 1 value (from "2050.00")
    assert series["data"][-1][1] == 2210.0         # GrowthPlan Jan 7 value


def test_chart_uses_display_name_label(tmp_path):
    """The series/title label comes from display_name, not a title-cased
    variable_name (proves display_name is honoured)."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    # metric_id=3 -> variable_name "ee_contrib" but display_name "Employee Contribution %"
    wrapper = CHART_SCRIPT.replace('DEFAULT_METRIC = "cash_return"', 'DEFAULT_METRIC = "3"')
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json"])
    assert result.success, result.error
    cfg = _read_output(work_dir)
    assert cfg["series"][0]["name"] == "Employee Contribution %"
    assert "Employee Contribution %" in cfg["title"]["text"]
    # string values parsed: "6.0" -> 6.0
    assert cfg["series"][0]["data"][0][1] == 6.0


def test_chart_funded_ratio_metric_id(tmp_path):
    """Per-metric selection by metric_id with numeric (non-string) values."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    wrapper = CHART_SCRIPT.replace('DEFAULT_METRIC = "cash_return"', 'DEFAULT_METRIC = "funded_ratio"')
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json"])
    assert result.success, result.error
    cfg = _read_output(work_dir)
    assert cfg["series"][0]["name"] == "Funded Ratio"
    assert len(cfg["series"][0]["data"]) == 7
    assert cfg["series"][0]["data"][0][1] == 0.921


def test_chart_missing_plan_fails(tmp_path):
    """Fail loud when the requested plan is absent — no output written."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    wrapper = CHART_SCRIPT.replace('DEFAULT_PLAN = "TestPlan"', 'DEFAULT_PLAN = "NoSuchPlan"')
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json"])
    assert not result.success
    assert "did not produce" in (result.error or "") or "exited with code" in (result.error or "")


def test_chart_no_points_in_range_fails(tmp_path):
    """Fail loud when no points fall in the requested date range."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    wrapper = (CHART_SCRIPT
               .replace('DEFAULT_START = "2026-01-01"', 'DEFAULT_START = "2030-01-01"')
               .replace('DEFAULT_END = "2026-01-07"', 'DEFAULT_END = "2030-01-07"'))
    result = _run(work_dir, wrapper, ["plan_timeseries_week1.json"])
    assert not result.success


# --- storage-injection / contract (generic, backward compatible) ----------

def test_missing_output_is_failure(tmp_path):
    """A script that ignores the contract and writes nothing is a failure."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    result = _run(work_dir, 'print("does nothing")', ["plan_timeseries_week1.json"])
    assert not result.success
    assert "did not produce" in (result.error or "")


def test_fixed_path_script_still_works(tmp_path):
    """Backward compatibility: a script that ignores argv and uses the fixed
    relative paths (input/*.json -> output/result.json) still runs."""
    work_dir = str(tmp_path)
    _seed(work_dir, "plan_timeseries_week1.json")
    legacy = (
        "import glob, json, os\n"
        "plans = []\n"
        "for p in sorted(glob.glob('input/*.json')):\n"
        "    plans += json.load(open(p, encoding='utf-8'))\n"
        "os.makedirs('output', exist_ok=True)\n"
        "json.dump({'plan_count': len(plans)}, open('output/result.json','w'))\n"
        "print('ok')\n"
    )
    result = _run(work_dir, legacy, ["plan_timeseries_week1.json"])
    assert result.success, result.error
    assert _read_output(work_dir)["plan_count"] == 2


# --- generated-script guard and sandbox output validation -------------------


def test_script_guard_rejects_storage_network_imports_and_missing_cli_contract():
    """Generated scripts cannot touch storage/network SDKs and must expose the CLI contract."""
    compliant = (
        "import argparse, json, os\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--input-data', required=True)\n"
        "parser.add_argument('--output', required=True)\n"
        "args = parser.parse_args()\n"
        "os.makedirs(os.path.dirname(args.output) or '.', exist_ok=True)\n"
        "json.dump({'ok': True}, open(args.output, 'w', encoding='utf-8'))\n"
    )
    validate_generated_script(compliant)

    for forbidden in (
        "import azure.storage.blob\n",
        "import requests\n",
        "import socket\n",
        "from google.cloud import storage\n",
    ):
        with pytest.raises(ValueError, match="forbidden import"):
            validate_generated_script(forbidden + compliant)

    with pytest.raises(ValueError, match="missing required CLI arg"):
        validate_generated_script("import argparse\nprint('no contract')\n")


def _writer_script(payload_expression: str) -> str:
    return (
        "import argparse, json, os\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--input-data', required=True)\n"
        "parser.add_argument('--output', required=True)\n"
        "args = parser.parse_args()\n"
        "os.makedirs(os.path.dirname(args.output) or '.', exist_ok=True)\n"
        f"payload = {payload_expression}\n"
        "with open(args.output, 'w', encoding='utf-8') as f:\n"
        "    json.dump(payload, f)\n"
    )


@pytest.mark.parametrize(
    ("payload_expression", "expected_error"),
    [
        ("{'chart': {'type': 'line'}, 'xAxis': {'type': 'datetime'}, 'series': [{'name': 'Empty', 'data': []}]}",
         "data must be non-empty"),
        ("{'chart': {'type': 'line'}, 'series': [{'name': 'Missing xAxis', 'data': [[1767225600000, 1]]}]}",
         "missing required key: xAxis"),
        ("{'chart': {'type': 'line'}, 'xAxis': {'type': 'datetime'}, 'series': [{'name': 'NaN', 'data': [[1767225600000, float('nan')], [1767312000000, float('inf')]]}]}",
         "non-finite"),
    ],
)
def test_sandbox_rejects_invalid_highcharts_outputs(tmp_path, payload_expression, expected_error):
    """Sandbox fails loud on empty data, missing keys, and non-finite JSON numbers."""
    result = run_script(_writer_script(payload_expression), str(tmp_path), validate_script=True, require_highcharts=True)
    assert not result.success
    assert expected_error in (result.error or "")


def test_sandbox_accepts_valid_highcharts_output(tmp_path):
    """A valid Highcharts object is accepted and canonicalized by the sandbox."""
    payload = (
        "{'chart': {'type': 'line'}, 'xAxis': {'type': 'datetime'}, "
        "'yAxis': {'title': {'text': 'Cash Return'}}, 'title': {'text': 'Cash Return for TestPlan (Jan 1, 2026)'}, "
        "'tooltip': {'shared': True}, 'series': [{'name': 'Cash Return', 'data': [[1767225600000, 1010.5]]}]}"
    )
    result = run_script(_writer_script(payload), str(tmp_path), validate_script=True, require_highcharts=True)
    assert result.success, result.error
    assert _read_output(str(tmp_path))["series"][0]["data"] == [[1767225600000, 1010.5]]


def test_executer_rejects_per_file_container_override_mismatch(tmp_path):
    """Non-local execution rejects input files that try to override the configured container."""
    data_request = DataRequest(input_files=[FileRef(blob_name="plan_timeseries_week1.json", container="wrong-container")])
    result = ExecuterAgent(local_mode=False).execute(TransformPlan(python_script=CHART_SCRIPT), data_request, work_dir=str(tmp_path))

    assert not result.success
    assert "container override" in (result.error or "")
    assert "wrong-container" in (result.error or "")
    assert settings.storage_input_container in (result.error or "")


# --- sandbox hardening guards ------------------------------------------------


def _compliant_script(extra: str = "") -> str:
    return (
        "import argparse, json, os\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--input-data', required=True)\n"
        "parser.add_argument('--output', required=True)\n"
        "args = parser.parse_args()\n"
        f"{extra}\n"
    )


@pytest.mark.parametrize(
    "import_line",
    [
        "import http.client",
        "import ftplib",
        "import smtplib",
        "import socket",
        "import requests",
        "import azure.storage.blob",
    ],
)
def test_script_guard_allowlist_rejects_network_and_forbidden_imports(import_line):
    """Only the stdlib allowlist is accepted; network/cloud imports are rejected."""
    with pytest.raises(ValueError, match="forbidden import"):
        validate_generated_script(_compliant_script(import_line))


def test_script_guard_allowlist_permits_minimal_valid_script():
    """A minimal script using only allowed imports and the CLI contract passes."""
    script = (
        "import argparse, json, os.path, sys\n"
        "from datetime import datetime\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--input-data', required=True)\n"
        "parser.add_argument('--output', required=True)\n"
        "args = parser.parse_args()\n"
        "stamp = datetime.utcnow().isoformat() + str(sys.version_info[0])\n"
        "out_dir = os.path.dirname(args.output)\n"
        "if out_dir:\n"
        "    os.makedirs(out_dir, exist_ok=True)\n"
        "with open(args.output, 'w', encoding='utf-8') as f:\n"
        "    json.dump({'ok': True, 'stamp': stamp}, f)\n"
    )
    validate_generated_script(script)


def test_script_guard_allowlist_permits_reference_chart_script():
    """The golden chart script remains valid under the hardened guard."""
    validate_generated_script(CHART_SCRIPT)


@pytest.mark.parametrize(
    "snippet",
    [
        "eval('1 + 1')",
        "exec('x = 1')",
        "compile('x = 1', '<x>', 'exec')",
        "__import__('os')",
        "import importlib",
        "import ctypes",
        "import subprocess",
        "os.system('echo blocked')",
        "os.popen('echo blocked')",
        "().__class__.__bases__[0].__subclasses__()",
    ],
)
def test_script_guard_rejects_escape_gadgets(snippet):
    """Known Python escape gadgets are statically rejected."""
    with pytest.raises(ValueError):
        validate_generated_script(_compliant_script(snippet))


@pytest.mark.parametrize("snippet", ["os.environ['X']", "os.getenv('X')"])
def test_script_guard_rejects_os_environment_access(snippet):
    """Generated scripts cannot read inherited host environment values."""
    with pytest.raises(ValueError, match="forbidden os access"):
        validate_generated_script(_compliant_script(snippet))


@pytest.mark.parametrize(
    "snippet",
    [
        "open('/etc/passwd')",
        "open('../secret', 'r')",
    ],
)
def test_script_guard_rejects_literal_open_paths_outside_contract(snippet):
    """Absolute paths and parent traversal in literal open() calls are blocked."""
    with pytest.raises(ValueError, match="forbidden open path"):
        validate_generated_script(_compliant_script(snippet))


def test_script_guard_allows_output_write_path():
    """Literal writes under ./output are allowed."""
    validate_generated_script(_compliant_script("open('output/result.json', 'w')"))


def test_sandbox_clean_subprocess_env_scrubs_cloud_credentials(monkeypatch):
    """The child process environment does not inherit cloud credentials/settings."""
    leaked_keys = {
        "AZURE_AI_MODEL_DEPLOYMENT_NAME": "gpt-secret",
        "STORAGE_ACCOUNT_URL": "https://storage.example",
        "FOUNDRY_PROJECT_ENDPOINT": "https://foundry.example",
        "MSI_ENDPOINT": "http://localhost:40342/msi",
    }
    for key, value in leaked_keys.items():
        monkeypatch.setenv(key, value)

    child_env = _clean_subprocess_env()

    for key in leaked_keys:
        assert key not in child_env
    assert not any(key.startswith(("AZURE_", "MSI_", "STORAGE_", "FOUNDRY_")) for key in child_env)
    assert child_env["PYTHONUTF8"] == "1"


def test_sandbox_resource_limiter_skips_cleanly_and_local_execution_succeeds(tmp_path):
    """rlimit setup is platform-guarded and normal sandbox execution still works."""
    if os.name != "posix":
        assert _resource_limiter() is None

    payload = (
        "{'chart': {'type': 'line'}, 'xAxis': {'type': 'datetime'}, "
        "'series': [{'name': 'Cash Return', 'data': [[1767225600000, 1010.5]]}]}"
    )
    result = run_script(_writer_script(payload), str(tmp_path), validate_script=True, require_highcharts=True)
    assert result.success, result.error


def test_workflow_cleans_per_run_temp_work_dir(monkeypatch):
    """DataTransformWorkflow removes its wf_run_* directory after loading preview."""
    agents_module = types.ModuleType("azure.ai.agents")
    agents_module.AgentsClient = object
    models_module = types.ModuleType("azure.ai.agents.models")
    models_module.ListSortOrder = types.SimpleNamespace(DESCENDING="desc")
    identity_module = types.ModuleType("azure.identity")
    identity_module.DefaultAzureCredential = object
    monkeypatch.setitem(sys.modules, "azure", types.ModuleType("azure"))
    monkeypatch.setitem(sys.modules, "azure.ai", types.ModuleType("azure.ai"))
    monkeypatch.setitem(sys.modules, "azure.ai.agents", agents_module)
    monkeypatch.setitem(sys.modules, "azure.ai.agents.models", models_module)
    monkeypatch.setitem(sys.modules, "azure.identity", identity_module)
    from src.workflow import DataTransformWorkflow

    class StubOrchestrator:
        def route(self, user_prompt):
            return "data_transform"

    class StubData:
        def resolve(self, user_prompt, available_files):
            return DataRequest(input_files=[FileRef(blob_name="input.json")])

    class StubTransformer:
        def build(self, user_prompt, data_request, output_schema):
            return TransformPlan(python_script="print('stub')")

    class StubExecuter:
        work_dir_seen = ""

        def execute(self, plan, data_request, work_dir):
            self.work_dir_seen = work_dir
            output_dir = os.path.join(work_dir, "output")
            os.makedirs(output_dir, exist_ok=True)
            with open(os.path.join(output_dir, "result.json"), "w", encoding="utf-8") as f:
                json.dump({"ok": True}, f)
            return ExecutionResult(success=True, output_file=FileRef(blob_name="local-result.json"))

    class StubResponse:
        def respond(self, user_prompt, data_request, execution, output_preview):
            assert output_preview == {"ok": True}
            return "done"

    before = {name for name in os.listdir(tempfile.gettempdir()) if name.startswith("wf_run_")}
    workflow = DataTransformWorkflow()
    workflow.orchestrator = StubOrchestrator()
    workflow.data = StubData()
    workflow.transformer = StubTransformer()
    workflow.executer = StubExecuter()
    workflow.response = StubResponse()

    result = workflow.run("make a chart", [FileRef(blob_name="input.json")])

    assert result.success
    assert workflow.executer.work_dir_seen
    assert not os.path.exists(workflow.executer.work_dir_seen)
    after = {name for name in os.listdir(tempfile.gettempdir()) if name.startswith("wf_run_")}
    assert after <= before


def test_workflow_short_circuits_data_agent_clarification(monkeypatch):
    """Ambiguous DataAgent output returns questions before transformer/executer/response."""
    agents_module = types.ModuleType("azure.ai.agents")
    agents_module.AgentsClient = object
    models_module = types.ModuleType("azure.ai.agents.models")
    models_module.ListSortOrder = types.SimpleNamespace(DESCENDING="desc")
    identity_module = types.ModuleType("azure.identity")
    identity_module.DefaultAzureCredential = object
    monkeypatch.setitem(sys.modules, "azure", types.ModuleType("azure"))
    monkeypatch.setitem(sys.modules, "azure.ai", types.ModuleType("azure.ai"))
    monkeypatch.setitem(sys.modules, "azure.ai.agents", agents_module)
    monkeypatch.setitem(sys.modules, "azure.ai.agents.models", models_module)
    monkeypatch.setitem(sys.modules, "azure.identity", identity_module)
    from src.workflow import DataTransformWorkflow

    questions = ["Which plan?", "Which metric?", "What date range?"]
    calls = {"transformer": 0, "executer": 0, "response": 0}

    class StubOrchestrator:
        def route(self, user_prompt):
            return "data_transform"

    class StubData:
        def resolve(self, user_prompt, available_files):
            if "ambiguous" in user_prompt:
                return DataRequest(needs_clarification=True, clarifying_questions=questions)
            return DataRequest(input_files=[FileRef(blob_name="input.json")])

    class StubTransformer:
        def build(self, user_prompt, data_request, output_schema):
            calls["transformer"] += 1
            return TransformPlan(python_script="print('stub')")

    class StubExecuter:
        def execute(self, plan, data_request, work_dir):
            calls["executer"] += 1
            output_dir = os.path.join(work_dir, "output")
            os.makedirs(output_dir, exist_ok=True)
            with open(os.path.join(output_dir, "result.json"), "w", encoding="utf-8") as f:
                json.dump({"ok": True}, f)
            return ExecutionResult(success=True, output_file=FileRef(blob_name="local-result.json"))

    class StubResponse:
        def respond(self, user_prompt, data_request, execution, output_preview):
            calls["response"] += 1
            return "done"

    workflow = DataTransformWorkflow()
    workflow.orchestrator = StubOrchestrator()
    workflow.data = StubData()
    workflow.transformer = StubTransformer()
    workflow.executer = StubExecuter()
    workflow.response = StubResponse()

    unclear = workflow.run("ambiguous chart request", [FileRef(blob_name="input.json")])

    assert not unclear.success
    assert unclear.clarifying_questions == questions
    assert unclear.commentary == "More information is needed before I can continue."
    assert calls == {"transformer": 0, "executer": 0, "response": 0}

    clear = workflow.run("clear chart request", [FileRef(blob_name="input.json")])

    assert clear.success
    assert calls == {"transformer": 1, "executer": 1, "response": 1}
