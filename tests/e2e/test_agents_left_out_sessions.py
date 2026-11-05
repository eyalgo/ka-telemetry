"""`ka-telemetry agents` finishes, and names the session, when one session cannot be put together.

A session whose six figures cannot be added up, or whose models cannot be compared, used to stop the
whole command. It is now left out of every figure the report prints and named in one line (text) or
one `left_out_sessions` member (`--json`), and the command exits 0. A report the command already
finished prints exactly what it printed before, and a stream it still cannot finish still stops.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry agents --dir <scratch> ...` entry point, asserting exit code and stderr.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
STREAM_PARITY = PRODUCT_ROOT / "tests" / "stream_parity"
BIG = 1e308
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
POINTER = "ka-telemetry agents --where session.id="
RUNS_COVERAGE = "Coverage: 3 read / 0 unreadable / 3 total (3 listed, 0 named)"
TEXT = {"stringValue": "claude-a"}
NUMBER = {"intValue": 7}
LIST_MODEL = {"stringValue": ["m"]}
OBJECT_MODEL = {"stringValue": {"name": "m"}}
FIGURES = (
    ("input", "input_tokens"),
    ("output", "output_tokens"),
    ("cache_read", "cache_read_tokens"),
    ("cache_creation", "cache_creation_tokens"),
    ("cost_usd", "cost_usd"),
    ("duration_ms", "duration_ms"),
)
_LEFT_OUT = "Session {session}'s requests are left out of this report: "
FIGURES_LINE = _LEFT_OUT + "ka-telemetry could not add up their {figures} values."
MODELS_LINE = (
    _LEFT_OUT + "some of their models are text and some are not, so ka-telemetry could not "
    "compare them."
)
BOTH_LINE = (
    _LEFT_OUT + "ka-telemetry could not add up their {figures} values, and some of their models "
    "are text and some are not, so it could not compare the models."
)


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def number(value: float) -> dict:
    return {"intValue": value} if isinstance(value, int) else {"doubleValue": value}


def line(
    session: str | None,
    *,
    agent: str = "worker",
    cost: float = 0.5,
    model: dict = TEXT,
    figures: dict[str, float] | None = None,
    event: str = "api_request",
    on_record: bool = True,
    on_resource: bool = False,
    extra: dict[str, dict] | None = None,
) -> str:
    """One `logs.jsonl` line holding one record; `figures` adds named numeric attributes."""
    attributes = [
        attribute("event.name", {"stringValue": event}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("cost_usd", number(cost)),
        attribute("model", model),
    ]
    attributes += [attribute(name, number(value)) for name, value in (figures or {}).items()]
    attributes += [attribute(name, value) for name, value in (extra or {}).items()]
    resource = []
    if session is not None:
        placed = attribute("session.id", {"stringValue": session})
        if on_record:
            attributes.append(placed)
        if on_resource:
            resource.append(placed)
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": resource}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def completed(session: str | None, *, agent: str = "worker") -> str:
    return line(session, agent=agent, event="subagent_completed")


def overflowing(session: str | None, *, agent: str = "worker") -> list[str]:
    return [line(session, agent=agent, cost=BIG), line(session, agent=agent, cost=BIG)]


def mixed_models(session: str | None, *, agent: str = "worker") -> list[str]:
    return [line(session, agent=agent, model=TEXT), line(session, agent=agent, model=NUMBER)]


def figures_overflowing(session: str | None, names: tuple[str, ...]) -> list[str]:
    """Two records of one row whose named figures are each `1e308`, so each sum overflows."""
    both = {name: BIG for name in names if name != "cost_usd"}
    cost = BIG if "cost_usd" in names else 0.5
    return [line(session, cost=cost, figures=both), line(session, cost=cost, figures=both)]


def requests_removed(lines: list[str], session: str | None) -> list[str]:
    """`lines` with every `api_request` record of `session` deleted and every line kept, which is
    the stream CP-751 holds a left-out session's report to. `None` is the requests that carry no
    `session.id` of their own (CP-748)."""

    def of_the_session(record: dict) -> bool:
        attributes = {item["key"]: item["value"] for item in record["attributes"]}
        if attributes.get("event.name") != {"stringValue": "api_request"}:
            return False
        own = attributes.get("session.id")
        return own is None if session is None else own == {"stringValue": session}

    kept = []
    for text in lines:
        export = json.loads(text)
        for resource_logs in export["body"]["resourceLogs"]:
            for scope in resource_logs["scopeLogs"]:
                scope["logRecords"] = [
                    record for record in scope["logRecords"] if not of_the_session(record)
                ]
        kept.append(json.dumps(export))
    return kept


def home_of(root: Path, name: str, lines: list[str]) -> Path:
    home = root / name
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
    return home


def run(home: Path, *argv: str, directory: Path | None = None) -> subprocess.CompletedProcess[str]:
    """The real entry point. `agents` is given the stream's directory; `runs` and `steps` read it
    from `HOME`, as they do for a person."""
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    where = ["--dir", str(directory or home / ".ka-telemetry")] if argv[0] == "agents" else []
    return base_command_result(subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", argv[0], *where, *argv[1:]],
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
        self, lines: list[str], *argv: str, json_output: bool
    ) -> subprocess.CompletedProcess:
        self.count += 1
        home = home_of(self.root, f"home{self.count}", lines)
        done = run(home, "agents", *argv, *(["--json"] if json_output else []))
        # The report names the directory it read; the same stream in another home reads the same.
        done.stdout = done.stdout.replace(str(home), "<home>")
        return done


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def finished(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 0, done
    assert done.stderr == ""
    return done.stdout


def text_without_notice(output: str, notice: str) -> str:
    lines = output.splitlines(keepends=True)
    assert notice + "\n" in lines
    lines.remove(notice + "\n")
    return "".join(lines)


def json_without_member(output: str) -> dict:
    payload = json.loads(output)
    payload.pop("left_out_sessions")
    return payload


def left_out_member(output: str) -> list[dict]:
    payload = json.loads(output)
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "left_out_sessions", keys
    return payload["left_out_sessions"]


def entry(session: str | None, figures: list[str], models: bool) -> dict:
    return {
        "session_id": session,
        "figures_not_added_up": figures,
        "models_not_compared": models,
    }


# ── CP-759: the two examples, in both forms ──────────────────────────────────────────────────────


def test_two_costs_of_1e308_for_a_selected_session_finish_with_the_left_out_line(scratch):
    lines = overflowing("B")
    text = finished(scratch.agents(lines, "--where", "session.id=B", json_output=False))
    first, second, *_ = text.splitlines()
    assert first == "0 agent row(s), 0 unreadable line(s) skipped."
    assert second == FIGURES_LINE.format(session="B", figures="cost_usd")
    assert text.startswith(first + "\n" + second + "\n")

    member = finished(scratch.agents(lines, "--where", "session.id=B", json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], False)]
    assert json.loads(member)["rows"] == []
    assert_the_rest_is_the_empty_selection(scratch, lines, text, member, second)


def test_a_text_and_an_integer_model_finish_with_the_models_line(scratch):
    lines = mixed_models("B")
    text = finished(scratch.agents(lines, "--where", "session.id=B", json_output=False))
    assert text.splitlines()[1] == MODELS_LINE.format(session="B")

    member = finished(scratch.agents(lines, "--where", "session.id=B", json_output=True))
    assert '"figures_not_added_up": []' in member
    assert '"models_not_compared": true' in member
    assert left_out_member(member) == [entry("B", [], True)]
    assert_the_rest_is_the_empty_selection(
        scratch, lines, text, member, MODELS_LINE.format(session="B")
    )


def assert_the_rest_is_the_empty_selection(scratch, lines, text, member, notice):
    """CP-751 on CP-759's scratch: apart from the line and the member, the report is what `agents`
    prints for the same two lines with `B`'s requests deleted, which is an empty selection."""
    removed = requests_removed(lines, "B")
    alone = finished(scratch.agents(removed, "--where", "session.id=B", json_output=False))
    assert alone.startswith("0 agent row(s), 0 unreadable line(s) skipped.\nTotal cost_usd: 0.0")
    assert text_without_notice(text, notice) == alone
    alone_json = finished(scratch.agents(removed, "--where", "session.id=B", json_output=True))
    assert json_without_member(member) == json.loads(alone_json)
    assert list(json_without_member(member)) == list(json.loads(alone_json))


