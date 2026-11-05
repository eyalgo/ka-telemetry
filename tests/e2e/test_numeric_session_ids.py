"""`ka-telemetry agents` and `check` finish on a stream whose session ids are of mixed kinds.

A `session.id` held as a number or a boolean beside one held as text used to stop both reports with
a `TypeError`, because the session ids were sorted together. The reports now order the two kinds
without changing a value: text first, then numbers by their own value. This file is self-contained:
it writes its own streams to temporary directories, each with its own temporary home, and runs the
real `python -B -m ka_telemetry` entry point over them, reading nothing of the machine it runs on.
"""

from __future__ import annotations

import json
import math
import random
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

from ka_telemetry import stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
COMMANDS = ("agents", "check")
DIRECTORY_NAME = "<dir>"


def _envelope(value) -> dict:
    """An OTLP attribute value that holds `value` as the kind it is."""
    if isinstance(value, dict):
        return value
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": value}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": value}


def _attributes(mapping: dict) -> list[dict]:
    return [{"key": key, "value": _envelope(value)} for key, value in mapping.items()]


def request(session, *, cost: float = 0.25, model: str = "m", **extra) -> dict:
    return {
        "event.name": "api_request",
        "session.id": session,
        "model": model,
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": cost,
        "duration_ms": 100,
        **extra,
    }


def completed(session, agent_type: str = "general") -> dict:
    record = {
        "event.name": "subagent_completed",
        "agent_type": agent_type,
        "duration_ms": 1000,
        "total_tool_uses": 3,
    }
    if session is not None:
        record["session.id"] = session
    return record


def log_line(*records: dict) -> str:
    """One `logs.jsonl` line: one export holding `records`."""
    scope = {"logRecords": [{"attributes": _attributes(record)} for record in records]}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def metric_line(*points: tuple, name: str = "claude_code.cost.usage") -> str:
    """One `metrics.jsonl` line; each point is `(session, value)`."""
    data_points = [
        {"attributes": _attributes({"session.id": session}), "asDouble": value}
        for session, value in points
    ]
    metric = {"name": name, "sum": {"dataPoints": data_points}}
    return json.dumps({"body": {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}})


def stream_of(root: Path, name: str, logs: list[str], metrics: list[str] | None = None) -> Path:
    """A home under `root` holding the stream, and the directory the stream is in."""
    directory = root / name / ".ka-telemetry"
    directory.mkdir(parents=True)
    (directory / "logs.jsonl").write_text("".join(f"{line}\n" for line in logs))
    if metrics is not None:
        (directory / "metrics.jsonl").write_text("".join(f"{line}\n" for line in metrics))
    return directory


