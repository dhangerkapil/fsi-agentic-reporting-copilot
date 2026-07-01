# FSI Agentic Reporting Copilot

> **Agentic reporting for Financial Services** — turn a plain-language question
> into a governed, executive-ready chart, produced by a multi-agent workflow on
> Microsoft Foundry.

A multi-agent solution on **Microsoft Foundry** that turns a natural-language
prompt plus one or more **input JSON files** into a single **output JSON file**,
with commentary. Built with the **Microsoft Agent Framework** and **Azure AI
Agents** (Foundry Agent Service), using **GPT-5.4** persistent agents.

> **Business case:** the primary use case is **retirement-plan
> executive reporting**. Input files hold retirement *plans*, each with
> *variables/metrics* carrying a daily *time-series* of values. A user asks, in
> plain language, to **chart a metric for a plan over a date range**, and the
> agent produces a **Highcharts chart configuration** (plus narrative). The
> business rules are taken directly from the supplied reference script
> `docs/generated_chart_script.py` (see *business rules* below). The same
> pipeline also supports plain data transformations.

> **Model note:** code, `.env.template`, and the validated deployment are aligned
> on **`gpt-5.4`** (`AZURE_AI_MODEL_DEPLOYMENT_NAME`). This avoids the
> previous code/deployment split and matches current quota reality.

It is deployed as a **hosted Foundry agent** (Invocations protocol), using the repository's hosted-agent pattern. When deployed, the agent runs
**inside Foundry as a container** (not locally) and is reached over
`POST /invocations`. The entry point is `src/host.py`
(`InvocationAgentServerHost`); `test_local.py` is a smoke-test client.

```
User Prompt  (e.g. "Plot daily Cash Return for TestPlan, Jan 1-7, 2026")
  -> OrchestratorAgent   decide which workflow to run (chart or data)
  -> DataAgent           extract plan / metric / date range + file(s); ask follow-ups if unclear
  -> TransformerAgent    generate a Python script following the business rules — storage-agnostic
  -> ExecuterAgent       download input(s), run the script, upload the output  (OWNS STORAGE)
  -> ResponseAgent       add executive commentary and reply
  -> response to user    (Highcharts config + commentary; output blob saved)
```

> Data may be spread across multiple files, so the DataAgent can select several
> inputs and the generated script merges them.

---

## Business rules (from `docs/generated_chart_script.py`)

The **TransformerAgent** emulates the supplied reference script. Its rules are encoded in `prompts/transformer.md` and demonstrated by
`examples/chart_script_reference.py`:

