"""Golden reference: chart-generation script for the TransformerAgent.

This mirrors the supplied reference ``docs/generated_chart_script.py`` and encodes
the business rules, adapted to the runtime's CLI contract:

  python chart_script_reference.py --input-data ./input --output ./output/result.json \
      [--plan TestPlan] [--metric cash_return] [--start 2026-01-01] [--end 2026-01-07]

What it does (business rules):
  * reads EVERY *.json file in the --input-data FOLDER and merges their top-level
    arrays (data may be spread across files);
  * combines same-``planName`` records across files before filtering;
  * selects the variable by ``metric_id`` first, then ``variable_name``;
  * labels the series/title using ``display_name`` when present (else a
    title-cased ``variable_name``);
  * filters the ``values`` time-series to an INCLUSIVE [start, end] date range;
  * converts each ``index`` date to epoch milliseconds (naive => UTC);
  * builds ``[epoch_ms, value]`` points sorted ascending;
  * emits a Highcharts line-chart configuration with the gold palette;
  * FAILS LOUDLY (non-zero exit) if the plan/variable/values are missing or no
    points fall in range — never writes an empty chart.

The TransformerAgent generates code equivalent to this, parameterised to the
plan / metric / date range requested by the user. Stdlib-only, storage-agnostic.
"""

import argparse
import glob
import json
import math
import os
from datetime import datetime, timezone

# Reporting defaults (the reference plan/metric/range from the supplied script)
DEFAULT_PLAN = "TestPlan"
DEFAULT_METRIC = "cash_return"
DEFAULT_START = "2026-01-01"
DEFAULT_END = "2026-01-07"
PALETTE = ["#FFB92A", "#B68600", "#F8E19A", "#F19D00"]
DATE_FORMAT = "%Y-%m-%d"


def parse_args():
    parser = argparse.ArgumentParser(description="Generate Highcharts JSON configuration from a plan dataset.")
    parser.add_argument("--input-data", required=True, help="Path to input folder containing runtime JSON data file(s)")
    parser.add_argument("--output", required=True, help="Path to output Highcharts JSON configuration file")
    parser.add_argument("--plan", default=DEFAULT_PLAN, help="planName to chart")
    parser.add_argument("--metric", default=DEFAULT_METRIC, help="metric_id or variable_name to chart")
    parser.add_argument("--start", default=DEFAULT_START, help="inclusive start date YYYY-MM-DD")
    parser.add_argument("--end", default=DEFAULT_END, help="inclusive end date YYYY-MM-DD")
    return parser.parse_args()


def fail(message):
    raise ValueError(message)


def parse_date(value, parse_format, field_name):
    if value is None:
        fail("Missing required date field: " + field_name)
    if isinstance(value, str):
        try:
            if parse_format:
                return datetime.strptime(value, parse_format)
            return datetime.fromisoformat(value)
        except ValueError as exc:
            fail("Unable to parse date for field " + field_name + ": " + str(value) +
                 " using format " + str(parse_format) + ". " + str(exc))
    fail("Date field " + field_name + " must be a string")


