# Data-Transformation Workflow — Deployment Steps

Deploy the multi-agent workflow as a **hosted Foundry agent** (Invocations
protocol). When deployed, the agent runs **inside Foundry as a container** — not
locally.

---

## Prerequisites

| Requirement | Details |
|-------------|---------|
| Azure subscription | With access to Azure AI Foundry |
| Azure CLI | v2.80+, `az login` authenticated |
| Azure Container Registry | e.g. `<acr>.azurecr.io` |
| Foundry Project | e.g. `<PROJECT_NAME>` in `<FOUNDRY_RESOURCE>` |
| Model deployment | `gpt-5.4` chat model deployed in the project (matches code and `.env.template`; check `az cognitiveservices usage list -l <region>`) |
| Storage account | Blob account with an input + output container |

---

## Step 1: Build and push the container image

> **Prompts and code are baked into the image.** Any change to `prompts/` or
> `src/` requires a rebuild + a new agent version (Step 3) to take effect.

```bash
cd data-workflow-agents

az acr build \
  --registry <acr> \
  --image data-workflow-agents:v6 \
  --platform linux/amd64 \
  --file Dockerfile \
  --no-logs .
```

> **Windows tip:** `az acr build` tars the whole context first and will fail on
> any locked or unrelated local file in the working tree. Build from a
> clean staging dir containing only `src/`, `prompts/`, `Dockerfile`,
> `requirements.txt`. The log stream can also crash with a cosmetic
> `UnicodeEncodeError`; the build still succeeds — verify with
> `az acr task list-runs --registry <acr> --top 1 -o table`.

Get the immutable digest:
```bash
az acr manifest list-metadata \
  --registry <acr> \
  --name data-workflow-agents \
  --query "[?tags[?@=='v6']].digest | [0]" -o tsv
```

---

## Step 2: RBAC

### 2a. AcrPull for the project managed identity
```bash
az role assignment create \
  --assignee-object-id <PROJECT_MI> \
  --assignee-principal-type ServicePrincipal \
  --role "AcrPull" \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.ContainerRegistry/registries/<acr>"
```

### 2b. After deploy — grant the agent identity model + storage access

> **Use the agent's own identity, not the project MI.** When you register the
> agent (Step 3) the response includes `instance_identity.principal_id` — a
> dedicated managed identity created for this agent. **All data-plane roles below
> must target that principal id.** After granting, allow **5–10 minutes** for
> Foundry data-plane RBAC to propagate before invoking.

```bash
# From the Step 3 registration response: .instance_identity.principal_id
AGENT_IDENTITY="<agent-identity-principal-id>"

# Model inference
az role assignment create --assignee-object-id $AGENT_IDENTITY \
  --assignee-principal-type ServicePrincipal \
  --role "Cognitive Services OpenAI User" \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<foundry-acct>"

# Foundry data plane — REQUIRED for persistent-agent ops (agents/threads/runs).
# "Foundry User" == role GUID 53ca6127-db72-4b80-b1b0-d745d6d5456d, which grants
# the dataAction Microsoft.CognitiveServices/*. Grant at BOTH account and project
# scope. Without it the first agent call fails with:
#   PermissionDenied … lacks data action …/AIServices/agents/read
az role assignment create --assignee-object-id $AGENT_IDENTITY \
  --assignee-principal-type ServicePrincipal \
  --role 53ca6127-db72-4b80-b1b0-d745d6d5456d \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<foundry-acct>"

az role assignment create --assignee-object-id $AGENT_IDENTITY \
  --assignee-principal-type ServicePrincipal \
  --role 53ca6127-db72-4b80-b1b0-d745d6d5456d \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<foundry-acct>/projects/<project>"

# Blob read (inputs) + write (outputs) — REQUIRED, the ExecuterAgent owns storage
az role assignment create --assignee-object-id $AGENT_IDENTITY \
  --assignee-principal-type ServicePrincipal \
  --role "Storage Blob Data Contributor" \
  --scope "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Storage/storageAccounts/<storage-acct>"
```

---

## Step 3: Register the hosted agent

