"""`ka-telemetry agents` and `check` finish on a session whose agent types are of mixed kinds.

An `agent_type` held as a number or a boolean beside one held as text, absent or another empty
value, in one session, used to stop both reports with a `TypeError`, because the session's
agent types were sorted together. `agents` now shows every agent type by its value as held and
orders them (empty values, then text, then numbers by value); `check`, which prints no agent
type, names the numeric ones of such sessions in one line and one `--json` member. This file is
self-contained: it writes its own streams to temporary directories, each with its own temporary
home, and runs the real `python -B -m ka_telemetry` entry point over them, reading nothing of the
machine it runs on.
"""

from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_output

from ka_telemetry import stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
COMMANDS = ("agents", "check")
EVERY_FORM = [(command, as_json) for command in COMMANDS for as_json in (False, True)]
BIG = 1e308
LIST = {"stringValue": ["s"]}
OBJECT = {"stringValue": {"n": "s"}}

# The words are change_text.md's, verbatim.
NOTICE = (
    "The totals check could not use the agent_type of some subagent_completed records, held as "
    "numbers or booleans rather than text: {agent_type_pairs}; run `ka-telemetry agents` on the "
    "same directory to see their rows."
)
NOTICE_OPENING = "The totals check could not use the agent_type of "
SUBAGENT_NOTICE_OPENING = "ka-telemetry could not use some subagent_completed records' "
METRIC_NOTICE_OPENING = "ka-telemetry could not use some claude_code.cost.usage data points'"

# Each numeric form: the value held, how `agents` prints it, the JSON value it is.
FORMS = {"int": (7, "7"), "double": (1.5, "1.5"), "bool": (True, "True")}
ALONGSIDE = {"text": "general", "absent": None}
ORDERS = pytest.mark.parametrize("number_first", [False, True], ids=["text-first", "number-first"])


# ── Streams ──────────────────────────────────────────────────────────────────────────────────────


def envelope(value) -> dict:
    """The OTLP value object of a plain Python value; a dict is already one."""
    if isinstance(value, dict):
        return value
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": value}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": value}


def request(session="A", *, cost=0.25, model="m", **more) -> dict:
    """One `api_request` as a mapping of attribute to value; `None` leaves the attribute off."""
    record = {
        "event.name": "api_request",
        "session.id": session,
        "model": model,
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": cost,
        "duration_ms": 100,
        **more,
    }
    return {key: value for key, value in record.items() if value is not None}


def completed(session="A", agent_type="general") -> dict:
    """One `subagent_completed` record; a `None` session or agent type leaves the attribute off."""
    record = {
        "event.name": "subagent_completed",
        "session.id": session,
        "agent_type": agent_type,
        "duration_ms": 1000,
        "total_tool_uses": 3,
    }
    return {key: value for key, value in record.items() if value is not None}


def line(*records: dict) -> str:
    """One `logs.jsonl` line holding `records`."""

    def attributes(mapping: dict) -> list[dict]:
        return [{"key": key, "value": envelope(value)} for key, value in mapping.items()]

    scope = {"logRecords": [{"attributes": attributes(record)} for record in records]}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def metrics_text(*points: tuple) -> str:
    """One `metrics.jsonl` line of cost data points, each `(session, cost)`."""
    data_points = [
        {"attributes": [{"key": "session.id", "value": envelope(session)}], "asDouble": cost}
        for session, cost in points
    ]
    metric = {"name": "claude_code.cost.usage", "sum": {"dataPoints": data_points}}
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"body": export}) + "\n"


def lines_of(entries: list) -> list[str]:
    return [item if isinstance(item, str) else line(*item) for item in entries]


def run(home: Path, command: str, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", str(home / ".ka-telemetry"),
         *argv],
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PYTHONPATH": str(PRODUCT_ROOT)},
    )


