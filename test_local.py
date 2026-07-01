"""Local smoke test for the HOSTED agent — POSTs to the Invocations endpoint.

Run the
container locally (`docker run -p 8088:8088 ...` or `python -m src.host`), then:

    python test_local.py

For a deployed Foundry agent, point ENDPOINT at the agent's
/endpoint/protocols/... URL and add the bearer token + Foundry-Features header
(see DEPLOYMENT_STEPS.md).
"""

import json

import requests

ENDPOINT = "http://localhost:8088/invocations"

payload = {
    "prompt": "Plot the daily Cash Return for TestPlan from Jan 1 to Jan 7, 2026 as a line chart for the executive report.",
    "available_files": [
        {"blob_name": "plan_timeseries_week1.json", "description": "Plans (TestPlan, GrowthPlan) with daily cash_return and funded_ratio time-series, week 1"},
        {"blob_name": "plan_timeseries_week2.json", "description": "TestPlan cash_return time-series, week 2 (Jan 8-14)"},
    ],
}

resp = requests.post(ENDPOINT, json=payload, timeout=180)
print(f"HTTP Status: {resp.status_code}")

for line in resp.text.split("\n"):
    if not line.startswith("data: "):
        continue
    data = json.loads(line[6:])
    if data["type"] == "done":
        result = data["result"]
        print(f"Workflow: {result['workflow']}  success={result['success']}")
        if result.get("output_file"):
            print(f"Output file: {result['output_file']['blob_name']}")
        if result.get("clarifying_questions"):
            print(f"Clarifying questions: {result['clarifying_questions']}")
        print(f"Commentary:\n{result.get('commentary', '')}")
        break
    if data["type"] == "error":
        print(f"ERROR: {data['message']}")
        break