```bash
TOKEN=$(az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv)
BASE_URL="https://<foundry-resource>.services.ai.azure.com/api/projects/<project>"

curl -X POST "$BASE_URL/agents?api-version=v1" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Foundry-Features: HostedAgents=V1Preview" \
  -d '{
    "name": "data-workflow-agents",
    "definition": {
      "kind": "hosted",
      "image": "<acr>.azurecr.io/data-workflow-agents@sha256:<digest>",
      "cpu": "1",
      "memory": "2Gi",
      "container_protocol_versions": [
        {"protocol": "invocations", "version": "1.0.0"}
      ],
      "environment_variables": {
        "AZURE_AI_MODEL_DEPLOYMENT_NAME": "gpt-5.4",
        "STORAGE_ACCOUNT_URL": "https://<storage-acct>.blob.core.windows.net",
        "STORAGE_INPUT_CONTAINER": "workflow-input",
        "STORAGE_OUTPUT_CONTAINER": "workflow-output"
      }
    }
  }'
```

> `FOUNDRY_PROJECT_ENDPOINT` is injected by the platform — do NOT set it here.
> Subsequent versions: POST to `/agents/data-workflow-agents`.

> Current validated deployment: agent version **v6 ACTIVE** in project `<PROJECT_NAME>`,
> image `<ACR_NAME>.azurecr.io/data-workflow-agents@<IMAGE_DIGEST>`,
> model `gpt-5.4`.

Alternatively, `azd up` (with the `azure.ai.agents` extension) performs the
**build + agent registration** via `azure.yaml` — but it does **not** provision
infrastructure (there is no `infra/` folder). The Foundry project, model
deployment, container registry, and storage account must already exist, and the
RBAC in Step 2 still applies. The manual REST path above is the primary,
fully-validated route.

---

## Step 4: Poll for active status

```bash
curl -s "$BASE_URL/agents/data-workflow-agents?api-version=v1" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Foundry-Features: HostedAgents=V1Preview" | jq '.versions.latest.status'
```

---

## Step 5: Invoke

The hosted invoke path for the invocations protocol is
`…/endpoint/protocols/invocations?api-version=v1` (note: **no** trailing
`/invoke`). It returns a Server-Sent-Events stream.

The stream includes the initial `status` event, named per-agent progress events,
and a terminal `done` or `error` event. Progress events use this exact contract:

```
event: progress
data: {"stage":"orchestrator|data|transformer|executer|response","status":"start|complete","detail":"..."}
```


```bash
curl -X POST "$BASE_URL/agents/data-workflow-agents/endpoint/protocols/invocations?api-version=v1" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Foundry-Features: HostedAgents=V1Preview" \
  -d '{
    "prompt": "Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report.",
    "available_files": [
      {"blob_name": "plan_timeseries_week1.json", "description": "Plans with daily cash_return / funded_ratio time-series, week 1"},
      {"blob_name": "plan_timeseries_week2.json", "description": "TestPlan cash_return time-series, week 2"}
    ]
  }'
```

> The handler also accepts a `{"input": { … }}` envelope (the platform may wrap
> the body), so either form works. The `done` event's `result.output_preview`
> carries the generated **Highcharts configuration**.

The agent downloads the named input blobs, rejects container overrides, validates
the generated script against the storage-agnostic CLI contract, runs it in the
sandbox, validates/canonicalizes strict JSON / Highcharts output, uploads
`result.json` to the output container, and returns SSE events ending with
`{"type": "done", "result": {...}}`.

### Local dev backend (no tokens)

For browser testing without pasting bearer tokens, run the local-only proxy in
`tools\test-frontend`. It binds to `127.0.0.1:8099`, serves the UI same-origin,
and uses your `az login` / `DefaultAzureCredential` identity for `/api/invoke`
(agent SSE) and `/api/upload` (to `workflow-input`). The UI detects
`/api/health` and hides token fields.

```powershell
az login
cd tools\test-frontend
pip install -r requirements-dev.txt
python devserver.py
# open http://localhost:8099
```

Drag in the sample data from `..\..\sample_data`, then click **Invoke Agent**.
The static-site flow with pasted `https://ai.azure.com` and
`https://storage.azure.com` tokens remains the alternative.

---

