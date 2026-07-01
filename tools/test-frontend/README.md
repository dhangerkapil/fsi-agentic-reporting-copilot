# Data-Transformation Workflow Agent — Browser SSE Tester

A single-file, dependency-free browser UI for invoking the deployed hosted
Foundry agent (`data-workflow-agents`), watching its Server-Sent-Events
stream, and **rendering the generated chart live with Highcharts**. Mirrors
this agent's
retirement-reporting chart use case.

## Easiest: local dev backend (no tokens)

This local-only helper serves the UI and proxies privileged calls through your
own `az login` / `DefaultAzureCredential` identity, so the browser never needs
pasted tokens.

```powershell
az login
cd tools\test-frontend
pip install -r requirements-dev.txt
python devserver.py
```

Open `http://localhost:8099`, drag in
`..\..\sample_data\plan_timeseries_week1.json`, then click **Invoke Agent**.
The page auto-detects `/api/health`, hides the token fields, uploads through
`POST /api/upload`, and invokes through `POST /api/invoke`.

## Alternative: static site with pasted tokens

1. **Get the agent token** (audience `https://ai.azure.com`):
   ```powershell
   az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
   ```
2. **Get the storage token** (audience `https://storage.azure.com`):
   ```powershell
   az account get-access-token --resource "https://storage.azure.com" --query accessToken -o tsv
   ```
3. **Open the tester** locally (`index.html`, or `python -m http.server 8000`) or from the hosted static website:
   ```text
   https://<STORAGE_ACCOUNT>.z##.web.core.windows.net/
   ```
4. Paste both tokens, confirm the agent endpoint plus storage account/container (`<STORAGE_ACCOUNT>` / `workflow-input` by default), then drag/drop or pick:
   - `..\..\sample_data\plan_timeseries_week1.json`
   - `..\..\sample_data\plan_timeseries_week2.json`
5. Successful uploads are PUT directly to `workflow-input` and auto-added to `available_files`. Click **Invoke Agent**, watch the five-stage SSE tracker, then view the **Final Result** chart and raw JSON.

The two tokens are intentionally separate: the agent token uses `https://ai.azure.com`, while browser blob uploads use `https://storage.azure.com`.

## CLI/local fallback

If browser upload or invocation is blocked, you can still seed blobs with Azure CLI and invoke with the same payload:

```powershell
az storage blob upload --account-name <acct> --auth-mode login -c workflow-input -f ..\..\sample_data\plan_timeseries_week1.json -n plan_timeseries_week1.json --overwrite
az storage blob upload --account-name <acct> --auth-mode login -c workflow-input -f ..\..\sample_data\plan_timeseries_week2.json -n plan_timeseries_week2.json --overwrite
```

Then use `curl` (see `../../DEPLOYMENT_STEPS.md`) or `../../test_local.py` against a locally-run container — same token and payload.

## Request contract

```json
{
  "prompt": "Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart.",
  "available_files": [
    { "blob_name": "plan_timeseries_week1.json", "description": "Plans with daily cash_return / funded_ratio time-series, week 1" },
    { "blob_name": "plan_timeseries_week2.json", "description": "TestPlan cash_return time-series, week 2" }
  ],
  "output_schema": { }
}
```

`available_files[*].blob_name` must exist in `workflow-input`; the browser upload control can create those blobs and fill the rows automatically, or you can keep typing pre-existing blob names manually.
`output_schema` is optional.

## Response

SSE events include the existing `data: {"type":"status", ...}` and final
`data: {"type":"done","result": <WorkflowResult>}` / `data: {"type":"error", ...}`
frames. The backend also emits named progress events:

```text
event: progress
data: {"stage":"orchestrator|data|transformer|executer|response","status":"start|complete","detail":"short text"}
```

The tracker maps `start` to running and `complete` to done. The result includes
`output_preview` — the generated **Highcharts configuration** — which the page
renders as a chart. The raw config is also available under **Raw JSON**.

## Highcharts loading

The page loads Highcharts at runtime from the first reachable CDN
(jsdelivr → cdnjs → code.highcharts.com), because some corporate networks block
`code.highcharts.com` (it returns 403). If none load, the chart area shows a note
and the valid config is still available under **Raw JSON** / **Download**.

## CORS

The hosted agent endpoint returns permissive CORS headers
(`Access-Control-Allow-Origin: *`, `Allow-Methods: POST`,
`Allow-Headers: authorization,content-type,foundry-features`), so invocation
works directly from the browser.

Browser-to-blob upload also requires CORS on the storage account for the page's
origin (local `http://localhost:<port>` during testing and the final
`https://<acct>.z##.web.core.windows.net` static-website origin). Configure this
on the storage account. The storage CORS rule must allow `PUT`/preflight and request headers such
as `authorization`, `content-type`, `x-ms-blob-type`, and `x-ms-version`. If you
see `CORS/Network Error`, use the CLI/local fallback above until CORS is updated.

> The endpoint, tokens, and uploaded data are used only by your browser to call
> your own Azure resources. Don't commit real tokens.
