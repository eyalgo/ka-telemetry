"""A pointer is left out where the per-agent report cannot show the session, on the real command.

`runs` and `steps` point each session they show at `ka-telemetry agents --where session.id=<id>`.
Two stream forms make that command stop for a session whose rows each read: a session whose rows
overflow their combined cost (form one), and another session's `model` values, which stop the
command for every session (form two). The pointer lookup leaves a session out of its answer in
each, and the reports print their body and the no-cost line with nothing in the pointer's place.

The file is self-contained: it writes its own streams and uses only `matched_sessions`, a real file
port and the commands, so it can be copied into an older checkout and run there. At the product
commit before this change (`c677a5b`) the `agents` half holds and the pointer half fails, which is
the comparison the change records.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result
from e2e.support import without_runs_statement, without_steps_statement

from ka_telemetry import _stream_read, stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
PARITY = PRODUCT_ROOT / "tests" / "parity"
AGENTS_JSON = PARITY / "agents.json"
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
OTHER_SESSION = "15b8016a-f529-44fe-b6ea-1013fea8a4a8"
NO_COST = "carries no cost"
POINTER = "ka-telemetry agents --where session.id="
RUNS_COVERAGE = "Coverage: 3 read / 0 unreadable / 3 total (3 listed, 0 named)"
STEPS_COVERAGE = (
    "  Coverage: 9 with a step / 1 without / 0 started with no result / "
    "0 agent files with no journal entry at all"
)


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def record_line(session: str, *, agent: str = "worker", model: dict | None = None,
                cost: float = 0.5, event: str = "api_request",
                extra: tuple[dict, ...] = ()) -> str:
    """One `logs.jsonl` line holding one record of `session`; `model` is an OTLP value. A whole
    number `cost` is sent as an `intValue`, and `extra` holds further attributes."""
    cost_value = {"intValue": cost} if isinstance(cost, int) else {"doubleValue": cost}
    attributes = [
        attribute("session.id", {"stringValue": session}),
        attribute("event.name", {"stringValue": event}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("cost_usd", cost_value),
        *extra,
    ]
    attributes.append(attribute("model", model or {"stringValue": "claude-a"}))
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


LIST_MODEL = {"stringValue": ["m"]}
OBJECT_MODEL = {"stringValue": {"name": "m"}}
NUMBER_MODEL = {"intValue": 7}

# Streams of form two for the sessions `sessions`: each is ordinary and the model that stops the
# command sits in the records of `OTHER_SESSION`.
FORM_TWO_MODELS = {
    "list model": [LIST_MODEL],
    "object model": [OBJECT_MODEL],
    "text and number in one row": [{"stringValue": "m"}, NUMBER_MODEL],
}


def form_two_stream(shape: str, *sessions: str) -> list[str]:
    return [
        *(record_line(session) for session in sessions),
        *(record_line(OTHER_SESSION, model=model) for model in FORM_TWO_MODELS[shape]),
    ]


def write_home(root: Path, lines: list[str]) -> Path:
    home = root / "home"
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    return home


def command(home: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    return base_command_result(subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", *argv],
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(PRODUCT_ROOT)},
    ), cwd=home)


def agents_exit(home: Path, session: str) -> subprocess.CompletedProcess[str]:
    directory = home / ".ka-telemetry"
    return command(home, "agents", "--dir", str(directory), "--where", f"session.id={session}")


def matched(home: Path, sessions: list[str], capsys) -> tuple[str, ...]:
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    capsys.readouterr()
    answer = transcript_notes.matched_sessions(sessions, reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    return answer


def assert_report_without_pointer(report: subprocess.CompletedProcess[str], coverage: str) -> None:
    assert report.returncode == 0, report
    assert coverage in report.stdout
    assert NO_COST in report.stdout
    assert POINTER not in report.stdout
    assert report.stderr == ""


def run_reports(home: Path) -> tuple[subprocess.CompletedProcess[str], ...]:
    runs = command(
        home, "runs", "--agents-json", str(AGENTS_JSON), "--projects-root", str(PARITY / "projects")
    )
    steps = command(home, "steps", "--projects-root", str(PARITY / "projects"))
    return runs, subprocess.CompletedProcess(
        steps.args, steps.returncode, without_steps_statement(steps.stdout), steps.stderr
    )


# ── An asked session's own structured values: `agents` reads past them ───────

STRUCTURED_VALUES = {
    "list": {"stringValue": ["m"]},
    "object": {"stringValue": {"n": "x"}},
    "empty list": {"stringValue": []},
    "empty object": {"stringValue": {}},
}
# Every row key `agents` reads past with its "could not use some requests' <key>" notice, from the
# command's own inventory. `session.id` is one, but a session whose own records hold it structured
# cannot be selected by `agents --where session.id=<id>`, so no asked session is selectable on it.
SELECTABLE_ROW_KEYS = [key for key in _stream_read._ROW_KEYS if key != "session.id"]


def structured_model_streams(session: str) -> dict[str, list[str]]:
    """The records of `session` whose `model` is a list or an object on some of them."""
    streams = {}
    for shape in ("list", "object"):
        value = STRUCTURED_VALUES[shape]
        streams[f"{shape} model alone"] = [record_line(session, model=value)]
        streams[f"{shape} model after text"] = [
            record_line(session),
            record_line(session, model=value),
        ]
        streams[f"{shape} model between text"] = [
            record_line(session),
            record_line(session, model=value),
            record_line(session),
        ]
    return streams


def structured_key_streams(session: str) -> dict[str, list[str]]:
    """The records of `session` with a row key held structured on one of them, beside a record
    without the key and a record with an ordinary one."""
    streams = {}
    for key in SELECTABLE_ROW_KEYS:
        for shape, value in STRUCTURED_VALUES.items():
            streams[f"{shape} {key}"] = [
                record_line(session, extra=(attribute(key, value),)),
                record_line(session),
                record_line(session, extra=(attribute(key, {"stringValue": "ordinary"}),)),
            ]
    return streams


def asked_streams(session: str) -> dict[str, list[str]]:
    return structured_model_streams(session) | structured_key_streams(session)


def assert_pointer_under_no_cost_line(report: subprocess.CompletedProcess[str], session: str):
    assert report.returncode == 0, report
    assert report.stderr == ""
    lines = report.stdout.splitlines()
    no_cost = next(n for n, line in enumerate(lines) if NO_COST in line)
    assert f"{POINTER}{session}" in lines[no_cost + 1]


def assert_agents_shows_the_cost(home: Path, session: str) -> None:
    shown = agents_exit(home, session)
    assert shown.returncode == 0, shown
    assert f"session={session}" in shown.stdout and "cost_usd=" in shown.stdout, shown


@pytest.mark.parametrize("name", sorted(asked_streams(RUN_SESSION)))
def test_runs_keeps_the_pointer_of_an_asked_session_with_a_structured_value(name, tmp_path):
    home = write_home(tmp_path, asked_streams(RUN_SESSION)[name])

    runs, _ = run_reports(home)

    assert_pointer_under_no_cost_line(runs, RUN_SESSION)


@pytest.mark.parametrize("name", sorted(asked_streams(FLOW_SESSION)))
def test_steps_keeps_the_pointer_of_an_asked_session_with_a_structured_value(name, tmp_path):
    home = write_home(tmp_path, asked_streams(FLOW_SESSION)[name])

    _, steps = run_reports(home)

    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)


@pytest.mark.parametrize("name", sorted(asked_streams(RUN_SESSION)))
def test_each_newly_matched_session_is_one_agents_shows_the_cost_of(name, tmp_path, capsys):
    home = write_home(tmp_path, asked_streams(RUN_SESSION)[name])

    assert_agents_shows_the_cost(home, RUN_SESSION)
    assert matched(home, [RUN_SESSION], capsys) == (RUN_SESSION,)
    assert matched(home, [OTHER_SESSION], capsys) == ()  # no id is matched that is not shown


def test_a_structured_value_on_one_asked_session_keeps_a_clean_asked_sessions_pointer(
    tmp_path, capsys
):
    # `runs` asks about both sessions of the parity transcripts, in the order it shows them.
    lines = [
        record_line(RUN_SESSION, model=STRUCTURED_VALUES["list"]),
        record_line(OTHER_SESSION),
    ]
    home = write_home(tmp_path, lines)

    for session in (RUN_SESSION, OTHER_SESSION):
        assert_agents_shows_the_cost(home, session)
    assert matched(home, [RUN_SESSION, OTHER_SESSION], capsys) == (RUN_SESSION, OTHER_SESSION)
    runs, _ = run_reports(home)
    assert_pointer_under_no_cost_line(runs, RUN_SESSION)
    assert runs.stdout.index(f"{POINTER}{RUN_SESSION}") < runs.stdout.index(
        f"{POINTER}{OTHER_SESSION}"
    )


def test_the_answer_keeps_the_order_first_asked(tmp_path, capsys):
    lines = [
        record_line(FLOW_SESSION),
        record_line(RUN_SESSION, model=STRUCTURED_VALUES["list"]),
        record_line(
            OTHER_SESSION, extra=(attribute("workflow.run_id", STRUCTURED_VALUES["object"]),)
        ),
    ]
    home = write_home(tmp_path, lines)
    asked = [OTHER_SESSION, RUN_SESSION, "absent", FLOW_SESSION, RUN_SESSION, OTHER_SESSION]

    assert matched(home, asked, capsys) == (OTHER_SESSION, RUN_SESSION, FLOW_SESSION)


# ── Form two: an unasked session's model stops the report ────────────────────


@pytest.mark.parametrize("shape", sorted(FORM_TWO_MODELS))
def test_an_unasked_sessions_unbuildable_model_leaves_the_pointer_in_place(
    shape, tmp_path, capsys
):
    home = write_home(tmp_path, form_two_stream(shape, RUN_SESSION))

    shown = agents_exit(home, RUN_SESSION)
    # `agents` finishes on every shape (a list or object model is read past, and the other
    # session's text and number are left out) and shows the asked session's cost.
    assert shown.returncode == 0, shown
    assert shown.stderr == ""
    assert f"session={RUN_SESSION}" in shown.stdout and "cost_usd=" in shown.stdout
    assert matched(home, [RUN_SESSION], capsys) == (RUN_SESSION,)


def test_an_unasked_sessions_structured_model_takes_no_asked_sessions_pointer_away(
    tmp_path, capsys
):
    lines = [
        record_line(RUN_SESSION),
        record_line(FLOW_SESSION),
        record_line(OTHER_SESSION, model=LIST_MODEL),
    ]
    home = write_home(tmp_path, lines)

    for session in (RUN_SESSION, FLOW_SESSION):
        assert_agents_shows_the_cost(home, session)
    assert matched(home, [RUN_SESSION, FLOW_SESSION], capsys) == (RUN_SESSION, FLOW_SESSION)


def test_a_lone_numeric_model_on_an_unasked_session_keeps_the_pointer(tmp_path, capsys):
    lines = [record_line(RUN_SESSION), record_line(OTHER_SESSION, model=NUMBER_MODEL)]
    home = write_home(tmp_path, lines)

    assert agents_exit(home, RUN_SESSION).returncode == 0
    assert matched(home, [RUN_SESSION], capsys) == (RUN_SESSION,)


@pytest.mark.parametrize("shape", ["list model", "object model"])
def test_runs_prints_the_pointer_of_a_shown_session_whose_model_agents_reads_past(shape, tmp_path):
    # `runs` shows `OTHER_SESSION` and asks about it: its structured model is its own value, which
    # `agents` reads past, so both shown sessions keep their pointer.
    home = write_home(tmp_path, form_two_stream(shape, RUN_SESSION, FLOW_SESSION))

    runs, _ = run_reports(home)

    assert runs.returncode == 0, runs
    assert RUNS_COVERAGE in runs.stdout and NO_COST in runs.stdout and runs.stderr == ""
    assert f"{POINTER}{RUN_SESSION}" in runs.stdout
    assert f"{POINTER}{OTHER_SESSION}" in runs.stdout


def test_runs_leaves_out_the_pointer_when_a_session_it_shows_holds_text_and_a_number(tmp_path):
    # The shown session `OTHER_SESSION` is left out by `agents` for its models: it gets no pointer,
    # and the shown sessions `agents` shows keep theirs.
    home = write_home(
        tmp_path, form_two_stream("text and number in one row", RUN_SESSION, FLOW_SESSION)
    )

    runs, _ = run_reports(home)

    assert runs.returncode == 0, runs
    assert RUNS_COVERAGE in runs.stdout and NO_COST in runs.stdout and runs.stderr == ""
    assert f"{POINTER}{RUN_SESSION}" in runs.stdout
    assert f"{POINTER}{OTHER_SESSION}" not in runs.stdout


@pytest.mark.parametrize("shape", sorted(FORM_TWO_MODELS))
def test_steps_prints_the_pointer_when_an_unasked_session_holds_a_model_agents_leaves_out(
    shape, tmp_path
):
    home = write_home(tmp_path, form_two_stream(shape, RUN_SESSION, FLOW_SESSION))

    _, steps = run_reports(home)

    assert STEPS_COVERAGE in steps.stdout
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)


UNASKED_SESSION = "0c2f5a9e-6b1d-4e57-9a40-3d8f7e12b6a4"
NUMBER_MODELS = {
    "integer": {"intValue": 7},
    "double": {"doubleValue": 7.5},
    "boolean": {"boolValue": True},
    "numeric string": {"intValue": "7"},
}


def reports_stream(unasked: list[str]) -> list[str]:
    """The sessions `runs` and `steps` ask about, and then `unasked` records of a session neither
    shows."""
    return [
        record_line(RUN_SESSION),
        record_line(OTHER_SESSION),
        record_line(FLOW_SESSION),
        *unasked,
    ]


@pytest.mark.parametrize("order", ["text first", "number first"])
@pytest.mark.parametrize("kind", sorted(NUMBER_MODELS))
def test_an_unasked_sessions_text_and_number_models_leave_the_pointer_in_place(
    kind, order, tmp_path, capsys
):
    models = [{"stringValue": "m"}, NUMBER_MODELS[kind]]
    models = models if order == "text first" else models[::-1]
    home = write_home(
        tmp_path, reports_stream([record_line(UNASKED_SESSION, model=m) for m in models])
    )

    for session in (RUN_SESSION, OTHER_SESSION, FLOW_SESSION):
        assert_agents_shows_the_cost(home, session)
    runs, steps = run_reports(home)
    assert_pointer_under_no_cost_line(runs, RUN_SESSION)
    assert f"{POINTER}{OTHER_SESSION}" in runs.stdout
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)
    sessions = [RUN_SESSION, OTHER_SESSION, FLOW_SESSION]
    assert matched(home, sessions, capsys) == tuple(sessions)


@pytest.mark.parametrize("position", ["before", "between", "after"])
@pytest.mark.parametrize("models", ["list", "object", "text beside list"])
def test_an_unasked_sessions_structured_model_leaves_the_pointer_in_place(
    models, position, tmp_path, capsys
):
    values = {
        "list": [LIST_MODEL],
        "object": [OBJECT_MODEL],
        "text beside list": [{"stringValue": "m"}, LIST_MODEL],
    }[models]
    bad = [record_line(UNASKED_SESSION, model=value) for value in values]
    clean = [record_line(RUN_SESSION), record_line(OTHER_SESSION), record_line(FLOW_SESSION)]
    lines = {
        "before": [*bad, *clean],
        "between": [clean[0], *bad, *clean[1:]],
        "after": [*clean, *bad],
    }[position]
    home = write_home(tmp_path, lines)

    for session in (RUN_SESSION, OTHER_SESSION, FLOW_SESSION):
        assert_agents_shows_the_cost(home, session)
    runs, steps = run_reports(home)
    assert_pointer_under_no_cost_line(runs, RUN_SESSION)
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)
    asked = [FLOW_SESSION, RUN_SESSION, "absent", OTHER_SESSION]
    assert matched(home, asked, capsys) == (FLOW_SESSION, RUN_SESSION, OTHER_SESSION)


def test_a_session_left_out_for_its_models_keeps_no_blocker_from_another_of_its_rows(
    tmp_path, capsys
):
    # `UNASKED_SESSION` holds text and a number in one row, so `agents` leaves it out, and the cost
    # too large for a float on its other row stops nothing: `agents` finishes and leaves the
    # overflowing session out. With its models in rows of their own the session stays, its cost
    # stops `agents`, and the lookup keeps the answer it gave before.
    stopper = record_line(UNASKED_SESSION, agent="stopper", cost=10**400)
    left_out = [
        record_line(UNASKED_SESSION, model={"stringValue": "m"}),
        record_line(UNASKED_SESSION, model=NUMBER_MODELS["integer"]),
    ]
    stays = [
        record_line(UNASKED_SESSION, agent="one", model={"stringValue": "m"}),
        record_line(UNASKED_SESSION, agent="two", model=NUMBER_MODELS["integer"]),
    ]
    overflowing = [*form_one_stream(RUN_SESSION), record_line(FLOW_SESSION)]
    asked = [RUN_SESSION, FLOW_SESSION]

    finishing = write_home(tmp_path / "finishes", [*overflowing, *left_out, stopper])
    assert_agents_shows_the_cost(finishing, FLOW_SESSION)
    assert agents_exit(finishing, RUN_SESSION).returncode == 0
    assert matched(finishing, asked, capsys) == (FLOW_SESSION,)

    stopping = write_home(tmp_path / "stops", [*overflowing, *stays, stopper])
    assert agents_exit(stopping, FLOW_SESSION).returncode != 0
    assert matched(stopping, asked, capsys) == (RUN_SESSION, FLOW_SESSION)


# ── Form one: a session's rows overflow their combined cost ──────────────────


def form_one_stream(*sessions: str, costs: tuple[float, ...] = (1e308, 1e308)) -> list[str]:
    """Rows of each session told apart by `agent.name`, each one ordinary record of that cost."""
    return [
        record_line(session, agent=f"agent-{n}", cost=cost)
        for session in sessions
        for n, cost in enumerate(costs)
    ]


def test_two_rows_that_overflow_their_combined_cost_leave_no_pointer(tmp_path, capsys):
    home = write_home(tmp_path, form_one_stream(RUN_SESSION))

    for alone in (0, 1):
        lone = write_home(tmp_path / f"alone-{alone}", [form_one_stream(RUN_SESSION)[alone]])
        assert agents_exit(lone, RUN_SESSION).returncode == 0
    zeroed = write_home(tmp_path / "zeroed", form_one_stream(RUN_SESSION, costs=(0, 0)))
    assert agents_exit(zeroed, RUN_SESSION).returncode == 0

    shown = agents_exit(home, RUN_SESSION)
    assert shown.returncode == 0, shown
    assert shown.stderr == ""
    assert matched(home, [RUN_SESSION], capsys) == ()


def test_only_the_overflowing_session_is_left_out_of_a_mixed_ask(tmp_path, capsys):
    lines = [*form_one_stream(RUN_SESSION), record_line(OTHER_SESSION)]
    home = write_home(tmp_path, lines)

    assert agents_exit(home, OTHER_SESSION).returncode == 0
    assert matched(home, [RUN_SESSION, OTHER_SESSION], capsys) == (OTHER_SESSION,)


def test_rows_of_1e308_1e308_and_minus_1e308_across_three_agents_are_form_one(tmp_path, capsys):
    lines = form_one_stream(RUN_SESSION, costs=(-1e308, 1e308, 1e308))
    home = write_home(tmp_path, lines)

    assert agents_exit(home, RUN_SESSION).returncode == 0
    assert matched(home, [RUN_SESSION], capsys) == ()


def test_whole_number_costs_whose_total_is_too_large_to_print_leave_no_pointer(tmp_path, capsys):
    costs = (10**308, 10**308)
    home = write_home(tmp_path, form_one_stream(RUN_SESSION, costs=costs))

    for alone, row in enumerate(form_one_stream(RUN_SESSION, costs=costs)):
        lone = write_home(tmp_path / f"alone-{alone}", [row])
        assert agents_exit(lone, RUN_SESSION).returncode == 0
    zeroed = write_home(tmp_path / "zeroed", form_one_stream(RUN_SESSION, costs=(0, 0)))
    assert agents_exit(zeroed, RUN_SESSION).returncode == 0

    shown = agents_exit(home, RUN_SESSION)
    assert shown.returncode == 0, shown
    assert matched(home, [RUN_SESSION], capsys) == ()


UNBUILDABLE_RUN_ID = attribute("workflow.run_id", {"stringValue": ["r"]})
# Records of `OTHER_SESSION` that stop `agents` for every session for a reason that is not a model:
# with them on the stream, an overflowing session's zero-cost stream fails too (CP-717 (ii)).
BLOCKERS = {
    "a row whose costs overflow": [record_line(OTHER_SESSION, cost=1e308)] * 2,
    "an unbuildable run id": [record_line(OTHER_SESSION, extra=(UNBUILDABLE_RUN_ID,))],
    "a cost too large for a float": [record_line(OTHER_SESSION, cost=10**400)],
}


@pytest.mark.parametrize("blocker", list(BLOCKERS))
def test_an_overflowing_session_beside_a_blocker_keeps_its_old_answer(blocker, tmp_path, capsys):
    home = write_home(tmp_path, [*form_one_stream(RUN_SESSION), *BLOCKERS[blocker]])
    zeroed = write_home(
        tmp_path / "zeroed", [*form_one_stream(RUN_SESSION, costs=(0, 0)), *BLOCKERS[blocker]]
    )

    # A blocker that is itself a session `agents` can leave out, or a row key it can read past,
    # no longer stops it; the others do. Where `agents` finishes it leaves the overflowing session
    # out and the lookup follows it (CP-849, the owner's ruling); where it stops, the answer is the
    # one the lookup gave before.
    finishes = blocker in ("a row whose costs overflow", "an unbuildable run id")
    assert (agents_exit(zeroed, RUN_SESSION).returncode == 0) is finishes
    assert matched(home, [RUN_SESSION], capsys) == (() if finishes else (RUN_SESSION,))


def test_an_unasked_session_overflowing_across_rows_does_not_change_the_asked_answer(
    tmp_path, capsys
):
    home = write_home(tmp_path, [record_line(RUN_SESSION), *form_one_stream(OTHER_SESSION)])

    assert agents_exit(home, RUN_SESSION).returncode == 0
    assert matched(home, [RUN_SESSION], capsys) == (RUN_SESSION,)


def test_runs_leaves_out_the_pointer_when_the_session_is_in_form_one(tmp_path):
    home = write_home(tmp_path, form_one_stream(RUN_SESSION, FLOW_SESSION))

    runs, _ = run_reports(home)

    assert_report_without_pointer(runs, RUNS_COVERAGE)


def test_steps_leaves_out_the_pointer_when_the_session_is_in_form_one(tmp_path):
    home = write_home(tmp_path, form_one_stream(RUN_SESSION, FLOW_SESSION))

    _, steps = run_reports(home)

    assert_report_without_pointer(steps, STEPS_COVERAGE)


def test_a_mixed_transcript_keeps_the_pointer_of_the_usable_session(tmp_path):
    lines = [*form_one_stream(RUN_SESSION), record_line(FLOW_SESSION)]
    home = write_home(tmp_path, lines)

    runs, steps = run_reports(home)

    assert runs.returncode == 0 and steps.returncode == 0
    assert POINTER not in runs.stdout
    assert f"{POINTER}{FLOW_SESSION}" in steps.stdout
    assert runs.stderr == steps.stderr == ""


def test_a_form_one_session_beside_a_usable_one_keeps_the_usable_pointer(tmp_path, capsys):
    lines = [*form_one_stream(RUN_SESSION), record_line(FLOW_SESSION)]
    home = write_home(tmp_path, lines)

    assert agents_exit(home, FLOW_SESSION).returncode == 0
    assert matched(home, [FLOW_SESSION, RUN_SESSION], capsys) == (FLOW_SESSION,)


def test_a_stream_holding_both_forms_answers_the_clean_session_alone(tmp_path, capsys):
    lines = [
        *form_one_stream(RUN_SESSION),
        record_line(FLOW_SESSION),
        record_line(OTHER_SESSION, model=LIST_MODEL),
    ]
    home = write_home(tmp_path, lines)

    assert agents_exit(home, FLOW_SESSION).returncode == 0
    assert matched(home, [RUN_SESSION, FLOW_SESSION], capsys) == (FLOW_SESSION,)


# ── An asked session `agents` leaves out gets no pointer, on the real reports ────────────────

LEFT_OUT_STREAMS = {
    "two overflowing costs across rows": lambda session: form_one_stream(session),
    "two overflowing costs in one row": lambda session: [record_line(session, cost=1e308)] * 2,
    "text and a number model": lambda session: [
        record_line(session, model={"stringValue": "m"}),
        record_line(session, model=NUMBER_MODEL),
    ],
    "text and a number model beside a list run id": lambda session: [
        record_line(
            session, model={"stringValue": "m"}, extra=(attribute("workflow.run_id", LIST_MODEL),)
        ),
        record_line(session, model=NUMBER_MODEL),
    ],
    "text and a number model beside a list model": lambda session: [
        record_line(session, model={"stringValue": "m"}),
        record_line(session, model=NUMBER_MODEL),
        record_line(session, agent="other", model=LIST_MODEL),
    ],
}


@pytest.mark.parametrize("name", list(LEFT_OUT_STREAMS))
def test_runs_and_steps_print_no_pointer_for_a_session_agents_leaves_out(name, tmp_path):
    lines = [*LEFT_OUT_STREAMS[name](RUN_SESSION), *LEFT_OUT_STREAMS[name](FLOW_SESSION)]
    home = write_home(tmp_path, lines)

    for session in (RUN_SESSION, FLOW_SESSION):
        left_out = agents_exit(home, session)
        assert left_out.returncode == 0, left_out
        assert f"session={session}" not in left_out.stdout
    runs, steps = run_reports(home)

    assert_report_without_pointer(runs, RUNS_COVERAGE)
    assert_report_without_pointer(steps, STEPS_COVERAGE)


@pytest.mark.parametrize("blocker", ["a row whose costs overflow", "an unbuildable run id"])
def test_runs_and_steps_print_no_pointer_beside_each_owner_ruled_blocker(blocker, tmp_path):
    home = write_home(tmp_path, [*form_one_stream(RUN_SESSION, FLOW_SESSION), *BLOCKERS[blocker]])

    for session in (RUN_SESSION, FLOW_SESSION):
        assert agents_exit(home, session).returncode == 0
    runs, steps = run_reports(home)

    # `runs` shows `OTHER_SESSION` too: with its key read past `agents` shows it, so it keeps its
    # pointer; with its costs overflowing `agents` leaves it out, like the others.
    for report in (runs, steps):
        assert report.returncode == 0 and report.stderr == "", report
        assert NO_COST in report.stdout
    assert f"{POINTER}{RUN_SESSION}" not in runs.stdout
    assert f"{POINTER}{FLOW_SESSION}" not in steps.stdout
    assert (f"{POINTER}{OTHER_SESSION}" in runs.stdout) is (blocker == "an unbuildable run id")


# Two rows of `RUN_SESSION` at 1e308: `agents` leaves it out whatever models the rows hold, so a
# model that is a number, on one row or both, changes nothing about its pointer.
NUMERIC_MODEL_ROWS = {
    "a number on both rows": (NUMBER_MODEL, NUMBER_MODEL),
    "a number on one row": (NUMBER_MODEL, None),
}
BESIDE_THE_NUMERIC_MODEL_ROWS = {
    "nothing": [],
    "an unasked list model": [record_line(OTHER_SESSION, model=LIST_MODEL)],
    "its own list run id": [
        record_line(
            RUN_SESSION,
            agent="third",
            cost=0.25,
            extra=(attribute("workflow.run_id", STRUCTURED_VALUES["list"]),),
        )
    ],
}


@pytest.mark.parametrize("beside", list(BESIDE_THE_NUMERIC_MODEL_ROWS))
@pytest.mark.parametrize("models", list(NUMERIC_MODEL_ROWS))
def test_a_session_whose_rows_with_a_number_model_overflow_gets_no_pointer(
    models, beside, tmp_path, capsys
):
    first, second = NUMERIC_MODEL_ROWS[models]
    home = write_home(
        tmp_path,
        [
            record_line(RUN_SESSION, agent="one", cost=1e308, model=first),
            record_line(RUN_SESSION, agent="two", cost=1e308, model=second),
            record_line(FLOW_SESSION),
            *BESIDE_THE_NUMERIC_MODEL_ROWS[beside],
        ],
    )

    left_out = agents_exit(home, RUN_SESSION)
    assert left_out.returncode == 0, left_out
    assert f"session={RUN_SESSION}" not in left_out.stdout
    assert_agents_shows_the_cost(home, FLOW_SESSION)
    assert matched(home, [RUN_SESSION], capsys) == ()
    assert matched(home, [RUN_SESSION, FLOW_SESSION], capsys) == (FLOW_SESSION,)


# Records whose own `session.id` is a list or an object: `agents` reads the key past and counts them
# under no session, so they are not any session's, and what they hold takes no pointer away.
STRUCTURED_SESSION = ["not a session"]
RECORDS_WITH_A_STRUCTURED_SESSION = {
    "text and a number model in one row": [
        record_line(STRUCTURED_SESSION),
        record_line(STRUCTURED_SESSION, model=NUMBER_MODEL),
    ],
    "text and a number model across two structured ids": [
        record_line(STRUCTURED_SESSION),
        record_line({"n": "x"}, model=NUMBER_MODEL),
    ],
    "two costs that overflow in one row": [
        record_line(STRUCTURED_SESSION, cost=1e308),
        record_line(STRUCTURED_SESSION, cost=1e308),
    ],
    "a list model": [record_line(STRUCTURED_SESSION, model=LIST_MODEL)],
}


@pytest.mark.parametrize("name", list(RECORDS_WITH_A_STRUCTURED_SESSION))
def test_a_record_whose_session_id_is_structured_takes_no_pointer_away(name, tmp_path, capsys):
    records = RECORDS_WITH_A_STRUCTURED_SESSION[name]

    clean = write_home(tmp_path / "clean", [record_line(RUN_SESSION), *records])
    assert_agents_shows_the_cost(clean, RUN_SESSION)
    assert matched(clean, [RUN_SESSION], capsys) == (RUN_SESSION,)

    # An asked session's own list model, which `agents` reads past too, keeps its pointer beside it.
    own_list = write_home(tmp_path / "own", [record_line(RUN_SESSION, model=LIST_MODEL), *records])
    assert_agents_shows_the_cost(own_list, RUN_SESSION)
    assert matched(own_list, [RUN_SESSION], capsys) == (RUN_SESSION,)


@pytest.mark.parametrize("name", list(RECORDS_WITH_A_STRUCTURED_SESSION))
def test_a_session_agents_leaves_out_stays_out_beside_a_record_with_a_structured_session_id(
    name, tmp_path, capsys
):
    home = write_home(
        tmp_path, [*form_one_stream(RUN_SESSION), *RECORDS_WITH_A_STRUCTURED_SESSION[name]]
    )

    left_out = agents_exit(home, RUN_SESSION)
    assert left_out.returncode == 0, left_out
    assert f"session={RUN_SESSION}" not in left_out.stdout
    assert matched(home, [RUN_SESSION], capsys) == ()


def test_a_cost_too_large_for_a_float_keeps_the_pointer_of_an_overflowing_session(tmp_path):
    blocker = BLOCKERS["a cost too large for a float"]
    home = write_home(tmp_path, [*form_one_stream(RUN_SESSION, FLOW_SESSION), *blocker])

    assert agents_exit(home, RUN_SESSION).returncode != 0
    runs, steps = run_reports(home)

    assert_pointer_under_no_cost_line(runs, RUN_SESSION)
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)


# ── The lookup invents no match, and no command's output moves ───────────────

# Every stream this change repairs or keeps, for a session `RUN_SESSION` and a second one: the
# streams `agents` finishes on. The one it stops on is held by its own tests, since a traceback
# names the lines of the code that raised it.
CASE_MATRIX: dict[str, list[str]] = {
    **{f"asked {name}": lines for name, lines in asked_streams(RUN_SESSION).items()},
    **{
        f"form two {shape}": form_two_stream(shape, RUN_SESSION, FLOW_SESSION)
        for shape in FORM_TWO_MODELS
    },
    **{
        f"unasked {kind}": reports_stream(
            [
                record_line(UNASKED_SESSION, model={"stringValue": "m"}),
                record_line(UNASKED_SESSION, model=NUMBER_MODELS[kind]),
            ]
        )
        for kind in sorted(NUMBER_MODELS)
    },
    **{
        f"left out {name}": [
            *LEFT_OUT_STREAMS[name](RUN_SESSION),
            *LEFT_OUT_STREAMS[name](FLOW_SESSION),
        ]
        for name in LEFT_OUT_STREAMS
    },
    **{
        f"blocker {name}": [*form_one_stream(RUN_SESSION, FLOW_SESSION), *BLOCKERS[name]]
        for name in ("a row whose costs overflow", "an unbuildable run id")
    },
    "two clean sessions": reports_stream([]),
}


def test_every_matched_id_is_one_agents_shows_the_cost_of(tmp_path, capsys):
    for number, (name, lines) in enumerate(CASE_MATRIX.items()):
        home = write_home(tmp_path / str(number), lines)
        asked = [OTHER_SESSION, FLOW_SESSION, "absent", RUN_SESSION, UNASKED_SESSION]
        for session in matched(home, asked, capsys):
            shown = agents_exit(home, session)
            assert shown.returncode == 0, (name, session, shown)
            assert f"session={session}" in shown.stdout and "cost_usd=" in shown.stdout, name


def test_a_stream_of_only_clean_sessions_prints_what_it_printed_before(tmp_path):
    home = write_home(tmp_path, reports_stream([]))

    runs, steps = run_reports(home)

    no_cost = "This report carries no cost, because ka-telemetry never computes a cost from tokens."
    pointer = (
        "Run `ka-telemetry agents --where session.id={0}` to see Claude Code's cost estimate for "
        "session {0}."
    )
    assert runs.returncode == steps.returncode == 0
    assert without_runs_statement(runs.stdout).splitlines()[-3:] == [
        no_cost,
        pointer.format(RUN_SESSION),
        pointer.format(OTHER_SESSION),
    ]
    assert steps.stdout.splitlines()[-2:] == [no_cost, pointer.format(FLOW_SESSION)]
    assert "Transcripts read: 3. Records read: 15. Unreadable lines: 0." in runs.stdout
    assert runs.stderr == steps.stderr == ""


def _as_captured(argv: tuple[str, ...], stdout: str) -> str:
    """What a command printed, as the digests below captured it: `runs` without the coverage
    statement it prints now, and every other command as it is."""
    if argv[0] == "runs":
        return without_runs_statement(stdout)
    return without_steps_statement(stdout) if argv[0] == "steps" else stdout


def capture(home: Path) -> str:
    """A digest of every command's output over the stream `agents` and `check` read, in text and
    `--json`, and of the `--json` form of `runs` and `steps`: exit status, stdout and stderr, with
    the scratch home named `<home>`."""
    directory = str(home / ".ka-telemetry")
    projects = str(PARITY / "projects")
    commands = [
        ("agents", "--dir", directory),
        ("agents", "--dir", directory, "--json"),
        ("check", "--dir", directory),
        ("check", "--dir", directory, "--json"),
        ("runs", "--agents-json", str(AGENTS_JSON), "--projects-root", projects, "--json"),
        ("steps", "--projects-root", projects, "--json"),
    ]
    digest = hashlib.sha256()
    for argv in commands:
        done = command(home, *argv)
        for part in (str(done.returncode), _as_captured(argv, done.stdout), done.stderr):
            digest.update(part.replace(str(home), "<home>").encode())
            digest.update(b"\0")
    return digest.hexdigest()[:20]


# Captured at product commit e5bb36a, before this change, over the streams above.
CAPTURES: dict[str, str] = {
    "asked list model alone": "c1800f1c3a90b3990158",
    "asked list model after text": "6e37ebce39a7c574afcc",
    "asked list model between text": "80c13133ef155c4f3649",
    "asked object model alone": "c1800f1c3a90b3990158",
    "asked object model after text": "6e37ebce39a7c574afcc",
    "asked object model between text": "80c13133ef155c4f3649",
    "asked list workflow.run_id": "1ebe04e88a9b9b842f40",
    "asked object workflow.run_id": "1ebe04e88a9b9b842f40",
    "asked empty list workflow.run_id": "1ebe04e88a9b9b842f40",
    "asked empty object workflow.run_id": "1ebe04e88a9b9b842f40",
    "asked list query_source": "3c440625066a0ef765bd",
    "asked object query_source": "3c440625066a0ef765bd",
    "asked empty list query_source": "3c440625066a0ef765bd",
    "asked empty object query_source": "3c440625066a0ef765bd",
    "asked list agent.name": "313bb3014b13a4ee6948",
    "asked object agent.name": "313bb3014b13a4ee6948",
    "asked empty list agent.name": "313bb3014b13a4ee6948",
    "asked empty object agent.name": "313bb3014b13a4ee6948",
    "form two list model": "90e7ffdfb9514f0650d4",
    "form two object model": "90e7ffdfb9514f0650d4",
    "form two text and number in one row": "7be08508911fc6974c4c",
    "unasked boolean": "3efe5fef18086ddd2578",
    "unasked double": "3efe5fef18086ddd2578",
    "unasked integer": "3efe5fef18086ddd2578",
    "unasked numeric string": "3efe5fef18086ddd2578",
    "left out two overflowing costs across rows": "6d6844c207284a5aff42",
    "left out two overflowing costs in one row": "da214103434a3d377f79",
    "left out text and a number model": "bff160ffd1e481489b5c",
    "left out text and a number model beside a list run id": "bff160ffd1e481489b5c",
    "left out text and a number model beside a list model": "bff160ffd1e481489b5c",
    "blocker a row whose costs overflow": "6c82a5c32e8c078e2511",
    "blocker an unbuildable run id": "89a92a43e890d61f6e5b",
    "two clean sessions": "935231eb6fb1e8943ec6",
}


def test_agents_and_check_output_is_unchanged_on_every_new_case(tmp_path):
    assert set(CAPTURES) == set(CASE_MATRIX)
    for number, (name, lines) in enumerate(CASE_MATRIX.items()):
        home = write_home(tmp_path / str(number), lines)
        assert capture(home) == CAPTURES[name], name


# ── A session `agents` leaves out loses only its own pointer ─────────────────

GENERATED_MODELS = [
    {"stringValue": "m"},
    {"stringValue": "n"},
    {"intValue": 7},
    {"doubleValue": 2.5},
    {"boolValue": True},
    LIST_MODEL,
    OBJECT_MODEL,
]
GENERATED_COSTS = [0.25, 1, 1e308, -1e308, 2**64, float("inf")]
GENERATED_FIGURES = [None, 10, 1e308]
SUMMED_FIGURES = [name for name in stream_usage.SUMMED_FIELDS if name != "cost_usd"]


def generated_stream(seed: int) -> list[str]:
    """Sessions `A`, `B` and `C` with a few rows of requests each, whose costs, tokens and models
    are drawn from values `agents` leaves a session out for or reads past, none too large for a
    float. A session `T` is named on a `tool_result` only."""
    chance = random.Random(seed)
    lines = [record_line("T", event="tool_result")]
    for session in ("A", "B", "C"):
        for _ in range(chance.randint(1, 3)):
            figure = chance.choice(GENERATED_FIGURES)
            field = chance.choice(SUMMED_FIGURES)
            extra = () if figure is None else (attribute(field, {"doubleValue": figure}),)
            lines.append(
                record_line(
                    session,
                    agent=chance.choice(["w1", "w2"]),
                    model=chance.choice(GENERATED_MODELS),
                    cost=chance.choice(GENERATED_COSTS),
                    extra=extra,
                )
            )
    chance.shuffle(lines)
    return lines


def shown_by_agents(home: Path, asked: list[str]) -> tuple[tuple[str, ...], bool]:
    """The asked ids the real `agents --where session.id=<id>` shows a row for, and whether it
    exited 0 for every one of them."""
    shown, finished = [], True
    for session in dict.fromkeys(asked):
        result = agents_exit(home, session)
        finished = finished and result.returncode == 0
        if result.returncode == 0 and f"session={session} " in result.stdout:
            shown.append(session)
    return tuple(shown), finished


@pytest.mark.parametrize("seed", range(40))
def test_every_added_match_is_one_agents_shows(seed, tmp_path, capsys):
    home = write_home(tmp_path, generated_stream(seed))
    for asked in (["A", "B", "C", "T", "Z"], ["C", "B", "A", "A"]):
        answer = matched(home, asked, capsys)
        shown, finished = shown_by_agents(home, asked)
        assert set(answer) <= set(shown), (seed, asked, answer, shown)
        if finished:
            assert answer == shown, (seed, asked, answer, shown)


# ── The reports, session by session, in each bad form ────────────────────────

BAD_FORMS = {
    # Both requests share one agent name, so they are one row whose costs cannot be added.
    "form one": lambda session: [record_line(session, cost=1e308)] * 2,
    "form one across rows": lambda session: form_one_stream(session),
    "form two": lambda session: [
        record_line(session, model={"stringValue": "m"}),
        record_line(session, model=NUMBER_MODEL),
    ],
    "form two reversed": lambda session: [
        record_line(session, model=NUMBER_MODEL),
        record_line(session, model={"stringValue": "m"}),
    ],
}


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_runs_prints_the_pointer_for_the_clean_session_in_each_form(form, tmp_path):
    # `runs` shows RUN_SESSION and OTHER_SESSION: the second is left out by `agents`.
    home = write_home(
        tmp_path,
        [record_line(RUN_SESSION), *BAD_FORMS[form](OTHER_SESSION), record_line(FLOW_SESSION)],
    )
    assert agents_exit(home, RUN_SESSION).returncode == 0
    assert f"session={OTHER_SESSION}" not in agents_exit(home, OTHER_SESSION).stdout

    runs, _ = run_reports(home)

    assert_pointer_under_no_cost_line(runs, RUN_SESSION)
    assert f"{POINTER}{OTHER_SESSION}" not in runs.stdout
    assert RUNS_COVERAGE in runs.stdout


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_steps_prints_the_pointer_for_the_clean_parent_session_in_each_form(form, tmp_path):
    # `steps` shows FLOW_SESSION as the parent session of its workflow run. The fixture holds one
    # run, so the left-out session on each side of it is exercised in turn: another session left
    # out takes nothing from it, and the parent left out gets no pointer itself.
    beside = write_home(
        tmp_path / "beside",
        [record_line(FLOW_SESSION), *BAD_FORMS[form](RUN_SESSION)],
    )
    _, steps = run_reports(beside)
    assert STEPS_COVERAGE in steps.stdout
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)

    itself = write_home(
        tmp_path / "itself",
        [record_line(RUN_SESSION), *BAD_FORMS[form](FLOW_SESSION)],
    )
    _, steps = run_reports(itself)
    assert_report_without_pointer(steps, STEPS_COVERAGE)


def projects_with_workflow_runs(root: Path, *run_sessions: str) -> Path:
    """A projects root holding a copy of the reference workflow run under each of `run_sessions`, a
    parent session named twice holding two runs. `steps` takes a run's parent session from the
    directory that holds it."""
    source = next((PARITY / "projects").glob(f"*/{FLOW_SESSION}/subagents/workflows/*"))
    project = root / "projects" / "-home-user-work-demo"
    for number, session in enumerate(run_sessions):
        workflows = project / session / "subagents" / "workflows"
        shutil.copytree(source, workflows / f"wf_{number}")
    return project.parent


def steps_over(home: Path, projects: Path) -> subprocess.CompletedProcess[str]:
    return command(home, "steps", "--projects-root", str(projects))


def pointers_of(report: subprocess.CompletedProcess[str]) -> list[str]:
    return [
        line.split("session.id=")[1].split("`")[0]
        for line in report.stdout.splitlines()
        if line.startswith("Run `ka-telemetry agents")
    ]


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_steps_over_two_parent_sessions_points_only_at_the_clean_one(form, tmp_path):
    home = write_home(tmp_path, [record_line(FLOW_SESSION), *BAD_FORMS[form](RUN_SESSION)])
    projects = projects_with_workflow_runs(tmp_path, FLOW_SESSION, RUN_SESSION)

    steps = steps_over(home, projects)

    assert steps.returncode == 0 and steps.stderr == "", steps
    assert f"session={RUN_SESSION}" in steps.stdout and f"session={FLOW_SESSION}" in steps.stdout
    assert_pointer_under_no_cost_line(steps, FLOW_SESSION)
    assert pointers_of(steps) == [FLOW_SESSION]


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_steps_with_repeated_parents_points_once_at_each_survivor_in_report_order(form, tmp_path):
    # The stream names the sessions in the opposite order to the report, and the session left out
    # stands between the two survivors in both.
    first, left_out, last = sorted((FLOW_SESSION, RUN_SESSION, OTHER_SESSION))
    home = write_home(
        tmp_path, [record_line(last), *BAD_FORMS[form](left_out), record_line(first)]
    )
    projects = projects_with_workflow_runs(tmp_path, first, first, left_out, last)

    steps = steps_over(home, projects)

    assert steps.returncode == 0 and steps.stderr == "", steps
    assert pointers_of(steps) == [first, last]


def test_several_survivors_keep_the_reports_session_order(tmp_path):
    # RUN_SESSION and OTHER_SESSION are clean and shown by `runs`; the session left out sits
    # between them in the file and is shown by neither report's order.
    home = write_home(
        tmp_path,
        [
            record_line(OTHER_SESSION),
            *form_one_stream(UNASKED_SESSION),
            record_line(RUN_SESSION),
            record_line(FLOW_SESSION),
        ],
    )

    runs, _ = run_reports(home)

    pointers = [line for line in runs.stdout.splitlines() if line.startswith("Run `ka-telemetry")]
    assert [line.split("session.id=")[1].split("`")[0] for line in pointers] == [
        RUN_SESSION,
        OTHER_SESSION,
    ]
    assert runs.stderr == ""


# Captured at product commit ad758a4, in a disposable clone, over the stream `reports_stream` writes
# with no unasked records: the digest of every `runs` and `steps` output byte, exit status and
# stderr, in text and `--json`, with the scratch home named `<home>`.
CLEAN_REPORTS_DIGEST = "ba34cfaad094d278b0bf"


def reports_digest(home: Path) -> str:
    projects = str(PARITY / "projects")
    digest = hashlib.sha256()
    for argv in (
        ("runs", "--agents-json", str(AGENTS_JSON), "--projects-root", projects),
        ("runs", "--agents-json", str(AGENTS_JSON), "--projects-root", projects, "--json"),
        ("steps", "--projects-root", projects),
        ("steps", "--projects-root", projects, "--json"),
    ):
        done = command(home, *argv)
        for part in (str(done.returncode), _as_captured(argv, done.stdout), done.stderr):
            digest.update(part.replace(str(home), "<home>").encode())
            digest.update(b"\0")
    return digest.hexdigest()[:20]


def test_a_clean_scratch_prints_what_it_printed_before(tmp_path):
    home = write_home(tmp_path, reports_stream([]))

    assert reports_digest(home) == CLEAN_REPORTS_DIGEST


# Captured at product commit ad758a4, in a disposable clone, by `capture` over `bad_form_stream`.
BAD_FORM_CAPTURES: dict[str, str] = {
    "form one": "d69187fa42b966e74133",
    "form one across rows": "65d1874d3197be10d77d",
    "form two": "7be08508911fc6974c4c",
    "form two reversed": "7be08508911fc6974c4c",
}


def bad_form_stream(form: str) -> list[str]:
    return [record_line(RUN_SESSION), *BAD_FORMS[form](OTHER_SESSION), record_line(FLOW_SESSION)]


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_agents_and_check_and_json_output_do_not_move_in_the_bad_forms(form, tmp_path):
    home = write_home(tmp_path, bad_form_stream(form))

    assert capture(home) == BAD_FORM_CAPTURES[form]


TOO_LARGE_LINE = record_line(UNASKED_SESSION, cost=10**400)


@pytest.mark.parametrize("form", list(BAD_FORMS))
def test_a_stream_agents_stops_on_keeps_the_old_answer_through_the_notes(form, tmp_path, capsys):
    bad = BAD_FORMS[form](OTHER_SESSION)
    home = write_home(tmp_path, [record_line(RUN_SESSION), *bad, TOO_LARGE_LINE])

    assert agents_exit(home, RUN_SESSION).returncode != 0
    assert agents_exit(home, OTHER_SESSION).returncode != 0
    # The answers the lookup gave before: unasked, form two's models stopped it, and form one's
    # did not. Across rows, each row builds, so it kept both sessions there.
    alone = () if form.startswith("form two") else (RUN_SESSION,)
    assert matched(home, [RUN_SESSION], capsys) == alone
    kept = (RUN_SESSION, OTHER_SESSION) if form == "form one across rows" else ()
    assert matched(home, [RUN_SESSION, OTHER_SESSION], capsys) == kept


# ── A session whose only request sits on a counted line has no pointer (CP-969, CP-974) ──


def stray_entry_line(session: str, *, stray_first: bool) -> str:
    """One `logs.jsonl` line whose `logRecords` holds a stray `5` beside one usable request of
    `session`, in either order."""
    good = json.loads(record_line(session))["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    records = [5, *good] if stray_first else [*good, 5]
    export = {"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}
    return json.dumps({"body": export})


@pytest.mark.parametrize("stray_first", [True, False], ids=["stray-first", "stray-last"])
def test_a_session_whose_only_request_sits_on_a_counted_line_has_no_pointer(
    stray_first, tmp_path, capsys
):
    lines = [stray_entry_line(RUN_SESSION, stray_first=stray_first), record_line(FLOW_SESSION)]
    home = write_home(tmp_path, lines)

    shown = agents_exit(home, RUN_SESSION)
    runs, steps = run_reports(home)

    assert shown.returncode == 0, shown
    assert f"session={RUN_SESSION}" not in shown.stdout
    assert matched(home, [RUN_SESSION], capsys) == ()
    assert f"{POINTER}{RUN_SESSION}" not in runs.stdout
    assert f"{POINTER}{RUN_SESSION}" not in steps.stdout
    # A good line for a different asked session keeps its pointer.
    assert_agents_shows_the_cost(home, FLOW_SESSION)
    assert matched(home, [RUN_SESSION, FLOW_SESSION], capsys) == (FLOW_SESSION,)
    assert f"{POINTER}{FLOW_SESSION}" in steps.stdout