# ── CP-751, CP-760: the left-out session is gone from every figure, and nothing else moves ───────


@pytest.mark.parametrize("failing", [overflowing, mixed_models], ids=["figures", "models"])
def test_a_finite_session_beside_a_left_out_one_prints_as_it_does_alone(scratch, failing):
    alone = [line("A", cost=0.25)]
    both = [*alone, *failing("B")]
    notice = (FIGURES_LINE if failing is overflowing else MODELS_LINE).format(
        session="B", figures="cost_usd"
    )

    text = finished(scratch.agents(both, json_output=False))
    assert text_without_notice(text, notice) == finished(scratch.agents(alone, json_output=False))
    assert "Total cost_usd: 0.250000" in text

    member = finished(scratch.agents(both, json_output=True))
    assert json_without_member(member) == json.loads(
        finished(scratch.agents(alone, json_output=True))
    )
    assert [item["session_id"] for item in left_out_member(member)] == ["B"]


@pytest.mark.parametrize(
    "failing",
    [
        overflowing,
        mixed_models,
        lambda session: [*overflowing(session), *mixed_models(session)],
    ],
    ids=["figures", "models", "both"],
)
def test_an_unselected_failing_session_is_left_out_and_not_named(scratch, failing):
    # The spec's Examples 5 and 6 each hold one cause, so each is proved alone, and then together.
    lines = [line("A", cost=0.25), *failing("C")]
    alone = [line("A", cost=0.25)]

    text = finished(scratch.agents(lines, "--where", "session.id=A", json_output=False))
    assert text == finished(scratch.agents(alone, "--where", "session.id=A", json_output=False))
    assert "left out" not in text

    member = finished(scratch.agents(lines, "--where", "session.id=A", json_output=True))
    assert "left_out_sessions" not in member
    assert json.loads(member) == json.loads(
        finished(scratch.agents(alone, "--where", "session.id=A", json_output=True))
    )