def run(directory: Path, command: str, *arguments: str, json_output: bool = False):
    """The real entry point over the stream in `directory`, under a home of its own."""
    home = directory.parent
    return base_command_result(subprocess.run(
        [
            sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", str(directory),
            *arguments, *(["--json"] if json_output else []),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PYTHONPATH": str(PRODUCT_ROOT)},
    ), cwd=home)


def finished(done: subprocess.CompletedProcess) -> str:
    """The standard output of a command that exited 0 with nothing on standard error."""
    assert done.returncode == 0, done
    assert done.stderr == ""
    assert "Traceback" not in done.stdout
    return done.stdout


def shown(done: subprocess.CompletedProcess, directory: Path) -> tuple[int, str, str]:
    """Exit status and both streams, the directory the report names written as `<dir>`."""
    return (
        done.returncode,
        done.stdout.replace(str(directory), DIRECTORY_NAME),
        done.stderr.replace(str(directory), DIRECTORY_NAME),
    )


# ── CP-883: what a report printed before it prints still ─────────────────────────────────────────

TEXT_ONLY_LOGS = [
    # A and B cost the same, so their agent rows tie and keep the order they were first read in.
    log_line(
        request("A"),
        request("B"),
        request("B", cost=0.125),
        completed("A"),
        completed("B", "explore"),
        completed("B"),
    ),
    log_line(request("A", cost=0.125), completed("A", "explore")),
]
TEXT_ONLY_METRICS = [metric_line(("A", 0.375), ("B", 0.375))]
NUMERIC_ONLY_LOGS = [
    log_line(request(10), request(7), request(1.5), request(True)),
    log_line(request(7, cost=0.5), completed(10), completed(7), completed(1.5), completed(True)),
]
NUMERIC_ONLY_METRICS = [metric_line((7, 0.75), (10, 0.25))]

# What the four forms printed over these streams before this change, committed as they were: each
# form is `[exit status, standard output, standard error]`, the directory written as `<dir>`.
EXPECTED = json.loads((Path(__file__).with_name("numeric_session_ids_expected.json")).read_text())


def _expected(name: str) -> dict[str, tuple[int, str, str]]:
    return {form: tuple(parts) for form, parts in EXPECTED[name].items()}


def _every_form(directory: Path) -> dict[str, tuple[int, str, str]]:
    return {
        f"{command}{' --json' if json_output else ''}": shown(
            run(directory, command, json_output=json_output), directory
        )
        for command in COMMANDS
        for json_output in (False, True)
    }


def test_text_only_streams_print_the_same_text_and_json(tmp_path):
    directory = stream_of(tmp_path, "text", TEXT_ONLY_LOGS, TEXT_ONLY_METRICS)
    assert _every_form(directory) == _expected("text")


def test_numeric_only_streams_print_the_same_text_and_json(tmp_path):
    directory = stream_of(tmp_path, "numeric", NUMERIC_ONLY_LOGS, NUMERIC_ONLY_METRICS)
    forms = _every_form(directory)
    assert forms == _expected("numeric")
    shown_ids = [line.split()[0] for line in forms["agents"][1].splitlines() if "session=" in line]
    assert [name for name in shown_ids if name.startswith("session=")][:4] == [
        "session=7", "session=10", "session=1.5", "session=True",
    ]
    rows = json.loads(forms["agents --json"][1])["rows"]
    assert [row["session_id"] for row in rows] == [7, 10, 1.5, True]
    assert [type(row["session_id"]) for row in rows] == [int, int, float, bool]
    checked = json.loads(forms["check --json"][1])["metrics_check"]
    assert [entry["session_id"] for entry in checked] == [True, 1.5, 7, 10]


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def test_stream_parity_figures_are_untouched(tmp_path):
    figures = PRODUCT_ROOT / "tests" / "stream_parity"
    before = _snapshot(figures)
    assert before, "the stored figures are missing"
    done = base_command_result(subprocess.run(
        [
            sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "tests/test_stream_parity.py", "tests/e2e/test_stream_parity.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=PRODUCT_ROOT,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
    ), cwd=PRODUCT_ROOT)
    assert done.returncode == 0, done.stdout[-2000:]
    assert _snapshot(figures) == before


# ── CP-884: a stop for another reason stays a stop ───────────────────────────────────────────────


def _stops_with(root: Path, name: str, logs: list[str], error: str) -> None:
    directory = stream_of(root, name, logs)
    for command in COMMANDS:
        for json_output in (False, True):
            done = run(directory, command, json_output=json_output)
            assert done.returncode == 1, (command, json_output, done)
            assert done.stderr.rstrip().splitlines()[-1].startswith(f"{error}:"), done.stderr


def test_a_cost_too_large_for_a_float_still_stops_both_reports(tmp_path):
    logs = [log_line(request("A"), request(7), request("C", cost=10**400))]
    _stops_with(tmp_path, "overflow", logs, "OverflowError")


def test_a_number_and_text_agent_type_in_one_session_finishes_both_reports(tmp_path):
    logs = [log_line(completed("s", 7), completed("s", "general"))]
    directory = stream_of(tmp_path, "agent-type", logs)
    for command in COMMANDS:
        for json_output in (False, True):
            finished(run(directory, command, json_output=json_output))


# ── CP-885: item 10's two scratches keep their lookup answer ─────────────────────────────────────


def matched(directory: Path, *asked: str) -> tuple[str, ...]:
    """The pointer lookup `runs` and `steps` call, over the real reader of `directory`."""
    return transcript_notes.matched_sessions(asked, stream_usage.build_reader(directory))


ITEM_TEN = {
    "two requests of 1e308": [log_line(request("A"), request("B", cost=1e308),
                                       request("B", cost=1e308))],
    "a text model and a number model": [
        log_line(request("A"), request("B", model="m"), request("B", model=7))
    ],
}


@pytest.mark.parametrize("scratch", sorted(ITEM_TEN))
def test_item_ten_scratches_keep_their_lookup_answer(scratch, tmp_path):
    directory = stream_of(tmp_path, "ten", ITEM_TEN[scratch])
    assert matched(directory, "A", "B") == ("A",)
    assert matched(directory, "B") == ()


# ── CP-871–CP-879: both reports finish, and show each session by its value as held ───────────────

FORMS = {"int": (7, "7"), "double": (1.5, "1.5"), "bool": (True, "True")}
EVERY_FORM = [(command, as_json) for command in COMMANDS for as_json in (False, True)]


def _ids_of(text: str, marker: str) -> list[str]:
    """The session of each report line of one kind, as printed: an agent row names a
    `workflow_run_id`, a subagent line an `agent_type`, a totals line a `log_cost_usd`."""
    return [
        line.split()[0].removeprefix("session=")
        for line in text.splitlines()
        if line.startswith("  session=") and marker in line
    ]


def agent_row_ids(text: str) -> list[str]:
    return _ids_of(text, " workflow_run_id=")


def subagent_ids(text: str) -> list[str]:
    return _ids_of(text, " agent_type=")


def totals_ids(text: str) -> list[str]:
    return _ids_of(text, "  log_cost_usd=")


def reprs(sessions) -> list[str]:
    """The sessions as Python holds them: `'A'` is text, `7` a number, `True` a boolean."""
    return [repr(session) for session in sessions]


def logs_of(sessions, *, cost: float = 0.25) -> list[str]:
    return [log_line(request(session, cost=cost)) for session in sessions]


def every_form_finishes(directory: Path) -> dict[tuple[str, bool], str]:
    return {
        (command, as_json): finished(run(directory, command, json_output=as_json))
        for command, as_json in EVERY_FORM
    }


@pytest.mark.parametrize("number_first", [False, True])
@pytest.mark.parametrize("kind", sorted(FORMS))
def test_all_twelve_commands_finish_on_each_numeric_scratch(kind, number_first, tmp_path):
    held, shown_text = FORMS[kind]
    arrival = [held, "A"] if number_first else ["A", held]
    directory = stream_of(tmp_path, "scratch", logs_of(arrival))
    output = every_form_finishes(directory)

    agents_text = output[("agents", False)]
    assert "  session=A workflow_run_id=None" in agents_text
    assert sorted(agent_row_ids(agents_text)) == sorted(["A", shown_text])
    assert all("cost_usd=0.250000" in line for line in agents_text.splitlines()
               if line.startswith("  session=") and " workflow_run_id=" in line)
    assert "Total cost_usd: 0.500000" in agents_text
    for text in (agents_text, output[("check", False)]):
        assert totals_ids(text) == ["A", shown_text]
        assert "  session=A  log_cost_usd=0.250000" in text
        assert f"  session={shown_text}  log_cost_usd=0.250000" in text

    agents_json = json.loads(output[("agents", True)])
    assert agents_json["total_cost_usd"] == 0.5
    assert reprs(row["session_id"] for row in agents_json["rows"]) == reprs(arrival)
    assert [row["cost_usd"] for row in agents_json["rows"]] == [0.25, 0.25]
    for payload in (agents_json, json.loads(output[("check", True)])):
        assert reprs(entry["session_id"] for entry in payload["metrics_check"]) == reprs(
            ["A", held]
        )
        assert [entry["log_cost_usd"] for entry in payload["metrics_check"]] == [0.25, 0.25]


OTHER_NUMBERS = {
    "zero": (0, 0),
    "false": (False, False),
    "negative integer": (-3, -3),
    "negative fraction": (-2.5, -2.5),
    "integer written as a string": ({"intValue": "7"}, 7),
    "integer past a float's range": (10**400, 10**400),
    "positive infinity": (float("inf"), float("inf")),
    "negative infinity": (float("-inf"), float("-inf")),
    "not a number": (float("nan"), float("nan")),
}


@pytest.mark.parametrize("number_first", [False, True])
@pytest.mark.parametrize("name", sorted(OTHER_NUMBERS))
def test_other_numeric_forms_finish_beside_text(name, number_first, tmp_path):
    written, held = OTHER_NUMBERS[name]
    arrival = [written, "A"] if number_first else ["A", written]
    directory = stream_of(tmp_path, "scratch", logs_of(arrival))
    output = every_form_finishes(directory)

    def sessions_of(payload: dict, member: str) -> list:
        return [entry["session_id"] for entry in payload[member]]

    for payload, member in (
        (json.loads(output[("agents", True)]), "rows"),
        (json.loads(output[("agents", True)]), "metrics_check"),
        (json.loads(output[("check", True)]), "metrics_check"),
    ):
        found = sessions_of(payload, member)
        assert len(found) == 2 and "A" in found
        number = next(session for session in found if session != "A")
        assert type(number) is type(held)
        if isinstance(held, float) and math.isnan(held):
            assert math.isnan(number)
        else:
            assert number == held
    for text in (output[("agents", False)], output[("check", False)]):
        assert sorted(totals_ids(text)) == sorted(["A", str(held)])


def _completed_logs(sessions, *, with_requests: bool) -> list[str]:
    records = [completed(session) for session in sessions]
    if with_requests:
        records += [request(session) for session in sessions]
    return [log_line(*records)]


@pytest.mark.parametrize("with_requests", [False, True])
@pytest.mark.parametrize("arrival", [[10, "B", 0, "A", 1.5], [1.5, "A", 0, "B", 10]])
def test_completed_agents_of_mixed_sessions_finish_in_the_stated_order(
    arrival, with_requests, tmp_path
):
    logs = _completed_logs(arrival, with_requests=with_requests)
    directory = stream_of(tmp_path, "scratch", logs)
    output = every_form_finishes(directory)
    assert subagent_ids(output[("agents", False)]) == ["0", "A", "B", "1.5", "10"]
    rows = json.loads(output[("agents", True)])["subagent_rows"]
    assert reprs(row["session_id"] for row in rows) == ["0", "'A'", "'B'", "1.5", "10"]


def test_a_number_beside_a_record_with_no_session_finishes(tmp_path):
    logs = [log_line(completed(7), completed(None))]
    output = every_form_finishes(stream_of(tmp_path, "scratch", logs))
    text = output[("agents", False)]
    assert [line.split()[:2] for line in text.splitlines() if " agent_type=" in line] == [
        ["session=None", "agent_type=general"], ["session=7", "agent_type=general"],
    ]
    rows = json.loads(output[("agents", True)])["subagent_rows"]
    assert reprs(row["session_id"] for row in rows) == ["None", "7"]


def test_empty_id_treatment_and_agent_type_order_are_kept_at_the_command(tmp_path):
    records = [
        completed(None, "b"), completed("", "a"), completed(0, "a"), completed(False, "b"),
        completed("A", "a"), completed(-1, "a"),
    ]
    output = every_form_finishes(stream_of(tmp_path, "scratch", [log_line(*records)]))
    rows = json.loads(output[("agents", True)])["subagent_rows"]
    assert reprs((row["session_id"], row["agent_type"]) for row in rows) == [
        "('', 'a')", "(0, 'a')", "(None, 'b')", "(False, 'b')", "('A', 'a')", "(-1, 'a')",
    ]


def _mixed_scratch(root: Path, kind: str) -> tuple[Path, object, str]:
    held, shown_text = FORMS[kind]
    records = [request("A", arm="x"), request(held, arm="y")]
    return stream_of(root, kind, [log_line(*records)]), held, shown_text


@pytest.mark.parametrize("kind", sorted(FORMS))
def test_where_and_compare_finish_on_a_mixed_stream(kind, tmp_path):
    directory, held, shown_text = _mixed_scratch(tmp_path, kind)
    filters = [(f"session.id={shown_text}", [shown_text], [held]), ("session.id=A", ["A"], ["A"])]
    if kind == "bool":
        filters += [("session.id=true", [], []), ("session.id=True", ["True"], [True])]
    for where, row_ids, json_ids in filters:
        text = finished(run(directory, "agents", "--where", where))
        assert agent_row_ids(text) == row_ids
        assert totals_ids(text) == row_ids
        payload = json.loads(finished(run(directory, "agents", "--where", where, json_output=True)))
        assert reprs(row["session_id"] for row in payload["rows"]) == reprs(json_ids)
        assert reprs(entry["session_id"] for entry in payload["metrics_check"]) == reprs(json_ids)
    for comparison in (("session.id", "A", shown_text), ("arm", "x", "y")):
        for as_json in (False, True):
            finished(run(directory, "agents", "--compare", *comparison, json_output=as_json))


@pytest.mark.parametrize("kind", sorted(FORMS))
def test_the_totals_check_still_reads_the_whole_stream_under_a_filter(kind, tmp_path):
    held, shown_text = FORMS[kind]
    records = [request("A", arm="x"), request("A", arm="y"), request(held, arm="y")]
    directory = stream_of(tmp_path, "scratch", [log_line(*records)])
    text = finished(run(directory, "agents", "--where", "arm=x"))
    assert agent_row_ids(text) == ["A"]
    # The filter keeps one of A's two requests; the totals check still counts both.
    assert "  session=A  log_cost_usd=0.500000" in text


@pytest.mark.parametrize("metric_session, joined", [("7", None), (7, 0.25)])
def test_a_text_metric_does_not_join_a_number_and_a_numeric_metric_does(
    metric_session, joined, tmp_path
):
    logs = logs_of(["A", 7])
    directory = stream_of(tmp_path, "scratch", logs, [metric_line((metric_session, 0.25))])
    output = every_form_finishes(directory)
    line = next(
        line for line in output[("check", False)].splitlines() if line.startswith("  session=7 ")
    )
    if joined is None:
        assert "no metric export" in line
    else:
        assert "metric_cost_usd=0.250000" in line
    for payload in (json.loads(output[("agents", True)]), json.loads(output[("check", True)])):
        entry = next(e for e in payload["metrics_check"] if e["session_id"] == 7)
        assert entry["metric_cost_usd"] == joined


def test_text_seven_and_number_seven_stay_two_sessions(tmp_path):
    directory = stream_of(tmp_path, "scratch", logs_of(["7", 7, "7"]))
    output = every_form_finishes(directory)
    assert agent_row_ids(output[("agents", False)]) == ["7", "7"]
    rows = json.loads(output[("agents", True)])["rows"]
    assert sorted(reprs(row["session_id"] for row in rows)) == ["'7'", "7"]
    assert {repr(row["session_id"]): row["request_count"] for row in rows} == {"'7'": 2, "7": 1}
    assert reprs(entry["session_id"] for entry in
                 json.loads(output[("check", True)])["metrics_check"]) == ["'7'", "7"]


@pytest.mark.parametrize("read_in_order", [(1, 1.0, True), (1.0, True, 1), (True, 1, 1.0)])
def test_one_one_point_zero_and_true_stay_one_session(read_in_order, tmp_path):
    directory = stream_of(tmp_path, "scratch", logs_of(["A", *read_in_order]))
    output = every_form_finishes(directory)
    first = read_in_order[0]
    row = next(line for line in output[("agents", False)].splitlines()
               if line.startswith(f"  session={first} "))
    assert "requests=3" in row and "cost_usd=0.750000" in row
    assert sorted(agent_row_ids(output[("agents", False)])) == sorted(["A", str(first)])
    rows = json.loads(output[("agents", True)])["rows"]
    assert reprs(row["session_id"] for row in rows if row["session_id"] != "A") == [repr(first)]


@pytest.mark.parametrize("kind", sorted(FORMS))
def test_a_mixed_stream_adds_no_line(kind, tmp_path):
    held, shown_text = FORMS[kind]
    mixed = stream_of(tmp_path, "mixed", logs_of(["A", held]))
    text_held = stream_of(tmp_path, "text", logs_of(["A", shown_text]))
    for command in COMMANDS:
        beside = finished(run(mixed, command)).replace(str(mixed), DIRECTORY_NAME)
        alone = finished(run(text_held, command)).replace(str(text_held), DIRECTORY_NAME)
        assert sorted(beside.splitlines()) == sorted(alone.splitlines())
        mixed_json = json.loads(finished(run(mixed, command, json_output=True)))
        alone_json = json.loads(finished(run(text_held, command, json_output=True)))
        assert list(mixed_json) == list(alone_json)
        for member in mixed_json:
            if isinstance(mixed_json[member], list) and mixed_json[member]:
                assert [list(entry) for entry in mixed_json[member]] == [
                    list(entry) for entry in alone_json[member]
                ]


ARRIVALS = [list(random.Random(seed).sample([10, "B", True, "A", 1.5], 5)) for seed in range(4)]


@pytest.mark.parametrize("arrival", ARRIVALS, ids=lambda arrival: "-".join(map(str, arrival)))
def test_totals_lines_come_in_the_stated_order(arrival, tmp_path):
    expected = ["A", "B", "True", "1.5", "10"]
    ties = stream_of(tmp_path, "ties", logs_of(arrival))
    ranked_costs = {10: 0.5, "B": 0.25, True: 0.125, "A": 0.75, 1.5: 0.0625}
    ranked = stream_of(
        tmp_path, "ranked", [log_line(request(s, cost=ranked_costs[s])) for s in arrival]
    )
    for directory in (ties, ranked):
        output = every_form_finishes(directory)
        for key in (("agents", False), ("check", False)):
            assert totals_ids(output[key]) == expected
        for key in (("agents", True), ("check", True)):
            found = json.loads(output[key])["metrics_check"]
            assert reprs(entry["session_id"] for entry in found) == reprs(
                ["A", "B", True, 1.5, 10]
            )
    # Agent rows keep their order: ties in the order first read, otherwise cost highest first.
    rows = json.loads(finished(run(ties, "agents", json_output=True)))["rows"]
    assert reprs(row["session_id"] for row in rows) == reprs(arrival)
    rows = json.loads(finished(run(ranked, "agents", json_output=True)))["rows"]
    assert reprs(row["session_id"] for row in rows) == reprs(["A", 10, "B", True, 1.5])


# Every number comes after all the text and by its own value, with no empty-id treatment at the
# totals check, so zero and false stand among the numbers there (CP-878).
TOTALS_ORDERS = {
    "zero and negatives": (["B", 0, -3, "A", -2.5], ["'A'", "'B'", "-3", "-2.5", "0"]),
    "false among fractions": ([0.5, False, "A", -1], ["'A'", "-1", "False", "0.5"]),
    "past a float's range": (
        [10**400, "A", float("inf"), 1e308, float("-inf"), -(10**400)],
        ["'A'", "-inf", repr(-(10**400)), "1e+308", repr(10**400), "inf"],
    ),
}


@pytest.mark.parametrize("name", sorted(TOTALS_ORDERS))
def test_totals_lines_put_every_number_after_the_text_by_its_value(name, tmp_path):
    arrival, expected = TOTALS_ORDERS[name]
    output = every_form_finishes(stream_of(tmp_path, "scratch", logs_of(arrival)))
    for command in COMMANDS:
        checked = json.loads(output[(command, True)])["metrics_check"]
        assert reprs(entry["session_id"] for entry in checked) == expected
        assert totals_ids(output[(command, False)]) == [
            str(entry["session_id"]) for entry in checked
        ]


# A boolean takes its value among the subagent lines, and only zero and false order as the empty id
# does (CP-879).
SUBAGENT_ORDERS = {
    "true among fractions": ([True, "A", 0.5, 2, "B"], ["'A'", "'B'", "0.5", "True", "2"]),
    "false, negatives and huge": (
        [10**400, False, -1, "A"], ["False", "'A'", "-1", repr(10**400)],
    ),
}


@pytest.mark.parametrize("name", sorted(SUBAGENT_ORDERS))
def test_subagent_lines_put_every_other_number_after_the_text_by_its_value(name, tmp_path):
    arrival, expected = SUBAGENT_ORDERS[name]
    directory = stream_of(tmp_path, "scratch", _completed_logs(arrival, with_requests=False))
    output = every_form_finishes(directory)
    rows = json.loads(output[("agents", True)])["subagent_rows"]
    assert reprs(row["session_id"] for row in rows) == expected
    assert subagent_ids(output[("agents", False)]) == [str(row["session_id"]) for row in rows]


def test_a_mixed_stream_adds_no_unreadable_count_or_coverage_member(tmp_path):
    held = stream_of(tmp_path, "mixed", logs_of(["A", 7]))
    text = stream_of(tmp_path, "text", logs_of(["A", "7"]))
    for command in COMMANDS:
        assert set(json.loads(finished(run(held, command, json_output=True)))) == set(
            json.loads(finished(run(text, command, json_output=True)))
        )


# ── CP-880–CP-882: the lookup answers as `agents` shows ──────────────────────────────────────────

LOOKUP_ASKS = {
    "int": [(("A",), ("A",)), (("A", "7"), ("A", "7"))],
    "double": [(("A",), ("A",)), (("A", "1.5"), ("A", "1.5"))],
    "bool": [
        (("A",), ("A",)), (("A", "true"), ("A",)), (("A", "True"), ("A", "True")),
    ],
}


def shown_by_agents(directory: Path, asked: tuple[str, ...]) -> tuple[str, ...]:
    """The asked ids, in the order first asked and each once, whose cost the real
    `agents --where session.id=<id>` shows a row for."""
    shown = []
    for session in dict.fromkeys(asked):
        text = finished(run(directory, "agents", "--where", f"session.id={session}"))
        if session in agent_row_ids(text):
            shown.append(session)
    return tuple(shown)


@pytest.mark.parametrize("number_first", [False, True])
@pytest.mark.parametrize("kind", sorted(FORMS))
def test_the_lookup_answers_as_agents_shows(kind, number_first, tmp_path):
    held, _ = FORMS[kind]
    arrival = [held, "A"] if number_first else ["A", held]
    directory = stream_of(tmp_path, "scratch", logs_of(arrival))
    for asked, literal in LOOKUP_ASKS[kind]:
        assert matched(directory, *asked) == literal
        assert matched(directory, *asked) == shown_by_agents(directory, asked)


@pytest.mark.parametrize("scratch", sorted(ITEM_TEN))
@pytest.mark.parametrize("number_first", [False, True])
def test_a_left_out_session_beside_a_numeric_one_takes_only_its_own_pointer(
    scratch, number_first, tmp_path
):
    clean = [log_line(request(7))]
    logs = [*clean, *ITEM_TEN[scratch]] if number_first else [*ITEM_TEN[scratch], *clean]
    directory = stream_of(tmp_path, "scratch", logs)
    assert matched(directory, "A", "B", "7") == ("A", "7")
    assert matched(directory, "A", "B", "7") == shown_by_agents(directory, ("A", "B", "7"))
    assert matched(directory, "A", "B") == ("A",)


def _generated_stream(generator: random.Random) -> tuple[list[str], list[str]]:
    """A finite-cost stream of sessions of every kind, some left out in each of the two ways, some
    with structured keys or models read past, and the ids to ask about."""
    pool = ["A", "C", "D", 7, 1.5, True, 0, "7"]
    sessions = generator.sample(pool, generator.randint(3, 6))
    records = []
    for session in sessions:
        kind = generator.choice(["clean", "clean", "overflowing", "mixed models", "no request"])
        if kind == "clean":
            records += [request(session, cost=generator.choice([0.25, 1.0]))
                        for _ in range(generator.randint(1, 2))]
        elif kind == "overflowing":
            records += [request(session, cost=1e308), request(session, cost=1e308)]
        elif kind == "mixed models":
            records += [request(session, model="m"), request(session, model=7)]
        else:
            records.append(completed(session))
        if generator.random() < 0.3:
            records.append(request(session, model={"stringValue": ["structured"]}))
    generator.shuffle(records)
    logs = [log_line(record) for record in records]
    ids = sessions + ["true", "absent"]
    asked = [str(generator.choice(ids)) for _ in range(generator.randint(1, 5))]
    return logs, asked


def test_the_lookup_follows_agents_on_generated_streams(tmp_path):
    generator = random.Random(11)
    for number in range(30):
        logs, asked = _generated_stream(generator)
        directory = stream_of(tmp_path, f"generated-{number}", logs)
        assert matched(directory, *asked) == shown_by_agents(directory, tuple(asked)), (
            number, asked
        )


def _colliding_stream(generator: random.Random) -> tuple[list[str], list[str]]:
    """A finite-cost stream whose sessions share a spelling or are equal in Python, each kept or
    left out on its own, with structured models and row keys read past, and the ids to ask about."""
    pool = ["A", "7", 7, 7.0, "1", 1, 1.0, True, "True", "0", 0, False, "False"]
    sessions = generator.sample(pool, generator.randint(3, 6))
    structured = {"arrayValue": {"values": [{"stringValue": "x"}]}}
    records = []
    for session in sessions:
        kind = generator.choice(["clean", "clean", "overflowing", "mixed models", "no request"])
        if kind == "clean":
            records += [request(session, cost=generator.choice([0.25, 1.0]))]
        elif kind == "overflowing":
            records += [request(session, cost=1e308), request(session, cost=1e308)]
        elif kind == "mixed models":
            records += [request(session, model="m"), request(session, model=7)]
        else:
            records.append(completed(session))
        if generator.random() < 0.2:
            records.append(request(session, model=structured))
        if generator.random() < 0.2:
            records.append(request(session, **{"workflow.run_id": structured}))
    generator.shuffle(records)
    ids = [str(session) for session in sessions] + ["true", "absent"]
    asked = [generator.choice(ids) for _ in range(generator.randint(1, 5))]
    return [log_line(record) for record in records], asked


def test_the_lookup_follows_agents_where_sessions_share_a_spelling(tmp_path):
    generator = random.Random(29)
    for number in range(40):
        logs, asked = _colliding_stream(generator)
        directory = stream_of(tmp_path, f"generated-{number}", logs)
        assert matched(directory, *asked) == shown_by_agents(directory, tuple(asked)), (
            number, asked
        )