def to_epoch_millis(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def parse_number(value, field_name):
    if value is None:
        fail("Missing required numeric field: " + field_name)
    if isinstance(value, bool):
        fail("Boolean value is not valid for numeric field: " + field_name)
    if isinstance(value, int) or isinstance(value, float):
        if not math.isfinite(value):
            fail("Non-finite value is not valid for numeric field: " + field_name)
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == "":
            fail("Empty string is not valid for numeric field: " + field_name)
        try:
            number = float(stripped)
            if not math.isfinite(number):
                fail("Non-finite value is not valid for numeric field: " + field_name)
            return int(number) if number.is_integer() else number
        except ValueError as exc:
            fail("Unable to parse numeric field " + field_name + ": " + str(value) + ". " + str(exc))
    fail("Unsupported value type for numeric field " + field_name + ": " + type(value).__name__)


def get_plan_name(plan):
    if not isinstance(plan, dict):
        fail("Each root item must be an object representing a plan")
    if "planName" not in plan:
        fail("Plan is missing required plan name field: planName")
    return plan.get("planName")


def find_variable(plan, metric):
    variables = plan.get("vars")
    if not isinstance(variables, list):
        fail("Plan " + str(get_plan_name(plan)) + " is missing variables collection field: vars")
    for variable in variables:
        if isinstance(variable, dict) and str(variable.get("metric_id")) == str(metric):
            return variable
    for variable in variables:
        if isinstance(variable, dict) and variable.get("variable_name") == metric:
            return variable
    return None


def collect_variable_values(data, plan_name, metric):
    found_plan = False
    found_variable = False
    label = None
    values = []
    for plan in data:
        if get_plan_name(plan) != plan_name:
            continue
        found_plan = True
        variable = find_variable(plan, metric)
        if variable is None:
            continue
        found_variable = True
        if label is None:
            label = variable.get("display_name") or metric_label(variable.get("variable_name") or metric)
        variable_values = variable.get("values")
        if not isinstance(variable_values, list):
            fail("Variable must contain a time-series collection field: values")
        values.extend(variable_values)
    if not found_plan:
        fail("Required plan not found: " + plan_name)
    if not found_variable:
        fail("Required variable not found for plan " + plan_name + ": metric_id/variable_name=" + str(metric))
    return label or metric_label(metric), values


def load_dataset(input_dir):
    """Read every *.json file in input_dir and merge their top-level arrays."""
    paths = sorted(glob.glob(os.path.join(input_dir, "*.json")))
    if not paths:
        fail("No input JSON files found in folder: " + str(input_dir))
    combined = []
    for path in paths:
        with open(path, "r", encoding="utf-8") as input_file:
            doc = json.load(input_file)
        if isinstance(doc, list):
            combined.extend(doc)
        else:
            combined.append(doc)
    return combined


def metric_label(metric):
    return str(metric).replace("_", " ").title()


def human_date_range(start_date, end_date):
    start_month = start_date.strftime("%b")
    end_month = end_date.strftime("%b")
    if start_date.year == end_date.year and start_date.month == end_date.month:
        if start_date.day == end_date.day:
            return "%s %d, %d" % (start_month, start_date.day, start_date.year)
        return "%s %d-%d, %d" % (start_month, start_date.day, end_date.day, start_date.year)
    if start_date.year == end_date.year:
        return "%s %d-%s %d, %d" % (start_month, start_date.day, end_month, end_date.day, start_date.year)
    return "%s %d, %d-%s %d, %d" % (
        start_month,
        start_date.day,
        start_date.year,
        end_month,
        end_date.day,
        end_date.year,
    )


def build_chart_config(data, plan_name, metric, start_str, end_str):
    if not isinstance(data, list):
        fail("Runtime dataset root must be an array")

    start_date = datetime.strptime(start_str, DATE_FORMAT)
    end_date = datetime.strptime(end_str, DATE_FORMAT)
    label, values = collect_variable_values(data, plan_name, metric)

    points = []
    seen = set()
    for item in values:
        if not isinstance(item, dict) or "index" not in item or "value" not in item:
            continue
        index_dt = parse_date(item.get("index"), DATE_FORMAT, "index")
        if index_dt < start_date or index_dt > end_date:
            continue
        y_value = parse_number(item.get("value"), "value")
        key = (to_epoch_millis(index_dt), y_value)
        if key in seen:
            continue
        seen.add(key)
        points.append([key[0], y_value])

    points.sort(key=lambda point: (point[0], repr(point[1])))
    if not points:
        fail("No data points found for plan " + plan_name + " metric " + str(metric) +
             " between " + start_str + " and " + end_str + " inclusive")

    title = "%s for %s (%s)" % (label, plan_name, human_date_range(start_date, end_date))
    return {
        "chart": {"type": "line"},
        "title": {"text": title},
        "xAxis": {"type": "datetime", "title": {"text": "Date"}},
        "yAxis": {"title": {"text": label}, "labels": {"format": "${value}"}},
        "tooltip": {"shared": True, "xDateFormat": "%b %e, %Y", "valuePrefix": "$", "valueDecimals": 2},
        "legend": {"enabled": False},
        "colors": PALETTE,
        "series": [{"name": label, "data": points, "color": PALETTE[0]}],
        "credits": {"enabled": False},
    }


def main():
    args = parse_args()
    data = load_dataset(args.input_data)
    chart_config = build_chart_config(data, args.plan, args.metric, args.start, args.end)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as output_file:
        json.dump(chart_config, output_file, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    print("Wrote Highcharts config with %d point(s) to %s" % (len(chart_config["series"][0]["data"]), args.output))


if __name__ == "__main__":
    main()