def test_a_selected_good_row_of_a_session_with_a_failing_hidden_row_names_the_whole_session(
    scratch,
):
    lines = [*overflowing("B", agent="bad"), line("B", agent="ok", cost=0.25)]

    text = finished(scratch.agents(lines, "--where", "agent.name=ok", json_output=False))
    assert FIGURES_LINE.format(session="B", figures="cost_usd") in text.splitlines()
    assert "ok" not in text.split("Total cost_usd")[0].split("skipped.", 1)[1]

    member = finished(scratch.agents(lines, "--where", "agent.name=ok", json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], False)]
    assert json.loads(member)["rows"] == []


def test_cross_row_cost_overflow_leaves_the_session_out_and_a_narrower_where_keeps_today_output(
    scratch,
):
    lines = [line("B", agent="x", cost=BIG), line("B", agent="y", cost=BIG)]

    text = finished(scratch.agents(lines, json_output=False))
    assert text.splitlines()[1] == FIGURES_LINE.format(session="B", figures="cost_usd")
    assert left_out_member(finished(scratch.agents(lines, json_output=True))) == [
        entry("B", ["cost_usd"], False)
    ]

    narrow = finished(scratch.agents(lines, "--where", "agent.name=x", json_output=False))
    assert "log_cost_usd=inf" in narrow
    assert "left out" not in narrow
    narrow_json = finished(scratch.agents(lines, "--where", "agent.name=x", json_output=True))
    assert "left_out_sessions" not in narrow_json


# ── CP-753/754: which words, in which order ──────────────────────────────────────────────────────


def named(*indexes: int) -> tuple[str, ...]:
    return tuple(FIGURES[index][1] for index in indexes)


@pytest.mark.parametrize(
    "indexes",
    [(0,), (4,), (5,), (4, 5), (0, 1), (0, 1, 4), (0, 2, 3, 5), (0, 1, 2, 3, 4, 5)],
    ids=lambda indexes: "+".join(FIGURES[index][0] for index in indexes),
)
def test_each_figure_and_each_combination_is_named_in_fixed_order(scratch, indexes):
    names = named(*indexes)
    labels = ", ".join(FIGURES[index][0] for index in indexes)
    lines = figures_overflowing("B", names)

    text = finished(scratch.agents(lines, json_output=False))
    assert text.splitlines()[1] == FIGURES_LINE.format(session="B", figures=labels)

    member = finished(scratch.agents(lines, json_output=True))
    assert left_out_member(member) == [entry("B", list(names), False)]


