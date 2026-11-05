"""`ka-telemetry agents` finishes, and names the session, when a `model` is not text.

A request whose `model` is a list or an object used to stop the command; a number or a boolean
model stopped it too where the report printed it as text. The command now reads past such a model,
counts the request in every figure, and names the session in one line (text) or one
`models_not_used` member (`--json`). A report that finished before prints what it printed.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry agents --dir <scratch> ...` entry point, asserting exit code and stderr.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
TEXT = {"stringValue": "m"}
OTHER_TEXT = {"stringValue": "n"}
NUMBER = {"intValue": 7}
BOOLEAN = {"boolValue": True}
LIST_MODEL = {"stringValue": ["m"]}
OBJECT_MODEL = {"stringValue": {"name": "m"}}
STRUCTURED = {"list": LIST_MODEL, "object": OBJECT_MODEL}
FIRST_LINE = "{rows} agent row(s), 0 unreadable line(s) skipped."
# The words are the published sentence in change_text.md.
AGENTS_NOTICE = (
    "Session {session}'s requests are counted in this report, but some of their models are not "
    "text, so ka-telemetry could not use those models and does not list them."
)
LEFT_OUT_MODELS = (
    "Session {session}'s requests are left out of this report: some of their models are text "
    "and some are not, so ka-telemetry could not compare them."
)
LEFT_OUT_COST = (
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)
BIG = 1e308


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def line(
    session: str | None,
    *,
    model: dict | None = TEXT,
    cost: float = 0.5,
    agent: str = "worker",
    event: str = "api_request",
    on_resource: bool = False,
    extra: dict[str, dict] | None = None,
) -> str:
    """One `logs.jsonl` line holding one record. `model=None` leaves the attribute off."""
    attributes = [
        attribute("event.name", {"stringValue": event}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("cost_usd", {"doubleValue": cost}),
    ]
    resource = []
    if model is not None:
        placed_model = attribute("model", model)
        (resource if on_resource else attributes).append(placed_model)
    if session is not None:
        attributes.append(attribute("session.id", {"stringValue": session}))
    attributes += [attribute(name, value) for name, value in (extra or {}).items()]
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": resource}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def home_of(root: Path, name: str, lines: list[str]) -> Path:
    home = root / name
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
    return home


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

    def agents(
        self, lines: list[str], *argv: str, json_output: bool = False
    ) -> subprocess.CompletedProcess:
        self.count += 1
        home = home_of(self.root, f"home{self.count}", lines)
        done = run(home, "agents", *argv, *(["--json"] if json_output else []))
        done.stdout = done.stdout.replace(str(home), "<home>")
        return done

    def check(
        self,
        lines: list[str] | None,
        *argv: str,
        json_output: bool = False,
        metrics: str | None = None,
    ) -> subprocess.CompletedProcess:
        self.count += 1
        home = home_of(self.root, f"home{self.count}", lines or [])
        if lines is None:
            (home / ".ka-telemetry" / "logs.jsonl").unlink()
        if metrics is not None:
            (home / ".ka-telemetry" / "metrics.jsonl").write_text(metrics)
        done = run(home, "check", *argv, *(["--json"] if json_output else []))
        done.stdout = done.stdout.replace(str(home), "<home>")
        return done

    def check_text_and_json(self, lines: list[str], **options) -> tuple[str, dict]:
        text = finished(self.check(lines, **options))
        return text, json.loads(finished(self.check(lines, json_output=True, **options)))

    def agents_text_and_json(self, lines: list[str], *argv: str) -> tuple[str, dict]:
        text = finished(self.agents(lines, *argv))
        return text, json.loads(finished(self.agents(lines, *argv, json_output=True)))


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def finished(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 0, done
    assert done.stderr == ""
    return done.stdout


def notice(session: str | None) -> str:
    return AGENTS_NOTICE.format(session=session)


def row_of(text: str, session: str | None) -> str:
    """The row line of `session` in the printed table."""
    rows = [
        item
        for item in text.splitlines()
        if item.lstrip().startswith(f"session={session} ") and " requests=" in item
    ]
    assert len(rows) == 1, text
    return rows[0]


def member_keys(payload: dict) -> list[str]:
    return list(payload)


def named(payload: dict) -> list[dict]:
    keys = member_keys(payload)
    after = "left_out_sessions" if "left_out_sessions" in payload else "skipped_lines"
    assert keys[keys.index(after) + 1] == "models_not_used", keys
    return payload["models_not_used"]


def without_notices(text: str) -> str:
    kept = [
        item
        for item in text.splitlines(keepends=True)
        if "could not use those models and does not list them" not in item
    ]
    return "".join(kept)


# ── CP-802 – CP-807: a request whose model is not text ───────────────────────────────────────────


@pytest.mark.parametrize("model", [NUMBER, BOOLEAN], ids=["intValue-7", "boolValue-true"])
def test_text_prints_an_all_number_row_and_names_the_session(scratch, model):
    text = finished(scratch.agents([line("A", model=model)]))
    lines = text.splitlines()
    assert lines[0] == FIRST_LINE.format(rows=1)
    assert lines[1] == notice("A")
    assert "models=(none)  cost_usd=0.500000" in lines[2]
    assert lines[2].lstrip().startswith("session=A ")


# What `agents --json` printed for one session `A` with a `cost_usd` of 0.5 and the model
# `{model}`, at b491bd8, written out as the bytes.
NUMBER_MODEL_JSON = (
    '{\n  "unreadable_metric_lines": 0,\n  "metrics_file": {\n    "state": "nothing_received"\n'
    '  },\n  "skipped_lines": 0,\n  "total_cost_usd": 0.5,\n  "rows": [\n    {\n'
    '      "session_id": "A",\n      "workflow_run_id": null,\n      "query_source": null,\n'
    '      "agent_name": "worker",\n      "models": [\n        {model}\n      ],\n'
    '      "request_count": 1,\n      "input_tokens": 0,\n      "output_tokens": 0,\n'
    '      "cache_read_tokens": 0,\n      "cache_creation_tokens": 0,\n      "cost_usd": 0.5,\n'
    '      "duration_ms": 0\n    }\n  ],\n  "subagent_coverage_note": "subagent_completed counts '
    "Agent-tool agents only \\u2014 a Workflow step's own requests (query_source "
    '\\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does '
    'not cover them.",\n  "subagent_rows": [],\n  "metrics_check": [\n    {\n'
    '      "session_id": "A",\n      "log_cost_usd": 0.5,\n      "metric_cost_usd": null,\n'
    '      "within_tolerance": null,\n      "possible_causes": [\n'
    '        "the session may have ended before Claude Code exported a cost metric for it",\n'
    '        "the session may still be running",\n'
    '        "the receiver (ka-telemetry receive) may not have been running when Claude Code sent '
    'the cost metric"\n      ]\n    }\n  ],\n  "cost_estimate_note": "Every cost here is an '
    "estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or "
    'difference of those estimates. None is a bill."\n}\n'
)


@pytest.mark.parametrize("model, shown", [(NUMBER, "7"), (BOOLEAN, "true")], ids=["number", "bool"])
def test_json_on_an_all_number_row_is_unchanged(scratch, model, shown):
    output = finished(scratch.agents([line("A", model=model)], json_output=True))
    assert output == NUMBER_MODEL_JSON.replace("{model}", shown)
    assert "models_not_used" not in output


@pytest.mark.parametrize("structured", list(STRUCTURED.values()), ids=list(STRUCTURED))
def test_a_list_or_object_model_finishes_in_text_and_json(scratch, structured):
    lines = [line("A", model=structured)]
    text = finished(scratch.agents(lines))
    assert text.splitlines()[:2] == [FIRST_LINE.format(rows=1), notice("A")]
    assert "models=(none)  cost_usd=0.500000" in text.splitlines()[2]

    output = finished(scratch.agents(lines, json_output=True))
    payload = json.loads(output)
    assert named(payload) == [{"session_id": "A"}]
    assert payload["skipped_lines"] == 0
    assert payload["rows"][0]["models"] == []
    assert payload["rows"][0]["cost_usd"] == 0.5
    assert output.endswith("\n")


@pytest.mark.parametrize(
    "model", [NUMBER, BOOLEAN, LIST_MODEL, OBJECT_MODEL], ids=["number", "bool", "list", "object"]
)
def test_a_session_with_a_text_model_beside_it_prints_as_it_does_alone(scratch, model):
    alone = [line("G", cost=0.25)]
    beside = [line("A", model=model), *alone]
    alone_text, alone_json = scratch.agents_text_and_json(alone)
    text, payload = scratch.agents_text_and_json(beside)
    assert row_of(text, "G") == row_of(alone_text, "G")
    assert notice("G") not in text
    assert {"session_id": "G"} not in payload.get("models_not_used", [])
    group = [row for row in payload["rows"] if row["session_id"] == "G"]
    assert group == alone_json["rows"]


def test_a_row_of_text_and_structured_models_shows_the_text(scratch):
    lines = [line("A", model=TEXT), line("A", model=LIST_MODEL)]
    text, payload = scratch.agents_text_and_json(lines)
    assert "models=m " in row_of(text, "A") or "models=m  " in row_of(text, "A")
    assert text.splitlines()[1] == notice("A")
    assert payload["rows"][0]["models"] == ["m"]
    assert named(payload) == [{"session_id": "A"}]


def test_a_row_of_a_scalar_and_a_structured_model(scratch):
    lines = [line("A", model=NUMBER), line("A", model=LIST_MODEL)]
    text, payload = scratch.agents_text_and_json(lines)
    assert "models=(none)" in row_of(text, "A")
    assert text.splitlines()[1] == notice("A")
    assert payload["rows"][0]["models"] == [7]
    assert named(payload) == [{"session_id": "A"}]


def test_a_row_of_text_scalar_and_structured_models_is_left_out_as_before_and_not_named_again(
    scratch,
):
    lines = [line("A", model=TEXT), line("A", model=NUMBER), line("A", model=LIST_MODEL)]
    text, payload = scratch.agents_text_and_json(lines)
    assert text.splitlines()[1] == LEFT_OUT_MODELS.format(session="A")
    assert "models_not_used" not in payload
    assert payload["left_out_sessions"] == [
        {"session_id": "A", "figures_not_added_up": [], "models_not_compared": True}
    ]
    assert notice("A") not in text


def test_repeated_structured_values_and_several_rows_name_a_session_once(scratch):
    lines = [
        line("A", model=LIST_MODEL),
        line("A", model=OBJECT_MODEL),
        line("A", model=LIST_MODEL, agent="other"),
        line("A", model=LIST_MODEL),
    ]
    text, payload = scratch.agents_text_and_json(lines)
    assert text.count(notice("A")) == 1
    assert named(payload) == [{"session_id": "A"}]


def test_where_scopes_the_naming(scratch):
    # `A` has a text model, `G` is the one selected: nobody is named.
    lines = [line("A", model=LIST_MODEL), line("G", model=TEXT, cost=0.25)]
    text, payload = scratch.agents_text_and_json(lines, "--where", "session.id=G")
    assert notice("A") not in text
    assert "models_not_used" not in payload

    # A number model beside `G`, under the same --where: today's bytes (no naming).
    number_lines = [line("A", model=NUMBER), line("G", model=TEXT, cost=0.25)]
    text, payload = scratch.agents_text_and_json(number_lines, "--where", "session.id=G")
    assert text.splitlines()[1].lstrip().startswith("session=G ")
    assert "models_not_used" not in payload

    # `A` has a 7 record and a no-model record: the --where on cost decides the naming.
    pair = [line("A", model=NUMBER, cost=0.5), line("A", model=None, cost=0.25)]
    text, payload = scratch.agents_text_and_json(pair, "--where", "cost_usd=0.25")
    assert "models_not_used" not in payload
    assert notice("A") not in text
    # Today's bytes: a model the --where does not select changes nothing the report prints.
    unselected = without_models(pair, lambda values: "intValue" in values.get("model", {}))
    assert text == scratch.agents_text_and_json(unselected, "--where", "cost_usd=0.25")[0]
    text, payload = scratch.agents_text_and_json(pair, "--where", "cost_usd=0.5")
    assert "models=(none)" in row_of(text, "A")
    assert text.splitlines()[1] == notice("A")
    # The JSON document keeps a number model, so it has nothing to name.
    assert "models_not_used" not in payload
    assert payload["rows"][0]["models"] == [7]


def test_a_left_out_session_precedes_the_model_notice_and_is_not_named(scratch):
    lines = [
        line("B", cost=BIG),
        line("B", cost=BIG),
        line("A", model=LIST_MODEL),
    ]
    text, payload = scratch.agents_text_and_json(lines)
    assert text.splitlines()[:3] == [
        FIRST_LINE.format(rows=1),
        LEFT_OUT_COST.format(session="B"),
        notice("A"),
    ]
    keys = member_keys(payload)
    assert keys[keys.index("skipped_lines") + 1 : keys.index("skipped_lines") + 3] == [
        "left_out_sessions",
        "models_not_used",
    ]
    assert payload["models_not_used"] == [{"session_id": "A"}]

    # A left-out session with its own structured model gains no notice.
    own = [line("B", cost=BIG, model=LIST_MODEL), line("B", cost=BIG), line("A")]
    text, payload = scratch.agents_text_and_json(own)
    assert notice("B") not in text
    assert "models_not_used" not in payload


def test_a_missing_session_id_is_none_in_text_and_null_in_json(scratch):
    text, payload = scratch.agents_text_and_json([line(None, model=LIST_MODEL)])
    assert text.splitlines()[1] == notice("None")
    assert named(payload) == [{"session_id": None}]


def test_several_sessions_come_in_ascending_printed_text_order(scratch):
    lines = [line("C", model=LIST_MODEL), line("A", model=LIST_MODEL), line("B")]
    text, payload = scratch.agents_text_and_json(lines)
    assert text.splitlines()[1:3] == [notice("A"), notice("C")]
    assert named(payload) == [{"session_id": "A"}, {"session_id": "C"}]

    # `10` sorts before `2` as text.
    ids = [line("2", model=LIST_MODEL), line("10", model=LIST_MODEL)]
    text, payload = scratch.agents_text_and_json(ids)
    assert text.splitlines()[1:3] == [notice("10"), notice("2")]
    assert named(payload) == [{"session_id": "10"}, {"session_id": "2"}]


# ── CP-805: the report is the one for the file with the unused models removed ───────────────────


def without_models(lines: list[str], unused: Callable[[dict], bool]) -> list[str]:
    """`lines` with the `model` attribute removed from every `api_request` record `unused` names."""
    kept = []
    for text in lines:
        export = json.loads(text)
        for resource_logs in export["body"]["resourceLogs"]:
            for scope in resource_logs["scopeLogs"]:
                for record in scope["logRecords"]:
                    values = {item["key"]: item["value"] for item in record["attributes"]}
                    if values.get("event.name") == {"stringValue": "api_request"} and unused(
                        values
                    ):
                        record["attributes"] = [
                            item for item in record["attributes"] if item["key"] != "model"
                        ]
        kept.append(json.dumps(export))
    return kept


def structured_model(values: dict) -> bool:
    model = values.get("model", {}).get("stringValue")
    return isinstance(model, (list, dict))


def scalar_or_structured_model(values: dict) -> bool:
    model = values.get("model", TEXT)
    return structured_model(values) or "stringValue" not in model


OPTIONS = [
    pytest.param((), id="no-options"),
    pytest.param(("--where", "session.id=A"), id="where-session"),
    pytest.param(("--prefix", "run"), id="prefix"),
    pytest.param(("--compare", "agent.name", "x", "y"), id="compare-agent"),
    pytest.param(("--where", "model=m"), id="where-model"),
    pytest.param(("--compare", "model", "m", "n"), id="compare-model"),
    pytest.param(("--where", "model=7"), id="where-removed-number"),
    pytest.param(("--where", "model=['m']"), id="where-removed-list"),
]


def rows_shown(text: str) -> set[str]:
    """The sessions the printed table has a row for."""
    return {
        item.split()[0].removeprefix("session=")
        for item in text.splitlines()
        if item.startswith("  session=") and " requests=" in item
    }


def sessions_named(text: str) -> set[str]:
    prefix, suffix = AGENTS_NOTICE.split("{session}")
    return {
        item.removeprefix(prefix).removesuffix(suffix)
        for item in text.splitlines()
        if item.startswith(prefix) and item.endswith(suffix)
    }


def the_unused_models_scratch() -> list[str]:
    labelled = {"run.id": {"stringValue": "r1"}}
    return [
        line("A", model=LIST_MODEL, extra=labelled),
        line("A", model=TEXT, agent="x", extra=labelled),
        line("C", model=OBJECT_MODEL, agent="y", cost=0.75),
        line("D", model=NUMBER, agent="x", cost=0.125),
        line("D", model=OTHER_TEXT, agent="y", cost=0.125),
        line("G", model=BOOLEAN, cost=0.25),
        line("H", model=TEXT, agent="y", cost=0.375),
    ]


@pytest.mark.parametrize("options", OPTIONS)
def test_the_output_equals_the_run_on_the_scratch_with_the_unused_models_removed(
    scratch, options
):
    lines = the_unused_models_scratch()
    edited = without_models(lines, scalar_or_structured_model)
    text = finished(scratch.agents(lines, *options))
    edited_text = finished(scratch.agents(edited, *options))
    assert without_notices(text) == edited_text
    # CP-809: a session is named only for a request the report counts, so every session named has
    # a row in the report.
    assert sessions_named(text) <= rows_shown(text)

    # JSON keeps the scalar models (the edit removes only the structured ones there). The document
    # is the edited file's, byte for byte, once the member is taken out.
    json_edited = without_models(lines, structured_model)
    shown = json.loads(finished(scratch.agents(lines, *options, json_output=True)))
    named_ids = {item["session_id"] for item in shown.pop("models_not_used", [])}
    edited_output = finished(scratch.agents(json_edited, *options, json_output=True))
    assert json.dumps(shown, indent=2) + "\n" == edited_output
    assert named_ids <= {row["session_id"] for row in shown["rows"]}


# ── Unread states, counters and what is not a request ────────────────────────────────────────────


def test_unreadable_lines_and_missing_files_keep_their_states_and_the_notice_follows_counters(
    scratch,
):
    lines = ["not json", line("A", model=LIST_MODEL), "{"]
    text = finished(scratch.agents(lines))
    first, second, *_ = text.splitlines()
    assert first == "1 agent row(s), 2 unreadable line(s) skipped."
    assert second == notice("A")
    payload = json.loads(finished(scratch.agents(lines, json_output=True)))
    assert payload["skipped_lines"] == 2
    assert named(payload) == [{"session_id": "A"}]

    # No selected request: nothing is named.
    text = finished(scratch.agents([line("A", model=LIST_MODEL)], "--where", "session.id=Z"))
    assert text.splitlines()[0] == FIRST_LINE.format(rows=0)
    assert notice("A") not in text

    # An absent, an empty and an unreadable logs file print their states and no notice.
    for name, content in (("absent", None), ("empty", ""), ("unreadable", "directory")):
        home = scratch.root / name
        (home / ".ka-telemetry").mkdir(parents=True)
        if content == "directory":
            (home / ".ka-telemetry" / "logs.jsonl").mkdir()
        elif content is not None:
            (home / ".ka-telemetry" / "logs.jsonl").write_text(content)
        out = finished(run(home, "agents"))
        assert "models are not text" not in out and "could not use" not in out


@pytest.mark.parametrize("metrics", ["absent", "empty", "unreadable", "garbage"])
def test_the_metrics_file_state_does_not_move_the_notice(scratch, metrics):
    home = home_of(scratch.root, f"metrics-{metrics}", [line("A", model=LIST_MODEL)])
    target = home / ".ka-telemetry" / "metrics.jsonl"
    if metrics == "empty":
        target.write_text("")
    elif metrics == "unreadable":
        target.mkdir()
    elif metrics == "garbage":
        target.write_text("garbage\n")
    lines = finished(run(home, "agents")).splitlines()
    assert lines[0].startswith("1 agent row(s), 0 unreadable line(s) skipped.")
    expected = notice("A")
    if metrics == "garbage":
        assert lines[0].endswith("left out of the totals check: 1.")
    assert lines[1] == expected


def test_non_request_and_resource_only_models_add_no_notice(scratch):
    lines = [
        line("A", model=LIST_MODEL, event="subagent_completed"),
        line("B", model=LIST_MODEL, on_resource=True),
        line("C"),
    ]
    text, payload = scratch.agents_text_and_json(lines)
    assert "could not use those models" not in text
    assert "models_not_used" not in payload


def test_a_stream_that_finishes_today_prints_as_today(scratch):
    lines = [line("A", cost=0.0), line("B", cost=-0.5), line("C", cost=0.125)]
    text, payload = scratch.agents_text_and_json(lines)
    assert "could not use those models" not in text
    assert "models_not_used" not in payload
    assert "cost_usd=-0.500000" in row_of(text, "B")
    numbers = [line("A", model=NUMBER), line("B", model=BOOLEAN)]
    payload = json.loads(finished(scratch.agents(numbers, json_output=True)))
    assert "models_not_used" not in payload
    assert [row["models"] for row in payload["rows"]] == [[7], [True]]


# change_text.md's line for a request whose session.id is a list: `agents`, then `check`.
ROW_KEY_NOTICE_SESSION = (
    "ka-telemetry could not use some requests' session.id, because those values are lists or "
    "objects rather than text; it counts those requests as if those values were absent."
)
CHECK_ROW_KEY_NOTICE_SESSION = (
    "ka-telemetry could not use some requests' session.id, because those values are lists or "
    "objects rather than text; it counts those requests as if those values were absent, so a "
    "request whose session.id it could not use is in no session's line of the totals check."
)


def test_a_row_key_list_finishes_and_an_oversized_cost_still_stops(scratch):
    listed_session = line("A").replace('"stringValue": "A"', '"stringValue": ["A"]')
    finished_run = scratch.agents([listed_session])
    assert finished_run.returncode == 0, finished_run
    assert finished_run.stderr == ""
    assert ROW_KEY_NOTICE_SESSION in finished_run.stdout.splitlines()

    oversized = line("A", cost=1e300).replace("1e+300", "1" + "0" * 400)
    huge = scratch.agents([oversized])
    assert huge.returncode != 0
    assert huge.stderr != ""


# ── `check`: the same rule, the totals-check sentence ────────────────────────────────────────────

CHECK_NOTICE = (
    "Session {session}'s requests are counted in the totals check, but some of their models are "
    "not text, so ka-telemetry could not use those models."
)
CHECK_LEFT_OUT_MODELS = (
    "Session {session}'s requests are left out of the totals check: some of their models are "
    "text and some are not, so ka-telemetry could not compare them."
)
CHECK_LEFT_OUT_COST = (
    "Session {session}'s requests are left out of the totals check: "
    "ka-telemetry could not add up their cost_usd values."
)
UNREADABLE_METRICS = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check: 1."
)
UNREADABLE_LOGS = "Unreadable lines in logs.jsonl, skipped and left out of the totals check: 1."


def check_notice(session: str | None) -> str:
    return CHECK_NOTICE.format(session=session)


def check_session_line(text: str, session: str | None) -> str:
    lines = [item for item in text.splitlines() if item.startswith(f"  session={session}  ")]
    assert len(lines) == 1, text
    return lines[0]


def check_named(payload: dict) -> list[dict]:
    return named(payload)


@pytest.mark.parametrize("structured", list(STRUCTURED.values()), ids=list(STRUCTURED))
def test_check_finishes_on_a_list_or_object_model_in_text_and_json(scratch, structured):
    lines = [line("A", model=structured)]
    text = finished(scratch.check(lines))
    rows = text.splitlines()
    assert rows[0] == check_notice("A")
    assert rows[1].startswith("No metrics.jsonl was found in <home>")
    assert rows[2].startswith("Totals check ")
    assert rows[3].startswith("  session=A  log_cost_usd=0.500000 ")

    output = finished(scratch.check(lines, json_output=True))
    payload = json.loads(output)
    keys = member_keys(payload)
    assert keys[keys.index("skipped_lines") + 1 : keys.index("skipped_lines") + 3] == [
        "models_not_used",
        "metrics_check",
    ]
    assert payload["models_not_used"] == [{"session_id": "A"}]
    assert payload["metrics_check"][0]["log_cost_usd"] == 0.5
    assert output.endswith("\n")


@pytest.mark.parametrize("model", [NUMBER, BOOLEAN], ids=["number", "bool"])
def test_check_prints_a_number_or_boolean_model_as_today(scratch, model):
    text, payload = scratch.check_text_and_json([line("A", model=model)])
    assert "could not use those models" not in text
    assert "models_not_used" not in payload
    assert text.splitlines()[0].startswith("No metrics.jsonl was found in <home>")
    assert payload["metrics_check"][0]["log_cost_usd"] == 0.5


@pytest.mark.parametrize(
    "model", [NUMBER, BOOLEAN, LIST_MODEL, OBJECT_MODEL], ids=["number", "bool", "list", "object"]
)
def test_check_a_session_with_a_text_model_beside_it_is_checked_alone_and_not_named(
    scratch, model
):
    alone_text, alone_json = scratch.check_text_and_json([line("G", cost=0.25)])
    text, payload = scratch.check_text_and_json([line("A", model=model), line("G", cost=0.25)])
    assert check_session_line(text, "G") == check_session_line(alone_text, "G")
    assert check_notice("G") not in text
    assert {"session_id": "G"} not in payload.get("models_not_used", [])
    group = [row for row in payload["metrics_check"] if row["session_id"] == "G"]
    assert group == alone_json["metrics_check"]


@pytest.mark.parametrize(
    "scalar", [TEXT, NUMBER], ids=["text-and-structured", "scalar-and-structured"]
)
def test_check_a_row_with_a_structured_model_beside_another_names_the_session(scratch, scalar):
    lines = [line("A", model=scalar), line("A", model=LIST_MODEL)]
    text, payload = scratch.check_text_and_json(lines)
    assert text.splitlines()[0] == check_notice("A")
    assert check_named(payload) == [{"session_id": "A"}]


def test_check_a_row_of_text_scalar_and_structured_models_is_left_out_as_before(scratch):
    lines = [line("A", model=TEXT), line("A", model=NUMBER), line("A", model=LIST_MODEL)]
    text, payload = scratch.check_text_and_json(lines)
    assert text.splitlines()[0] == CHECK_LEFT_OUT_MODELS.format(session="A")
    assert "models_not_used" not in payload
    assert payload["left_out_sessions"] == [
        {"session_id": "A", "figures_not_added_up": [], "models_not_compared": True}
    ]
    assert check_notice("A") not in text


def test_check_repeated_structured_values_and_several_rows_name_a_session_once(scratch):
    lines = [
        line("A", model=LIST_MODEL),
        line("A", model=OBJECT_MODEL),
        line("A", model=LIST_MODEL, agent="other"),
    ]
    text, payload = scratch.check_text_and_json(lines)
    assert text.count(check_notice("A")) == 1
    assert check_named(payload) == [{"session_id": "A"}]


def test_check_a_left_out_session_precedes_the_model_notice_and_is_not_named(scratch):
    lines = [line("B", cost=BIG), line("B", cost=BIG), line("A", model=LIST_MODEL)]
    text, payload = scratch.check_text_and_json(lines)
    assert text.splitlines()[:2] == [CHECK_LEFT_OUT_COST.format(session="B"), check_notice("A")]
    keys = member_keys(payload)
    start = keys.index("skipped_lines") + 1
    assert keys[start : start + 2] == ["left_out_sessions", "models_not_used"]
    assert payload["models_not_used"] == [{"session_id": "A"}]

    own = [line("B", cost=BIG, model=LIST_MODEL), line("B", cost=BIG), line("A")]
    text, payload = scratch.check_text_and_json(own)
    assert check_notice("B") not in text
    assert "models_not_used" not in payload


def test_check_the_notice_follows_the_unreadable_line_statements(scratch):
    stream = [line("B", cost=BIG), line("B", cost=BIG), line("A", model=LIST_MODEL)]
    both = ["not json", *stream]
    text = finished(scratch.check(both, metrics="garbage\n"))
    assert text.splitlines()[:5] == [
        UNREADABLE_METRICS,
        UNREADABLE_LOGS,
        CHECK_LEFT_OUT_COST.format(session="B"),
        check_notice("A"),
        text.splitlines()[4],
    ]
    assert text.splitlines()[4].startswith("Totals check ")

    logs_only = finished(scratch.check(["not json", line("A", model=LIST_MODEL)]))
    assert logs_only.splitlines()[:2] == [UNREADABLE_LOGS, check_notice("A")]
    metrics_only = finished(scratch.check([line("A", model=LIST_MODEL)], metrics="garbage\n"))
    assert metrics_only.splitlines()[:2] == [UNREADABLE_METRICS, check_notice("A")]
    payload = json.loads(
        finished(scratch.check(["not json", *stream], json_output=True, metrics="garbage\n"))
    )
    assert payload["skipped_lines"] == 1
    assert payload["unreadable_metric_lines"] == 1
    assert check_named(payload) == [{"session_id": "A"}]


def test_check_a_missing_session_id_is_none_in_text_and_null_in_json(scratch):
    text, payload = scratch.check_text_and_json([line(None, model=LIST_MODEL)])
    assert text.splitlines()[0] == check_notice("None")
    assert check_named(payload) == [{"session_id": None}]


def test_check_several_sessions_come_in_ascending_printed_text_order(scratch):
    lines = [line("C", model=LIST_MODEL), line("A", model=LIST_MODEL), line("B")]
    text, payload = scratch.check_text_and_json(lines)
    assert text.splitlines()[:2] == [check_notice("A"), check_notice("C")]
    assert check_named(payload) == [{"session_id": "A"}, {"session_id": "C"}]
    ids = [line("2", model=LIST_MODEL), line("10", model=LIST_MODEL)]
    text, payload = scratch.check_text_and_json(ids)
    assert text.splitlines()[:2] == [check_notice("10"), check_notice("2")]


def test_check_equals_the_run_on_the_scratch_with_the_unused_models_removed(scratch):
    lines = the_unused_models_scratch()
    edited = without_models(lines, structured_model)
    text, _ = scratch.check_text_and_json(lines)
    edited_text, _ = scratch.check_text_and_json(edited)
    kept = [
        item
        for item in text.splitlines(keepends=True)
        if "could not use those models" not in item
    ]
    assert "".join(kept) == edited_text

    # The document is the edited file's, byte for byte, once the member is taken out.
    shown = json.loads(finished(scratch.check(lines, json_output=True)))
    shown.pop("models_not_used", None)
    assert json.dumps(shown, indent=2) + "\n" == finished(scratch.check(edited, json_output=True))


def test_check_absent_unreadable_and_empty_logs_and_metrics_keep_their_states(scratch):
    absent = finished(scratch.check(None))
    assert "could not use those models" not in absent
    for content in ("", "garbage\n"):
        text = finished(scratch.check([line("A")], metrics=content))
        assert "could not use those models" not in text
    empty = finished(scratch.check([]))
    assert "could not use those models" not in empty


def test_check_non_request_and_resource_only_models_add_no_notice(scratch):
    lines = [
        line("A", model=LIST_MODEL, event="subagent_completed"),
        line("B", model=LIST_MODEL, on_resource=True),
        line("C"),
    ]
    text, payload = scratch.check_text_and_json(lines)
    assert "could not use those models" not in text
    assert "models_not_used" not in payload


def test_a_row_key_list_finishes_and_an_oversized_cost_still_stops_check(scratch):
    listed_session = line("A").replace('"stringValue": "A"', '"stringValue": ["A"]')
    finished_run = scratch.check([listed_session])
    assert finished_run.returncode == 0, finished_run
    assert finished_run.stderr == ""
    assert CHECK_ROW_KEY_NOTICE_SESSION in finished_run.stdout.splitlines()

    oversized = line("A", cost=1e300).replace("1e+300", "1" + "0" * 400)
    huge = scratch.check([oversized])
    assert huge.returncode != 0
    assert huge.stderr != ""