| Rule | Behaviour |
|---|---|
| **Input model** | JSON array of *plans*; each plan has `planName` and `vars`; each var has `metric_id`, `variable_name`, an optional `display_name`, and a `values` time-series of `{ "index": "YYYY-MM-DD", "value": <number or numeric string> }`. |
| **Multi-file same-plan merge** | Read every `*.json`, merge top-level arrays, combine all matching plan/metric value records across files, dedupe, then filter by date. |
| **Plan selection** | Select the plan whose `planName` matches the request; fail if absent. |
| **Metric selection** | Match by `metric_id` first, then by `variable_name`; fail if absent. |
| **Label/title** | Use the variable's `display_name` for the chart title/series; else a title-cased `variable_name`. Titles use human ranges such as `Cash Return for TestPlan (Jan 1-7, 2026)` (collapsed same-month ranges; cross-month handled). |
| **Date filter** | Keep `values` with `start <= index <= end` (**inclusive** both ends). |
| **Numeric rules** | Accept int/float/**numeric string** (the sample data stores some values as strings, e.g. `"10000"`); reject booleans/empty strings; whole floats → int. |
| **Time axis** | Convert each `index` to **epoch milliseconds** (naive dates = UTC); points `[ms, value]` sorted ascending. |
| **Output (chart)** | A **Highcharts line-chart config**: `chart`, `title`, datetime `xAxis`, `$`-formatted `yAxis`, `series`, gold palette `["#FFB92A","#B68600","#F8E19A","#F19D00"]`, legend/credits off. |
| **Fail loud + strict JSON** | If the plan/metric/values are missing or no points fall in range, fail (non-zero exit) — never write an empty chart. Output is strict canonical JSON (`allow_nan=False`, sorted keys, stable separators). |
| **Determinism** | Transformer calls run at `temperature=0` (and `seed=0` where supported); sandbox canonicalizes JSON so identical input yields byte-identical output. |

The model decides only *which* plan/metric/range/title (from the prompt); the
*rules* above are fixed. The shape matches the sample `docs/input.json`
(plans → vars with `display_name` → `values` with string values). Plain-data
requests instead emit the aggregated JSON the user asked for.

---

## The key design question: where to inject the storage container info?

> *"Do I make the TransformerAgent aware of the storage container so it generates
> the script to use it, or hardcode it in the ExecuterAgent to go to a default
> container and download the data?"*

**Recommendation: do not make the TransformerAgent storage-aware. Put all
storage responsibility in the ExecuterAgent and give the generated script a
fixed _local_ I/O contract.**

### The I/O contract (the heart of the design)

The TransformerAgent is instructed to write a script that:

- reads every `*.json` file in the input folder passed as **`--input-data`**
  (default `./input`), and
- writes exactly one file to the path passed as **`--output`**
  (default `./output/result.json`).

It is explicitly told it knows **nothing** about storage, containers, URLs, or
credentials. `src/script_guard.py` statically validates that generated scripts use
only a small import allowlist, avoid network/storage SDKs and escape gadgets, keep
`open()` paths inside the local contract, and declare the `--input-data` /
`--output` CLI arguments before the sandbox runs them. The ExecuterAgent passes
the two paths as command-line arguments —
the house CLI convention for `--input-data` / `--output` — so generated
scripts drop straight into their pipeline. (See `prompts/transformer.md`. Scripts
that ignore `argv` and use the fixed relative paths still work, so the contract is
backward compatible.)

The **ExecuterAgent** then maps that local contract onto the real containers:

1. Downloads the selected input blobs into `./input/` (using Managed Identity).
2. Runs the script in an isolated sandbox subprocess, invoking it as
   `python -I _transform.py --input-data ./input --output ./output/result.json`.
3. Validates `./output/result.json` as strict JSON / Highcharts when applicable,
   then uploads it to the output container.

**Output can be data or a chart.** For a *chart / report / dashboard* request it
emits a **Highcharts configuration** JSON (the format a reporting front-end
consumes); otherwise it emits the aggregated/transformed data JSON. See
`examples/chart_script_reference.py` for the golden example (adapted from the
supplied reference `docs/generated_chart_script.py`).

### Why this is the right boundary

| Concern | Storage in the generated script (rejected) | Storage in the Executer (chosen) |
|---|---|---|
| **Security** | Credentials/SAS/container names leak into model-generated code & logs | Credentials never appear in generated code |
| **Stability** | Script breaks if storage config changes; LLM may hallucinate SDK calls | Script depends only on local files — identical across dev, test, and deployment |
| **Least privilege** | Every script needs storage rights | Only the Executer's identity touches storage |
| **Testability** | Can't run without Azure | Scripts run against local folders offline |
| **Reliability** | LLM-written network/auth code is a failure source | Deterministic, hand-written, retryable I/O |

In short: **the model writes pure data logic; the platform handles I/O.** This is
the same separation Foundry's own code-interpreter uses (mounted files in, files
out) and is the recommended pattern.

---

## Architecture

See `architecture/architecture.excalidraw` (open at <https://aka.ms/excalidraw>).

| Layer | Component | Role |
|---|---|---|
| Client | User prompt | Natural-language request |
| Agents (Foundry, persistent, GPT-5.4) | OrchestratorAgent | Routes the prompt to a workflow |
| | DataAgent | Resolves variables + input file(s); asks clarifying questions |
| | TransformerAgent | Generates the storage-agnostic Python script |
| | ExecuterAgent | **Owns storage** — download, sandbox-run, upload |
| | ResponseAgent | Adds commentary, replies to the user |
| Model | Azure OpenAI GPT-5.4 | Shared deployment for all agents |
| Storage | Azure Blob Storage | Input container + output container (JSON) |
| Cross-cutting | Entra ID / Managed Identity, Key Vault, App Insights | Auth, secrets, telemetry |

---

## Project layout

```
data-workflow-agents/
├── README.md
├── requirements.txt
├── .env.template
├── Dockerfile                   # hosted mode container entry point
├── .dockerignore
├── agent.yaml                   # ContainerAgent (kind: hosted, invocations)
├── agent.manifest.yaml          # AgentManifest (display name, tags, model binding)
├── azure.yaml                   # azd: host: azure.ai.agent registration config
├── architecture/
│   └── architecture.excalidraw
├── prompts/                     # per-agent system prompts (incl. the I/O contract)
│   ├── orchestrator.md
│   ├── data.md
│   ├── transformer.md
│   └── response.md
├── src/
│   ├── config.py                # env-driven settings
│   ├── models.py                # hand-off contracts + I/O contract constants
│   ├── storage.py               # Blob download/upload (Executer-only, lazy azure import)
│   ├── script_guard.py          # AST validation for generated-script safety/contract
│   ├── sandbox.py               # isolated subprocess runner + output validation
│   ├── workflow.py              # orchestration of the 5 agents
│   ├── host.py                  # HOSTED entry point (Invocations protocol / SSE)
│   └── agents/
│       ├── foundry.py           # persistent-agent helper (Azure AI Projects)
│       ├── prompts.py           # prompt loader
│       ├── orchestrator_agent.py
│       ├── data_agent.py
│       ├── transformer_agent.py
│       ├── executer_agent.py
│       └── response_agent.py
├── test_local.py                # smoke-test client (POST /invocations)
├── examples/                    # ready-to-POST bodies + golden chart script
│   ├── invoke_chart_cash_return.json / invoke_chart_growthplan.json
│   ├── register_body.json            # hosted-agent registration body
│   └── chart_script_reference.py     # Highcharts reference script (golden example)
├── tools/
│   └── test-frontend/           # browser SSE tester + local dev proxy
├── sample_data/                 # retirement plan time-series (week1 / week2)
└── tests/                       # offline tests (no Azure required)
```

---

## End-to-end implementation

This section traces a single request through the code, file by file, so you can
see exactly how the five agents, the model, the sandbox, and Blob Storage fit
together.

### Request lifecycle

```
HTTP POST (SSE)                         ┌──────────────── Foundry hosted container ───────────────┐
{prompt, available_files,  ──────────▶  │ host.py  (InvocationAgentServerHost, @app.invoke_handler)│
 output_schema?}                        │    │  parse body, unwrap {"input": …}, build FileRef[]    │
                                        │    ▼                                                     │
                                        │ workflow.py  DataTransformWorkflow.run()                 │
                                        │    │                                                     │
   1. route ───────────────────────────┼──▶ OrchestratorAgent.route()      (LLM)  prompts/orchestrator.md
   2. resolve vars + files ─────────────┼──▶ DataAgent.resolve()            (LLM)  prompts/data.md
        └─ needs_clarification? ────────┼──▶ return clarifying_questions  ──────────┐
   3. generate script ──────────────────┼──▶ TransformerAgent.build()       (LLM)  prompts/transformer.md
   4. download→run→upload ──────────────┼──▶ ExecuterAgent.execute()    (NO LLM)    │
        ├─ storage.download_inputs()  ──┼──▶ Blob: workflow-input  ────────────────┤  Managed
        ├─ sandbox.run_script()       ──┼──▶ isolated subprocess (./input→./output)│  Identity
        └─ storage.upload_output()    ──┼──▶ Blob: workflow-output ────────────────┤
   5. commentary ────────────────────────┼─▶ ResponseAgent.respond()         (LLM)  prompts/response.md
                                        │    ▼                                                     │
   SSE: data:{type:status} … data:{type:done, result: WorkflowResult}  ◀───────────┘             │
                                        └──────────────────────────────────────────────────────────┘
```

### Stage-by-stage

| # | Stage | Code | Uses LLM? | Input → Output |
|---|---|---|---|---|
| 0 | HTTP entry | `src/host.py` | – | Request JSON → SSE stream. Reads `prompt`/`message`, `available_files`, optional `output_schema`; unwraps a `{"input": …}` envelope; emits `status`, per-stage `progress`, then `done`/`error`. |
| 1 | Route | `src/agents/orchestrator_agent.py` | ✅ | Prompt → workflow name. Anything other than `data_transform` short-circuits with an error. |
| 2 | Resolve data | `src/agents/data_agent.py` | ✅ | Prompt + `available_files` → `DataRequest` (variables, chosen `input_files`, `needs_clarification`). If unsure it returns **clarifying questions** instead of guessing. |
| 3 | Generate script | `src/agents/transformer_agent.py` | ✅ | Prompt + variables + **input file names** + optional schema → a **self-contained Python script** (`TransformPlan.python_script`). The model is told only the *local* contract — never storage. |
| 4 | Execute | `src/agents/executer_agent.py` + `src/storage.py` + `src/script_guard.py` + `src/sandbox.py` | ❌ deterministic | Rejects per-file container overrides, downloads selected blobs into `work_dir/input/`, statically validates and runs the script with a scrubbed env/resource limits, validates/canonicalizes strict JSON / Highcharts output, uploads `work_dir/output/result.json` → `ExecutionResult`, then deletes the temp work dir. |
| 5 | Respond | `src/agents/response_agent.py` | ✅ | Prompt + a small preview of the output file → executive `commentary`. |
| — | Assemble | `src/workflow.py` | – | Packs everything into a `WorkflowResult` (`success`, `output_file`, `commentary`, `clarifying_questions`, `error`, and `output_preview` — the generated chart config, so UIs can render it without a second blob fetch). |

### SSE streaming contract

`workflow.py` accepts an `on_progress(stage, status, detail)` callback. `host.py`
emits it as named SSE events in pipeline order, alongside the existing `status`,
`done`, and `error` events:

```
event: progress
data: {"stage":"orchestrator|data|transformer|executer|response","status":"start|complete","detail":"..."}
```

The browser tester renders these events as a live five-step tracker. The final
`done` event still carries `result.output_preview` for immediate chart rendering.

### How the agents call the model

Every LLM stage goes through `src/agents/foundry.py` (`PersistentAgent`), which
wraps `azure.ai.agents.AgentsClient`. On first use it **creates or reuses a
persistent Foundry agent**, then per call creates a thread, posts the message,
runs `runs.create_and_process(thread_id, agent_id)`, and reads the latest
assistant message. `run_json()` parses the assistant reply as JSON for the
structured hand-offs in `src/models.py`. The client is built from the
platform-injected `FOUNDRY_PROJECT_ENDPOINT` using `DefaultAzureCredential`
(Managed Identity when hosted).

> **Prompt-versioned agent names.** Each agent is named `<base>-<hash8>` where the
> hash is derived from its instructions (e.g. `wf-orchestrator-1a2b3c4d`). Within
> one prompt version the agent is created once and reused across cold starts; when
> a prompt changes (a new image), a new name is used so a **fresh agent with the
> new instructions** is created instead of silently reusing a stale one.

### The storage-injection mechanism

The design answer is enforced in code by a **fixed local I/O contract** plus a
**single storage owner**:

- `src/models.py` defines the contract constants — `INPUT_DIR = "input"`,
  `OUTPUT_DIR = "output"`, `OUTPUT_FILENAME = "result.json"`.
- `prompts/transformer.md` tells the model to read the input folder passed as
  `--input-data` (default `./input`) and write the file passed as `--output`
  (default `./output/result.json`), and **never** to reference storage,
  containers, SAS, or credentials. So the generated script is storage-agnostic and
  identical across dev, test, and deployment. (This `--input-data` / `--output` argparse
  convention matches the supplied reference `docs/generated_chart_script.py`.)
- `src/storage.py` is the **only** module that imports the Azure Storage SDK. It
  is owned exclusively by the ExecuterAgent. `download_inputs()` pulls the chosen
  blobs from `STORAGE_INPUT_CONTAINER` into `work_dir/input/`;
  `upload_output()` pushes `work_dir/output/result.json` to
  `STORAGE_OUTPUT_CONTAINER`. Both use `DefaultAzureCredential` (the hosted
  agent's Managed Identity) — no keys in code or model output.
- `src/script_guard.py` parses generated code with `ast` before execution and
  enforces an import allowlist (`argparse`, `collections`, `csv`, `datetime`,
  `decimal`, `functools`, `glob`, `itertools`, `json`, `math`, `os`,
  `os.path`, `re`, `statistics`, `sys`, `typing`). It rejects network/storage
  modules (`http.client`, `ftplib`, `socket`, `requests`, `azure`, and similar),
  escape gadgets (`eval`/`exec`/`compile`/`__import__`, `importlib`, `ctypes`,
  subprocess/multiprocessing, dangerous `os.*` calls), dunder traversal
  (`__subclasses__`, `__globals__`, `__builtins__`, `__mro__`, `__bases__`,
  `__code__`), `os.environ` / `os.getenv`, unsafe literal `open()` paths
  (absolute or `..`), writes outside `./output`, and missing `--input-data` /
  `--output` CLI arguments. The boundary is code-enforced, not prompt-only.
- `src/agents/executer_agent.py` rejects any per-file `container` override that
  differs from the configured workflow input container. Blob I/O stays on the
  configured containers.
- `src/sandbox.py` runs the script as a hardened subprocess
  (`python -I _transform.py --input-data ./input --output ./output/result.json`,
  `cwd=work_dir`, wall-clock timeout, captured stdout/stderr) with a scrubbed
  minimal environment so `AZURE_*`, `MSI_*`, `STORAGE_*`, and `FOUNDRY_*` values
  do not leak. On POSIX hosts it applies `resource.setrlimit` caps for memory,
  CPU, file size, process count, and open files; Windows skips those caps cleanly.
  It validates parseable strict JSON, rejects NaN/Infinity, validates Highcharts
  required keys (`chart`, `xAxis`, `series`) with non-empty epoch-ms data, and
  canonicalizes JSON. Generated code therefore never sees credentials or the host
  environment, and a blank chart is never success.
- `src/workflow.py` deletes each per-run temp work directory in a `finally` block
  after loading the output preview, preventing data residue and disk fill.
- `Dockerfile` runs the hosted container as non-root `appuser`.

Net effect: **the storage boundary is defended at multiple layers**: prompt
contract, AST guard, single Executer-owned blob I/O, container-override rejection,
scrubbed subprocess environment, output validation, temp cleanup, and non-root
container execution. ACA dynamic sessions remain the documented future option for
a hard kernel/network boundary; they were intentionally not adopted for this v6
path because they add latency and operational complexity to a working in-process
subprocess runner.

### Short-circuits & failure handling

`workflow.py` returns a `WorkflowResult` early (with `success=False`) when: the
prompt isn't a data-transform request, the DataAgent needs clarification, no
input files match, the TransformerAgent produces no script, or the Executer
fails (download / non-zero exit / missing output / upload). `host.py` always
responds `200 OK` with an SSE body; unexpected exceptions surface as a
`{"type": "error", …}` event with the traceback.

---

## End-to-end flow (worked example)

![End-to-end flow](docs/assets/diagram-end-to-end-v6.png)

Source diagram: `docs/DataWorkflowAgent_EndToEnd_v6.excalidraw`.

Worked request: *"Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report."*

1. **OrchestratorAgent** routes the request to `data_transform` because the user is asking for a chart from supplied plan data.
2. **DataAgent** resolves the business intent: plan `TestPlan`, metric `cash_return`, inclusive range `2026-01-01` to `2026-01-07`, and the available input blobs `plan_timeseries_week1.json` / `plan_timeseries_week2.json`.
3. **TransformerAgent** generates a storage-agnostic Python script that reads only `--input-data` and writes only `--output`, following the chart rules: merge same-plan files, select metric by `metric_id` then `variable_name`, parse numeric strings, sort epoch-ms points, and fail loudly on missing data.
4. **ExecuterAgent** owns storage: downloads the selected blobs from `workflow-input`, runs the script in the sandbox, validates/canonicalizes the Highcharts JSON, and uploads `result-*.json` to `workflow-output`.
5. **ResponseAgent** adds executive commentary; the SSE `done` event includes `success: true`, the output blob, commentary, and `output_preview` so the UI can render the chart immediately.

The validated Cash Return `output_preview` is:

```json
{"chart":{"type":"line"},"colors":["#FFB92A","#B68600","#F8E19A","#F19D00"],"credits":{"enabled":false},"legend":{"enabled":false},"series":[{"color":"#FFB92A","data":[[1767225600000,1010.5],[1767312000000,1025.75],[1767398400000,998.2],[1767484800000,1040],[1767571200000,1055.3],[1767657600000,1033.1],[1767744000000,1062.45]],"name":"Cash Return"}],"title":{"text":"Cash Return for TestPlan (Jan 1-7, 2026)"},"tooltip":{"shared":true,"valueDecimals":2,"valuePrefix":"$","xDateFormat":"%b %e, %Y"},"xAxis":{"title":{"text":"Date"},"type":"datetime"},"yAxis":{"labels":{"format":"${value}"},"title":{"text":"Cash Return"}}}
```

**Clarification branch:** if the prompt is too vague, for example *"Make me a chart."*, the DataAgent sets `success=false`, returns clarifying questions, and the pipeline stops before Transformer/Executer. The validated questions are: "Which plan: TestPlan or GrowthPlan?", "Which metric: cash_return, funded_ratio, or ee_contrib?", and "What date range?".

---

## Getting started (hosted agent)

### 1. Configure

Set these in the agent definition (`agent.yaml` / `agent.manifest.yaml`) or your
`.env` for a local container run. `FOUNDRY_PROJECT_ENDPOINT` is **injected by the
platform** when hosted — do not hardcode it.

| Variable | Notes |
|---|---|
| `AZURE_AI_MODEL_DEPLOYMENT_NAME` | `gpt-5.4` deployment name |
| `STORAGE_ACCOUNT_URL` | input/output blob account |
| `STORAGE_INPUT_CONTAINER` / `STORAGE_OUTPUT_CONTAINER` | container names |

Auth uses `DefaultAzureCredential` — **Managed Identity** when hosted in Foundry,
`az login` when running the container locally. No keys in code.

### 2. Deploy to Foundry

```powershell
azd up        # builds Dockerfile and registers the hosted agent; existing infra is required
```

Or build + push the image and register the agent manually (see
[DEPLOYMENT_STEPS.md](DEPLOYMENT_STEPS.md)):

```bash
az acr build --registry <acr> --image data-workflow-agents:v6 \
  --platform linux/amd64 --file Dockerfile .
```

The hosted agent's Managed Identity needs **Storage Blob Data Contributor** on
the storage account, plus the usual Foundry/model roles (Foundry User,
Cognitive Services OpenAI User).

### 3. Invoke

`POST /invocations` (SSE response):

```json
{
  "prompt": "Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report.",
  "available_files": [
    {"blob_name": "plan_timeseries_week1.json", "description": "Plans (TestPlan, GrowthPlan) with daily cash_return and funded_ratio time-series, week 1"},
    {"blob_name": "plan_timeseries_week2.json", "description": "TestPlan cash_return time-series, week 2 (Jan 8-14)"}
  ]
}
```

### 4. Local container smoke test

```powershell
python -m pip install -r requirements.txt
python -m src.host            # serves the Invocations endpoint on :8088
python test_local.py          # POSTs the sample request
```

### 5. Offline unit tests (no Azure needed)

```powershell
python -m pytest tests/ -v
```

These prove the storage-injection design, sandbox hardening, and the
business rules: storage-agnostic scripts run unchanged against local `./input` and
`./output` folders (Executer in `local_mode`), with no Foundry or Blob calls. The
suite runs the golden chart script (`examples/chart_script_reference.py`)
through the sandbox and asserts plan/metric selection, inclusive/custom date
filtering, epoch-millis points, full Highcharts schema, the gold palette,
deterministic byte-identical output, multi-week same-plan merge, script-guard
negatives for the import allowlist / escape gadgets / unsafe `open()` paths / env
access, subprocess env scrubbing and resource-limit behavior, temp cleanup,
output-validation negatives, container-guard behaviour, human title formatting,
and fail-loud behaviour (46 tests).

---

## Chart / executive-reporting use case

This is the **primary** use case. The supplied reference script
(`docs/generated_chart_script.py`) that turns a retirement-plan dataset into a
**Highcharts** chart configuration; the **TransformerAgent now generates scripts
in exactly this style**, following the *business rules* table above. The
runtime, prompts, sample data, examples, tests, and frontend are all centred on
this case.

Try the golden script offline against the sample plan data:

```powershell
# from data-workflow-agents/
mkdir _demo\input, _demo\output -Force
Copy-Item sample_data\plan_timeseries_week1.json _demo\input\
Copy-Item sample_data\plan_timeseries_week2.json _demo\input\
python examples\chart_script_reference.py --input-data _demo\input --output _demo\output\result.json
Get-Content _demo\output\result.json    # -> Highcharts line-chart config (TestPlan cash_return, 7 points)
# other plan/metric/range:
python examples\chart_script_reference.py --input-data _demo\input --output _demo\output\g.json --plan GrowthPlan
Remove-Item _demo -Recurse -Force
```

Via the hosted agent, upload the two sample files to the input container, then
POST `examples/invoke_chart_cash_return.json`. The DataAgent extracts the plan /
metric / date range, the TransformerAgent generates a chart script in this style,
and the ExecuterAgent runs it and uploads the Highcharts config. The `done` event
also carries `output_preview` (the chart config) so the browser frontend can
render it live (see screenshot below).

---

## Deployment walkthrough — validated end-to-end (2026-06-27)

This section documents the **exact steps that were executed** to deploy this
agent as a hosted Foundry agent and validate it end-to-end. All commands were run
from PowerShell on Windows with the Azure CLI (`az`) already authenticated.

### Resources used

| Item | Value |
|---|---|
| Subscription | `<SUBSCRIPTION_ID>` (`msft-nonprod-<your-alias>`) |
| Resource group | `rg-<FOUNDRY_RESOURCE>` |
| Foundry account | `<FOUNDRY_RESOURCE>` (kind `AIServices`, region `eastus2`) |
| Project | `<PROJECT_NAME>` |
| Project endpoint | `https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>` |
| Container registry | `<ACR_NAME>` (`<ACR_NAME>.azurecr.io`) |
| Storage account | `<STORAGE_ACCOUNT>` (created for this PoC) |
| Containers | `workflow-input`, `workflow-output` |
| Model deployment | `gpt-5.4` (GlobalStandard) — see model note above |
| Agent name | `data-workflow-agents` |

### Step 0 — Prerequisites

```powershell
az version                     # Azure CLI 2.80+ (2.86.0 used)
az account show                # confirm the right subscription
# A server-side build is used (az acr build), so a local Docker daemon is NOT required.
```

### Step 1 — Model deployment

`gpt-5.4` was already deployed in `<FOUNDRY_RESOURCE>` and is the configured default in
code, `.env.template`, and `examples/register_body.json`. Check quota with
`az cognitiveservices usage list -l eastus2` before changing model deployments.

### Step 2 — Storage (containers + sample data)

A dedicated storage account was created with **public network access** so both
the workstation (to seed sample data) and the Foundry agent (via Managed
Identity) can reach it:

```powershell
az storage account create -n <STORAGE_ACCOUNT> -g rg-<FOUNDRY_RESOURCE> -l eastus2 `
  --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 `
  --public-network-access Enabled

# A subscription policy enforces shared-key-disabled, so use Entra (AAD) auth.
# Grant yourself the data-plane role, then create containers + upload:
az role assignment create --assignee-object-id <your-object-id> --assignee-principal-type User `
  --role "Storage Blob Data Contributor" `
  --scope "$(az storage account show -n <STORAGE_ACCOUNT> -g rg-<FOUNDRY_RESOURCE> --query id -o tsv)"

az storage container create --account-name <STORAGE_ACCOUNT> --auth-mode login -n workflow-input
az storage container create --account-name <STORAGE_ACCOUNT> --auth-mode login -n workflow-output
az storage blob upload --account-name <STORAGE_ACCOUNT> --auth-mode login -c workflow-input -f .\sample_data\plan_timeseries_week1.json -n plan_timeseries_week1.json --overwrite
az storage blob upload --account-name <STORAGE_ACCOUNT> --auth-mode login -c workflow-input -f .\sample_data\plan_timeseries_week2.json -n plan_timeseries_week2.json --overwrite
```

### Step 3 — Build & push the container image (server-side)

```powershell
cd data-workflow-agents
az acr build --registry <ACR_NAME> --image data-workflow-agents:v6 `
  --platform linux/amd64 --file Dockerfile .
```

> On Windows the `az acr build` **log stream** can crash the CLI client with a
> cosmetic `UnicodeEncodeError` (cp1252 console). The **build still succeeds**
> server-side. Verify with:
> ```powershell
> az acr task list-runs --registry <ACR_NAME> --top 1 -o table   # status = Succeeded
> az acr manifest list-metadata --registry <ACR_NAME> --name data-workflow-agents `
>   --query "[?tags[?@=='v6']].digest | [0]" -o tsv
> ```
> Digest deployed: `<IMAGE_DIGEST>`.

### Step 4 — RBAC for image pull

The **project** managed identity needs `AcrPull` so the platform can pull the
image (the account MI was granted too, for safety):

```powershell
$acr = "/subscriptions/<sub>/resourceGroups/rg-<FOUNDRY_RESOURCE>/providers/Microsoft.ContainerRegistry/registries/<ACR_NAME>"
az role assignment create --assignee-object-id <PROJECT_MI_OBJECT_ID> `
  --assignee-principal-type ServicePrincipal --role "AcrPull" --scope $acr   # project MI
```

### Step 5 — Register the hosted agent (REST)

`agent.yaml`/`agent.manifest.yaml` describe the agent; registration is a REST
`POST /agents` with the **invocations** protocol and the four environment
variables (`FOUNDRY_PROJECT_ENDPOINT` is injected by the platform — not set
here):

```powershell
$token = az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
az rest --method post `
  --url "https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>/agents?api-version=v1" `
  --resource "https://ai.azure.com" `
  --headers "Foundry-Features=HostedAgents=V1Preview" "Content-Type=application/json" `
  --body '@examples/register_body.json'
```

`examples/register_body.json`:

```json
{
  "name": "data-workflow-agents",
  "definition": {
    "kind": "hosted",
    "image": "<ACR_NAME>.azurecr.io/data-workflow-agents@<IMAGE_DIGEST>",
    "cpu": "1",
    "memory": "2Gi",
    "container_protocol_versions": [ { "protocol": "invocations", "version": "1.0.0" } ],
    "environment_variables": {
      "AZURE_AI_MODEL_DEPLOYMENT_NAME": "gpt-5.4",
      "STORAGE_ACCOUNT_URL": "https://<STORAGE_ACCOUNT>.blob.core.windows.net",
      "STORAGE_INPUT_CONTAINER": "workflow-input",
      "STORAGE_OUTPUT_CONTAINER": "workflow-output"
    }
  }
}
```

The response includes a **dedicated agent identity** under
`instance_identity.principal_id` (e.g. `<agent-identity-object-id>`). **This — not the project
MI — is the identity the running container uses.** Poll until active:

```powershell
az rest --method get `
  --url "https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>/agents/data-workflow-agents?api-version=v1" `
  --resource "https://ai.azure.com" --headers "Foundry-Features=HostedAgents=V1Preview" `
  --query "versions.latest.status"          # -> "active"
```

### Step 6 — RBAC for the agent **instance identity**

Grant the `instance_identity` principal the model, Foundry data-plane, and
storage roles (scope: the Foundry account **and** project for the data-plane
role; the storage account for blob I/O):

```powershell
$agentMI = "<AGENT_IDENTITY_OBJECT_ID>"   # from instance_identity.principal_id
$acct = "/subscriptions/<sub>/resourceGroups/rg-<FOUNDRY_RESOURCE>/providers/Microsoft.CognitiveServices/accounts/<FOUNDRY_RESOURCE>"
$proj = "$acct/projects/<PROJECT_NAME>"
$stg  = "/subscriptions/<sub>/resourceGroups/rg-<FOUNDRY_RESOURCE>/providers/Microsoft.Storage/storageAccounts/<STORAGE_ACCOUNT>"

# Foundry data plane (role GUID 53ca6127… = "Foundry User"; grants Microsoft.CognitiveServices/* data action)
az role assignment create --assignee-object-id $agentMI --assignee-principal-type ServicePrincipal --role 53ca6127-db72-4b80-b1b0-d745d6d5456d --scope $acct
az role assignment create --assignee-object-id $agentMI --assignee-principal-type ServicePrincipal --role 53ca6127-db72-4b80-b1b0-d745d6d5456d --scope $proj
# Model inference + project ops
az role assignment create --assignee-object-id $agentMI --assignee-principal-type ServicePrincipal --role "Cognitive Services OpenAI User" --scope $acct
az role assignment create --assignee-object-id $agentMI --assignee-principal-type ServicePrincipal --role "Azure AI Developer" --scope $acct
# Blob read (inputs) + write (outputs) — REQUIRED, the ExecuterAgent owns storage
az role assignment create --assignee-object-id $agentMI --assignee-principal-type ServicePrincipal --role "Storage Blob Data Contributor" --scope $stg
```

> **`Foundry User` is essential.** Without it the workflow fails at the first
> agent call with `PermissionDenied … lacks the required data action
> Microsoft.CognitiveServices/accounts/AIServices/agents/read`. Allow **5–10
> minutes** for Foundry **data-plane** RBAC to propagate before a clean run.

### Step 7 — Invoke (the validated test)

The hosted invoke path for the invocations protocol is
`…/agents/{name}/endpoint/protocols/invocations?api-version=v1` and returns an
SSE stream:

```powershell
$token = az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
$url = "https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>/agents/data-workflow-agents/endpoint/protocols/invocations?api-version=v1"
curl.exe -s -S -X POST $url -H "Authorization: Bearer $token" -H "Content-Type: application/json" `
  -H "Foundry-Features: HostedAgents=V1Preview" --data '@examples/invoke_chart_cash_return.json' --max-time 240
```

`examples/invoke_chart_cash_return.json`:

```json
{
  "prompt": "Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report.",
  "available_files": [
    {"blob_name": "plan_timeseries_week1.json", "description": "Plans with daily cash_return and funded_ratio time-series, week 1"},
    {"blob_name": "plan_timeseries_week2.json", "description": "TestPlan cash_return time-series, week 2 (Jan 8-14)"}
  ]
}
```

### Step 8 — Verified results ✅

The deployed agent (image **v6**, agent version v6 ACTIVE) was tested
end-to-end with first-week and multi-week chart prompts to prove the
TransformerAgent generates plan-specific scripts dynamically while following the
business rules and the sandbox hardening — including the real
`docs/input.json` shape (string values + `display_name` labels). The active ACR digest is
`<IMAGE_DIGEST>`. Each run streamed per-agent
`progress` events, then a `done` event with `success: true`, the output blob
name, executive commentary, **and `output_preview`** (the Highcharts config, so
the UI can render it):

| Prompt | Output blob | Highcharts series |
|---|---|---|
| **TestPlan** Cash Return, Jan 1–7 | `result-...json` | title `Cash Return for TestPlan (Jan 1-7, 2026)`; `xAxis.type=datetime`; 7 points |
| **TestPlan** Cash Return, Jan 1–14 | `result-...json` | 14 points including week-2 values — proves same-plan multi-file merge |
| Browser-driven (frontend/local dev backend) | `result-...json` | five-step progress tracker and chart rendered live |

This proves: **string values** parsed (`"1010.50"` → `1010.5`), the **inclusive
date filter**, **`display_name`** used for labels, human title formatting, strict
Highcharts output, and **multi-file same-plan merge** with week-2 data included
for Jan 1–14. Outputs were confirmed in the
`workflow-output` container:

```powershell
az storage blob list --account-name <STORAGE_ACCOUNT> --auth-mode login -c workflow-output -o table
```

This validates the **storage-injection design, sandbox hardening, and the
business rules end to end**: the agent's Managed Identity performed all blob
I/O, while the generated script only ever touched `./input` and
`./output/result.json` and produced a correct Highcharts configuration.

### Update to a new version

The agent prompts and code are baked into the container image, so **any change to
`prompts/` or `src/` requires a rebuild + a new agent version** to take effect on
the live agent:

```powershell
# Build from a CLEAN staging dir to avoid packaging unrelated local files;
# staging avoids the whole-tree walk:
$stage = "$env:TEMP\data-workflow-build-stage"; Remove-Item $stage -Recurse -Force -EA SilentlyContinue
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item Dockerfile,requirements.txt $stage; Copy-Item src,prompts $stage -Recurse
az acr build --registry <ACR_NAME> --image data-workflow-agents:v6 --platform linux/amd64 --file "$stage\Dockerfile" $stage
# Get the new digest, put it in examples/register_body.json, then create a new version:
az rest --method post `
  --url "https://<FOUNDRY_RESOURCE>.services.ai.azure.com/api/projects/<PROJECT_NAME>/agents/data-workflow-agents?api-version=v1" `
  --resource "https://ai.azure.com" --headers "Foundry-Features=HostedAgents=V1Preview" "Content-Type=application/json" `
  --body '@examples/register_body.json'
```

> **Persistent-agent prompt versioning:** `foundry.py` names each persistent agent
> `<base>-<hash8>` where the hash is derived from its instructions. A prompt change
> therefore creates fresh agents (with the new instructions) instead of silently
> reusing the old ones. **This was essential** — an earlier rebuild that reused
> agents by plain name kept the *old* prompts and mis-routed chart requests as
> `unsupported`. The instance identity is unchanged across versions, so existing
> RBAC carries over.

### Troubleshooting (observed)

| Symptom | Cause | Fix |
|---|---|---|
| `az` not recognized | CLI not on PATH | install Azure CLI; reopen shell |
| `InsufficientQuota` on model deploy | target model quota = 0 | request quota, or use the configured `gpt-5.4` deployment |
| `KeyBasedAuthenticationNotPermitted` | policy disables shared key | use `--auth-mode login` (Entra) + `Storage Blob Data Contributor` |
| `Permission denied` during `az acr build` | OneDrive-locked or unrelated local file in the tree breaks the tar packer | build from a **clean staging dir** (src + prompts + Dockerfile + requirements only) |
| `UnicodeEncodeError` during `az acr build` | Windows cp1252 console vs. log stream | cosmetic — verify with `az acr task list-runs` |
| Chart request routed as `unsupported` after a rebuild | persistent agents reused by name with **stale** prompts | use prompt-hash agent names (already in `foundry.py`); the new version recreates agents |
| `PermissionDenied … agents/read` | agent identity missing Foundry data plane | grant **Foundry User** to `instance_identity`, wait 5–10 min |
| Chart doesn't render in the browser | `code.highcharts.com` blocked (403) | the frontend falls back to jsdelivr/cdnjs and shows the raw config if all are blocked |

---

## Test with the browser frontend

A single-file browser **SSE tester** is included at
[`tools/test-frontend/index.html`](tools/test-frontend/index.html), adapted to this
agent's contract (prompt + blob-referenced `available_files` + optional
`output_schema`). It streams the agent's SSE events, renders the final
`WorkflowResult` (success, output blob, commentary), **and draws the generated
chart live with Highcharts** from the `output_preview`.

Validated end-to-end against the live agent (browser → Foundry → Highcharts). Run the
tester locally (see below) to watch the five-stage SSE tracker and the generated chart
rendered live with Highcharts.

**Layout:** a two-pane UI — **Request** on the left (backend mode/token fields when needed, endpoint, presets,
prompt, file rows, payload), **SSE Events / Final Result** on the right, with a
live stats bar (events, elapsed, bytes).

### Easiest path — Local dev backend (no tokens)

Use the local dev proxy when testing from your workstation. It binds only to
`127.0.0.1:8099`, serves the UI same-origin, and uses your `az login` /
`DefaultAzureCredential` identity for both `/api/invoke` (streaming agent SSE)
and `/api/upload` (to `workflow-input`). The UI auto-detects this backend and
hides the token fields.

```powershell
az login
cd tools\test-frontend
pip install -r requirements-dev.txt
python devserver.py
# open http://localhost:8099
```

Then drag in `..\..\sample_data\plan_timeseries_week1.json` and
`..\..\sample_data\plan_timeseries_week2.json`, confirm the prompt, and click
**Invoke Agent**.

### Alternative path — Static site with pasted tokens

The static-site flow still works when you cannot run the local proxy: get an
`https://ai.azure.com` token for the agent and an `https://storage.azure.com`
token for direct browser upload, paste them into the hosted/static UI, upload the
files, then invoke.

### Prerequisites

- The hosted agent is deployed and **active** (see the walkthrough above).
- The **test data files are uploaded** to the input container (next step), or you
  use the local dev backend/static UI upload flow.
- You can run `az` and have access to the project.

### Step 1 — Upload the test data files

The agent reads inputs **from Blob Storage by name**, so the files must exist in
the input container first. The repo ships two demo files in `sample_data/`:

```powershell
cd data-workflow-agents
$acct = "<STORAGE_ACCOUNT>"   # your input storage account
az storage blob upload --account-name $acct --auth-mode login -c workflow-input -f .\sample_data\plan_timeseries_week1.json -n plan_timeseries_week1.json --overwrite
az storage blob upload --account-name $acct --auth-mode login -c workflow-input -f .\sample_data\plan_timeseries_week2.json -n plan_timeseries_week2.json --overwrite

# confirm
az storage blob list --account-name $acct --auth-mode login -c workflow-input -o table
```

`plan_timeseries_week1.json` holds plans **TestPlan** and **GrowthPlan** with
daily `cash_return` and `funded_ratio` time-series (Jan 1–7);
`plan_timeseries_week2.json` adds TestPlan `cash_return` for Jan 8–14 — so you can
chart any plan/metric and exercise the inclusive date filter and multi-file merge.

### Step 2 — Get bearer tokens (static-site flow only)

```powershell
az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
```

Copy the token string (valid ~60–75 min). For browser uploads from the static site, also get a storage token with `az account get-access-token --resource "https://storage.azure.com" --query accessToken -o tsv`. The local dev backend does not require pasted tokens.

### Step 3 — Open the frontend

Open `tools/test-frontend/index.html` directly in a browser, or serve it locally:

```powershell
cd data-workflow-agents\tools\test-frontend
python -m http.server 8000
# then browse to http://localhost:8000
```

### Step 4 — Invoke

1. In static-site mode, paste the **Bearer Token** (and storage token if uploading). In local-dev mode, token fields are hidden.
2. Confirm the **Agent Endpoint** (pre-filled with the deployed agent's
   invocations URL; edit the resource/project/agent names if different).
3. Pick a **preset** or edit the **Prompt** and **Available files** rows
   (each row = a `blob_name` already in `workflow-input` + a description).
4. Click **▶ Invoke Agent**.

You'll see `status`, named `progress` events for orchestrator/data/transformer/
executer/response start+complete, then `done` stream into the left **SSE
Events** tab; the view auto-switches to **Final Result**, showing the success
pill, generated **output blob name**, ResponseAgent **commentary**, and the
**rendered Highcharts chart** drawn from the `output_preview`.

### Scenario presets

The browser includes six sample presets. Use the full scenario matrix in
[Test scenarios](#test-scenarios) for prompts and expected results.

### Step 5 — Verify / download the output

The `done` event's `output_file.blob_name` is written to the output container.
Use the **💾 Download** button for the raw `WorkflowResult` JSON, or pull the
generated Highcharts config from storage:

```powershell
$blob = "result-xxxxxxxx.json"   # from the Final Result tab
az storage blob download --account-name <STORAGE_ACCOUNT> --auth-mode login -c workflow-output -n $blob -f $blob
Get-Content $blob                 # -> Highcharts configuration JSON
```

### Testing with your own data

1. Upload your plan dataset JSON to `workflow-input`
   (`az storage blob upload … -n my_plans.json`).
2. In the frontend, **+ Add file** and enter the `blob_name` + a short
   description for each.
3. Write a prompt naming the **plan**, **metric**, and **date range** to chart
   (e.g. *"Plot funded_ratio for TestPlan, Jan 1–7, 2026"*), then **Invoke**.

### Browser/CORS note

The hosted endpoint returns permissive CORS headers — verified against this
deployment:

```
Access-Control-Allow-Origin:  *
Access-Control-Allow-Methods: POST
Access-Control-Allow-Headers: authorization,content-type,foundry-features
```

So the browser tester works **directly** (from `file://` or `http://localhost`),
including the preflight for the `Authorization`, `Content-Type`, and
`Foundry-Features` headers it sends. If you've customised networking (e.g. a
private endpoint or a gateway that strips these headers) and see a
`CORS/Network Error`, fall back to the equivalent `curl` call (Step 7 of the
walkthrough) or `test_local.py` against a locally-run container — same token and
payload.

---

## Test scenarios

Use these sample scenarios to validate the live v6 behavior from the browser tester. The same presets work in both modes:

- **Local dev backend, no pasted tokens:** `az login`, then from `tools\test-frontend` run `pip install -r requirements-dev.txt` and `python devserver.py`; open `http://localhost:8099`.
- **Hosted static UI:** open <https://<STORAGE_ACCOUNT>.z##.web.core.windows.net/>, paste an agent token for `https://ai.azure.com` and a storage token for `https://storage.azure.com`, then upload or reference the sample blobs.

| Scenario | Preset | Prompt | Expected result |
|---|---|---|---|
| Cash Return first week | Cash Return chart | Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report. | `success=true`; title `Cash Return for TestPlan (Jan 1-7, 2026)`; 7 points; first `[1767225600000,1010.5]`; last `[1767744000000,1062.45]`. |
| Multi-week merge | Multi-week (merge) | Plot the daily Cash Return for TestPlan from Jan 1 to Jan 14, 2026 as a line chart for the executive report. | `success=true`; 14 points including week 2; last point value `1110.6`, proving same-plan multi-file merge. |
| GrowthPlan chart | GrowthPlan chart | Chart the Cash Return for GrowthPlan over Jan 1-7, 2026 as a line graph. | `success=true`; 7 GrowthPlan Cash Return points, `2050` → `2210`. |
| Funded Ratio metric | Funded Ratio chart | Plot the Funded Ratio for TestPlan from Jan 1 to Jan 7, 2026 as a line chart. | `success=true`; metric selected by `metric_id`; 7 points, `0.921` → `0.934`. |
| Clarification | Clarification test | Make me a chart. | `success=false`; DataAgent asks: "Which plan: TestPlan or GrowthPlan?", "Which metric: cash_return, funded_ratio, or ee_contrib?", "What date range?"; pipeline stops before script execution. |
| No data in range | No data in range | Plot the daily Cash Return for TestPlan from Mar 1 to Mar 7, 2026 as a line chart. | Fails loud with no chart points; no empty Highcharts config is accepted. |

### Run each scenario in the UI

1. Start either UI path above. For local dev, the UI auto-detects `/api/health` and hides token fields; for hosted, paste both tokens before invoking.
2. Ensure `plan_timeseries_week1.json` and `plan_timeseries_week2.json` are available. Drag/drop them into the upload area, or keep the preset blob rows if they already exist in `workflow-input`.
3. Click one preset from the table. The preset fills the prompt and the required `available_files` rows.
4. Click **Invoke Agent** and watch the five stages: Orchestrator, Data, Transformer, Executer, Response.
5. On success scenarios, verify the **Final Result** chart title, point count, first/last values, output blob, and raw `output_preview` JSON. On clarification/no-data scenarios, verify `success=false`, the visible questions or fail-loud error, and that no empty chart is rendered.

The offline test suite remains **46/46** for the storage boundary, sandbox hardening, chart rules, and scenario coverage.

---

## Notes & extension points

- **Persistent agents**: created once by name and reused
  (`REUSE_PERSISTENT_AGENTS=True`). Set to `False` to create fresh agents per run.
- **Stronger isolation**: the in-process subprocess runner is now hardened
  (import allowlist, gadget/path/env guards, scrubbed env, POSIX resource limits,
  non-root container, temp cleanup). The remaining residual is lack of a hard
  kernel/network boundary; adopt ACA dynamic sessions later only if that boundary
  is worth the added latency and operational complexity. The local I/O contract,
  script guard, and output validation expectations stay the same.
- **Schema-driven output**: include `output_schema` in the request body to give
  the TransformerAgent a target output shape.
- **Clarifying questions**: if the DataAgent is unsure, the workflow returns
  questions instead of guessing (see `WorkflowResult.clarifying_questions`).