def test_a_session_failing_figures_and_models_gets_the_one_combined_line(scratch):
    lines = [*overflowing("B"), line("B", model=NUMBER)]
    text = finished(scratch.agents(lines, json_output=False))
    assert text.splitlines()[1] == BOTH_LINE.format(session="B", figures="cost_usd")
    assert text.count("Session B's requests") == 1
    member = finished(scratch.agents(lines, json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], True)]


def test_a_missing_session_id_prints_none_and_null(scratch):
    lines = overflowing(None)
    text = finished(scratch.agents(lines, json_output=False))
    assert text.splitlines()[1] == FIGURES_LINE.format(session="None", figures="cost_usd")
    member = finished(scratch.agents(lines, json_output=True))
    assert left_out_member(member) == [entry(None, ["cost_usd"], False)]


def test_several_left_out_sessions_come_in_ascending_printed_text_order(scratch):
    lines = [*overflowing("C"), *overflowing(None), *mixed_models("B"), *overflowing("A")]
    text = finished(scratch.agents(lines, json_output=False))
    notices = text.splitlines()[1:5]
    named_sessions = [item.split("'")[0].removeprefix("Session ") for item in notices]
    assert named_sessions == ["A", "B", "C", "None"]

    member = finished(scratch.agents(lines, json_output=True))
    assert [item["session_id"] for item in left_out_member(member)] == ["A", "B", "C", None]


def test_a_resource_only_session_id_is_not_regrouped(scratch):
    # The records carry no session.id of their own, so the resource's "R" does not make them one
    # session called R: they are the requests with no record-level id, as before this change.
    lines = [
        line("R", on_record=False, on_resource=True, cost=BIG),
        line("R", on_record=False, on_resource=True, cost=BIG),
    ]
    text = finished(scratch.agents(lines, json_output=False))
    assert text.splitlines()[1] == FIGURES_LINE.format(session="None", figures="cost_usd")

    winner = [
        line("D", on_record=True, on_resource=True, cost=BIG),
        line("D", on_record=True, on_resource=True, cost=BIG),
    ]
    text = finished(scratch.agents(winner, json_output=False))
    assert text.splitlines()[1] == FIGURES_LINE.format(session="D", figures="cost_usd")


def test_subagent_completed_records_of_a_left_out_session_stay(scratch):
    lines = [line("A", cost=0.25), *overflowing("B"), completed("B"), completed("A")]
    removed = [line("A", cost=0.25), completed("B"), completed("A")]
    notice = FIGURES_LINE.format(session="B", figures="cost_usd")

    text = finished(scratch.agents(lines, json_output=False))
    assert text_without_notice(text, notice) == finished(
        scratch.agents(removed, json_output=False)
    )
    member = finished(scratch.agents(lines, json_output=True))
    assert json_without_member(member) == json.loads(
        finished(scratch.agents(removed, json_output=True))
    )
    assert {row["session_id"] for row in json.loads(member)["subagent_rows"]} == {"A", "B"}


def test_the_comparison_is_computed_without_the_left_out_sessions_requests(scratch):
    arm = lambda value: {"arm": {"stringValue": value}}  # noqa: E731
    survivors = [
        line("A", cost=1e16, extra=arm("x")),
        line("C", cost=0.3, extra=arm("x")),
        line("A", cost=1.0, extra=arm("x")),
        line("A", cost=-1e16, extra=arm("x")),
        line("C", cost=0.1, extra=arm("y")),
    ]
    bad = [
        line("B", cost=BIG, extra=arm("x")),
        line("B", cost=BIG, extra=arm("y")),
    ]
    options = ("--compare", "arm", "x", "y")
    for as_json in (False, True):
        mixed = finished(scratch.agents([*survivors, *bad], *options, json_output=as_json))
        alone = finished(scratch.agents(survivors, *options, json_output=as_json))
        if as_json:
            assert json_without_member(mixed) == json.loads(alone)
        else:
            notice = FIGURES_LINE.format(session="B", figures="cost_usd")
            assert text_without_notice(mixed, notice) == alone


