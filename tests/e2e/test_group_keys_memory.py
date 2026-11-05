"""`agents` and `check` keep what they hold about a grouping value they could not use bounded.

The evidence grows with the distinct keys the commands name, not with the records or data points
repeating one structured value: 60,000 repetitions peak no more than 1.5 times 2,000 do. Each
command runs as a child of a small fresh driver, because a child forked from a large process
starts from that process's size on Linux, so measuring under pytest would set a floor that can
hide growth. The fixtures are written before the measured child starts.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
STRUCTURED = {"stringValue": ["s"]}
SMALL = 2_000
LARGE = 60_000
ALLOWED_GROWTH = 1.5

# Runs one command as a child of a small fresh driver and prints its exit status and the child's
# peak resident set.
MEASURE = """
import resource, subprocess, sys
home, checkout, command, *options = sys.argv[1:]
done = subprocess.run(
    [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", ".ka-telemetry", *options],
    capture_output=True, text=True, cwd=home, check=False,
    env={"HOME": home, "PYTHONPATH": checkout},
)
print(done.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
"""


def attributes(mapping: dict) -> list[dict]:
    return [
        {"key": key, "value": value if isinstance(value, dict) else {"stringValue": value}}
        for key, value in mapping.items()
    ]


def log_line(*records: dict) -> str:
    export = {
        "resourceLogs": [
            {
                "resource": {"attributes": []},
                "scopeLogs": [{"logRecords": [{"attributes": attributes(r)} for r in records]}],
            }
        ]
    }
    return json.dumps({"body": export}) + "\n"


def metric_line(session) -> str:
    point = {"attributes": attributes({"session.id": session}), "asDouble": 0.25}
    metric = {"name": "claude_code.cost.usage", "sum": {"dataPoints": [point]}}
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"body": export}) + "\n"


REQUEST = {"event.name": "api_request", "session.id": "A", "model": "m", "cost_usd": 0.25}
COMPLETED = {"event.name": "subagent_completed", "duration_ms": 10, "total_tool_uses": 1}

# What each place writes, once per repetition: the logs line, the metrics line, the options.
PLACES = {
    "label": (log_line(REQUEST | {"team.a": STRUCTURED}), "", ("--prefix", "team")),
    "subagent session.id": (
        log_line(COMPLETED | {"session.id": STRUCTURED, "agent_type": "general"}),
        "",
        (),
    ),
    "subagent agent_type": (
        log_line(COMPLETED | {"session.id": "A", "agent_type": STRUCTURED}),
        "",
        (),
    ),
    "metric session": ("", metric_line(STRUCTURED), ()),
}


def peak_of(tmp_path: Path, place: str, command: str, repetitions: int) -> int:
    logs_line, metrics_line, options = PLACES[place]
    home = tmp_path / f"{place.replace(' ', '-')}-{command}-{repetitions}"
    (home / ".ka-telemetry").mkdir(parents=True)
    logs = log_line(REQUEST) + logs_line * repetitions
    (home / ".ka-telemetry" / "logs.jsonl").write_text(logs)
    if metrics_line:
        (home / ".ka-telemetry" / "metrics.jsonl").write_text(metrics_line * repetitions)
    done = subprocess.run(
        [sys.executable, "-I", "-c", MEASURE, str(home), str(PRODUCT_ROOT), command, *options],
        capture_output=True,
        text=True,
        check=False,
    )
    status, peak = done.stdout.split()
    assert status == "0", done
    return int(peak)


# `check` takes no prefix, so it reads no label; every other place is read by both commands.
CASES = [
    (command, place)
    for command in ("agents", "check")
    for place in PLACES
    if not (command == "check" and place == "label")
]


@pytest.mark.parametrize(("command", "place"), CASES)
def test_peak_memory_does_not_grow_with_repeated_structured_values(tmp_path, command, place):
    small = peak_of(tmp_path, place, command, SMALL)
    large = peak_of(tmp_path, place, command, LARGE)
    assert large <= ALLOWED_GROWTH * small, (command, place, small, large)
