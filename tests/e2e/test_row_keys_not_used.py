"""`ka-telemetry agents` and `check` finish, and say which row keys they could not use.

A request holds four row keys: `session.id`, `workflow.run_id`, `query_source` and `agent.name`.
When one of them is a list or an object the command cannot group the request, and used to end in a
traceback. It now reads the request as if that key were absent, counts it everywhere the same
request would be counted, and names the keys it could not use: one line in text, one
`row_keys_not_used` member in `--json`.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry <command> --dir <scratch>` entry point, asserting exit code, standard
error and the exact output. The oracle for almost every case is the same command on the same
stream with the unusable keys deleted, which is how the behaviour is defined.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
ROW_KEYS = ("session.id", "workflow.run_id", "query_source", "agent.name")
LISTED = {"stringValue": ["s"]}
OBJECTED = {"stringValue": {"n": "s"}}
STRUCTURED = {"list": LISTED, "object": OBJECTED}
# What a row prints for each key, and how `--json` spells it.
TEXT_NAME = {
    "session.id": "session",
    "workflow.run_id": "workflow_run_id",
    "query_source": "query_source",
    "agent.name": "agent",
}
JSON_NAME = {
    "session.id": "session_id",
    "workflow.run_id": "workflow_run_id",
    "query_source": "query_source",
    "agent.name": "agent_name",
}
# The words are change_text.md's, verbatim: the one line of `agents`, and the two of `check`.
NOTICE = (
    "ka-telemetry could not use some requests' {keys}, because those values are lists or objects "
    "rather than text; it counts those requests as if those values were absent."
)
CHECK_SESSION_NOTICE = (
    "ka-telemetry could not use some requests' {keys}, because those values are lists or objects "
    "rather than text; it counts those requests as if those values were absent, so a request "
    "whose session.id it could not use is in no session's line of the totals check."
)
NOTICE_START = "ka-telemetry could not use some requests' "
FIRST_LINE = "{rows} agent row(s), {skipped} unreadable line(s) skipped."
# The product's existing sentences, which the new line follows.
MODELS_NOTICE = (
    "Session {session}'s requests are counted in this report, but some of their models are not "
    "text, so ka-telemetry could not use those models and does not list them."
)
LEFT_OUT_COST = (
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)
BIG = 1e308


def notice_of(keys: list[str]) -> str:
    return NOTICE.format(keys=", ".join(keys))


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


def request(
    session="A", *, cost=0.5, agent="x", model="m", run=None, source=None, **more
) -> dict:
    """One `api_request` as a mapping of attribute to value; `None` leaves the attribute off."""
    record = {
        "event.name": "api_request",
        "session.id": session,
        "workflow.run_id": run,
        "query_source": source,
        "agent.name": agent,
        "model": model,
        "cost_usd": cost,
    }
    record.update(more)
    return {key: value for key, value in record.items() if value is not None}


def held(key: str, shape: dict, **fields) -> dict:
    """The one-record scratch of the proof: session `A`, cost 0.5, agent `x`, model `m`, with `key`
    held as `shape`."""
    return request(**{"session": "A", "agent": "x", **fields}) | {key: shape}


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


def structured(value) -> bool:
    return isinstance(value, dict) and any(isinstance(v, (list, dict)) for v in value.values())


def deleted(entries: list) -> list:
    """`entries` with each structured row key deleted from its `api_request` record."""

    def edit(record: dict) -> dict:
        if record.get("event.name") != "api_request":
            return record
        return {k: v for k, v in record.items() if not (k in ROW_KEYS and structured(v))}

    return [item if isinstance(item, str) else [edit(r) for r in item] for item in entries]


def lines_of(entries: list) -> list[str]:
    return [item if isinstance(item, str) else line(*item) for item in entries]


def run(home: Path, command: str, *argv: str) -> subprocess.CompletedProcess[str]:
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    return base_command_result(subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", str(home / ".ka-telemetry")]
        + list(argv),
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(PRODUCT_ROOT)},
    ), cwd=home)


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
        logs = home / ".ka-telemetry" / "logs.jsonl"
        if entries is not None:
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


def stopped(done: subprocess.CompletedProcess) -> None:
    """The command stops where it always stopped: it fails, and prints nothing."""
    assert done.returncode != 0
    assert done.stdout == ""


def row_text(session, run_id, source, agent, *, requests=1, cost="0.500000") -> str:
    return (
        f"  session={session} workflow_run_id={run_id} query_source={source} agent={agent}"
        f"  requests={requests}  models=m  cost_usd={cost}"
    )


def without_notice(output: str, *, as_json: bool) -> str:
    """`output` less the one line or member this change adds, nothing else touched."""
    if as_json:
        payload = json.loads(output)
        del payload["row_keys_not_used"]
        return json.dumps(payload, indent=2) + "\n"
    kept = [item for item in output.splitlines(keepends=True) if NOTICE_START not in item]
    assert len(kept) == len(output.splitlines()) - 1, output
    return "".join(kept)


def member_after(payload: dict, anchor: str) -> None:
    keys = list(payload)
    assert keys[keys.index(anchor) + 1] == "row_keys_not_used", keys


def fingerprint(output: str) -> str:
    return hashlib.sha256(output.encode()).hexdigest()


def totals_check_lines(output: str, session: str) -> list[str]:
    return [item for item in output.splitlines() if item.startswith(f"  session={session}  ")]


def metrics_line(session: str, cost: float) -> str:
    """One `metrics.jsonl` line holding a cost data point for `session`."""
    point = {"attributes": [{"key": "session.id", "value": envelope(session)}], "asDouble": cost}
    metric = {"name": "claude_code.cost.usage", "sum": {"dataPoints": [point]}}
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"body": export}) + "\n"


# What `agents` and `check` printed at the base, 777ea28, on the streams this change must leave as
# they were (CP-824, CP-827): the sha256 of standard output, the scratch home written `<home>`.
# Captured by running these streams through the base's own entry point in a fresh clone.
BASELINE: dict[str, str] = {
    "agents | numeric and boolean keys | text": (
        "df4f5cb769b3ddcf8e1ac606b01650a1e892e75b72b45d91b489b04a81c0b3c1"
    ),
    "agents | numeric and boolean keys | json": (
        "c56022b73fcfc6e0a850a1b5e07500cf01c4d046e35c1080c1e7d4db00c51ff6"
    ),
    "agents | text keys | text": (
        "8a0bb6770697acfc588df4795683b07b690e4ff593ea9e2bfa0e6350572350cf"
    ),
    "agents | text keys | json": (
        "4871f3caf99260b403b4c6a12e27ec79af60bc5d732b52f61d6cbc6dd25550f6"
    ),
    "agents | missing keys | text": (
        "0d10202ff12a210e9f98ace01c6e36298cee65875e972954477645ac3bcb6ae9"
    ),
    "agents | missing keys | json": (
        "becec66646c0c94356b4f5d5a375002a77c6f0063b6be693b6aa565d180b9b6d"
    ),
    "agents | decoded-null keys | text": (
        "0d10202ff12a210e9f98ace01c6e36298cee65875e972954477645ac3bcb6ae9"
    ),
    "agents | decoded-null keys | json": (
        "becec66646c0c94356b4f5d5a375002a77c6f0063b6be693b6aa565d180b9b6d"
    ),
    "agents | a structured resource session only | text": (
        "e65cb8d7971a7df53400d35ee73f8a1fe1165d1f57dc6969639ccf7129127b97"
    ),
    "agents | a structured resource session only | json": (
        "a105b20a6cd6193a4b70af76bce5e8eb2f0f51c35aea25d24570542d08dc0eae"
    ),
    "agents | an event that is not a request | text": (
        "133bba4b5b98d8b02697e88c0105b6e0e4d121dfeab2449ee321936ca96d772a"
    ),
    "agents | an event that is not a request | json": (
        "f70e605598f500ec6bdfac0c53e258d15d2804296d6cb0f4a122a92deb10dc9a"
    ),
    "agents | G alone | text": (
        "df1ad1266e442fb6b9ca6dc1c26435cd69f2c35bf6031ed0440571cf262fa0ab"
    ),
    "agents | G alone | json": (
        "b4653bb1303a1de7b908b4b75b04bb1ff5cf9569f516d02d6ebdfc9033a66b5b"
    ),
    "check | numeric and boolean keys | text": (
        "8232c30e8d879905b804e4e7851ac34617742c49786f1e2b1fe9d89a366f445e"
    ),
    "check | numeric and boolean keys | json": (
        "9f0c1752c246d265c4f89b3002f16ac1fa5122173e59f387b470607c7ad0d8a7"
    ),
    "check | text keys | text": (
        "8be59b80a057b76adbc2d962b0881a6a4b0459062e830d2cb97e637b3ccef20c"
    ),
    "check | text keys | json": (
        "386ce55edbd86ff6d3e97140cfd8541813e41f748874164c0f27f314bb6f2774"
    ),
    "check | missing keys | text": (
        "0d22e95cdc7279861298c25c3078c04db505b97d380624814f5d86d0e47d847e"
    ),
    "check | missing keys | json": (
        "4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9"
    ),
    "check | decoded-null keys | text": (
        "0d22e95cdc7279861298c25c3078c04db505b97d380624814f5d86d0e47d847e"
    ),
    "check | decoded-null keys | json": (
        "4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9"
    ),
    "check | a structured resource session only | text": (
        "0d22e95cdc7279861298c25c3078c04db505b97d380624814f5d86d0e47d847e"
    ),
    "check | a structured resource session only | json": (
        "4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9"
    ),
    "check | an event that is not a request | text": (
        "8be59b80a057b76adbc2d962b0881a6a4b0459062e830d2cb97e637b3ccef20c"
    ),
    "check | an event that is not a request | json": (
        "386ce55edbd86ff6d3e97140cfd8541813e41f748874164c0f27f314bb6f2774"
    ),
    "check | G alone | text": (
        "47ed442ef1bc4616ab9ecd26475e5b55ca6f03c04c36e6000e27b88e77e17aa3"
    ),
    "check | G alone | json": (
        "82bdf0d72627c11857242d2b243fa4dcbcfb5c9382324ea922e29454a3781cab"
    ),
}


# ── `agents`: the proof, key by key ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", ROW_KEYS)
@pytest.mark.parametrize("shape", STRUCTURED)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_finishes_on_each_structured_row_key(scratch, key, shape, json_output):
    done = scratch.agents([[held(key, STRUCTURED[shape])]], json_output=json_output)
    output = finished(done)
    if json_output:
        payload = json.loads(output)
        member_after(payload, "skipped_lines")
        assert payload["row_keys_not_used"] == [{"key": key}]
        (row,) = payload["rows"]
        assert row[JSON_NAME[key]] is None
        assert (row["request_count"], row["cost_usd"]) == (1, 0.5)
        assert payload["total_cost_usd"] == 0.5
        return
    lines = output.splitlines()
    assert lines[0] == FIRST_LINE.format(rows=1, skipped=0)
    assert lines[1] == notice_of([key])
    assert output.count(NOTICE_START) == 1
    shown = {"session.id": "A", "workflow.run_id": None, "query_source": None, "agent.name": "x"}
    shown[key] = None
    assert row_text(*shown.values()) in lines
    assert "Total cost_usd: 0.500000" in lines


# ── `agents`: a record that carries text keys prints as it does alone ────────────────────────────

BESIDE = request("G", cost=0.25, agent="x", run="r", source="q")
BESIDE_ROW = row_text("G", "r", "q", "x", cost="0.250000")


@pytest.mark.parametrize("key", ROW_KEYS)
@pytest.mark.parametrize("shape", STRUCTURED)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_prints_a_text_keyed_record_beside_it_as_it_prints_alone(
    scratch, key, shape, json_output
):
    alone = finished(scratch.agents([[BESIDE]], json_output=json_output))
    together = finished(
        scratch.agents([[held(key, STRUCTURED[shape])], [BESIDE]], json_output=json_output)
    )
    # G alone prints byte for byte what the base printed (CP-827).
    assert fingerprint(alone) == BASELINE[f"agents | G alone | {'json' if json_output else 'text'}"]
    if json_output:
        row_of = lambda out: [  # noqa: E731
            r for r in json.loads(out)["rows"] if r["session_id"] == "G"
        ]
        assert row_of(together) == row_of(alone) and len(row_of(alone)) == 1
        entry_of = lambda out: [  # noqa: E731
            e for e in json.loads(out)["metrics_check"] if e["session_id"] == "G"
        ]
        assert entry_of(together) == entry_of(alone) and len(entry_of(alone)) == 1
        assert "row_keys_not_used" not in json.loads(alone)
        return
    assert BESIDE_ROW in alone.splitlines() and BESIDE_ROW in together.splitlines()
    # G's totals-check line in `agents` is the one G alone gets, too.
    assert totals_check_lines(together, "G") == totals_check_lines(alone, "G")
    assert len(totals_check_lines(alone, "G")) == 1
    assert NOTICE_START not in alone
    assert alone.splitlines()[0] == FIRST_LINE.format(rows=1, skipped=0)


# ── `agents`: the output is the edited stream's, plus the line ───────────────────────────────────

L, O = LISTED, OBJECTED
EDITED_STREAMS = {
    "each key alone": [[held(key, L)] for key in ROW_KEYS],
    "a row that merges with a record carrying none": [
        [request("A", cost=0.25, agent=L), request("A", cost=0.5, agent=None)]
    ],
    "two keys in one record": [[request(L, agent=O)]],
    "keys across records, in the fixed order": [
        [request("A", agent=L)],
        [request("B", source=O)],
        [request("C", run=L)],
        [request(O, agent=O)],
    ],
    "one key on many records": [[request("A", agent=L, cost=0.125)] * 5],
    "other event and a metric-free completed record": [
        [request("A", agent=L)],
        [{"event.name": "subagent_completed", "session.id": "A", "agent_type": "general"}],
        "not json",
    ],
    "an intValue list": [[request({"intValue": [1]})]],
}


@pytest.mark.parametrize("name", EDITED_STREAMS)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_output_equals_the_edited_stream_output_plus_the_notice(
    scratch, name, json_output
):
    entries = EDITED_STREAMS[name]
    repaired = finished(scratch.agents(entries, json_output=json_output))
    expected = finished(scratch.agents(deleted(entries), json_output=json_output))
    assert without_notice(repaired, as_json=json_output) == expected
    if not json_output:
        assert repaired.count(NOTICE_START) == 1


# A metrics file that is absent, one that is read, and one whose only line cannot be read.
METRICS_OUTCOMES = {
    "absent": None,
    "read": metrics_line("A", 0.75),
    "unreadable": "not json\n",
}
METRICS_STREAM = [[request("A", agent=L, cost=0.25), request("A", agent=None, cost=0.5)]]


@pytest.mark.parametrize("outcome", METRICS_OUTCOMES)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_output_equals_the_edited_stream_output_with_each_metrics_outcome(
    scratch, outcome, json_output
):
    metrics = METRICS_OUTCOMES[outcome]
    repaired = finished(scratch.agents(METRICS_STREAM, json_output=json_output, metrics=metrics))
    expected = finished(
        scratch.agents(deleted(METRICS_STREAM), json_output=json_output, metrics=metrics)
    )
    assert without_notice(repaired, as_json=json_output) == expected
    if outcome == "read" and not json_output:
        (check,) = totals_check_lines(repaired, "A")
        assert "log_cost_usd=0.750000" in check and "no metric export" not in check


def test_agents_names_each_key_once_in_the_fixed_order(scratch):
    entries = EDITED_STREAMS["keys across records, in the fixed order"]
    text = finished(scratch.agents(entries))
    assert notice_of(list(ROW_KEYS)) in text.splitlines()
    payload = json.loads(finished(scratch.agents(entries, json_output=True)))
    assert payload["row_keys_not_used"] == [{"key": key} for key in ROW_KEYS]
    merging = EDITED_STREAMS["a row that merges with a record carrying none"]
    merged = finished(scratch.agents(merging))
    assert row_text("A", None, None, None, requests=2, cost="0.750000") in merged.splitlines()
    assert "Total cost_usd: 0.750000" in merged.splitlines()


# ── `agents`: --where, --prefix and --compare read the edited stream ─────────────────────────────

OPTION_STREAM = [
    [request(L, cost=0.5, **{"team.a": "t"})],
    [request("G", cost=0.25, run="r", source="q")],
    [request("A", agent=L, cost=0.125), request("A", agent="y", cost=0.0625)],
]
OPTION_SETS = {
    "where on the session that lost its id": ("--where", "session.id=G"),
    "where on an agent": ("--where", "agent.name=x"),
    "compare on the agent": ("--compare", "agent.name", "x", "y"),
    "prefix": ("--prefix", "team"),
    "a filter that matches nothing": ("--where", "session.id=nobody"),
    "a filter on a removed key": ("--where", "agent.name=None"),
    "a comparison of a removed key": ("--compare", "session.id", "A", "G"),
    "where and prefix": ("--prefix", "team", "--where", "team.a=t"),
}


@pytest.mark.parametrize("options", OPTION_SETS.values(), ids=OPTION_SETS.keys())
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_where_prefix_and_compare_read_the_edited_stream(scratch, options, json_output):
    repaired = finished(scratch.agents(OPTION_STREAM, *options, json_output=json_output))
    expected = finished(
        scratch.agents(deleted(OPTION_STREAM), *options, json_output=json_output)
    )
    assert without_notice(repaired, as_json=json_output) == expected
    keys = ["session.id", "agent.name"]  # named from the whole stream, whatever the options select
    if json_output:
        assert json.loads(repaired)["row_keys_not_used"] == [{"key": key} for key in keys]
    else:
        assert notice_of(keys) in repaired.splitlines()


# ── `agents`: a model notice comes before the line ───────────────────────────────────────────────


def test_agents_model_notice_precedes_the_row_key_notice(scratch):
    entries = [[request(L, model={"stringValue": ["m"]})]]
    text = finished(scratch.agents(entries)).splitlines()
    assert text[0] == FIRST_LINE.format(rows=1, skipped=0)
    assert text[1] == MODELS_NOTICE.format(session=None)
    assert text[2] == notice_of(["session.id"])
    payload = json.loads(finished(scratch.agents(entries, json_output=True)))
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1 :][:2] == ["models_not_used", "row_keys_not_used"]
    assert payload["models_not_used"] == [{"session_id": None}]


def test_agents_groups_models_after_the_row_key_is_removed(scratch):
    entries = [[request(L, model="m"), request(None, model=7)]]
    repaired = finished(scratch.agents(entries))
    expected = finished(scratch.agents(deleted(entries)))
    # The removed session.id puts both requests in the missing identity, which the model rule
    # leaves out; evidence that belongs only to a left-out identity is not named.
    assert repaired == expected
    assert NOTICE_START not in repaired
    assert LEFT_OUT_MODELS_NONE in repaired


LEFT_OUT_MODELS_NONE = (
    "Session None's requests are left out of this report: some of their models are text and "
    "some are not, so ka-telemetry could not compare them."
)


# ── `agents`: a key removed only from a left-out session is not named ────────────────────────────

OVERFLOWING_B = [request("B", agent=L, cost=BIG), request("B", agent="x", cost=BIG)]


def test_agents_names_no_key_that_was_removed_only_from_a_left_out_session(scratch):
    text = finished(scratch.agents([OVERFLOWING_B]))
    assert LEFT_OUT_COST.format(session="B") in text.splitlines()
    assert NOTICE_START not in text
    payload = json.loads(finished(scratch.agents([OVERFLOWING_B], json_output=True)))
    assert [item["session_id"] for item in payload["left_out_sessions"]] == ["B"]
    assert "row_keys_not_used" not in payload


def test_agents_names_a_key_a_retained_session_also_lost(scratch):
    entries = [OVERFLOWING_B, [request("C", agent=O)]]
    text = finished(scratch.agents(entries)).splitlines()
    assert LEFT_OUT_COST.format(session="B") in text and notice_of(["agent.name"]) in text
    payload = json.loads(finished(scratch.agents(entries, json_output=True)))
    member_after(payload, "left_out_sessions")
    assert payload["row_keys_not_used"] == [{"key": "agent.name"}]


def test_agents_names_only_the_keys_of_the_sessions_it_keeps(scratch):
    other_left_out = [request("D", cost=BIG), request("D", agent="y", cost=BIG)]
    entries = [OVERFLOWING_B, other_left_out, [request("C", source=L)]]
    text = finished(scratch.agents(entries)).splitlines()
    assert LEFT_OUT_COST.format(session="D") in text
    assert notice_of(["query_source"]) in text


def test_agents_does_not_name_a_left_out_missing_identity_group(scratch):
    entries = [[request(L, cost=BIG), request(None, agent="x", cost=BIG)]]
    text = finished(scratch.agents(entries))
    assert LEFT_OUT_COST.format(session=None) in text.splitlines()
    assert NOTICE_START not in text


def test_agents_names_a_key_removed_from_a_session_it_excluded_without_naming(scratch):
    entries = [OVERFLOWING_B, [request("A")]]
    text = finished(scratch.agents(entries, "--where", "session.id=A")).splitlines()
    assert not any("left out" in item for item in text)  # B is excluded, and not named left out
    assert notice_of(["agent.name"]) in text


# A session id is the stream's text, and may hold a line break: its left-out sentence then takes
# two lines of the output, and the line still follows the whole of it (CP-821).
BROKEN_ID = "a\nb"


def test_agents_line_follows_a_left_out_sentence_that_takes_two_lines(scratch):
    entries = [
        [request(BROKEN_ID, cost=BIG), request(BROKEN_ID, cost=BIG)],
        [request("C", agent=L)],
    ]
    repaired = finished(scratch.agents(entries))
    left_out = LEFT_OUT_COST.format(session=BROKEN_ID)
    first = FIRST_LINE.format(rows=1, skipped=0)
    assert repaired.startswith(f"{first}\n{left_out}\n{notice_of(['agent.name'])}\n"), repaired
    expected = finished(scratch.agents(deleted(entries)))
    assert without_notice(repaired, as_json=False) == expected


# ── `agents`: where the line goes ────────────────────────────────────────────────────────────────

NOISY = [
    "not json",
    [request("B", cost=BIG), request("B", agent="y", cost=BIG)],
    [request(L, model={"stringValue": ["m"]}), request("A", agent=O)],
    "{broken",
]


def test_agents_notice_position_with_unreadable_lines_left_out_and_model_lines(scratch):
    text = finished(scratch.agents(NOISY)).splitlines()
    assert text[0] == FIRST_LINE.format(rows=2, skipped=2)
    assert text[1] == LEFT_OUT_COST.format(session="B")
    assert text[2] == MODELS_NOTICE.format(session=None)
    assert text[3] == notice_of(["session.id", "agent.name"])


@pytest.mark.parametrize(
    ("entries", "anchor"),
    [
        (["not json", [request("A", agent=L)]], "skipped_lines"),
        ([OVERFLOWING_B, [request("C", agent=L)]], "left_out_sessions"),
        ([[request("A", agent=L, model={"stringValue": ["m"]})]], "models_not_used"),
        (NOISY, "models_not_used"),
    ],
    ids=["skipped only", "left out", "models", "all three"],
)
def test_agents_json_member_follows_the_last_of_the_existing_members(scratch, entries, anchor):
    payload = json.loads(finished(scratch.agents(entries, json_output=True)))
    member_after(payload, anchor)


def test_agents_repeated_removals_give_one_line_and_never_a_value(scratch):
    entries = [[request("A", agent=L, cost=0.25)] * 4, [request("B", agent=O, cost=0.25)] * 3]
    text = finished(scratch.agents(entries))
    assert text.count(NOTICE_START) == 1 and '"s"' not in text and "['s']" not in text
    payload = json.loads(finished(scratch.agents(entries, json_output=True)))
    assert payload["row_keys_not_used"] == [{"key": "agent.name"}]


def test_agents_names_nothing_when_nothing_was_removed(scratch):
    text = finished(scratch.agents([[request("A")]]))
    assert NOTICE_START not in text
    as_json = finished(scratch.agents([[request("A")]], json_output=True))
    assert "row_keys_not_used" not in json.loads(as_json)


# ── `agents`: streams it finished on print what they printed ─────────────────────────────────────

UNCHANGED_STREAMS = {
    "numeric and boolean keys": [[request(7, agent=True, run=1.5, source=False)]],
    "text keys": [[request("A", run="r", source="q")]],
    "missing keys": [[request(None, agent=None)]],
    "decoded-null keys": [[request({"stringValue": None}, agent={})]],
    "a structured resource session only": [[request(None)]],
    "an event that is not a request": [
        [request("A")],
        [{"event.name": "other", **{key: L for key in ROW_KEYS if key != "session.id"}}],
    ],
}


def unchanged_lines(name: str) -> list[str]:
    entries = UNCHANGED_STREAMS[name]
    resource = {"session.id": L} if "resource" in name else None
    return [item if isinstance(item, str) else line(*item, resource=resource) for item in entries]


@pytest.mark.parametrize("name", UNCHANGED_STREAMS)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_leaves_streams_it_finished_on_unchanged(scratch, name, json_output):
    output = finished(scratch.agents(unchanged_lines(name), json_output=json_output))
    assert NOTICE_START not in output and "row_keys_not_used" not in output
    # Byte for byte what the base printed on the same stream (CP-824).
    assert fingerprint(output) == BASELINE[f"agents | {name} | {'json' if json_output else 'text'}"]
    if not json_output and name == "numeric and boolean keys":
        row = row_text(7, 1.5, False, True)
        assert row in output.splitlines()


def test_agents_prints_what_it_printed_on_an_empty_missing_or_unreadable_log(scratch):
    empty = finished(scratch.agents([]))
    assert empty.splitlines()[0] == FIRST_LINE.format(rows=0, skipped=0)
    unreadable = finished(scratch.agents(["not json", "{broken"]))
    assert unreadable.splitlines()[0] == FIRST_LINE.format(rows=0, skipped=2)
    absent = scratch.agents(None)
    assert absent.returncode == 0 and NOTICE_START not in absent.stdout


# ── `agents`: what the old stop-test held now finishes ───────────────────────────────────────────


def test_agents_finishes_on_the_three_streams_the_old_stop_test_held(scratch):
    prefix_label = [[request("A", **{"team.a": L})]]
    assert "team.a" in finished(scratch.agents(prefix_label, "--prefix", "team"))
    on_completed = [
        [request("A")],
        [{"event.name": "subagent_completed", "session.id": L, "agent_type": "general"}],
    ]
    assert "session=None" in finished(scratch.agents(on_completed))
    metric = {
        "name": "claude_code.cost.usage",
        "sum": {"dataPoints": [{"attributes": [{"key": "session.id", "value": L}], "asDouble": 1}]},
    }
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    output = finished(scratch.agents([[request("A")]], metrics=json.dumps({"body": export}) + "\n"))
    assert "no metric export" in output


# ── `check`: the proof, key by key ───────────────────────────────────────────────────────────────

CHECK_MODELS_NOTICE = (
    "Session {session}'s requests are counted in the totals check, but some of their models are "
    "not text, so ka-telemetry could not use those models."
)
CHECK_LEFT_OUT_COST = (
    "Session {session}'s requests are left out of the totals check: "
    "ka-telemetry could not add up their cost_usd values."
)
UNREADABLE_LOGS = "Unreadable lines in logs.jsonl, skipped and left out of the totals check: 1."
NO_SESSIONS = "  No sessions to check."


def check_notice_of(keys: list[str]) -> str:
    template = CHECK_SESSION_NOTICE if "session.id" in keys else NOTICE
    return template.format(keys=", ".join(keys))


def check_line(session: str, cost: str) -> str:
    return f"  session={session}  log_cost_usd={cost}  no metric export"


@pytest.mark.parametrize("key", ROW_KEYS)
@pytest.mark.parametrize("shape", STRUCTURED)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_finishes_on_each_structured_row_key(scratch, key, shape, json_output):
    done = scratch.check([[held(key, STRUCTURED[shape])]], json_output=json_output)
    output = finished(done)
    if json_output:
        assert output.endswith("}\n")
        payload = json.loads(output)
        member_after(payload, "skipped_lines")
        assert payload["row_keys_not_used"] == [{"key": key}]
        if key == "session.id":
            assert payload["metrics_check"] == []
        else:
            (entry,) = payload["metrics_check"]
            assert (entry["session_id"], entry["log_cost_usd"]) == ("A", 0.5)
        return
    lines = output.splitlines()
    assert check_notice_of([key]) in lines
    assert lines[0] == check_notice_of([key])
    assert output.count(NOTICE_START) == 1
    if key == "session.id":
        assert NO_SESSIONS in lines
    else:
        assert any(item.startswith("  session=A  log_cost_usd=0.500000") for item in lines)


# ── `check`: a record that carries text keys prints as it does alone ─────────────────────────────


@pytest.mark.parametrize("key", ROW_KEYS)
@pytest.mark.parametrize("shape", STRUCTURED)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_prints_a_text_keyed_record_beside_it_as_it_prints_alone(
    scratch, key, shape, json_output
):
    alone = finished(scratch.check([[BESIDE]], json_output=json_output))
    together = finished(
        scratch.check([[held(key, STRUCTURED[shape])], [BESIDE]], json_output=json_output)
    )
    assert NOTICE_START not in alone and "row_keys_not_used" not in alone
    # G alone prints byte for byte what the base printed (CP-827).
    assert fingerprint(alone) == BASELINE[f"check | G alone | {'json' if json_output else 'text'}"]
    if json_output:
        entry_of = lambda out: [  # noqa: E731
            e for e in json.loads(out)["metrics_check"] if e["session_id"] == "G"
        ]
        assert entry_of(together) == entry_of(alone) and len(entry_of(alone)) == 1
        return
    mine = lambda out: [i for i in out.splitlines() if i.startswith("  session=G")]  # noqa: E731
    assert mine(together) == mine(alone) and len(mine(alone)) == 1


# ── `check`: the output is the edited stream's, plus the line ────────────────────────────────────


@pytest.mark.parametrize("name", EDITED_STREAMS)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_output_equals_the_edited_stream_output_plus_the_notice(scratch, name, json_output):
    entries = EDITED_STREAMS[name]
    repaired = finished(scratch.check(entries, json_output=json_output))
    expected = finished(scratch.check(deleted(entries), json_output=json_output))
    assert without_notice(repaired, as_json=json_output) == expected
    if not json_output:
        assert repaired.count(NOTICE_START) == 1


@pytest.mark.parametrize("outcome", METRICS_OUTCOMES)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_output_equals_the_edited_stream_output_with_each_metrics_outcome(
    scratch, outcome, json_output
):
    metrics = METRICS_OUTCOMES[outcome]
    repaired = finished(scratch.check(METRICS_STREAM, json_output=json_output, metrics=metrics))
    expected = finished(
        scratch.check(deleted(METRICS_STREAM), json_output=json_output, metrics=metrics)
    )
    assert without_notice(repaired, as_json=json_output) == expected
    if outcome == "read" and not json_output:
        (check,) = totals_check_lines(repaired, "A")
        assert "log_cost_usd=0.750000" in check and "no metric export" not in check


def test_check_names_each_key_once_in_the_fixed_order(scratch):
    entries = EDITED_STREAMS["keys across records, in the fixed order"]
    assert check_notice_of(list(ROW_KEYS)) in finished(scratch.check(entries)).splitlines()
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["row_keys_not_used"] == [{"key": key} for key in ROW_KEYS]


def test_check_uses_the_session_id_message_only_when_session_id_is_named(scratch):
    with_session = finished(scratch.check([[request(L, agent=L)]])).splitlines()
    assert CHECK_SESSION_NOTICE.format(keys="session.id, agent.name") in with_session
    without = finished(scratch.check([[request("A", agent=L)]])).splitlines()
    assert NOTICE.format(keys="agent.name") in without
    assert not any("totals check." in item and NOTICE_START in item for item in without)


# ── `check`: a model notice comes before the line ────────────────────────────────────────────────


def test_check_model_notice_precedes_the_row_key_notice(scratch):
    entries = [[request(L, model={"stringValue": ["m"]})]]
    text = finished(scratch.check(entries)).splitlines()
    assert text[0] == CHECK_MODELS_NOTICE.format(session=None)
    assert text[1] == check_notice_of(["session.id"])
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1 :][:2] == ["models_not_used", "row_keys_not_used"]


CHECK_LEFT_OUT_MODELS_NONE = (
    "Session None's requests are left out of the totals check: "
    "some of their models are text and some are not, so ka-telemetry could not compare them."
)


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_groups_models_after_the_row_key_is_removed(scratch, json_output):
    entries = [[request(L, model="m"), request(None, model=7)]]
    repaired = finished(scratch.check(entries, json_output=json_output))
    expected = finished(scratch.check(deleted(entries), json_output=json_output))
    # The removed session.id puts both requests in the missing identity, whose text and scalar
    # models `check` cannot compare, so it leaves that identity out; nothing else is named.
    assert repaired == expected
    if json_output:
        payload = json.loads(repaired)
        assert [item["session_id"] for item in payload["left_out_sessions"]] == [None]
        assert "row_keys_not_used" not in payload
    else:
        assert CHECK_LEFT_OUT_MODELS_NONE in repaired.splitlines()
        assert NOTICE_START not in repaired


# ── `check`: it keeps what agents leaves out ─────────────────────────────────────────────────────


def test_check_keeps_its_total_when_a_key_is_removed_from_a_session_agents_leaves_out(scratch):
    text = finished(scratch.check([OVERFLOWING_B])).splitlines()
    assert not any(item.startswith(NOTICE_START) and "left out" in item for item in text)
    assert any(item.startswith("  session=B  log_cost_usd=inf") for item in text)
    assert notice_of(["agent.name"]) in text
    payload = json.loads(finished(scratch.check([OVERFLOWING_B], json_output=True)))
    assert payload["row_keys_not_used"] == [{"key": "agent.name"}]
    assert "left_out_sessions" not in payload


# Session E's two requests share one row once its structured agent.name is gone, and their
# costs then overflow that row: `check` leaves E out.
LEFT_OUT_E = [request("E", agent=L, cost=BIG), request("E", agent=None, cost=BIG)]


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_names_no_key_that_was_removed_only_from_a_left_out_session(scratch, json_output):
    done = finished(scratch.check([LEFT_OUT_E, [request("A")]], json_output=json_output))
    if json_output:
        payload = json.loads(done)
        assert [item["session_id"] for item in payload["left_out_sessions"]] == ["E"]
        assert "row_keys_not_used" not in payload
    else:
        assert CHECK_LEFT_OUT_COST.format(session="E") in done.splitlines()
        assert NOTICE_START not in done


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_names_a_key_a_retained_session_also_lost(scratch, json_output):
    done = finished(scratch.check([LEFT_OUT_E, [request("C", agent=O)]], json_output=json_output))
    if json_output:
        payload = json.loads(done)
        member_after(payload, "left_out_sessions")
        assert payload["row_keys_not_used"] == [{"key": "agent.name"}]
    else:
        lines = done.splitlines()
        assert lines[:2] == [CHECK_LEFT_OUT_COST.format(session="E"), notice_of(["agent.name"])]


def test_check_does_not_name_a_left_out_missing_identity_group(scratch):
    entries = [[request(L, cost=BIG), request(None, cost=BIG)], [request("A")]]
    text = finished(scratch.check(entries))
    assert CHECK_LEFT_OUT_COST.format(session=None) in text.splitlines()
    assert NOTICE_START not in text


# ── `check`: where the line goes ─────────────────────────────────────────────────────────────────

CHECK_NOISY = [
    "not json",
    [request("B", cost=BIG), request("B", agent="y", cost=BIG)],
    [request(L, model={"stringValue": ["m"]}), request("A", agent=O)],
]
# Every statement `check` can print before the line: both unreadable-line statements, a left-out
# session, and a session whose models could not be used.
CHECK_EVERY_STATEMENT = [
    "not json",
    [request("E", cost=BIG), request("E", cost=BIG)],
    [request(L, model={"stringValue": ["m"]}), request("A", agent=O)],
]
UNREADABLE_METRICS = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check: 1."
)


def test_check_notice_position_with_unreadable_lines_left_out_and_model_lines(scratch):
    text = finished(scratch.check(CHECK_NOISY)).splitlines()
    assert text[0] == UNREADABLE_LOGS
    assert text[1] == CHECK_MODELS_NOTICE.format(session=None)
    assert text[2] == check_notice_of(["session.id", "agent.name"])
    every = finished(scratch.check(CHECK_EVERY_STATEMENT, metrics="not json\n")).splitlines()
    assert every[:5] == [
        UNREADABLE_METRICS,
        UNREADABLE_LOGS,
        CHECK_LEFT_OUT_COST.format(session="E"),
        CHECK_MODELS_NOTICE.format(session=None),
        check_notice_of(["session.id", "agent.name"]),
    ]
    metrics_only = finished(scratch.check([[request("A", agent=L)]], metrics="not json\n"))
    assert metrics_only.splitlines()[:2] == [UNREADABLE_METRICS, notice_of(["agent.name"])]
    first = finished(scratch.check([[request("A", agent=L)]])).splitlines()
    assert first[0] == notice_of(["agent.name"])


def test_check_line_follows_a_left_out_sentence_that_takes_two_lines(scratch):
    entries = [
        [request(BROKEN_ID, cost=BIG), request(BROKEN_ID, cost=BIG)],
        [request("C", agent=L)],
    ]
    repaired = finished(scratch.check(entries))
    left_out = CHECK_LEFT_OUT_COST.format(session=BROKEN_ID)
    assert repaired.startswith(f"{left_out}\n{notice_of(['agent.name'])}\n"), repaired
    expected = finished(scratch.check(deleted(entries)))
    assert without_notice(repaired, as_json=False) == expected


@pytest.mark.parametrize(
    ("entries", "anchor"),
    [
        (["not json", [request("A", agent=L)]], "skipped_lines"),
        ([LEFT_OUT_E, [request("C", agent=L)]], "left_out_sessions"),
        ([[request("A", agent=L, model={"stringValue": ["m"]})]], "models_not_used"),
        (CHECK_NOISY, "models_not_used"),
        (CHECK_EVERY_STATEMENT, "models_not_used"),
    ],
    ids=["skipped only", "left out", "models", "all", "every statement"],
)
def test_check_json_member_follows_the_last_of_the_existing_members(scratch, entries, anchor):
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    member_after(payload, anchor)


def test_check_repeated_removals_give_one_line_and_never_a_value(scratch):
    entries = [[request("A", agent=L, cost=0.25)] * 4, [request("B", agent=O, cost=0.25)] * 3]
    text = finished(scratch.check(entries))
    assert text.count(NOTICE_START) == 1 and '"s"' not in text and "['s']" not in text
    payload = json.loads(finished(scratch.check(entries, json_output=True)))
    assert payload["row_keys_not_used"] == [{"key": "agent.name"}]


# ── `check`: streams it finished on print what they printed ──────────────────────────────────────


@pytest.mark.parametrize("name", UNCHANGED_STREAMS)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_leaves_streams_it_finished_on_unchanged(scratch, name, json_output):
    output = finished(scratch.check(unchanged_lines(name), json_output=json_output))
    assert NOTICE_START not in output and "row_keys_not_used" not in output
    # Byte for byte what the base printed on the same stream (CP-824).
    assert fingerprint(output) == BASELINE[f"check | {name} | {'json' if json_output else 'text'}"]


def test_check_prints_what_it_printed_on_an_empty_missing_or_unreadable_log(scratch):
    assert NO_SESSIONS in finished(scratch.check([])).splitlines()
    assert UNREADABLE_LOGS in finished(scratch.check(["not json"])).splitlines()
    absent = scratch.check(None)
    assert absent.returncode == 0 and NOTICE_START not in absent.stdout


# ── `check`: what the old stop-test held now finishes ────────────────────────────────────────────


def test_check_finishes_on_the_streams_the_old_stop_test_held(scratch):
    on_completed = [
        [request("A")],
        [{"event.name": "subagent_completed", "session.id": L, "agent_type": "general"}],
    ]
    assert "subagent_completed records" in finished(scratch.check(on_completed))
    metric = {
        "name": "claude_code.cost.usage",
        "sum": {"dataPoints": [{"attributes": [{"key": "session.id", "value": L}], "asDouble": 1}]},
    }
    export = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    output = finished(scratch.check([[request("A")]], metrics=json.dumps({"body": export}) + "\n"))
    assert "no metric export" in output


# ── Evidence stays bounded however many requests repeat a removed key ────────────────────────────

# Runs one command as a child of a small fresh driver and prints its exit status and the child's
# peak resident set: a child forked from a large process starts from that process's size on Linux,
# so measuring under pytest would set a floor that can hide growth.
MEASURE = """
import resource, subprocess, sys
home, checkout, command = sys.argv[1:]
done = subprocess.run(
    [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", ".ka-telemetry"],
    capture_output=True, text=True, cwd=home, check=False,
    env={"HOME": home, "PYTHONPATH": checkout},
)
print(done.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
"""


def peak_of(tmp_path: Path, command: str, requests: int) -> int:
    home = tmp_path / f"{command}-{requests}"
    (home / ".ka-telemetry").mkdir(parents=True)
    one = line(request("A", agent=LISTED, cost=0.25))
    (home / ".ka-telemetry" / "logs.jsonl").write_text((one + "\n") * requests)
    done = subprocess.run(
        [sys.executable, "-I", "-c", MEASURE, str(home), str(PRODUCT_ROOT), command],
        capture_output=True,
        text=True,
        check=False,
    )
    status, peak = done.stdout.split()
    assert status == "0", done
    return int(peak)


@pytest.mark.parametrize("command", ["agents", "check"])
def test_peak_memory_does_not_grow_with_requests_holding_a_repeated_structured_key(
    tmp_path, command
):
    small = peak_of(tmp_path, command, 2_000)
    large = peak_of(tmp_path, command, 60_000)
    assert large <= 1.5 * small, (command, small, large)