# ── CP-752: what still stops the command ─────────────────────────────────────────────────────────


def stops(done: subprocess.CompletedProcess) -> None:
    assert done.returncode != 0, done
    assert done.stdout == ""
    assert done.stderr != ""


def test_a_lone_10_to_the_400_cost_still_stops_as_it_does_today(scratch):
    # Two sessions that overflow only when added together now finish
    # (test_agents_cross_session_totals).
    for as_json in (False, True):
        stops(scratch.agents([line("A", cost=10**400)], json_output=as_json))


MODEL_LINE = (
    "Session A's requests are counted in this report, but some of their models are not text, "
    "so ka-telemetry could not use those models and does not list them."
)


@pytest.mark.parametrize(
    "model", [LIST_MODEL, OBJECT_MODEL], ids=["list-model", "object-model"]
)
def test_a_structured_model_finishes_and_names_its_session(scratch, model):
    text = finished(scratch.agents([line("A", model=model)], json_output=False))
    assert text.splitlines()[1] == MODEL_LINE
    member = json.loads(finished(scratch.agents([line("A", model=model)], json_output=True)))
    assert member["models_not_used"] == [{"session_id": "A"}]


def test_an_in_class_session_beside_a_structured_model_finishes_and_names_it(scratch):
    lines = [*overflowing("B"), line("A", model=LIST_MODEL)]
    text = finished(scratch.agents(lines, json_output=False))
    left_out_line = FIGURES_LINE.format(session="B", figures="cost_usd")
    assert text.splitlines()[1:3] == [left_out_line, MODEL_LINE]
    member = json.loads(finished(scratch.agents(lines, json_output=True)))
    assert [item["session_id"] for item in member["left_out_sessions"]] == ["B"]
    assert member["models_not_used"] == [{"session_id": "A"}]


# ── CP-756: what finished before prints what it printed ──────────────────────────────────────────


def test_the_original_report_is_printed_unchanged_when_it_succeeds(scratch):
    # B has a hidden overflowing row and a selected finite one; metrics.jsonl is a directory, so the
    # whole-session rows are never built and `agents` finishes today. It prints that, no notice.
    # The text below is what the product printed for this stream at the change's base, `df43622`,
    # taken from a disposable clone of it.
    lines = [*overflowing("B", agent="bad"), line("B", agent="ok", cost=0.25)]
    for as_json in (False, True):
        home = home_of(scratch.root, f"guard-{as_json}", lines)
        (home / ".ka-telemetry" / "metrics.jsonl").mkdir()
        shown = finished(run(home, "agents", "--where", "agent.name=ok", *(["--json"] * as_json)))
        assert "left out" not in shown
        assert "left_out_sessions" not in shown
        if as_json:
            payload = json.loads(shown)
            assert payload["total_cost_usd"] == 0.25
            assert [(row["session_id"], row["agent_name"]) for row in payload["rows"]] == [
                ("B", "ok")
            ]
            assert payload["metrics_file"]["state"] == "unopenable"
            assert list(payload)[-1] == "coverage"
            assert payload["coverage"] == {
                "files_read": 1,
                "files_not_read": [
                    {"file": "metrics.jsonl", "state": "unopenable", "reason": "Is a directory"}
                ],
                "unreadable_records": 0,
            }
        else:
            assert shown.replace(str(home), "<home>") == BASE_GUARD_TEXT + COVERAGE_LINE


COVERAGE_LINE = (
    "Coverage: 1 of 2 files read. Not read: metrics.jsonl (Is a directory). "
    "Unreadable lines in logs.jsonl: 0.\n"
)
BASE_GUARD_TEXT = (
    "1 agent row(s), 0 unreadable line(s) skipped.\n"
    "  session=B workflow_run_id=None query_source=None agent=ok  requests=1  models=claude-a"
    "  cost_usd=0.250000\n"
    "    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n"
    "Total cost_usd: 0.250000\n"
    "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it,"
    " or a total, mean or difference of those estimates. None is a bill.\n"
    "\n"
    "subagent_completed counts Agent-tool agents only — a Workflow step's own requests"
    ' (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this'
    " count does not cover them.\n"
    "No subagent_completed records read.\n"
    "\n"
    "There is a metrics.jsonl at <home>/.ka-telemetry, but ka-telemetry could not read it:"
    " Is a directory. No session was checked in the totals check. Run this command again once"
    " metrics.jsonl can be read.\n"
)