class Scratch:
    """Fresh homes under one test's directory, so one test can compare several streams."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0

    def run(self, command, entries, *argv, json_output=False, metrics=None):
        """`command` over a stream of `entries` (record lists, or raw lines)."""
        self.count += 1
        home = self.root / f"home{self.count}"
        (home / ".ka-telemetry").mkdir(parents=True)
        logs = home / ".ka-telemetry" / "logs.jsonl"
        logs.write_text("".join(f"{item}\n" for item in lines_of(entries)))
        if metrics is not None:
            (home / ".ka-telemetry" / "metrics.jsonl").write_text(metrics)
        return run(home, command, *argv, *(["--json"] if json_output else []))

    def agents(self, entries, *argv, json_output=False, **options):
        return self.run("agents", entries, *argv, json_output=json_output, **options)

    def check(self, entries, *argv, json_output=False, **options):
        return self.run("check", entries, *argv, json_output=json_output, **options)

    def pairs(self, entries, **options) -> list[dict]:
        """The numeric completed-agent rows `agents --json` lists, in its order: what `check`
        names, as `session_id` and `agent_type` as held."""
        rows = rows_of(finished(self.agents(entries, json_output=True, **options)))
        return [
            {"session_id": row["session_id"], "agent_type": row["agent_type"]}
            for row in rows
            if isinstance(row["agent_type"], (int, float)) and row["agent_type"]
        ]

    def notice(self, entries, **options) -> str:
        """The line `check` prints for `entries`: each pair as `agents` prints its row."""
        shown = ", ".join(
            f"session={item['session_id']} agent_type={item['agent_type']}"
            for item in self.pairs(entries, **options)
        )
        return NOTICE.format(agent_type_pairs=shown)


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def finished(done: subprocess.CompletedProcess) -> str:
    """The standard output of a command that exited 0 with nothing on standard error."""
    assert done.returncode == 0, done
    assert done.stderr == ""
    assert "Traceback" not in done.stdout
    return done.stdout


def pair(held, other, number_first: bool, session="A") -> list[dict]:
    """The two records of a session, in either file order."""
    records = [completed(session, held), completed(session, other)]
    return records if number_first else records[::-1]


def agent_lines(text: str) -> list[str]:
    """The `subagent_completed` lines `agents` prints, whole."""
    return [item for item in text.splitlines() if " agent_type=" in item and " count=" in item]


def shown_types(text: str) -> list[str]:
    """The agent types of the lines above, as printed."""
    return [item.split(" agent_type=", 1)[1].split(" count=", 1)[0] for item in agent_lines(text)]


def notice_lines(text: str) -> list[str]:
    return [item for item in text.splitlines() if item.startswith(NOTICE_OPENING)]


def rows_of(output: str) -> list:
    return json.loads(output)["subagent_rows"]


def types_of(output: str) -> list:
    return [row["agent_type"] for row in rows_of(output)]


def reprs(values) -> list[str]:
    return [repr(value) for value in values]


# ── Both reports finish ──────────────────────────────────────────────────────────────────────────


@ORDERS
@pytest.mark.parametrize("other", sorted(ALONGSIDE))
@pytest.mark.parametrize("form", sorted(FORMS))
def test_each_numeric_form_beside_text_or_absent_finishes_all_four_commands(
    form, other, number_first, scratch
):
    held, _ = FORMS[form]
    entries = [pair(held, ALONGSIDE[other], number_first)]
    for command, as_json in EVERY_FORM:
        finished(scratch.run(command, entries, json_output=as_json))


@ORDERS
@pytest.mark.parametrize("other", sorted(ALONGSIDE))
@pytest.mark.parametrize("form", sorted(FORMS))
def test_agents_shows_each_numeric_agent_type_by_its_held_value(
    form, other, number_first, scratch
):
    held, printed = FORMS[form]
    entries = [[request("A")], pair(held, ALONGSIDE[other], number_first)]
    text = finished(scratch.agents(entries))
    beside = "general" if other == "text" else "None"
    assert agent_lines(text) == [
        f"  session=A agent_type={beside} count=1 duration_ms=1000 total_tool_uses=3",
        f"  session=A agent_type={printed} count=1 duration_ms=1000 total_tool_uses=3",
    ]
    rows = rows_of(finished(scratch.agents(entries, json_output=True)))
    assert reprs(row["agent_type"] for row in rows) == [
        repr(ALONGSIDE[other]),
        repr(held),
    ]
    assert [row["count"] for row in rows] == [1, 1]
    assert [row["duration_ms"] for row in rows] == [1000, 1000]
    assert [row["total_tool_uses"] for row in rows] == [3, 3]


BOUNDARY = {
    "zero": ([7, 0], ["0", "7"]),
    "false": ([7, False], ["False", "7"]),
    "empty text": ([7, ""], ["''", "7"]),
    "absent": ([7, None], ["None", "7"]),
    "list": ([7, LIST], ["None", "7"]),
    "object": ([7, OBJECT], ["None", "7"]),
    "bytes": ([7, {"bytesValue": "aGk="}], None),
    "text seven": ([7, "7"], ["'7'", "7"]),
    "string-form int": ([{"intValue": "7"}, "general"], ["'general'", "7"]),
    "negative": ([-3, -1.5, "general"], ["'general'", "-3", "-1.5"]),
    "negative reversed": ([-1.5, -3, "general"], ["'general'", "-3", "-1.5"]),
    "infinities": ([float("inf"), float("-inf"), "general"], ["'general'", "-inf", "inf"]),
    "nan": ([float("nan"), "general"], None),
    "beyond a float": ([10**400, 1.5, "general"], ["'general'", "1.5", str(10**400)]),
}


@pytest.mark.parametrize("name", sorted(BOUNDARY))
def test_mixed_forms_beyond_the_three_scratches_finish(name, scratch):
    types, expected = BOUNDARY[name]
    entries = [[request("A")], [completed("A", each) for each in types]]
    for command, as_json in EVERY_FORM:
        done = finished(scratch.run(command, entries, json_output=as_json))
        if command == "agents" and as_json and expected is not None:
            assert reprs(types_of(done)) == expected
            assert json.loads(done)["total_cost_usd"] == 0.25


SESSIONS = [
    "A", 7, True, 1.5, None, "", 0, False,
]


@pytest.mark.parametrize("session", SESSIONS, ids=repr)
def test_every_kind_of_session_name_finishes_with_a_mixed_session(session, scratch):
    entries = [[request(session)], [completed(session, 7), completed(session, "general")]]
    for command, as_json in EVERY_FORM:
        finished(scratch.run(command, entries, json_output=as_json))


def test_sessions_equal_natively_or_sharing_the_empty_id_group_are_mixed_together(scratch):
    # `1`, `1.0` and `true` are one session, and no session id, "", 0 and false are one: the 7
    # of one spelling is beside the text of the other, so each group is a mixed session.
    entries = [[
        completed(1, 7), completed(1.0, "x"),
        completed(None, 1.5), completed("", "y"),
        completed(True, 9),
    ]]
    done = finished(scratch.check(entries))
    (notice,) = notice_lines(done)
    assert notice == scratch.notice(entries)
    done = finished(scratch.check(entries, json_output=True))
    assert json.loads(done)["agent_types_not_used"] == [1.5, 7, 9]


def test_agents_where_and_compare_finish_on_a_mixed_stream(scratch):
    entries = [[request("A"), request("B", cost=0.5)], pair(7, "general", True)]
    for argv in (
        ("--where", "session.id=A"),
        ("--where", "session.id=B"),
        ("--where", "model=none"),
        ("--compare", "session.id", "A", "B"),
    ):
        for as_json in (False, True):
            finished(scratch.agents(entries, *argv, json_output=as_json))


# ── The order and the grouping ───────────────────────────────────────────────────────────────────


def test_rows_within_a_session_come_in_the_cp_895_order(scratch):
    held = [7, "b", None, 1.5, "a", True, 0, 10]
    entries = [[request("A")], [completed("A", each) for each in held]]
    text = finished(scratch.agents(entries))
    assert shown_types(text) == ["None", "0", "a", "b", "True", "1.5", "7", "10"]
    rows = rows_of(finished(scratch.agents(entries, json_output=True)))
    assert reprs(row["agent_type"] for row in rows) == [
        "None", "0", "'a'", "'b'", "True", "1.5", "7", "10",
    ]


def test_the_order_of_sessions_is_not_changed_by_the_agent_type_order(scratch):
    entries = [[
        completed("B", 7), completed("B", "z"),
        completed(3, "y"), completed(3, 2),
        completed("A", "b"), completed("A", 1),
    ]]
    text = finished(scratch.agents(entries))
    sessions = [item.split()[0] for item in agent_lines(text)]
    assert sessions == [f"session={name}" for name in ("A", "A", "B", "B", 3, 3)]
    assert shown_types(text) == ["b", "1", "z", "7", "y", "2"]


def test_equal_empty_agent_types_keep_first_read_order(scratch):
    entries = [[completed("A", each) for each in ("x", 0, None, "", 7)]]
    assert shown_types(finished(scratch.agents(entries))) == ["0", "None", "", "x", "7"]
    reversed_entries = [[completed("A", each) for each in ("x", "", None, 0, 7)]]
    assert shown_types(finished(scratch.agents(reversed_entries))) == ["", "None", "0", "x", "7"]


def test_seven_and_text_seven_stay_two_rows(scratch):
    entries = [[completed("A", 7), completed("A", "7")]]
    text = finished(scratch.agents(entries))
    assert shown_types(text) == ["7", "7"]
    rows = rows_of(finished(scratch.agents(entries, json_output=True)))
    assert reprs(row["agent_type"] for row in rows) == ["'7'", "7"]


@pytest.mark.parametrize("held", [[1, 1.0, True], [True, 1.0, 1], [1.0, True, 1]])
def test_one_and_one_point_zero_and_true_merge_and_keep_the_first_value(held, scratch):
    entries = [[completed("A", each) for each in held] + [completed("A", "general")]]
    rows = rows_of(finished(scratch.agents(entries, json_output=True)))
    assert reprs(row["agent_type"] for row in rows) == ["'general'", repr(held[0])]
    assert [row["count"] for row in rows] == [1, 3]
    assert [row["duration_ms"] for row in rows] == [1000, 3000]
    assert [row["total_tool_uses"] for row in rows] == [3, 9]
    text = finished(scratch.agents(entries))
    assert shown_types(text) == ["general", str(held[0])]


def test_agents_prints_the_figures_of_each_row(scratch):
    entries = [[completed("A", 7), completed("A", 7), completed("A", "general")]]
    assert agent_lines(finished(scratch.agents(entries))) == [
        "  session=A agent_type=general count=1 duration_ms=1000 total_tool_uses=3",
        "  session=A agent_type=7 count=2 duration_ms=2000 total_tool_uses=6",
    ]


# ── `check` names what it does not show ──────────────────────────────────────────────────────────


@ORDERS
@pytest.mark.parametrize("other", sorted(ALONGSIDE))
@pytest.mark.parametrize("form", sorted(FORMS))
def test_check_adds_exactly_one_line_naming_the_value_as_agents_prints_it(
    form, other, number_first, scratch
):
    held, printed = FORMS[form]
    entries = [[request("A")], pair(held, ALONGSIDE[other], number_first)]
    text = finished(scratch.check(entries))
    assert notice_lines(text) == [scratch.notice(entries)]
    assert text.count("could not use") == 1
    assert "agent_type" in notice_lines(text)[0]


def test_check_names_nan_and_values_equal_to_each_other_once(scratch):
    entries = [[completed("A", float("nan")), completed("A", "general")]]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]
    entries = [[completed("A", 1), completed("A", "g"), completed("B", True), completed("B", "g")]]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


def test_check_lists_the_values_in_the_order_agents_gives_each_once(scratch):
    entries = [[
        completed("A", 10), completed("A", "g"), completed("B", True), completed("B", ""),
        completed("C", 1.5), completed("C", None), completed("D", 7), completed("D", 0),
    ]]
    text = finished(scratch.check(entries))
    assert notice_lines(text) == [scratch.notice(entries)]


@pytest.mark.parametrize("form", sorted(FORMS))
def test_check_json_adds_agent_types_not_used_with_native_values(form, scratch):
    held, _ = FORMS[form]
    entries = [[request("A")], pair(held, "general", True)]
    done = finished(scratch.check(entries, json_output=True))
    payload = json.loads(done)
    assert reprs(payload["agent_types_not_used"]) == [repr(held)]
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "agent_types_not_used"
    assert keys[keys.index("agent_types_not_used") + 1] == "agent_type_sessions_not_used"
    assert keys[keys.index("agent_type_sessions_not_used") + 1] == "metrics_check"
    assert done.endswith("}\n") and not done.endswith("\n\n")


def test_check_json_shows_nan_and_keeps_scalar_types(scratch):
    entries = [[
        completed("A", float("nan")), completed("A", "g"),
        completed("B", 7), completed("B", "g"),
        completed("C", True), completed("C", "g"),
        completed("D", 1.5), completed("D", "g"),
    ]]
    done = finished(scratch.check(entries, json_output=True))
    values = json.loads(done)["agent_types_not_used"]
    # NaN has no place in the order, so only the members are held to account here.
    assert sorted(reprs(values)) == sorted(["nan", "True", "1.5", "7"])
    assert "NaN" in done
    assert not any(isinstance(value, str) for value in values)


def test_the_numeric_values_of_mixed_and_non_mixed_sessions_are_both_named(scratch):
    entries = [[
        completed("A", 7), completed("A", "general"), completed("B", 9),
    ]]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["agent_types_not_used"] == [7, 9]
    assert payload["agent_type_sessions_not_used"] == [
        {"session_id": "A", "agent_type": 7},
        {"session_id": "B", "agent_type": 9},
    ]


def test_a_value_in_a_mixed_and_a_nonmixed_session_is_named_once(scratch):
    entries = [[
        completed("A", 7), completed("A", "general"), completed("B", 7), completed("C", 7),
    ]]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["agent_types_not_used"] == [7]


@pytest.mark.parametrize("a_first", [True, False])
def test_the_first_eligible_representative_wins_in_either_arrival_order(a_first, scratch):
    # `1` in session Z and `true` in session Y, each beside text. The sessions are named so that
    # source order and session order disagree.
    z = [completed("Z", 1), completed("Z", "general")]
    y = [completed("Y", True), completed("Y", "general")]
    entries = [z + y] if a_first else [y + z]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    expected = [1] if a_first else [True]
    assert reprs(payload["agent_types_not_used"]) == reprs(expected)
    text = finished(scratch.check(entries))
    assert notice_lines(text) == [scratch.notice(entries)]


def test_the_first_record_read_chooses_the_representative_whichever_session_holds_it(scratch):
    entries = [[completed("X", 1), completed("A", True), completed("A", "general")]]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert reprs(payload["agent_types_not_used"]) == ["1"]
    assert reprs(item["agent_type"] for item in payload["agent_type_sessions_not_used"]) == [
        "True", "1",
    ]


def test_a_session_made_mixed_by_a_late_text_record_is_reported(scratch):
    entries = [
        [completed("A", 7)],
        [request("B")],
        [completed("A", "late")],
    ]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


def test_a_cost_too_large_for_a_float_beside_a_mixed_session_still_stops_with_overflowerror(
    scratch,
):
    entries = [
        [request("A"), completed("A", 7), completed("A", "general")],
        [request("C", cost=10**400)],
    ]
    for command, as_json in EVERY_FORM:
        done = scratch.run(command, entries, json_output=as_json)
        assert done.returncode == 1, (command, as_json, done)
        assert done.stderr.rstrip().splitlines()[-1].startswith("OverflowError:"), done.stderr


# ── Where the line and the member stand ──────────────────────────────────────────────────────────

MIXED = [completed("D", 7), completed("D", "general")]
SUBAGENT_KEYS = [completed(LIST, "g"), completed("D", LIST)]
UNREADABLE = "not json"
LEFT_OUT = [request("B", cost=BIG), request("B", cost=BIG)]
MODELS = [request("M", model={"stringValue": ["m"]})]
ROW_KEYS = [request("R", **{"agent.name": LIST})]
METRICS = metrics_text((LIST, 0.25))


def position(text: str, opening: str) -> int:
    (found,) = [i for i, item in enumerate(text.splitlines()) if item.startswith(opening)]
    return found


def test_the_new_line_stands_after_the_structured_key_line_and_before_the_metric_line(scratch):
    entries = [SUBAGENT_KEYS + MIXED]
    text = finished(scratch.check(entries, metrics=METRICS))
    subagent = position(text, SUBAGENT_NOTICE_OPENING)
    new = position(text, NOTICE_OPENING)
    metric = position(text, METRIC_NOTICE_OPENING)
    assert new == subagent + 1 and metric == new + 1
    only = finished(scratch.check([MIXED], metrics=METRICS))
    assert position(only, METRIC_NOTICE_OPENING) == position(only, NOTICE_OPENING) + 1


def test_the_new_line_stands_after_every_notice_that_precedes_it(scratch):
    entries = [UNREADABLE, LEFT_OUT, MODELS + ROW_KEYS + SUBAGENT_KEYS + MIXED]
    text = finished(scratch.check(entries, metrics=METRICS))
    lines = text.splitlines()
    new = position(text, NOTICE_OPENING)
    predecessors = [
        i for i, item in enumerate(lines)
        if item.startswith(("Unreadable lines in logs.jsonl", "Session B's requests are left out",
                            "Session M's requests are counted", SUBAGENT_NOTICE_OPENING,
                            "ka-telemetry could not use some requests' "))
    ]
    assert predecessors and max(predecessors) < new
    assert lines[new + 1].startswith(METRIC_NOTICE_OPENING)


def test_the_member_stands_after_the_last_present_predecessor_member(scratch):
    cases = [
        ([UNREADABLE, MIXED], "skipped_lines"),
        ([LEFT_OUT + MIXED], "left_out_sessions"),
        ([MODELS + MIXED], "models_not_used"),
        ([ROW_KEYS + MIXED], "row_keys_not_used"),
        ([SUBAGENT_KEYS + MIXED], "subagent_keys_not_used"),
    ]
    for entries, anchor in cases:
        payload = json.loads(finished(scratch.check(entries, json_output=True)))
        keys = list(payload)
        assert keys[keys.index(anchor) + 1] == "agent_types_not_used", (anchor, keys)
    everything = [UNREADABLE, LEFT_OUT, MODELS + ROW_KEYS + SUBAGENT_KEYS + MIXED]
    payload = json.loads(finished(scratch.check(everything, json_output=True, metrics=METRICS)))
    keys = list(payload)
    assert keys[keys.index("subagent_keys_not_used") + 1] == "agent_types_not_used"
    assert keys[keys.index("agent_types_not_used") + 1] == "agent_type_sessions_not_used"
    assert keys[keys.index("agent_type_sessions_not_used") + 1] == "metric_keys_not_used"


def test_a_mixed_stream_adds_nothing_else(scratch):
    entries = [[request("A"), completed("A", 7), completed("A", "general")]]
    agents = finished(scratch.agents(entries))
    assert "could not use" not in agents and NOTICE_OPENING not in agents
    check = finished(scratch.check(entries))
    assert check.count("could not use") == 1
    assert "0 unreadable line(s)" in agents
    assert "  session=A  log_cost_usd=0.250000" in check
    assert "agent_types_not_used" not in finished(scratch.agents(entries, json_output=True))
    plain = [[request("A"), completed("A", "general")]]
    base = finished(scratch.check(plain))
    # Each stream has a home of its own, and the output names it; nothing else may differ.
    without = "".join(i for i in check.splitlines(keepends=True) if NOTICE_OPENING not in i)
    assert re.sub(r"home\d+", "home", without) == re.sub(r"home\d+", "home", base)


@pytest.mark.parametrize(
    "entries",
    [
        [[request("A"), completed("A", "g"), completed("A", None)]],
        [[request("A"), completed("A", 0), completed("A", "general")]],
        [[request("A"), completed("A", False), completed("A", "general")]],
        [[request("A"), completed("A", None), completed("A", "general")]],
        [[request("A"), completed("A", LIST), completed("A", "general")]],
    ],
    ids=["text", "zero", "false", "absent", "projected away"],
)
def test_a_stream_with_no_numeric_agent_type_has_neither_the_line_nor_the_member(entries, scratch):
    assert NOTICE_OPENING not in finished(scratch.check(entries))
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert "agent_types_not_used" not in payload
    assert "agent_type_sessions_not_used" not in payload


@pytest.mark.parametrize(
    "entries",
    [
        [[request("A"), completed("A", 7), completed("A", 1.5)]],
        [[request("A"), completed("A", 7)], [completed("B", "general")]],
    ],
    ids=["numbers only", "number in one session and text in another"],
)
def test_a_session_that_is_not_mixed_is_named_too(entries, scratch):
    text = finished(scratch.check(entries))
    assert notice_lines(text) == [scratch.notice(entries)]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["agent_type_sessions_not_used"] == scratch.pairs(entries)


def test_check_names_both_sessions_and_both_values_when_a_holds_seven_alone_and_b_holds_true_alone(
    scratch,
):
    # Example 8, literally: neither session is mixed, and the line names both.
    entries = [[request("A"), completed("A", 7), request("B"), completed("B", True)]]
    text = finished(scratch.check(entries))
    (notice,) = notice_lines(text)
    assert "session=A agent_type=7, session=B agent_type=True" in notice
    for word in ("could not use", "agent_type", "ka-telemetry agents"):
        assert word in notice
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["agent_types_not_used"] == [True, 7]
    assert payload["agent_types_not_used"][0] is True
    assert payload["agent_type_sessions_not_used"] == [
        {"session_id": "A", "agent_type": 7},
        {"session_id": "B", "agent_type": True},
    ]
    assert payload["agent_type_sessions_not_used"][1]["agent_type"] is True


def test_pairs_follow_the_row_order_under_reversed_arrival_and_repeats(scratch):
    forward = [
        completed("B", 9), completed("A", 7), completed("A", 3), completed("B", 9),
        completed("C", 5), completed("C", "general"),
    ]
    for entries in ([forward], [forward[::-1]]):
        payload = json.loads(finished(scratch.check(entries, json_output=True)))
        assert payload["agent_type_sessions_not_used"] == [
            {"session_id": "A", "agent_type": 3},
            {"session_id": "A", "agent_type": 7},
            {"session_id": "B", "agent_type": 9},
            {"session_id": "C", "agent_type": 5},
        ]
        assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


def test_each_pair_is_printed_as_the_agents_text_row_prints_its_session_and_value(scratch):
    # CP-976: each pair's session and value as the `agents` row for it prints them, in the order
    # `agents` lists those rows; read off the printed rows, not off `agents --json`.
    entries = [
        [completed(session, value) for session in SESSIONS for value in (7, True, 1.5, "general")]
    ]
    rows = agent_lines(finished(scratch.agents(entries)))
    printed = [item.strip().split(" count=", 1)[0] for item in rows]
    numeric = [item for item in printed if not item.endswith(" agent_type=general")]
    assert len(numeric) > len(SESSIONS)
    (notice,) = notice_lines(finished(scratch.check(entries)))
    assert notice == NOTICE.format(agent_type_pairs=", ".join(numeric))


def test_the_pair_line_leaves_the_coverage_line_last_when_metrics_cannot_be_read(
    scratch, tmp_path
):
    entries = [LEFT_OUT, MODELS + ROW_KEYS + SUBAGENT_KEYS + MIXED]
    home = tmp_path / "unreadable"
    (home / ".ka-telemetry" / "metrics.jsonl").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text(
        "".join(f"{item}\n" for item in lines_of(entries))
    )
    text = base_output(finished(run(home, "check")), home / ".ka-telemetry")
    lines = text.splitlines()
    assert lines[-1].startswith("Coverage: 1 of 2 files read. Not read: metrics.jsonl (")
    assert NOTICE_OPENING in text and text.count(NOTICE_OPENING) == 1
    assert "session=D agent_type=7" in text
    payload = json.loads(finished(run(home, "check", "--json")))
    keys = list(payload)
    assert payload["agent_type_sessions_not_used"] == [{"session_id": "D", "agent_type": 7}]
    assert keys[-1] == "coverage"
    assert keys[keys.index("agent_types_not_used") + 1] == "agent_type_sessions_not_used"


def test_the_pair_line_and_member_leave_every_other_line_and_member_in_order(scratch):
    entries = [UNREADABLE, LEFT_OUT, MODELS + ROW_KEYS + SUBAGENT_KEYS + MIXED]
    text = finished(scratch.check(entries, metrics=METRICS))
    without = "".join(i for i in text.splitlines(keepends=True) if NOTICE_OPENING not in i)
    assert [i for i in text.splitlines() if NOTICE_OPENING not in i] == without.splitlines()
    assert notice_lines(text) == [scratch.notice(entries, metrics=METRICS)]
    payload = json.loads(finished(scratch.check(entries, json_output=True, metrics=METRICS)))
    assert payload["agent_type_sessions_not_used"] == [{"session_id": "D", "agent_type": 7}]


# ── The lookup answers as `agents` shows ─────────────────────────────────────────────────────────


def matched(directory: Path, *asked: str) -> tuple[str, ...]:
    """The pointer lookup `runs` and `steps` call, over the real reader of `directory`."""
    return transcript_notes.matched_sessions(asked, stream_usage.build_reader(directory))


def agent_row_ids(text: str) -> list[str]:
    """The session of each agent row `agents` printed (a row names a `workflow_run_id`)."""
    return [
        item.split()[0].removeprefix("session=")
        for item in text.splitlines()
        if item.startswith("  session=") and " workflow_run_id=" in item
    ]


def shown_by_agents(directory: Path, asked: tuple[str, ...]) -> tuple[str, ...]:
    """The asked ids, in the order first asked and each once, whose cost the real
    `agents --where session.id=<id>` shows an agent row for."""
    shown = []
    for session in dict.fromkeys(asked):
        text = finished(run(directory.parent, "agents", "--where", f"session.id={session}"))
        if session in agent_row_ids(text):
            shown.append(session)
    return tuple(shown)


def stream_in(scratch: Scratch, entries: list) -> Path:
    """A directory holding a stream of `entries`, for the lookup and the command to read."""
    scratch.count += 1
    directory = scratch.root / f"home{scratch.count}" / ".ka-telemetry"
    directory.mkdir(parents=True)
    (directory / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines_of(entries)))
    return directory


@pytest.mark.parametrize("requested", [False, True], ids=["no request", "a request"])
@pytest.mark.parametrize("other", sorted(ALONGSIDE))
@pytest.mark.parametrize("form", sorted(FORMS))
def test_the_lookup_and_agents_where_agree_on_each_form_pair(form, other, requested, scratch):
    held, _ = FORMS[form]
    entries = [pair(held, ALONGSIDE[other], True)] + ([[request("A")]] if requested else [])
    directory = stream_in(scratch, entries)
    expected = ("A",) if requested else ()
    assert matched(directory, "A") == expected
    assert shown_by_agents(directory, ("A",)) == expected
    text = finished(run(directory.parent, "agents", "--where", "session.id=A"))
    assert ("0 agent row(s)" in text) is (not requested)


@pytest.mark.parametrize("b_requested", [False, True], ids=["B no request", "B a request"])
@pytest.mark.parametrize("a_requested", [False, True], ids=["A no request", "A a request"])
@pytest.mark.parametrize("form", sorted(FORMS))
def test_the_lookup_and_agents_where_agree_when_an_unasked_session_holds_both_records(
    form, a_requested, b_requested, scratch
):
    held, _ = FORMS[form]
    entries = [pair(held, "general", True, session="B")]
    entries += [[request("A")]] if a_requested else []
    entries += [[request("B")]] if b_requested else []
    directory = stream_in(scratch, entries)
    assert matched(directory, "A") == (("A",) if a_requested else ())
    assert matched(directory, "A") == shown_by_agents(directory, ("A",))
    assert matched(directory, "B") == shown_by_agents(directory, ("B",))
    assert matched(directory, "A", "B") == shown_by_agents(directory, ("A", "B"))


AGENT_TYPES = ["general", None, 7, 1.5, True, 0, LIST, OBJECT, {"intValue": "7"}]
GENERATED_SESSIONS = ["A", "B", "7", 7, 0, 1.5, True, "", None]


def generated_stream(generator: random.Random) -> tuple[list, list[str]]:
    """A stream of sessions of every kind, each with requests and completed agents of mixed
    types, and the ids to ask about."""
    sessions = generator.sample(GENERATED_SESSIONS, generator.randint(2, 5))
    entries = []
    for session in sessions:
        if generator.random() < 0.7:
            entries.append([request(session)])
        entries.append([
            completed(session, generator.choice(AGENT_TYPES))
            for _ in range(generator.randint(1, 3))
        ])
    generator.shuffle(entries)
    ids = ["A", "B", "7", "0", "1.5", "True", "true", "absent", "none"]
    asked = [generator.choice(ids) for _ in range(generator.randint(1, 5))]
    return entries, asked


def test_the_lookup_follows_the_first_asked_order_each_once(scratch):
    generator = random.Random(11)
    for number in range(25):
        entries, asked = generated_stream(generator)
        directory = stream_in(scratch, entries)
        assert matched(directory, *asked) == shown_by_agents(directory, tuple(asked)), (
            number, asked
        )


def test_the_lookup_answers_an_ask_with_repeats_reordering_and_nothing(scratch):
    entries = [
        [request("A"), request("B"), request(7)],
        pair(7, "general", True, session="A"),
        pair(1.5, None, False, session="B"),
        pair(True, "general", True, session=7),
    ]
    directory = stream_in(scratch, entries)
    for asked in (("B", "A", "B", "A"), ("7", "A", "7"), ("A", "nobody", "B"), ()):
        assert matched(directory, *asked) == shown_by_agents(directory, asked)
    assert matched(directory, "B", "A", "B", "A") == ("B", "A")
    assert matched(directory) == ()


# ── Each form, as both reports hold it ───────────────────────────────────────────────────────────

# The agent types of one session; what `agents --json` holds for them; what `check` names, as
# `--json` holds it and as the line prints it.
NAMED_FORMS = {
    "zero": ([7, 0], ["0", "7"], ["7"], "7"),
    "zero as a double": ([7, 0.0], ["0.0", "7"], ["7"], "7"),
    "false": ([7, False], ["False", "7"], ["7"], "7"),
    "empty text": ([7, ""], ["''", "7"], ["7"], "7"),
    "absent": ([7, None], ["None", "7"], ["7"], "7"),
    "list": ([7, LIST], ["None", "7"], ["7"], "7"),
    "object": ([7, OBJECT], ["None", "7"], ["7"], "7"),
    "bytes": ([7, {"bytesValue": "aGk="}], ["None", "7"], ["7"], "7"),
    "text seven": ([7, "7"], ["'7'", "7"], ["7"], "7"),
    "string-form int": ([{"intValue": "7"}, "general"], ["'general'", "7"], ["7"], "7"),
    "a double equal to an integer": ([1.0, "general"], ["'general'", "1.0"], ["1.0"], "1.0"),
    "negative": ([-1.5, -3, "general"], ["'general'", "-3", "-1.5"], ["-3", "-1.5"], "-3, -1.5"),
    "infinities": (
        [float("inf"), float("-inf"), "general"],
        ["'general'", "-inf", "inf"],
        ["-inf", "inf"],
        "-inf, inf",
    ),
    "beyond a float": (
        [10**400, 1.5, "general"],
        ["'general'", "1.5", str(10**400)],
        ["1.5", str(10**400)],
        f"1.5, {10**400}",
    ),
}


@pytest.mark.parametrize("name", sorted(NAMED_FORMS))
def test_each_form_is_held_by_agents_and_named_by_check(name, scratch):
    types, rows, member, printed = NAMED_FORMS[name]
    entries = [[request("A")], [completed("A", each) for each in types]]
    assert reprs(types_of(finished(scratch.agents(entries, json_output=True)))) == rows
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert reprs(payload["agent_types_not_used"]) == member
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


@pytest.mark.parametrize(
    "held", [[1, True], [True, 1], [1.0, True], [True, 1.0]], ids=repr
)
def test_values_equal_in_one_session_are_named_by_the_one_read_first(held, scratch):
    entries = [[completed("A", each) for each in held] + [completed("A", "general")]]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert reprs(payload["agent_types_not_used"]) == [repr(held[0])]
    text = finished(scratch.check(entries))
    assert notice_lines(text) == [scratch.notice(entries)]


@pytest.mark.parametrize("session", SESSIONS, ids=repr)
def test_every_kind_of_session_name_shows_its_rows_in_order_and_is_named(session, scratch):
    entries = [[completed(session, 7), completed(session, "general")]]
    assert shown_types(finished(scratch.agents(entries))) == ["general", "7"]
    rows = rows_of(finished(scratch.agents(entries, json_output=True)))
    assert reprs(row["agent_type"] for row in rows) == ["'general'", "7"]
    assert reprs(row["session_id"] for row in rows) == [repr(session)] * 2
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


def test_a_session_named_nan_is_a_session_like_any_other(scratch):
    entries = [[completed(float("nan"), 7), completed(float("nan"), "general")]]
    for command, as_json in EVERY_FORM:
        finished(scratch.run(command, entries, json_output=as_json))
    assert shown_types(finished(scratch.agents(entries))) == ["general", "7"]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


def test_a_mixed_session_is_named_however_a_nan_session_falls_among_its_rows(scratch):
    # A `NaN` session compares with nothing, so it can keep a mixed session's two rows apart and
    # no sort ever compares them: this stream finished before the change, with nothing said of
    # the `5`. The session is mixed all the same, and neither report drops the value silently.
    entries = [[completed(1, 5), completed(float("nan"), "x"), completed(1, "general")]]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["agent_types_not_used"] == [5]
    assert sorted(shown_types(finished(scratch.agents(entries)))) == ["5", "general", "x"]


def test_a_session_left_out_of_the_totals_is_named_when_it_is_mixed(scratch):
    entries = [LEFT_OUT + [completed("B", 5), completed("B", "general")] + MIXED]
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert [item["session_id"] for item in payload["left_out_sessions"]] == ["B"]
    assert payload["agent_types_not_used"] == [5, 7]
    assert notice_lines(finished(scratch.check(entries))) == [scratch.notice(entries)]


# Each thing `check` can say above the new line, and the words its own line opens with.
PREDECESSORS = {
    "unreadable metric line": ([MIXED], "not json\n", "Unreadable lines in metrics.jsonl"),
    "unreadable log line": ([UNREADABLE, MIXED], None, "Unreadable lines in logs.jsonl"),
    "left-out session": ([LEFT_OUT + MIXED], None, "Session B's requests are left out"),
    "unused model": ([MODELS + MIXED], None, "Session M's requests are counted"),
    "row key": ([ROW_KEYS + MIXED], None, "ka-telemetry could not use some requests' "),
    "subagent key": ([SUBAGENT_KEYS + MIXED], None, SUBAGENT_NOTICE_OPENING),
}


@pytest.mark.parametrize("name", sorted(PREDECESSORS))
def test_the_new_line_stands_directly_after_each_notice_that_precedes_it(name, scratch):
    entries, metrics, opening = PREDECESSORS[name]
    text = finished(scratch.check(entries, metrics=metrics))
    assert text.splitlines()[position(text, NOTICE_OPENING) - 1].startswith(opening)


def test_the_new_member_stands_after_the_skipped_lines_with_an_unreadable_metric_line(scratch):
    payload = json.loads(
        finished(scratch.check([MIXED], json_output=True, metrics="not json\n"))
    )
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "agent_types_not_used"
    assert payload["unreadable_metric_lines"] == 1
    assert payload["agent_types_not_used"] == [7]
    assert payload["agent_type_sessions_not_used"] == [{"session_id": "D", "agent_type": 7}]


def test_a_mixed_stream_adds_nothing_else_to_check_json_or_agents_json(scratch):
    def without_homes(output: str) -> dict:
        return json.loads(re.sub(r"home\d+", "home", output))

    plain = [[request("A"), completed("A", "general")]]
    mixed = [[request("A"), completed("A", 7), completed("A", "general")]]
    check = without_homes(finished(scratch.check(mixed, json_output=True)))
    assert check.pop("agent_types_not_used") == [7]
    assert check.pop("agent_type_sessions_not_used") == [{"session_id": "A", "agent_type": 7}]
    assert check == without_homes(finished(scratch.check(plain, json_output=True)))
    agents = without_homes(finished(scratch.agents(mixed, json_output=True)))
    agents_plain = without_homes(finished(scratch.agents(plain, json_output=True)))
    assert list(agents) == list(agents_plain)
    agents.pop("subagent_rows"), agents_plain.pop("subagent_rows")
    assert agents == agents_plain


@pytest.mark.parametrize(
    "held",
    [[0, False], [0, None, ""], [False, "general", ""], ["7", "general"]],
    ids=repr,
)
def test_a_session_with_no_number_other_than_zero_is_not_mixed(held, scratch):
    entries = [[completed("A", each) for each in held]]
    assert notice_lines(finished(scratch.check(entries))) == []
    assert "agent_types_not_used" not in finished(scratch.check(entries, json_output=True))


@pytest.mark.parametrize("requested", [False, True], ids=["no request", "a request"])
@pytest.mark.parametrize("other", sorted(ALONGSIDE))
@pytest.mark.parametrize("form", sorted(FORMS))
def test_agents_where_shows_the_completed_agents_only_of_a_session_with_an_agent_row(
    form, other, requested, scratch
):
    held, printed = FORMS[form]
    beside = "general" if other == "text" else "None"
    entries = [pair(held, ALONGSIDE[other], True)] + ([[request("A")]] if requested else [])
    argv = ("--where", "session.id=A")
    shown = agent_lines(finished(scratch.agents(entries, *argv)))
    assert shown == (
        [
            f"  session=A agent_type={beside} count=1 duration_ms=1000 total_tool_uses=3",
            f"  session=A agent_type={printed} count=1 duration_ms=1000 total_tool_uses=3",
        ]
        if requested
        else []
    )


@pytest.mark.parametrize("b_requested", [False, True], ids=["B no request", "B a request"])
def test_agents_where_shows_no_line_for_an_unasked_session_holding_both_records(
    b_requested, scratch
):
    entries = [pair(7, "general", True, session="B"), [request("A")]]
    entries += [[request("B")]] if b_requested else []
    text = finished(scratch.agents(entries, "--where", "session.id=A"))
    assert agent_row_ids(text) == ["A"]
    assert agent_lines(text) == []