## Runtime validation and test coverage

Current v6 hardening is enforced at runtime, not only by prompts:

- `src/script_guard.py` enforces an import allowlist, rejects network/storage
  modules, escape gadgets (`eval`/`exec`/`compile`/`__import__`, `importlib`,
  `ctypes`, subprocess/multiprocessing, dangerous `os.*`), dunder traversal,
  `os.environ` / `os.getenv`, unsafe literal `open()` paths (absolute or `..`),
  writes outside `./output`, and missing `--input-data` / `--output` CLI args.
- `src/sandbox.py` runs the script with `python -I`, a scrubbed minimal
  subprocess environment (no `AZURE_*`, `MSI_*`, `STORAGE_*`, `FOUNDRY_*` leak),
  and POSIX `resource.setrlimit` caps for memory/CPU/file size/processes/open
  files (skipped cleanly on Windows). It validates strict JSON / Highcharts
  output, rejects NaN/Infinity, empty `series[0].data`, missing
  `chart`/`xAxis`/`series`, and canonicalizes JSON for deterministic
  byte-identical output.
- `src/agents/executer_agent.py` rejects per-file container overrides so blob I/O
  stays on the configured workflow container. `src/workflow.py` deletes each
  per-run temp work directory after loading the output preview, and `Dockerfile`
  runs the hosted container as non-root `appuser`.
- The storage boundary is defended at multiple layers: prompt contract, AST guard,
  single Executer-owned blob I/O, container-override rejection, scrubbed env,
  output validation, temp cleanup, and non-root execution. ACA dynamic sessions
  remain the documented future hard kernel/network isolation option; they were
  intentionally not adopted now because of extra latency and operational
  complexity.
- Tests are **46/46 passing**, covering determinism, multi-week same-plan merge,
  import/gadget/path/env hardening negatives, env scrub/resource-limit behavior,
  temp cleanup, output-validation negatives, container guard, full Highcharts
  schema, custom inclusive date ranges, and human title formatting.

---

## Platform-injected environment variables (do NOT redeclare)

| Variable | Purpose |
|----------|---------|
| `FOUNDRY_PROJECT_ENDPOINT` | Foundry project endpoint URL |
| `FOUNDRY_AGENT_NAME` / `FOUNDRY_AGENT_VERSION` | Identity of the running agent |
| `FOUNDRY_HOSTING_ENVIRONMENT` | Signals hosted mode |

## Custom environment variables (set in the agent definition)

| Variable | Required | Description |
|----------|----------|-------------|
| `AZURE_AI_MODEL_DEPLOYMENT_NAME` | Yes | Chat model deployment name — must match an existing deployment (this PoC: `gpt-5.4`) |
| `STORAGE_ACCOUNT_URL` | Yes | Blob account for input/output |
| `STORAGE_INPUT_CONTAINER` | Yes | Input JSON container |
| `STORAGE_OUTPUT_CONTAINER` | Yes | Output JSON container |

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Version stuck `creating` | Image pull failure | Verify AcrPull on project MI |
| `"status": "failed"` | Model call denied | Agent needs Foundry User + Cognitive Services OpenAI User |
| `PermissionDenied … agents/read` | Agent identity missing Foundry data plane | Grant **Foundry User** (`53ca6127…`) to `instance_identity` at account + project scope, wait 5–10 min |
| `Principal does not have access to API/Operation` | Data-plane RBAC still propagating | Wait 5–10 min and retry |
| Input download / output upload error | Missing storage RBAC | Grant Storage Blob Data Contributor to the agent identity |
| `preview_feature_required` | Missing header | Add `Foundry-Features: HostedAgents=V1Preview` |
| `InsufficientQuota` on model deploy | Target model quota = 0 | Request quota or deploy an available model (e.g. `gpt-5.4`) |
| `UnicodeEncodeError` during `az acr build` (Windows) | cp1252 console vs. log stream | Cosmetic — build succeeds; verify with `az acr task list-runs --registry <acr> --top 1` |
| `KeyBasedAuthenticationNotPermitted` on blob ops | Subscription policy disables shared key | Use `--auth-mode login` (Entra) + Storage Blob Data Contributor |