def test_a_prefix_on_a_report_that_already_succeeds_prints_no_notice(scratch):
    label = {"team.run_id": {"stringValue": "r1"}}
    lines = [line("A", cost=0.25, extra=label), line("A", cost=0.5)]
    for as_json in (False, True):
        shown = finished(scratch.agents(lines, "--prefix", "team", json_output=as_json))
        assert "left out" not in shown
        assert "left_out_sessions" not in shown


@pytest.mark.skipif(not STREAM_PARITY.is_dir(), reason="no reference data set in this copy")
def test_reference_set_output_has_no_notice_and_the_same_first_line(tmp_path):
    for as_json in (False, True):
        shown = finished(
            run(tmp_path, "agents", *(["--json"] if as_json else []), directory=STREAM_PARITY)
        )
        assert "left out" not in shown
        assert "left_out_sessions" not in shown
        if not as_json:
            first_line = "16 agent row(s), 1 unreadable line(s) skipped."
            assert shown.splitlines()[0].startswith(first_line)


# ── CP-757: the pointers are not part of this change ─────────────────────────────────────────────


def test_runs_and_steps_keep_their_pointer_lines(scratch):
    # `agents` now finishes on the session left out of this stream, but the pointer lookup still
    # excludes it: neither report points at the session that `agents` names as left out. The
    # pointer lines asserted are the ones the product printed for this stream at the change's base,
    # `df43622`, taken from a disposable clone of it: `runs` none, `steps` the finite session's.
    parity = PRODUCT_ROOT / "tests" / "parity"
    lines = [line(FLOW_SESSION, cost=0.25), *overflowing(RUN_SESSION)]
    home = home_of(scratch.root, "pointers", lines)
    runs = run(
        home, "runs", "--agents-json", str(parity / "agents.json"),
        "--projects-root", str(parity / "projects"),
    )
    steps = run(home, "steps", "--projects-root", str(parity / "projects"))
    for report in (runs, steps):
        assert report.returncode == 0, report
        assert f"{POINTER}{RUN_SESSION}" not in report.stdout
        assert report.stderr == ""
    assert RUNS_COVERAGE in runs.stdout

    def pointed_at(report: subprocess.CompletedProcess) -> list[str]:
        return [text for text in report.stdout.splitlines() if POINTER in text]

    assert pointed_at(runs) == []
    assert pointed_at(steps) == [
        f"Run `{POINTER}{FLOW_SESSION}` to see Claude Code's cost estimate for session"
        f" {FLOW_SESSION}."
    ]


# ── Where the notice goes, and what the JSON round trip must not change ──────────────────────────


def test_the_notice_goes_under_a_first_line_that_carries_the_metrics_note(scratch):
    lines = [line("A", cost=0.25), *overflowing("B")]
    home = home_of(scratch.root, "metrics-note", lines)
    (home / ".ka-telemetry" / "metrics.jsonl").write_text("not json\n")
    shown = finished(run(home, "agents"))
    first, second, *_ = shown.splitlines()
    assert second == FIGURES_LINE.format(session="B", figures="cost_usd")
    assert first != second
    assert "unreadable" in first.lower()
    assert shown.count(second) == 1


def test_json_keeps_an_infinite_cost_and_a_non_ascii_session_id_through_the_member(scratch):
    infinite = {"doubleValue": float("inf")}
    lines = [
        line("é-session", extra={"cost_usd": infinite}, cost=0.25),
        *overflowing("B"),
    ]
    alone = finished(scratch.agents(lines[:1], json_output=True))
    both = finished(scratch.agents(lines, json_output=True))
    assert left_out_member(both) == [entry("B", ["cost_usd"], False)]
    assert json.dumps(json_without_member(both), indent=2) + "\n" == alone
