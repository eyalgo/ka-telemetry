"""`ka-telemetry agents` and `check` finish, and say which grouping values they could not use.

Three places hold a value the commands group by: a `--prefix` label of an `api_request`, the
`session.id` and `agent_type` of a `subagent_completed` record, and the `session.id` of a
`claude_code.cost.usage` data point. When one of them is a list or an object the commands used to
end in a traceback. They now read it as if it were absent, keep the record or data point and its
figures, and name the keys they could not use: one line in text and one JSON member per place.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry <command> --dir <scratch>` entry point, asserting exit code, standard
error and the exact output. The oracle for most cases is the same command on the same stream with
the unusable values deleted, which is how the behaviour is defined.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
L = {"stringValue": ["s"]}
O = {"stringValue": {"n": "s"}}  # noqa: E741 - the pair the other e2e files call L and O
STRUCTURED = {"list": L, "object": O}
SHAPES = pytest.mark.parametrize("shape", STRUCTURED)
BOTH_OUTPUTS = pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])

# The words are change_text.md's, verbatim.
LABEL_NOTICE = (
    "ka-telemetry could not use some requests' {labels} label values, because they are lists or "
    "objects rather than text; it counts those requests as if those values were absent, and uses "
    "no value from a request's resource in their place."
)
AGENTS_AGENT_TYPE_NOTICE = (
    "ka-telemetry could not use some subagent_completed records' agent_type, because those values "
    "are lists or objects rather than text; it counts those records as if those values were "
    "absent."
)
AGENTS_SESSION_NOTICE = (
    "ka-telemetry could not use some subagent_completed records' {keys}, because those values are "
    "lists or objects rather than text; it counts those records as if those values were absent, "
    "so a record whose session.id it could not use is counted under session=None."
)
METRIC_NOTICE = (
    "ka-telemetry could not use some claude_code.cost.usage data points' session.id, because "
    "those values are lists or objects rather than text; those data points are in no session's "
    "line of the totals check."
)
CHECK_SUBAGENT_NOTICE = (
    "ka-telemetry could not use some subagent_completed records' {keys}, because those values are "
    "lists or objects rather than text."
)
CHECK_MODELS_NOTICE = (
    "Session {session}'s requests are counted in the totals check, but some of their models are "
    "not text, so ka-telemetry could not use those models."
)
CHECK_LEFT_OUT_COST = (
    "Session {session}'s requests are left out of the totals check: "
    "ka-telemetry could not add up their cost_usd values."
)
UNREADABLE_LOGS = "Unreadable lines in logs.jsonl, skipped and left out of the totals check: 1."
ROW_KEY_NOTICE = (
    "ka-telemetry could not use some requests' {keys}, because those values are lists or objects "
    "rather than text; it counts those requests as if those values were absent."
)
NOTICE_START = "ka-telemetry could not use some "
NEW_MEMBERS = ("labels_not_used", "subagent_keys_not_used", "metric_keys_not_used")
FIRST_LINE = "{rows} agent row(s), {skipped} unreadable line(s) skipped."
MODELS_NOTICE = (
    "Session {session}'s requests are counted in this report, but some of their models are not "
    "text, so ka-telemetry could not use those models and does not list them."
)
LEFT_OUT_COST = (
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)
SUBAGENTS_FILTERED_OUT = (
    "subagent_completed records were read, but none is in a session the rows show. "
    "Run without --where to list them."
)
BIG = 1e308
BROKEN_ID = "a\nb"
TEAM = ("--prefix", "team")
SECRET = {"stringValue": ["secret-value"]}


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


def request(session="A", *, cost=0.5, agent="x", model="m", **more) -> dict:
    """One `api_request` as a mapping of attribute to value; `None` leaves the attribute off."""
    record = {
        "event.name": "api_request",
        "session.id": session,
        "agent.name": agent,
        "model": model,
        "cost_usd": cost,
    }
    record.update(more)
    return {key: value for key, value in record.items() if value is not None}


def completed(session="A", agent_type="general", **more) -> dict:
    """One `subagent_completed` record, with its two figures."""
    record = {
        "event.name": "subagent_completed",
        "session.id": session,
        "agent_type": agent_type,
        "duration_ms": 1000,
        "total_tool_uses": 3,
    }
    record.update(more)
    return {key: value for key, value in record.items() if value is not None}


def line(*records: dict, resource: dict | None = None) -> str:
    """One `logs.jsonl` line holding `records`."""

    def attributes(mapping: dict) -> list[dict]:
        return [{"key": key, "value": envelope(value)} for key, value in mapping.items()]

    export = {
        "resourceLogs": [
            {
                "resource": {"attributes": attributes(resource or {})},
                "scopeLogs": [{"logRecords": [{"attributes": attributes(r)} for r in records]}],
            }
        ]
    }
    return json.dumps({"body": export})


def metrics_text(*points: tuple) -> str:
    """One `metrics.jsonl` line of cost data points, each `(session, cost)`; a `None` session
    leaves the attribute off. A cost that is not a number is written as it is."""

    def point(session, cost) -> dict:
        attributes = [] if session is None else [{"key": "session.id", "value": envelope(session)}]
        return {"attributes": attributes, "asDouble": cost}

    metric = {
        "name": "claude_code.cost.usage",
        "sum": {"dataPoints": [point(*each) for each in points]},
    }
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"body": export}) + "\n"


def structured(value) -> bool:
    return isinstance(value, dict) and any(isinstance(v, (list, dict)) for v in value.values())


def deleted(entries: list) -> list:
    """`entries` with each structured `team.` label deleted from its `api_request` and each
    structured `session.id` and `agent_type` deleted from its `subagent_completed` record."""

    def edit(record: dict) -> dict:
        event = record.get("event.name")
        if event == "api_request":
            return {
                k: v for k, v in record.items() if not (k.startswith("team.") and structured(v))
            }
        if event == "subagent_completed":
            return {
                k: v
                for k, v in record.items()
                if not (k in ("session.id", "agent_type") and structured(v))
            }
        return record

    return [item if isinstance(item, str) else [edit(r) for r in item] for item in entries]


def lines_of(entries: list) -> list[str]:
    return [item if isinstance(item, str) else line(*item) for item in entries]


def run(home: Path, command: str, *argv: str) -> subprocess.CompletedProcess[str]:
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", str(home / ".ka-telemetry")]
        + list(argv),
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(PRODUCT_ROOT)},
    )


class Scratch:
    """Fresh homes under one test's directory, so one test can compare several streams."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0

    def run(
        self,
        command: str,
        entries: list | None,
        *argv: str,
        json_output: bool = False,
        metrics: str | None = None,
    ) -> subprocess.CompletedProcess:
        """`command` over a stream of `entries` (records, or raw lines); `None` writes no log."""
        self.count += 1
        home = self.root / f"home{self.count}"
        (home / ".ka-telemetry").mkdir(parents=True)
        if entries is not None:
            logs = home / ".ka-telemetry" / "logs.jsonl"
            logs.write_text("".join(f"{item}\n" for item in lines_of(entries)))
        if metrics is not None:
            (home / ".ka-telemetry" / "metrics.jsonl").write_text(metrics)
        done = run(home, command, *argv, *(["--json"] if json_output else []))
        done.stdout = done.stdout.replace(str(home), "<home>")
        return done

    def agents(self, entries, *argv, json_output=False, **options):
        return self.run("agents", entries, *argv, json_output=json_output, **options)

    def check(self, entries, *argv, json_output=False, **options):
        return self.run("check", entries, *argv, json_output=json_output, **options)


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def finished(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 0, done
    assert done.stderr == ""
    return done.stdout


def is_new_notice(item: str) -> bool:
    """A line one of these three places adds: the row-key notice shares the opening, but names
    requests' keys rather than their label values."""
    if not item.startswith(NOTICE_START):
        return False
    return not item.startswith(NOTICE_START + "requests' ") or " label values, " in item


def without_notices(output: str, *, as_json: bool) -> str:
    """`output` less the lines or members these three places add, nothing else touched."""
    if as_json:
        payload = json.loads(output)
        for member in NEW_MEMBERS:
            payload.pop(member, None)
        return json.dumps(payload, indent=2) + "\n"
    return "".join(item for item in output.splitlines(keepends=True) if not is_new_notice(item))


def member_after(payload: dict, anchor: str, member: str) -> None:
    keys = list(payload)
    assert keys[keys.index(anchor) + 1] == member, keys


def totals_check_line(output: str, session: str) -> str:
    (found,) = [item for item in output.splitlines() if item.startswith(f"  session={session}  ")]
    return found


# ── `agents`: the proof, place by place ──────────────────────────────────────────────────────────


@SHAPES
@BOTH_OUTPUTS
def test_agents_finishes_on_a_structured_label(scratch, shape, json_output):
    entries = [[request("A", **{"team.a": STRUCTURED[shape]})]]
    done = scratch.agents(entries, *TEAM, json_output=json_output)
    output = finished(done)
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines", "labels_not_used")
        assert payload["labels_not_used"] == [{"key": "team.a"}]
        (row,) = payload["rows"]
        assert (row["request_count"], row["cost_usd"], row["team"]) == (1, 0.5, {})
        assert payload["total_cost_usd"] == 0.5
        return
    lines = output.splitlines()
    assert lines[0] == FIRST_LINE.format(rows=1, skipped=0)
    assert lines[1] == LABEL_NOTICE.format(labels="team.a")
    assert "requests=1  models=m  cost_usd=0.500000" in output
    assert "team:" not in output
    assert "Total cost_usd: 0.500000" in output


@SHAPES
@BOTH_OUTPUTS
def test_agents_finishes_on_a_structured_subagent_session_id(scratch, shape, json_output):
    entries = [[request("A")], [completed(STRUCTURED[shape])]]
    output = finished(scratch.agents(entries, json_output=json_output))
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines", "subagent_keys_not_used")
        assert payload["subagent_keys_not_used"] == [{"key": "session.id"}]
        (row,) = payload["subagent_rows"]
        assert (row["session_id"], row["count"], row["duration_ms"]) == (None, 1, 1000)
        assert payload["total_cost_usd"] == 0.5
        return
    assert output.splitlines()[1] == AGENTS_SESSION_NOTICE.format(keys="session.id")
    assert "  session=None agent_type=general count=1 duration_ms=1000 total_tool_uses=3" in output
    assert "Total cost_usd: 0.500000" in output


@SHAPES
@BOTH_OUTPUTS
def test_agents_finishes_on_a_structured_subagent_agent_type(scratch, shape, json_output):
    entries = [[request("A")], [completed("A", agent_type=STRUCTURED[shape])]]
    output = finished(scratch.agents(entries, json_output=json_output))
    if json_output:
        payload = json.loads(output)
        assert payload["subagent_keys_not_used"] == [{"key": "agent_type"}]
        (row,) = payload["subagent_rows"]
        assert (row["session_id"], row["agent_type"]) == ("A", None)
        return
    assert output.splitlines()[1] == AGENTS_AGENT_TYPE_NOTICE
    assert "  session=A agent_type=None count=1 duration_ms=1000 total_tool_uses=3" in output


@SHAPES
@BOTH_OUTPUTS
def test_agents_finishes_on_a_structured_metric_session(scratch, shape, json_output):
    done = scratch.agents(
        [[request("A")]], json_output=json_output, metrics=metrics_text((STRUCTURED[shape], 0.5))
    )
    output = finished(done)
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines", "metric_keys_not_used")
        assert payload["metric_keys_not_used"] == [{"key": "session.id"}]
        assert payload["metrics_file"]["state"] == "read"
        (check,) = payload["metrics_check"]
        assert (check["log_cost_usd"], check["metric_cost_usd"]) == (0.5, None)
        return
    assert output.splitlines()[1] == METRIC_NOTICE
    assert totals_check_line(output, "A").startswith(
        "  session=A  log_cost_usd=0.500000  no metric export"
    )


def test_agents_resource_label_and_overridden_label_follow_the_record_first_rule(scratch):
    on_resource = line(request("A"), resource={"team.a": L})
    output = finished(scratch.agents([on_resource], *TEAM))
    assert output.splitlines()[1] == LABEL_NOTICE.format(labels="team.a")
    over_text = line(request("A", **{"team.a": L}), resource={"team.a": "r"})
    output = finished(scratch.agents([over_text], *TEAM))
    assert output.splitlines()[1] == LABEL_NOTICE.format(labels="team.a")
    assert "team.a=r" not in output and "team:" not in output
    kept = line(request("A", **{"team.a": "t"}), resource={"team.a": L})
    alone = line(request("A", **{"team.a": "t"}))
    output = finished(scratch.agents([kept], *TEAM))
    assert NOTICE_START not in output
    assert output == finished(scratch.agents([alone], *TEAM))


def test_agents_names_only_the_structured_label_among_two(scratch):
    entries = [[request("A", **{"team.a": L, "team.b": "u"})]]
    output = finished(scratch.agents(entries, *TEAM))
    assert output.splitlines()[1] == LABEL_NOTICE.format(labels="team.a")
    assert "    team: team.b=u" in output.splitlines()
    assert "team.a" not in "".join(output.splitlines()[2:])


@BOTH_OUTPUTS
def test_agents_compare_puts_a_removed_label_on_the_none_side_only(scratch, json_output):
    entries = [[request("A", **{"team.a": L})], [request("D", **{"team.a": "t"})]]
    options = (*TEAM, "--compare", "team.a", "t", "u")
    real = finished(scratch.agents(entries, *options, json_output=json_output))
    oracle = finished(scratch.agents(deleted(entries), *options, json_output=json_output))
    assert without_notices(real, as_json=json_output) == without_notices(
        oracle, as_json=json_output
    )
    assert ("labels_not_used" in real) if json_output else (NOTICE_START in real)


def test_agents_names_the_labels_in_code_point_order_and_once(scratch):
    entries = [
        [request("A", **{"team.b": L, "team.B": O})],
        [request("B", **{"team.b": O, "team.a": L})],
    ]
    output = finished(scratch.agents(entries, *TEAM))
    assert output.splitlines()[1] == LABEL_NOTICE.format(labels="team.B, team.a, team.b")


def test_agents_does_not_name_a_label_the_where_leaves_out_or_a_left_out_session_holds(scratch):
    left_by_where = [[request("G", **{"team.a": "t"})], [request("A", **{"team.a": L})]]
    kept = finished(scratch.agents(left_by_where, *TEAM, "--where", "session.id=G"))
    assert NOTICE_START not in kept
    assert kept == finished(
        scratch.agents(deleted(left_by_where), *TEAM, "--where", "session.id=G")
    )
    left_out = [
        [request("B", cost=BIG, **{"team.a": L}), request("B", agent="y", cost=BIG)],
        [request("C")],
    ]
    output = finished(scratch.agents(left_out, *TEAM))
    assert output.splitlines()[1] == LEFT_OUT_COST.format(session="B")
    assert not any(" label values" in item for item in output.splitlines())
    unread = finished(scratch.agents([[request("A", **{"team.a": L})]], "--prefix", "org"))
    assert NOTICE_START not in unread


def test_agents_names_a_subagent_key_of_a_left_out_session_and_under_a_where(scratch):
    entries = [
        [request("B", cost=BIG), request("B", agent="y", cost=BIG)],
        [completed("B", agent_type=L)],
    ]
    lines = finished(scratch.agents(entries)).splitlines()
    assert lines[1] == LEFT_OUT_COST.format(session="B")
    assert lines[2] == AGENTS_AGENT_TYPE_NOTICE
    filtered = [[request("G")], [completed("H", agent_type=L)]]
    output = finished(scratch.agents(filtered, "--where", "session.id=G"))
    assert SUBAGENTS_FILTERED_OUT in output
    assert output.splitlines()[1] == AGENTS_AGENT_TYPE_NOTICE


# ── `agents`: every notice at once, and where it goes ────────────────────────────────────────────

EVERYTHING = [
    [request("A", agent=L, **{"team.a": L, "team.b": "u"}), request("D", **{"team.a": "t"})],
    [completed(L, agent_type=O), completed("D")],
]
EVERYTHING_METRICS = metrics_text((L, 0.25), ("D", 0.5))


def test_agents_prints_all_four_notices_in_order(scratch):
    text = finished(scratch.agents(EVERYTHING, *TEAM, metrics=EVERYTHING_METRICS))
    lines = text.splitlines()
    assert lines[1] == ROW_KEY_NOTICE.format(keys="agent.name")
    assert lines[2] == LABEL_NOTICE.format(labels="team.a")
    assert lines[3] == AGENTS_SESSION_NOTICE.format(keys="session.id, agent_type")
    assert lines[4] == METRIC_NOTICE
    payload = json.loads(
        finished(scratch.agents(EVERYTHING, *TEAM, json_output=True, metrics=EVERYTHING_METRICS))
    )
    keys = list(payload)
    anchor = keys.index("skipped_lines")
    assert keys[anchor + 1 : anchor + 5] == [
        "row_keys_not_used",
        "labels_not_used",
        "subagent_keys_not_used",
        "metric_keys_not_used",
    ]


def test_agents_line_positions_follow_a_left_out_sentence_that_takes_two_lines(scratch):
    entries = [
        [request(BROKEN_ID, cost=BIG), request(BROKEN_ID, cost=BIG)],
        [request("C", **{"team.a": L})],
    ]
    output = finished(scratch.agents(entries, *TEAM))
    first = FIRST_LINE.format(rows=1, skipped=0)
    left_out = LEFT_OUT_COST.format(session=BROKEN_ID)
    expected_start = f"{first}\n{left_out}\n{LABEL_NOTICE.format(labels='team.a')}\n"
    assert output.startswith(expected_start), output
    assert without_notices(output, as_json=False) == finished(
        scratch.agents(deleted(entries), *TEAM)
    )


OVERFLOWING = [request("B", cost=BIG), request("B", agent="y", cost=BIG)]
NOISY = [
    "not json",
    OVERFLOWING,
    [request(L, model={"stringValue": ["m"]}), request("A", **{"team.a": L})],
    "{broken",
]


def test_agents_line_positions_with_unreadable_lines_left_out_and_model_lines(scratch):
    lines = finished(scratch.agents(NOISY, *TEAM)).splitlines()
    assert lines[0] == FIRST_LINE.format(rows=2, skipped=2)
    assert lines[1] == LEFT_OUT_COST.format(session="B")
    assert lines[2] == MODELS_NOTICE.format(session=None)
    assert lines[3] == ROW_KEY_NOTICE.format(keys="session.id")
    assert lines[4] == LABEL_NOTICE.format(labels="team.a")


@pytest.mark.parametrize(
    ("entries", "anchor"),
    [
        (["not json", [request("A", **{"team.a": L})]], "skipped_lines"),
        ([OVERFLOWING, [request("C", **{"team.a": L})]], "left_out_sessions"),
        ([[request("A", model={"stringValue": ["m"]}, **{"team.a": L})]], "models_not_used"),
        ([[request("A", agent=L, **{"team.a": L})]], "row_keys_not_used"),
    ],
    ids=["skipped only", "left out", "models", "row keys"],
)
def test_agents_json_members_follow_the_last_present_member(scratch, entries, anchor):
    payload = json.loads(finished(scratch.agents(entries, *TEAM, json_output=True)))
    member_after(payload, anchor, "labels_not_used")


# ── `agents`: what the report keeps ──────────────────────────────────────────────────────────────

OPTIONS = {
    "no options": (),
    "prefix": TEAM,
    "compare a removed label": (*TEAM, "--compare", "team.a", "t", "u"),
    "where on a removed label": (*TEAM, "--where", "team.a=None"),
    "where on a kept label": (*TEAM, "--where", "team.b=u"),
}


@pytest.mark.parametrize("options", OPTIONS.values(), ids=OPTIONS)
@BOTH_OUTPUTS
def test_agents_output_equals_the_edited_stream_output_plus_the_notices(
    scratch, options, json_output
):
    real = finished(
        scratch.agents(EVERYTHING, *options, json_output=json_output, metrics=EVERYTHING_METRICS)
    )
    oracle = finished(
        scratch.agents(
            deleted(EVERYTHING),
            *options,
            json_output=json_output,
            metrics=metrics_text((None, 0.25), ("D", 0.5)),
        )
    )
    assert without_notices(real, as_json=json_output) == without_notices(
        oracle, as_json=json_output
    )


@BOTH_OUTPUTS
def test_agents_prints_a_text_valued_record_beside_it_as_it_prints_alone(scratch, json_output):
    alone = [[request("G", **{"team.a": "t"})], [completed("G")]]
    beside = [*EVERYTHING, *alone]
    metrics = metrics_text(("G", 0.5))
    beside_metrics = metrics_text((L, 0.25), ("D", 0.5), ("G", 0.5))
    both = finished(
        scratch.agents(beside, *TEAM, json_output=json_output, metrics=beside_metrics)
    )
    one = finished(scratch.agents(alone, *TEAM, json_output=json_output, metrics=metrics))
    if json_output:
        seen = json.loads(both)
        for table, key in (("rows", "session_id"), ("subagent_rows", "session_id")):
            kept = [row for row in seen[table] if row[key] == "G"]
            assert kept == [row for row in json.loads(one)[table] if row[key] == "G"]
        return
    mine = [item for item in both.splitlines() if "session=G" in item]
    assert len(mine) == 3
    assert mine == [item for item in one.splitlines() if "session=G" in item]


@pytest.mark.parametrize(
    ("entries", "metrics"),
    [
        (
            [
                [request("7", **{"team.a": 7}), request("7", **{"team.a": True})],
                [completed(7, agent_type=True)],
            ],
            metrics_text((7, 1)),
        ),
        ([[request("A", **{"team.a": "t"})], [completed("A")]], metrics_text(("A", 1))),
    ],
    ids=["numbers and booleans", "text only"],
)
@BOTH_OUTPUTS
def test_agents_leaves_streams_it_finished_on_unchanged(scratch, entries, metrics, json_output):
    output = finished(scratch.agents(entries, *TEAM, json_output=json_output, metrics=metrics))
    assert NOTICE_START not in output and "_not_used" not in output
    if not json_output:
        assert "team: team.a=" in output


def test_agents_prints_what_it_printed_on_an_empty_missing_or_unreadable_log(scratch):
    for entries in ([], None, ["not json", "{broken"]):
        output = finished(scratch.agents(entries, *TEAM))
        assert NOTICE_START not in output
    unreadable = finished(scratch.agents(["not json"], *TEAM))
    assert unreadable.splitlines()[0] == FIRST_LINE.format(rows=0, skipped=1)


@BOTH_OUTPUTS
def test_agents_repeated_removals_give_one_line_and_never_a_value(scratch, json_output):
    entries = [
        [
            request("A", cost=0.125, **{"team.a": SECRET}),
            completed(SECRET, agent_type=SECRET),
        ]
    ] * 5
    output = finished(
        scratch.agents(
            entries, *TEAM, json_output=json_output, metrics=metrics_text((SECRET, 1), (SECRET, 2))
        )
    )
    assert "secret-value" not in output
    if json_output:
        payload = json.loads(output)
        assert payload["labels_not_used"] == [{"key": "team.a"}]
        assert payload["subagent_keys_not_used"] == [{"key": "session.id"}, {"key": "agent_type"}]
        assert payload["metric_keys_not_used"] == [{"key": "session.id"}]
        return
    lines = output.splitlines()
    assert sum(item.startswith(NOTICE_START) for item in lines) == 3
    assert sum(" label values" in item for item in lines) == 1


# ── `check`: the proof, place by place ───────────────────────────────────────────────────────────


CHECK_OVERFLOWING = [request("B", cost=BIG), request("B", cost=BIG)]


def check_without_notices(output: str, *, as_json: bool) -> str:
    """`output` less the lines or members `check` adds for these places, nothing else touched."""
    if as_json:
        payload = json.loads(output)
        for member in NEW_MEMBERS:
            payload.pop(member, None)
        return json.dumps(payload, indent=2) + "\n"
    return "".join(item for item in output.splitlines(keepends=True) if not is_new_notice(item))


@SHAPES
@BOTH_OUTPUTS
def test_check_finishes_on_a_structured_subagent_session_id(scratch, shape, json_output):
    entries = [[request("A")], [completed(STRUCTURED[shape])]]
    output = finished(scratch.check(entries, json_output=json_output))
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines", "subagent_keys_not_used")
        assert payload["subagent_keys_not_used"] == [{"key": "session.id"}]
        assert output.endswith("}\n") and not output.endswith("\n\n")
        return
    assert output.splitlines()[0] == CHECK_SUBAGENT_NOTICE.format(keys="session.id")
    assert totals_check_line(output, "A").startswith(
        "  session=A  log_cost_usd=0.500000  no metric export"
    )


@SHAPES
@BOTH_OUTPUTS
def test_check_finishes_on_a_structured_subagent_agent_type(scratch, shape, json_output):
    entries = [[request("A")], [completed("A", agent_type=STRUCTURED[shape])]]
    output = finished(scratch.check(entries, json_output=json_output))
    if json_output:
        assert json.loads(output)["subagent_keys_not_used"] == [{"key": "agent_type"}]
        return
    assert output.splitlines()[0] == CHECK_SUBAGENT_NOTICE.format(keys="agent_type")
    assert "counted under" not in output


@SHAPES
@BOTH_OUTPUTS
def test_check_finishes_on_a_structured_metric_session(scratch, shape, json_output):
    done = scratch.check(
        [[request("A")]], json_output=json_output, metrics=metrics_text((STRUCTURED[shape], 0.5))
    )
    output = finished(done)
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines", "metric_keys_not_used")
        assert payload["metric_keys_not_used"] == [{"key": "session.id"}]
        (check,) = payload["metrics_check"]
        assert (check["log_cost_usd"], check["metric_cost_usd"]) == (0.5, None)
        return
    assert output.splitlines()[0] == METRIC_NOTICE
    assert totals_check_line(output, "A").startswith(
        "  session=A  log_cost_usd=0.500000  no metric export"
    )


def test_check_beside_a_good_data_point_keeps_the_good_figure(scratch):
    metrics = metrics_text((L, 0.25), ("A", 0.5))
    output = finished(scratch.check([[request("A")]], metrics=metrics))
    assert output.splitlines()[0] == METRIC_NOTICE
    assert "metric_cost_usd=0.500000" in totals_check_line(output, "A")


@BOTH_OUTPUTS
def test_check_a_data_point_with_a_structured_session_and_a_non_number_value_finishes(
    scratch, json_output
):
    entries = [[request("A")]]
    real = finished(scratch.check(entries, json_output=json_output, metrics=metrics_text((L, "x"))))
    oracle = finished(
        scratch.check(entries, json_output=json_output, metrics=metrics_text((None, "x")))
    )
    assert check_without_notices(real, as_json=json_output) == check_without_notices(
        oracle, as_json=json_output
    )
    assert ("metric_keys_not_used" in real) if json_output else (METRIC_NOTICE in real)


def test_check_reads_no_label(scratch):
    with_label = finished(scratch.check([[request("A", **{"team.a": L})]]))
    assert with_label == finished(scratch.check([[request("A")]]))
    assert NOTICE_START not in with_label


def test_check_prints_the_subagent_line_without_a_count_claim(scratch):
    entries = [[request("A")], [completed(L, agent_type=O)]]
    output = finished(scratch.check(entries))
    assert output.splitlines()[0] == CHECK_SUBAGENT_NOTICE.format(keys="session.id, agent_type")
    assert "session=None" not in output and "counts those" not in output


@BOTH_OUTPUTS
def test_check_prints_a_text_valued_record_beside_it_as_it_prints_alone(scratch, json_output):
    alone = [[request("G")], [completed("G")]]
    metrics = metrics_text(("G", 0.5))
    beside_metrics = metrics_text((L, 0.25), ("D", 0.5), ("G", 0.5))
    both = finished(
        scratch.check([*EVERYTHING, *alone], json_output=json_output, metrics=beside_metrics)
    )
    one = finished(scratch.check(alone, json_output=json_output, metrics=metrics))
    if json_output:
        pick = [row for row in json.loads(both)["metrics_check"] if row["session_id"] == "G"]
        assert pick == json.loads(one)["metrics_check"]
        return
    assert totals_check_line(both, "G") == totals_check_line(one, "G")


@pytest.mark.parametrize("name", ["everything", "subagent only", "metric only"])
@BOTH_OUTPUTS
def test_check_output_equals_the_edited_stream_output_plus_the_notices(scratch, name, json_output):
    streams = {
        "everything": (EVERYTHING, EVERYTHING_METRICS, metrics_text((None, 0.25), ("D", 0.5))),
        "subagent only": ([[request("A")], [completed(L)]], None, None),
        "metric only": ([[request("A")]], metrics_text((O, 0.25)), metrics_text((None, 0.25))),
    }
    entries, metrics, edited = streams[name]
    real = finished(scratch.check(entries, json_output=json_output, metrics=metrics))
    oracle = finished(scratch.check(deleted(entries), json_output=json_output, metrics=edited))
    assert check_without_notices(real, as_json=json_output) == check_without_notices(
        oracle, as_json=json_output
    )


def test_check_line_positions_follow_unreadable_line_statements_left_out_and_model_lines(scratch):
    entries = [
        "not json",
        CHECK_OVERFLOWING,
        [request(L, model={"stringValue": ["m"]}), completed(L, agent_type=O)],
    ]
    output = finished(scratch.check(entries, metrics=metrics_text((L, 0.25))))
    lines = output.splitlines()
    assert lines[0] == UNREADABLE_LOGS
    assert lines[1] == CHECK_LEFT_OUT_COST.format(session="B")
    assert lines[2] == CHECK_MODELS_NOTICE.format(session=None)
    assert lines[3].startswith("ka-telemetry could not use some requests' session.id,")
    assert lines[4] == CHECK_SUBAGENT_NOTICE.format(keys="session.id, agent_type")
    assert lines[5] == METRIC_NOTICE
    broken = [
        [request(BROKEN_ID, cost=BIG), request(BROKEN_ID, cost=BIG)],
        [request("C"), completed("C", agent_type=L)],
    ]
    two_lines = finished(scratch.check(broken)).splitlines()
    assert two_lines[:2] == CHECK_LEFT_OUT_COST.format(session=BROKEN_ID).splitlines()
    assert two_lines[2] == CHECK_SUBAGENT_NOTICE.format(keys="agent_type")


@pytest.mark.parametrize(
    ("entries", "anchor"),
    [
        (["not json", [request("A"), completed(L)]], "skipped_lines"),
        ([CHECK_OVERFLOWING, [request("C"), completed(L)]], "left_out_sessions"),
        ([[request("A", model={"stringValue": ["m"]}), completed(L)]], "models_not_used"),
        ([[request("A", agent=L), completed(L)]], "row_keys_not_used"),
    ],
    ids=["skipped only", "left out", "models", "row keys"],
)
def test_check_json_members_follow_the_last_present_member_and_keep_the_terminal_newline(
    scratch, entries, anchor
):
    output = finished(scratch.check(entries, json_output=True))
    member_after(json.loads(output), anchor, "subagent_keys_not_used")
    assert output.endswith("}\n") and not output.endswith("\n\n")


@pytest.mark.parametrize(
    "entries",
    [
        [[request(7)], [completed(7, agent_type=True)]],
        [[request("A")], [completed("A")]],
    ],
    ids=["numbers and booleans", "text only"],
)
@BOTH_OUTPUTS
def test_check_leaves_streams_it_finished_on_without_a_group_key_notice(
    scratch, entries, json_output
):
    output = finished(scratch.check(entries, json_output=json_output, metrics=metrics_text((7, 1))))
    assert NOTICE_START not in output
    for member in ("subagent_keys_not_used", "metric_keys_not_used", "row_keys_not_used"):
        assert member not in output
    # A numeric agent type is the one thing named here now, whatever else the stream holds.
    numeric = entries[1][0]["agent_type"] is True
    marker = "agent_type_sessions_not_used" if json_output else "session=7 agent_type=True"
    assert (marker in output) == numeric


def test_check_prints_what_it_printed_on_an_empty_missing_or_unreadable_log(scratch):
    for entries in ([], None, ["not json", "{broken"]):
        assert NOTICE_START not in finished(scratch.check(entries))


def test_check_names_a_subagent_key_whatever_the_left_out_sessions_are(scratch):
    entries = [CHECK_OVERFLOWING, [completed("B", agent_type=L)]]
    lines = finished(scratch.check(entries)).splitlines()
    assert lines[0] == CHECK_LEFT_OUT_COST.format(session="B")
    assert lines[1] == CHECK_SUBAGENT_NOTICE.format(keys="agent_type")


@BOTH_OUTPUTS
def test_check_repeated_removals_give_one_line_and_never_a_value(scratch, json_output):
    entries = [[request("A", cost=0.125), completed(SECRET, agent_type=SECRET)]] * 5
    metrics = metrics_text((SECRET, 1), (SECRET, 2))
    output = finished(scratch.check(entries, json_output=json_output, metrics=metrics))
    assert "secret-value" not in output
    if json_output:
        payload = json.loads(output)
        assert payload["subagent_keys_not_used"] == [{"key": "session.id"}, {"key": "agent_type"}]
        assert payload["metric_keys_not_used"] == [{"key": "session.id"}]
        return
    assert sum(item.startswith(NOTICE_START) for item in output.splitlines()) == 2


# ── Added by the code-integrity review: CP-840's cost, and CP-841 scratch by scratch ─────────────
# change_spec.md CP-840 has every place assert "the cost: `Total cost_usd: 0.500000`
# (`"total_cost_usd": 0.5`) in `agents`, and `A`'s totals-check line with `log_cost_usd=0.500000`
# (`"log_cost_usd": 0.5`) in both commands"; the place-by-place tests above leave most of it out.
# CP-841 adds `G`'s text values "to each of CP-840's scratches" and compares `G`'s row, subagent
# row and totals-check line or entry with `G` alone; the test above does it on one combined stream
# and, in text, leaves out the label line under `G`'s row.


def cp840_scratch(place: str, shape: str) -> tuple[list, str | None, tuple[str, ...]]:
    """CP-840's scratch for `place`: its entries, its metrics and the options it runs with."""
    held = STRUCTURED[shape]
    if place == "label":
        return [[request("A", **{"team.a": held})]], None, TEAM
    if place == "subagent session.id":
        return [[request("A")], [completed(held, agent_type="general-purpose")]], None, ()
    if place == "subagent agent_type":
        return [[request("A")], [completed("A", agent_type=held)]], None, ()
    return [[request("A")]], metrics_text((held, 0.5)), ()


CP840 = [
    ("agents", "label"),
    ("agents", "subagent session.id"),
    ("agents", "subagent agent_type"),
    ("agents", "metric session.id"),
    ("check", "subagent session.id"),
    ("check", "subagent agent_type"),
    ("check", "metric session.id"),
]
CP840_CASES = pytest.mark.parametrize(
    ("command", "place"), CP840, ids=[f"{command} {place}" for command, place in CP840]
)


@CP840_CASES
@SHAPES
@BOTH_OUTPUTS
def test_every_place_keeps_the_requests_cost_in_every_total_it_states(
    scratch, command, place, shape, json_output
):
    entries, metrics, options = cp840_scratch(place, shape)
    output = finished(
        scratch.run(command, entries, *options, json_output=json_output, metrics=metrics)
    )
    if json_output:
        payload = json.loads(output)
        (check,) = [item for item in payload["metrics_check"] if item["session_id"] == "A"]
        assert check["log_cost_usd"] == 0.5
        if command == "agents":
            assert payload["total_cost_usd"] == 0.5
        return
    assert totals_check_line(output, "A").startswith("  session=A  log_cost_usd=0.500000  ")
    if command == "agents":
        assert "Total cost_usd: 0.500000" in output.splitlines()


def g_pieces(output: str, *, as_json: bool) -> tuple:
    """`G`'s row (with the lines under it), subagent row and totals-check line or entry."""
    if as_json:
        payload = json.loads(output)
        return tuple(
            [item for item in payload.get(table) or [] if item["session_id"] == "G"]
            for table in ("rows", "subagent_rows", "metrics_check")
        )
    lines = output.splitlines()
    row: list[str] = []
    under_row = False
    for item in lines:
        if item.startswith("  session=G workflow_run_id="):
            under_row = True
        elif not item.startswith("    "):
            under_row = False
        if under_row:
            row.append(item)
    subagent = [item for item in lines if item.startswith("  session=G agent_type=")]
    return row, subagent, [item for item in lines if item.startswith("  session=G  ")]


G_ENTRIES = [
    [request("G", cost=0.25, **{"team.a": "t"})],
    [completed("G", agent_type="explore")],
]


@CP840_CASES
@SHAPES
@BOTH_OUTPUTS
def test_a_text_valued_session_beside_each_scratch_prints_as_it_prints_alone(
    scratch, command, place, shape, json_output
):
    entries, metrics, options = cp840_scratch(place, shape)
    g_metrics = metrics_text(("G", 0.25))
    beside_metrics = g_metrics if metrics is None else metrics + g_metrics
    beside = [*entries, *G_ENTRIES]
    both = finished(
        scratch.run(command, beside, *options, json_output=json_output, metrics=beside_metrics)
    )
    alone = finished(
        scratch.run(command, G_ENTRIES, *options, json_output=json_output, metrics=g_metrics)
    )
    row, subagent, check = g_pieces(alone, as_json=json_output)
    assert check, alone  # both commands print G's totals-check line or entry
    if command == "agents":
        assert row and subagent, alone
        if options and not json_output:
            assert "    team: team.a=t" in row  # the label line under G's row is compared too
    assert g_pieces(both, as_json=json_output) == (row, subagent, check)
