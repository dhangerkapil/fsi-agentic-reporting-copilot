import argparse
import json
from datetime import datetime, timezone


def parse_args():
    parser = argparse.ArgumentParser(description="Generate Highcharts JSON configuration from runtime dataset.")
    parser.add_argument("--input-data", required=True, help="Path to input runtime JSON data file")
    parser.add_argument("--output", required=True, help="Path to output Highcharts JSON configuration file")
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
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == "":
            fail("Empty string is not valid for numeric field: " + field_name)
        try:
            number = float(stripped)
            if number.is_integer():
                return int(number)
            return number
        except ValueError as exc:
            fail("Unable to parse numeric field " + field_name + ": " + str(value) + ". " + str(exc))
    fail("Unsupported value type for numeric field " + field_name + ": " + type(value).__name__)


def get_plan_name(plan):
    if not isinstance(plan, dict):
        fail("Each root item must be an object representing a plan")
    if "planName" not in plan:
        fail("Plan is missing required plan name field: planName")
    return plan.get("planName")


def find_variable(plan, metric_id, variable_name):
    variables = plan.get("vars")
    if not isinstance(variables, list):
        fail("Plan " + str(get_plan_name(plan)) + " is missing variables collection field: vars")

    metric_matches = []
    for variable in variables:
        if isinstance(variable, dict) and str(variable.get("metric_id")) == str(metric_id):
            metric_matches.append(variable)
    if metric_matches:
        return metric_matches[0]

    name_matches = []
    for variable in variables:
        if isinstance(variable, dict) and variable.get("variable_name") == variable_name:
            name_matches.append(variable)
    if name_matches:
        return name_matches[0]

    return None


def build_chart_config(data):
    if not isinstance(data, list):
        fail("Runtime dataset root must be an array")

    target_plan_name = "TestPlan"
    target_plan = None
    for plan in data:
        if get_plan_name(plan) == target_plan_name:
            target_plan = plan
            break

    if target_plan is None:
        fail("Required plan not found: " + target_plan_name)

    variable = find_variable(target_plan, "1", "cash_return")
    if variable is None:
        fail("Required variable not found for plan " + target_plan_name +
             ": metric_id=1 or variable_name=cash_return")

    values = variable.get("values")
    if not isinstance(values, list):
        fail("Cash Return variable must contain a time-series collection field: values")

    start_date = datetime.strptime("2026-01-01", "%Y-%m-%d")
    end_date = datetime.strptime("2026-01-07", "%Y-%m-%d")

    points = []
    for item in values:
        if not isinstance(item, dict):
            continue
        if "index" not in item or "value" not in item:
            continue
        index_dt = parse_date(item.get("index"), "%Y-%m-%d", "index")
        if index_dt < start_date or index_dt > end_date:
            continue
        y_value = parse_number(item.get("value"), "value")
        points.append([to_epoch_millis(index_dt), y_value])

    points.sort(key=lambda point: point[0])

    if not points:
        fail("No Cash Return data points found for plan TestPlan between 2026-01-01 and 2026-01-07 inclusive")

    palette = ["#FFB92A", "#B68600", "#F8E19A", "#F19D00"]

    chart_config = {
        "chart": {
            "type": "line"
        },
        "title": {
           "text": "Cash Return for TestPlan (Jan 1-7, 2026)"
        },
        "xAxis": {
            "type": "datetime",
            "title": {
                "text": "Date"
            }
        },
        "yAxis": {
            "title": {
                "text": "Cash Return"
            },
            "labels": {
                "format": "${value}"
            }
        },
        "tooltip": {
            "shared": True,
            "xDateFormat": "%b %e, %Y",
            "valuePrefix": "$",
            "valueDecimals": 2
        },
        "legend": {
            "enabled": False
        },
        "colors": palette,
        "series": [
            {
                "name": "Cash Return",
                "data": points,
                "color": palette[0]
            }
        ],
        "credits": {
            "enabled": False
        }
    }

    return chart_config


def main():
    args = parse_args()
    with open(args.input_data, "r", encoding="utf-8") as input_file:
        data = json.load(input_file)

    chart_config = build_chart_config(data)

    with open(args.output, "w", encoding="utf-8") as output_file:
        json.dump(chart_config, output_file, ensure_ascii=False, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()