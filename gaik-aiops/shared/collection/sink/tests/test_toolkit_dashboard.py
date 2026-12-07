"""The Toolkit modules dashboard's count expressions are the ones promtool tests.

Grafana's dashboard JSON cannot be run by promtool, so its count expressions are also kept as rules
(deploy/compose/prometheus/tests/toolkit-dashboard-counts.rules.yml) that a rule test runs on made-up
series, through a collector restart among others. This test fails when the two drift apart.
"""

import json
from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[4] / "deploy" / "compose"
DASHBOARD = COMPOSE / "grafana" / "dashboards" / "monitoring" / "toolkit-modules.json"
RULES = COMPOSE / "prometheus" / "tests" / "toolkit-dashboard-counts.rules.yml"


def _panel_expressions() -> dict[str, list[str]]:
    panels = json.loads(DASHBOARD.read_text())["panels"]
    return {panel["title"]: [target["expr"] for target in panel["targets"]] for panel in panels}


def _over_six_hours(expression: str) -> str:
    return expression.replace("$__range", "6h").replace('=~"$environment"', '=~".*"')


def _rules() -> dict[str, str]:
    groups = yaml.safe_load(RULES.read_text())["groups"]
    return {rule["record"]: rule["expr"] for group in groups for rule in group["rules"]}


def test_the_tested_count_expressions_are_the_dashboards():
    panels, rules = _panel_expressions(), _rules()
    assert rules == {
        "dashboard:toolkit_runs:6h": _over_six_hours(panels["Runs by module"][0]),
        "dashboard:toolkit_failed_runs:6h": _over_six_hours(panels["Failed runs by module"][0]),
        "dashboard:toolkit_calls_outside_a_module:6h": _over_six_hours(panels["Model calls by module"][1]),
    }


def test_every_count_panel_counts_the_same_way():
    # The hourly panels and the model calls use the tested expression with another window or span kind.
    panels = _panel_expressions()
    runs = panels["Runs by module"][0]
    assert panels["Runs per hour by module"] == [runs.replace("$__range", "1h")]
    calls = panels["Model calls by module"]
    assert calls[0] == runs.replace("SPAN_KIND_INTERNAL", "SPAN_KIND_CLIENT")
    assert panels["Model calls per hour by module"] == [call.replace("$__range", "1h") for call in calls]


def test_no_panel_subtracts_an_earlier_count_from_a_later_one():
    # A counter begins again from 0 when the collector restarts: "now minus then" is then below zero.
    for title, expressions in _panel_expressions().items():
        for expression in expressions:
            assert " - " not in expression, title
