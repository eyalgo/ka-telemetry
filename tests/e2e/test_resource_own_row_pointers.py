"""A session named only on the resource is judged by its own rows, as `agents --where` judges it.

`transcript_notes.matched_sessions` decides which sessions `runs` and `steps` point at
`ka-telemetry agents --where session.id=<id>`. A stream whose `session.id` sits on the resource and
on no record shares one row key between its sessions. The lookup used to judge the shared row's
sum and to leave a session unjudged whenever its own row could not be built on its own or held a
number for a model, so it kept a pointer for a session `agents` leaves out. It now judges such a
session by its own rows: any of them that `agents` cannot add up or whose models it cannot compare
takes the session, with all its rows, out of the answer; the costs of the rest are ranked highest
first, as `agents` adds them.

The file is self-contained: it writes its own streams with the real `Files` port, runs the real
`python -B -m ka_telemetry` entry point as the oracle, and validates the coverage addition
before comparing the prior output bytes. The `agents` and `check` output of the streams first met
here was captured once from the
product commit before this change and is committed beside this file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

from ka_telemetry import _stream_read, stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
A, D, E, R = "A", "D", "E", "R"
BIG = 1e308
TEXT = {"stringValue": "claude-a"}
NUMBER = {"intValue": 7}
A_LIST = {"arrayValue": {"values": [{"stringValue": "x"}]}}
AN_OBJECT = {"kvlistValue": {"values": [{"key": "x", "value": {"stringValue": "y"}}]}}
NO_MODEL = None
LEFT_OUT = "Session None's requests are left out of this report:"
SUMMED = stream_usage.SUMMED_FIELDS


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def number_value(number: float) -> dict:
    return {"intValue": number} if isinstance(number, int) else {"doubleValue": number}


def line(session: str | None, *, agent: str = "worker", cost: float = 0.5,
         model: dict | None = TEXT, on_record: bool = False, on_resource: bool = True,
         figures: dict[str, float] | None = None) -> str:
    """One `logs.jsonl` line holding one `api_request` record. `session` goes on the resource by
    default and on the record when `on_record`; `figures` sets any summed figure."""
    attributes = [
        attribute("event.name", {"stringValue": "api_request"}),
        attribute("agent.name", {"stringValue": agent}),
    ]
    if model is not None:
        attributes.append(attribute("model", model))
    for name, number in {"cost_usd": cost, **(figures or {})}.items():
        attributes.append(attribute(name, number_value(number)))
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


def worker(session: str, cost: float, **options) -> str:
    return line(session, agent="worker", cost=cost, **options)


def reviewer(session: str, cost: float, **options) -> str:
    return line(session, agent="reviewer", cost=cost, **options)


def write_home(root: Path, lines: list[str]) -> Path:
    home = root / "home"
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
    return home


def home_of(tmp_path: Path, lines: list[str], name: str = "stream") -> Path:
    return write_home(tmp_path / re.sub(r"\W+", "-", name), lines)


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


def matched(home: Path, sessions: list[str], capsys) -> tuple[str, ...]:
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    capsys.readouterr()
    answer = transcript_notes.matched_sessions(sessions, reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    return answer


def agents_says(home: Path, session: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """What the real `agents --where session.id=<session>` does: it exits 0 and either prints a row
    (shown) or names the session as left out and prints none."""
    shown = command(
        home, "agents", "--dir", str(home / ".ka-telemetry"), "--where", f"session.id={session}"
    )
    assert shown.returncode == 0, shown
    rows = [item for item in shown.stdout.splitlines() if item.startswith("  session=")]
    named = [item for item in shown.stdout.splitlines() if item.startswith(LEFT_OUT)]
    assert bool(rows) != bool(named), shown.stdout
    return shown, "shown" if rows else "left out"


def agents_keeps(home: Path, asked: list[str]) -> tuple[str, ...]:
    """The asked ids `agents` shows, in the order first asked."""
    return tuple(
        session
        for session in dict.fromkeys(asked)
        if agents_says(home, session)[1] == "shown"
    )


TOTAL_LEFT_OUT = "The total cost_usd of the rows is left out of this report:"


def agents_output(home: Path, session: str) -> str:
    """What the real `agents --where session.id=<session>` prints; it must exit 0."""
    shown = command(
        home, "agents", "--dir", str(home / ".ka-telemetry"), "--where", f"session.id={session}"
    )
    assert shown.returncode == 0, shown
    return shown.stdout


def own_requests_are_left_out(output: str) -> bool:
    """Whether a line begins `Session ` and holds `requests are left out of this report:`."""
    return any(
        item.startswith("Session ") and "requests are left out of this report:" in item
        for item in output.splitlines()
    )


def named_on_record(session: str, cost: float, **options) -> str:
    return worker(session, cost, on_record=True, on_resource=False, **options)


def numbered_on_record(number: int, cost: float, agent: str = "worker") -> str:
    """A request whose own record names its session by the number `number`."""
    export = json.loads(line(None, agent=agent, cost=cost))
    record = export["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append(attribute("session.id", {"intValue": number}))
    return json.dumps(export)


def in_both_orders(stream: list[str]) -> list[list[str]]:
    return [stream, stream[::-1]]


# ── The three streams of the request ─────────────────────────────────────────

STREAM_ONE = [worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(D, -BIG)]
STREAM_TWO = [worker(A, BIG, model=NUMBER), reviewer(A, BIG), reviewer(D, -BIG)]
STREAM_THREE = [worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(D, -0.5)]
ASKS = ([A], [D], [A, D], [D, A])
ANSWERS = {
    "one": (STREAM_ONE, ((), (), (), ())),
    "two": (STREAM_TWO, ((), (D,), (D,), (D,))),
    "three": (STREAM_THREE, ((), (D,), (D,), (D,))),
}


def test_stream_one_gives_no_pointer_for_either_session(tmp_path, capsys):
    home = home_of(tmp_path, STREAM_ONE)

    for asked in ASKS:
        assert matched(home, asked, capsys) == (), asked
    for session in (A, D):
        shown, verdict = agents_says(home, session)
        assert verdict == "left out", session
        assert LEFT_OUT in shown.stdout


def a_left_out_and_d_kept(home: Path) -> None:
    shown, verdict = agents_says(home, A)
    assert verdict == "left out"
    assert LEFT_OUT in shown.stdout
    shown, verdict = agents_says(home, D)
    assert verdict == "shown"
    assert any("cost_usd=-" in item for item in shown.stdout.splitlines()), shown.stdout


def test_stream_two_leaves_a_out_and_keeps_d(tmp_path, capsys):
    stream, answers = ANSWERS["two"]
    home = home_of(tmp_path, stream)

    assert [matched(home, asked, capsys) for asked in ASKS] == list(answers)
    a_left_out_and_d_kept(home)


def test_stream_three_leaves_a_out_and_keeps_d(tmp_path, capsys):
    stream, answers = ANSWERS["three"]
    home = home_of(tmp_path, stream)

    assert [matched(home, asked, capsys) for asked in ASKS] == list(answers)
    a_left_out_and_d_kept(home)


# ── The verdict is a session's own, whoever it is asked beside ───────────────


def test_an_unasked_partner_cancelling_a_session_leaves_it_out_and_takes_nothing_from_another(
    tmp_path, capsys
):
    # E is never asked: its rows cancel A's in the shared row, and D's own row is clean.
    home = home_of(
        tmp_path,
        [worker(A, BIG), worker(E, -BIG), worker(A, BIG), worker(E, -BIG), reviewer(D, 0.5)],
    )

    assert matched(home, [A, D], capsys) == (D,)
    assert matched(home, [A], capsys) == ()
    assert matched(home, [D], capsys) == (D,)
    assert matched(home, [D, A], capsys) == (D,)
    assert agents_keeps(home, [A, D]) == (D,)


def test_an_own_row_that_overflows_part_way_leaves_the_session_out_whatever_it_is_asked_beside(
    tmp_path, capsys
):
    # A's row is BIG, BIG, -BIG: the sum comes back, and the way there does not.
    home = home_of(tmp_path, [worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(A, -BIG)])

    assert matched(home, [A], capsys) == ()
    assert matched(home, [A, D], capsys) == (D,)
    assert agents_keeps(home, [A, D]) == (D,)


def test_a_token_figure_that_overflows_in_each_sessions_own_row_leaves_both_out(tmp_path, capsys):
    home = home_of(
        tmp_path,
        [
            worker(A, 0, figures={"input_tokens": BIG}),
            worker(D, 0, figures={"input_tokens": -BIG}),
            worker(A, 0, figures={"input_tokens": BIG}),
            worker(D, 0, figures={"input_tokens": -BIG}),
        ],
    )

    assert matched(home, [A, D], capsys) == ()
    for session in (A, D):
        shown, verdict = agents_says(home, session)
        assert verdict == "left out", session
        assert "could not add up their input values" in shown.stdout


def figure_stream(figure: str) -> list[str]:
    """Each session's own row holds the figure twice at a magnitude no float adds; the row they
    share cancels, so `agents` finishes and names each session."""
    return [
        worker(A, 0, figures={figure: BIG}),
        worker(D, 0, figures={figure: -BIG}),
        worker(A, 0, figures={figure: BIG}),
        worker(D, 0, figures={figure: -BIG}),
    ]


@pytest.mark.parametrize("figure", SUMMED)
def test_every_summed_figure_decides_the_own_row_verdict_not_only_cost(figure, tmp_path, capsys):
    home = home_of(tmp_path, figure_stream(figure), figure)

    assert agents_keeps(home, [A, D]) == ()
    for asked in ([A], [D], [A, D], [D, A]):
        assert matched(home, asked, capsys) == (), asked


# E, never asked, cancels A's overflowing worker row in the row they share, so `agents` finishes.
ONE_OVERFLOWING_ROW_AMONG_CLEAN_ONES = [
    worker(A, BIG), worker(E, -BIG), worker(A, BIG), worker(E, -BIG),
    reviewer(A, 0.5), reviewer(D, 0.25), worker(D, 0.25),
]


def test_a_session_excluded_by_one_own_row_loses_its_clean_rows_too(tmp_path, capsys):
    home = home_of(
        tmp_path,
        ONE_OVERFLOWING_ROW_AMONG_CLEAN_ONES,
    )

    assert matched(home, [A, D], capsys) == (D,)
    assert matched(home, [A], capsys) == ()
    assert agents_keeps(home, [A, D]) == (D,)


# ── Models ───────────────────────────────────────────────────────────────────


def numeric_model_stream(cost: float) -> list[str]:
    return [worker(A, cost, model=NUMBER), reviewer(A, cost), reviewer(D, cost)]


@pytest.mark.parametrize("cost", [0, 0.5])
def test_a_numeric_only_model_still_enters_the_ranked_cost_diagnosis(cost, tmp_path, capsys):
    # A clean session whose model is a number is kept: `agents` reads the number past.
    clean = home_of(tmp_path, numeric_model_stream(cost), "clean")
    assert matched(clean, [A, D], capsys) == (A, D)
    assert agents_keeps(clean, [A, D]) == (A, D)
    # The same shape whose costs cannot be added is left out whatever its model is.
    overflowing = home_of(tmp_path, STREAM_TWO, "overflowing")
    assert matched(overflowing, [A, D], capsys) == (D,)


MODELS = {"list": A_LIST, "object": AN_OBJECT, "absent": NO_MODEL, "number": NUMBER}


def model_streams(model: dict | None) -> dict[str, list[str]]:
    return {
        "clean": [worker(A, 0.5, model=model), worker(D, 0.25)],
        "overflowing": [worker(A, BIG, model=model), reviewer(A, BIG), reviewer(D, -BIG)],
    }


@pytest.mark.parametrize("model", MODELS.values(), ids=MODELS.keys())
def test_clean_structured_models_and_absent_models_are_judged_as_agents_judges_them(
    model, tmp_path, capsys
):
    for name, stream in model_streams(model).items():
        home = home_of(tmp_path, stream, f"{name}-{model}")

        assert matched(home, [A, D], capsys) == agents_keeps(home, [A, D]), name


def test_a_mixed_text_and_scalar_model_in_the_complete_group_still_rejects_the_group(
    tmp_path, capsys
):
    home = home_of(tmp_path, [worker(A, 0.5), worker(D, 0.5, model=NUMBER)])

    assert agents_keeps(home, [A, D]) == ()
    assert matched(home, [A, D], capsys) == ()
    assert matched(home, [D], capsys) == ()


# ── The reports ──────────────────────────────────────────────────────────────

PARITY = PRODUCT_ROOT / "tests" / "parity"
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
OTHER_SESSION = "15b8016a-f529-44fe-b6ea-1013fea8a4a8"
NO_COST_LINE = (
    "This report carries no cost, because ka-telemetry never computes a cost from tokens."
)
POINTER = "ka-telemetry agents --where session.id="


def stream_two_for(left_out: str, kept: str) -> list[str]:
    """Stream (2) with the sessions named as a transcript names them."""
    return [worker(left_out, BIG, model=NUMBER), reviewer(left_out, BIG), reviewer(kept, -BIG)]


def run_report(home: Path, name: str) -> subprocess.CompletedProcess[str]:
    if name == "runs":
        return command(
            home, "runs", "--agents-json", str(PARITY / "agents.json"),
            "--projects-root", str(PARITY / "projects"),
        )
    return command(home, "steps", "--projects-root", str(PARITY / "projects"))


def pointer_line(session: str) -> str:
    return (
        f"Run `{POINTER}{session}` to see Claude Code's cost estimate for session {session}."
    )


STATEMENT_OPENERS = (
    "The list of background runs was read from ",
    "Transcripts read: ",
    "Files read (journals, agent transcripts and meta files): ",
)


STREAM_LINE_OPENER = "To point at the per-agent report for each session that sent telemetry, "


def names_pointer_or_stream(line: str) -> bool:
    """A pointer line, or the statement's stream line, which is the one line of the statement that
    differs between a run with a stream and one without."""
    return POINTER in line or line.startswith(STREAM_LINE_OPENER)


def before_the_statement(lines: list[str]) -> list[str]:
    """The report's lines up to the coverage statement it ends with. The statement names the
    stream's state, so it differs between a run with a stream and one without, and the pointer
    tests compare the lines that come before it."""
    for position, item in enumerate(lines):
        if item.startswith(STATEMENT_OPENERS):
            return lines[:position]
    return lines


def after_the_no_cost_line(report: subprocess.CompletedProcess[str]) -> list[str]:
    lines = report.stdout.splitlines()
    assert NO_COST_LINE in lines
    lines = before_the_statement(lines)
    return lines[lines.index(NO_COST_LINE):]


def test_runs_prints_no_pointer_for_a_session_left_out_and_one_for_the_other(tmp_path):
    home = home_of(tmp_path, stream_two_for(RUN_SESSION, OTHER_SESSION))

    report = run_report(home, "runs")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [NO_COST_LINE, pointer_line(OTHER_SESSION)]
    assert RUN_SESSION not in "".join(
        item for item in report.stdout.splitlines() if POINTER in item
    )


def test_steps_prints_no_pointer_for_a_left_out_session(tmp_path):
    home = home_of(tmp_path, stream_two_for(FLOW_SESSION, OTHER_SESSION))

    report = run_report(home, "steps")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [NO_COST_LINE]
    assert POINTER not in report.stdout


def test_steps_prints_the_pointer_for_a_kept_session(tmp_path):
    home = home_of(tmp_path, stream_two_for(OTHER_SESSION, FLOW_SESSION))

    report = run_report(home, "steps")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [NO_COST_LINE, pointer_line(FLOW_SESSION)]


@pytest.mark.parametrize(
    ("name", "left_out", "kept"),
    [("runs", RUN_SESSION, OTHER_SESSION), ("steps", FLOW_SESSION, OTHER_SESSION),
     ("steps", OTHER_SESSION, FLOW_SESSION)],
)
def test_reports_differ_from_the_telemetry_free_run_only_by_the_pointer_lines(
    name, left_out, kept, tmp_path
):
    home = home_of(tmp_path, stream_two_for(left_out, kept), "with-telemetry")
    bare = tmp_path / "bare" / "home"
    bare.mkdir(parents=True)

    report = run_report(home, name)
    without = run_report(bare, name)

    assert (report.returncode, report.stderr) == (without.returncode, without.stderr) == (0, "")
    body = [item for item in report.stdout.splitlines() if not names_pointer_or_stream(item)]
    assert body == [
        item for item in without.stdout.splitlines() if not names_pointer_or_stream(item)
    ]


# ── Spill, late records and bounded memory ───────────────────────────────────


def padding(count: int) -> list[str]:
    """Rows of a third session, each its own agent."""
    return [line("F", agent=f"filler-{n}", cost=0.25) for n in range(count)]


def own_padding(sessions: tuple[str, ...], count: int) -> list[str]:
    """Zero-cost rows of each asked session, each under an agent of its own, so every store pushes
    rows out and the later records meet rows that are no longer in memory."""
    return [
        line(session, agent=f"own-{session}-{n}", cost=0)
        for n in range(count)
        for session in sessions
    ]


def with_other_rows(stream: list[str]) -> list[str]:
    return [*padding(40), *stream]


def with_own_rows_ahead(stream: list[str]) -> list[str]:
    return [stream[0], *own_padding((A, D), 3), *padding(3), *stream[1:]]


SHAPES = {"40 other rows first": with_other_rows, "own rows ahead of the later records":
          with_own_rows_ahead}


@pytest.mark.parametrize("stream_name", sorted(ANSWERS))
@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("resident", [None, 2])
def test_each_answer_holds_when_other_rows_spill_the_stores(
    resident, shape, stream_name, tmp_path, capsys, monkeypatch
):
    stream, answers = ANSWERS[stream_name]
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    home = home_of(tmp_path, SHAPES[shape](stream), f"{stream_name}-{shape}-{resident}")

    for asked, expected in zip(ASKS, answers):
        assert matched(home, asked, capsys) == expected, asked


def test_a_late_record_naming_the_id_on_the_record_gives_no_pointer(
    tmp_path, capsys, monkeypatch
):
    # A is first met by the resource alone, its overflowing rows pushed out, and then named on a
    # record: it is a session named both ways, and its own resource-only requests, which `agents`
    # leaves out, take its pointer. Spilled and unspilled rows answer alike.
    stream = [
        worker(A, BIG), worker(A, BIG), *padding(40),
        worker(A, 0.5, on_record=True, on_resource=False),
    ]
    home = home_of(tmp_path, stream)
    unspilt = matched(home, [A], capsys)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)

    assert matched(home, [A], capsys) == unspilt == ()


# A is named on a record once and by the resource on rows of its own that overflow, so it is a
# session named both ways and `agents` leaves its own resource-only requests out; E cancels them in
# the row they share, so the shared group stands. D is a clean session named only on the resource.
MIXED_BESIDE_RESOURCE_ONLY = [
    worker(A, BIG), worker(E, -BIG), worker(A, BIG), worker(E, -BIG),
    reviewer(A, 0.5, on_record=True, on_resource=False), line(D, agent="tester", cost=0.5),
]


@pytest.mark.parametrize("resident", [None, 2])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_the_pinned_stream_drops_a_and_keeps_d(resident, reversed_lines, tmp_path, capsys,
                                               monkeypatch):
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    stream = [*MIXED_BESIDE_RESOURCE_ONLY, *padding(6)]
    lines = stream[::-1] if reversed_lines else stream
    home = home_of(tmp_path, lines, f"{resident}-{reversed_lines}")

    for asked, expected in (([A], ()), ([D], (D,)), ([A, D], (D,)), ([D, A], (D,))):
        assert matched(home, asked, capsys) == expected, asked


# ── A session named both ways is judged on its own requests ──────────────────
#
# A asked id with a record that names it on its own `session.id`, and a request that only the
# resource names for it. `agents --where session.id=A` keeps the two apart, a group each, and leaves
# the session's requests out only for a group of A's own that it cannot add up.

BOTH_WAYS_ONE = [named_on_record(A, BIG), worker(A, BIG)]
BOTH_WAYS_TWO = [named_on_record(A, 0.5), worker(A, BIG), worker(A, BIG)]
CLEAN_D = line(D, agent="tester", cost=0.5)


@pytest.mark.parametrize("stream", in_both_orders(BOTH_WAYS_ONE), ids=["written", "reversed"])
def test_stream_one_keeps_the_pointer_for_a_session_named_both_ways(stream, tmp_path, capsys):
    home = home_of(tmp_path, stream)

    assert matched(home, [A], capsys) == (A,)
    shown, verdict = agents_says(home, A)
    assert verdict == "shown"
    assert TOTAL_LEFT_OUT in shown.stdout
    assert not own_requests_are_left_out(shown.stdout)


@pytest.mark.parametrize("stream", in_both_orders(BOTH_WAYS_TWO), ids=["written", "reversed"])
def test_stream_two_drops_the_pointer_for_a_session_named_both_ways(stream, tmp_path, capsys):
    home = home_of(tmp_path, stream)

    assert matched(home, [A], capsys) == ()
    assert own_requests_are_left_out(agents_output(home, A))


@pytest.mark.parametrize("place", ["first", "between", "last"])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_stream_one_beside_a_clean_d_keeps_each_asked_order(place, reversed_lines, tmp_path,
                                                            capsys):
    base = BOTH_WAYS_ONE[::-1] if reversed_lines else BOTH_WAYS_ONE
    stream = {"first": [CLEAN_D, *base], "between": [base[0], CLEAN_D, base[1]],
              "last": [*base, CLEAN_D]}[place]
    home = home_of(tmp_path, stream, f"{place}-{reversed_lines}")

    assert matched(home, [A, D], capsys) == (A, D)
    assert matched(home, [D, A], capsys) == (D, A)
    assert matched(home, [A], capsys) == (A,)
    assert matched(home, [D], capsys) == (D,)
    assert agents_keeps(home, [A, D]) == (A, D)
    # Each id once, in the order first asked; an id the stream never names; an empty ask.
    assert matched(home, [A, D, A, D], capsys) == (A, D)
    assert matched(home, ["Z", D, "Z", A], capsys) == (D, A)
    assert matched(home, ["Z"], capsys) == ()
    assert matched(home, [], capsys) == ()


@pytest.mark.parametrize("stream", in_both_orders(BOTH_WAYS_TWO), ids=["written", "reversed"])
@pytest.mark.parametrize("place", ["first", "last"])
@pytest.mark.parametrize("agent", ["tester", "worker"])
def test_bare_stream_two_beside_a_clean_d_gives_no_pointer_for_either(
    stream, place, agent, tmp_path, capsys
):
    clean = line(D, agent=agent, cost=0.5)
    lines = [clean, *stream] if place == "first" else [*stream, clean]
    home = home_of(tmp_path, lines, f"{place}-{agent}-{stream[0] == BOTH_WAYS_TWO[0]}")

    for asked in ([A], [D], [A, D], [D, A]):
        assert matched(home, asked, capsys) == (), asked
    shown = agents_output(home, D)
    assert LEFT_OUT in shown
    assert not [item for item in shown.splitlines() if item.startswith("  session=")]


def test_a_total_left_out_takes_nothing_from_a_both_ways_session(tmp_path, capsys):
    home = home_of(tmp_path, [*BOTH_WAYS_ONE, reviewer(A, -BIG)])

    assert matched(home, [A], capsys) == (A,)
    shown = agents_output(home, A)
    assert TOTAL_LEFT_OUT in shown
    assert not own_requests_are_left_out(shown)


# CP-938: record side clean, the requests only the resource names for A failing in each way.
RESOURCE_SIDE_FAILURES = {
    "one row's cost": [worker(A, BIG), worker(A, BIG)],
    "costs of two agents": [worker(A, BIG), reviewer(A, BIG)],
    "models partly text, partly a number": [worker(A, 0.5), worker(A, 0.5, model=NUMBER)],
    "a numeric-only model among the costs": [worker(A, BIG, model=NUMBER), reviewer(A, BIG)],
    **{f"{figure} figure": [worker(A, 0, figures={figure: BIG})] * 2 for figure in SUMMED},
}


@pytest.mark.parametrize("name", sorted(RESOURCE_SIDE_FAILURES))
def test_each_reason_agents_leaves_a_both_ways_session_out_removes_its_pointer(
    name, tmp_path, capsys
):
    lines = [named_on_record(A, 0.25), *RESOURCE_SIDE_FAILURES[name]]
    home = home_of(tmp_path, lines, re.sub(r"\W+", "-", name))

    assert own_requests_are_left_out(agents_output(home, A)), name
    assert matched(home, [A], capsys) == ()


def test_an_unasked_cancelling_partner_does_not_hide_a_both_ways_sessions_failure(
    tmp_path, capsys
):
    alone = [named_on_record(A, 0.25), *RESOURCE_SIDE_FAILURES["one row's cost"]]
    home = home_of(tmp_path, [*alone, worker(E, -BIG), worker(E, -BIG)], "with-partner")
    isolated = home_of(tmp_path, alone, "isolated")

    assert own_requests_are_left_out(agents_output(isolated, A))
    assert matched(home, [A], capsys) == ()


def test_a_number_on_the_record_and_its_text_on_the_resource_name_one_session(tmp_path, capsys):
    home = home_of(tmp_path, [numbered_on_record(7, BIG), worker("7", BIG)])

    assert matched(home, ["7"], capsys) == ("7",)
    assert not own_requests_are_left_out(agents_output(home, "7"))
    # The number and the text name two groups; one keyed by the printable id would add them.
    both = home_of(tmp_path, [numbered_on_record(7, BIG), named_on_record("7", BIG),
                              worker("7", BIG)], "number-text-and-resource")
    assert matched(both, ["7"], capsys) == ("7",)


RECORD_SIDE = {
    "one row's cost cannot be added": ([named_on_record(A, BIG), named_on_record(A, BIG),
                                        worker(A, 0.5)], ()),
    "costs of two agents cannot be added": ([named_on_record(A, BIG),
                                             reviewer(A, BIG, on_record=True, on_resource=False),
                                             worker(A, 0.5)], ()),
    "a clean extra row beside a failing one": ([named_on_record(A, BIG), named_on_record(A, BIG),
                                                reviewer(A, 0.25, on_record=True,
                                                         on_resource=False),
                                                worker(A, 0.5)], ()),
    "costs that add": ([named_on_record(A, 0.25), worker(A, 0.5)], (A,)),
}


@pytest.mark.parametrize("name", sorted(RECORD_SIDE))
def test_a_failing_record_side_removes_the_whole_session_and_a_clean_one_keeps_it(
    name, tmp_path, capsys
):
    lines, expected = RECORD_SIDE[name]
    home = home_of(tmp_path, lines, re.sub(r"\W+", "-", name))

    assert matched(home, [A], capsys) == expected
    assert own_requests_are_left_out(agents_output(home, A)) == (expected == ())


# CP-938, for a session named by a number and by its text as well: the spellings are two groups of
# the report, and `agents` names the session left out for either of them.
SPELLING_LEFT_OUT = {
    "the number's row": [numbered_on_record(7, BIG), numbered_on_record(7, BIG),
                         named_on_record("7", 0.25), worker("7", 0.5)],
    "the number's costs of two agents": [numbered_on_record(7, BIG),
                                         numbered_on_record(7, BIG, agent="reviewer"),
                                         named_on_record("7", 0.25), worker("7", 0.5)],
    "the text's row": [named_on_record("7", BIG), named_on_record("7", BIG),
                       numbered_on_record(7, 0.25), worker("7", 0.5)],
}


@pytest.mark.parametrize("name", sorted(SPELLING_LEFT_OUT))
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
@pytest.mark.parametrize("resident", [None, 2])
def test_a_spelling_left_out_takes_the_pointer_of_a_both_ways_session(
    name, reversed_lines, resident, tmp_path, capsys, monkeypatch
):
    stream = SPELLING_LEFT_OUT[name]
    home = home_of(tmp_path, stream[::-1] if reversed_lines else stream, name)
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)

    assert own_requests_are_left_out(agents_output(home, "7"))
    assert matched(home, ["7"], capsys) == ()


# CP-938, on a report `agents` could build: it looks for a session to leave out only when the
# report of all the session's rows cannot be built. Costs of one group that overflow on their own
# leave nothing out where the rows of the other group, ranked ahead of them, bring the sum back.
COSTS_THE_REPORT_ADDS = {
    "a record's cost ahead of the resource's": [named_on_record(A, BIG), worker(A, -BIG),
                                                reviewer(A, -BIG)],
    "the resource's cost ahead of the records'": [worker(A, BIG), named_on_record(A, -BIG),
                                                  reviewer(A, -BIG, on_record=True,
                                                           on_resource=False)],
}
# The same costs with nothing ahead of them: the report cannot be built, and they are left out.
COSTS_THE_REPORT_CANNOT_ADD = {
    "the resource's, past a small record": [named_on_record(A, 0.25), worker(A, -BIG),
                                            reviewer(A, -BIG)],
    "the records', past a small resource": [worker(A, 0.25), named_on_record(A, -BIG),
                                            reviewer(A, -BIG, on_record=True, on_resource=False)],
    "a group that fails beside a cost with no rank": [named_on_record(A, BIG),
                                                      reviewer(A, BIG, on_record=True,
                                                               on_resource=False),
                                                      worker(A, float("nan"))],
}


@pytest.mark.parametrize("name", sorted(COSTS_THE_REPORT_ADDS))
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
@pytest.mark.parametrize("resident", [None, 2])
def test_costs_the_report_adds_leave_a_both_ways_session_its_pointer(
    name, reversed_lines, resident, tmp_path, capsys, monkeypatch
):
    stream = COSTS_THE_REPORT_ADDS[name]
    home = home_of(tmp_path, stream[::-1] if reversed_lines else stream, name)
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)

    assert not own_requests_are_left_out(agents_output(home, A))
    assert matched(home, [A], capsys) == (A,)


@pytest.mark.parametrize("name", sorted(COSTS_THE_REPORT_CANNOT_ADD))
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
@pytest.mark.parametrize("resident", [None, 2])
def test_costs_the_report_cannot_add_take_a_both_ways_sessions_pointer(
    name, reversed_lines, resident, tmp_path, capsys, monkeypatch
):
    stream = COSTS_THE_REPORT_CANNOT_ADD[name]
    home = home_of(tmp_path, stream[::-1] if reversed_lines else stream, name)
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)

    assert own_requests_are_left_out(agents_output(home, A))
    assert matched(home, [A], capsys) == ()


def not_a_number_on_record(cost: float, agent: str = "worker") -> str:
    """A request whose own record holds the float that is not equal to itself for its session."""
    export = json.loads(line(None, agent=agent, cost=cost))
    record = export["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append(attribute("session.id", {"doubleValue": float("nan")}))
    return json.dumps(export)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([not_a_number_on_record(BIG), worker("nan", BIG)], ("nan",)),
        ([not_a_number_on_record(BIG), not_a_number_on_record(BIG, agent="reviewer"),
          worker("nan", 0.5)], ()),
    ],
    ids=["two groups, each adds", "the record's group cannot add"],
)
def test_a_session_named_by_the_float_not_equal_to_itself_is_one_group(
    lines, expected, tmp_path, capsys
):
    # JSON reads every such float as one object, so `agents` holds them as one session; a slot for
    # each would leave the overflow of the second stream unseen.
    home = home_of(tmp_path, lines)

    assert own_requests_are_left_out(agents_output(home, "nan")) == (expected == ())
    assert matched(home, ["nan"], capsys) == expected


# CP-942: the answers that moved, with 40 other sessions' rows ahead and between, rows pushed out
# of memory, and either order of the lines.
MOVED_ANSWERS = {
    "stream one": (BOTH_WAYS_ONE, [A], (A,)),
    "stream two": (BOTH_WAYS_TWO, [A], ()),
    "stream one beside D": ([*BOTH_WAYS_ONE, CLEAN_D], [D, A], (D, A)),
    "bare stream two beside D": ([*BOTH_WAYS_TWO, CLEAN_D], [A, D], ()),
    "the pinned stream": (MIXED_BESIDE_RESOURCE_ONLY, [A, D], (D,)),
    "a total left out": ([*BOTH_WAYS_ONE, reviewer(A, -BIG)], [A], (A,)),
    "a number and its text": ([numbered_on_record(7, BIG), worker("7", BIG)], ["7"], ("7",)),
}
LAYOUTS = {
    "none": lambda stream: stream,
    "40 ahead": lambda stream: [*padding(40), *stream],
    "40 between": lambda stream: [
        item for line_ in stream for item in (*padding(40), line_)
    ],
}


@pytest.mark.parametrize("name", sorted(MOVED_ANSWERS))
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
@pytest.mark.parametrize("resident", [None, 2])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_forty_other_sessions_rows_ahead_and_between_change_no_answer(
    name, layout, resident, reversed_lines, tmp_path, capsys, monkeypatch
):
    stream, asked, expected = MOVED_ANSWERS[name]
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    lines = LAYOUTS[layout](stream[::-1] if reversed_lines else stream)
    home = home_of(tmp_path, lines, f"{name}-{layout}-{resident}-{reversed_lines}")

    assert matched(home, asked, capsys) == expected


# CP-942 names every answer of CP-933 to CP-941, so the rest of them take the same layouts. The
# `agents` output of these streams is captured without the 40 rows: padding adds no new shape.
OTHER_ANSWERS = {
    **{f"resource side, {name}": ([named_on_record(A, 0.25), *lines], [A], ())
       for name, lines in RESOURCE_SIDE_FAILURES.items()},
    **{f"record side, {name}": (lines, [A], expected)
       for name, (lines, expected) in RECORD_SIDE.items()},
    **{f"a spelling left out, {name}": (lines, ["7"], ())
       for name, lines in SPELLING_LEFT_OUT.items()},
    **{f"costs the report adds, {name}": (lines, [A], (A,))
       for name, lines in COSTS_THE_REPORT_ADDS.items()},
    "stream one beside D, each asked": ([*BOTH_WAYS_ONE, CLEAN_D], [A, D], (A, D)),
    "another session puts the group out": (
        [named_on_record(A, 0.5), line(A, agent="a2", cost=0.5),
         line(E, agent="e1", cost=BIG), line(E, agent="e1", cost=BIG)], [A], (A,)),
    "another session's models put the group out": (
        [named_on_record(A, 0.5), line(A, agent="a2", cost=0.5),
         line(E, agent="e1", cost=0.25), line(E, agent="e1", cost=0.25, model=NUMBER)], [A], (A,)),
}


@pytest.mark.parametrize("name", sorted(OTHER_ANSWERS))
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
@pytest.mark.parametrize("resident", [None, 2])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_forty_other_sessions_rows_leave_every_other_answer_as_it_is(
    name, layout, resident, reversed_lines, tmp_path, capsys, monkeypatch
):
    stream, asked, expected = OTHER_ANSWERS[name]
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    lines = LAYOUTS[layout](stream[::-1] if reversed_lines else stream)
    home = home_of(tmp_path, lines, f"{name}-{layout}-{resident}-{reversed_lines}")

    assert matched(home, asked, capsys) == expected


MEMORY_DRIVER = """
import json
import resource
import sys
import tempfile
from pathlib import Path

checkout, rows, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
sys.path.insert(0, checkout)
from ka_telemetry import stream_usage, transcript_notes


def record(session, agent, cost, on_record=False):
    attributes = [
        {"key": "event.name", "value": {"stringValue": "api_request"}},
        {"key": "agent.name", "value": {"stringValue": agent}},
        {"key": "cost_usd", "value": {"doubleValue": cost}},
        {"key": "model", "value": {"stringValue": "claude-a"}},
    ]
    placed = {"key": "session.id", "value": {"stringValue": session}}
    if on_record:
        attributes.append(placed)
    resource_attributes = [] if on_record else [placed]
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": resource_attributes},
                                "scopeLogs": [scope]}]}
    return json.dumps({"body": export}) + "\\n"


directory = Path(tempfile.mkdtemp()) / ".ka-telemetry"
directory.mkdir()
with open(directory / "logs.jsonl", "w") as stream:
    if mode == "resource":
        stream.write(record("A", "worker", 1e308))
        stream.write(record("U", "worker", -1e308))  # cancels A's cost in the row they share
    elif mode == "both ways, kept":
        stream.write(record("A", "recorded", 1e308, on_record=True))
        stream.write(record("A", "worker", 1e308))  # the two groups overflow only together
    else:
        stream.write(record("A", "recorded", 0.5, on_record=True))
        stream.write(record("A", "worker", 1e308))
        stream.write(record("U", "worker", -1e308))  # cancels A's cost in the row they share
    for number in range(rows):
        stream.write(record("A", f"own-{number}", 0.0))
        stream.write(record(f"U{number}", f"other-{number}", 0.25))
    if mode == "resource":
        stream.write(record("A", "worker", 1e308))  # the late overflow, of A's own row
        stream.write(record("U", "worker", -1e308))
    elif mode == "both ways, kept":
        stream.write(record("A", "late", 0.5))  # a late contribution to the ranked costs
    else:
        stream.write(record("A", "worker", 1e308))  # the late overflow, of A's own resource row
        stream.write(record("U", "worker", -1e308))
    stream.write(record("D", "reviewer", 0.5))
reader = stream_usage.Reader(files=stream_usage.Files(), directory=directory)
answer = transcript_notes.matched_sessions(["A", "D"], reader)
print(json.dumps({"answer": list(answer),
                  "peak": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))
"""
SMALL_ROWS, LARGE_ROWS, ALLOWED_GROWTH = 3_000, 18_000, 1.5


def own_row_memory(rows: int, mode: str = "resource") -> dict:
    done = subprocess.run(
        [sys.executable, "-I", "-c", MEMORY_DRIVER, str(PRODUCT_ROOT), str(rows), mode],
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_own_row_lookup_memory_is_bounded_by_asked_ids():
    small, large = own_row_memory(SMALL_ROWS), own_row_memory(LARGE_ROWS)

    # The answer is asserted too, so a lookup that failed and answered empty cannot pass as small.
    assert small["answer"] == large["answer"] == ["D"]
    assert large["peak"] <= ALLOWED_GROWTH * small["peak"], (small["peak"], large["peak"])


@pytest.mark.parametrize(
    ("mode", "answer"), [("both ways, kept", ["A", "D"]), ("both ways, rejected", ["D"])]
)
def test_both_ways_lookup_memory_is_bounded_by_asked_ids(mode, answer):
    small, large = own_row_memory(SMALL_ROWS, mode), own_row_memory(LARGE_ROWS, mode)

    # The answers are asserted too, so a lookup that failed and answered empty cannot pass as small.
    assert small["answer"] == large["answer"] == answer
    assert large["peak"] <= ALLOWED_GROWTH * small["peak"], (small["peak"], large["peak"])


# ── Failures: silent, whole-call, every store closed ─────────────────────────


class _FailingDatabase:
    """A scratch database that fails at one step and records that it was closed."""

    def __init__(self, database, step: str, closed: list[bool]) -> None:
        self._database = database
        self._step = step
        self._closed = closed
        self._passes_over_the_rows = 0

    def __enter__(self):
        self._database.__enter__()
        return self

    def __exit__(self, *exc):
        return self._database.__exit__(*exc)

    def execute(self, sql, *args):
        import sqlite3

        if self._step == "read" and sql.startswith("SELECT"):
            raise sqlite3.OperationalError("read refused")
        if self._step == "write" and sql.startswith(("INSERT", "UPDATE")):
            raise sqlite3.OperationalError("write refused")
        if sql.startswith("SELECT state"):  # a pass over every row, not a look-up of one
            self._passes_over_the_rows += 1
            if self._step == f"pass {self._passes_over_the_rows}":
                raise sqlite3.OperationalError("pass refused")
        return self._database.execute(sql, *args)

    def executemany(self, sql, *args):
        import sqlite3

        if self._step == "write":
            raise sqlite3.OperationalError("write refused")
        return self._database.executemany(sql, *args)

    def close(self):
        import sqlite3

        self._database.close()
        self._closed.append(True)
        if self._step == "close":
            raise sqlite3.OperationalError("close refused")


FAILURE_STREAM = [
    worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(D, -0.5),
    *own_padding((A, D), 3), *padding(6),
]


@pytest.mark.parametrize(
    ("store", "step"),
    [("session_rows.db", "read"), ("session_rows.db", "pass 1"), ("session_rows.db", "pass 2"),
     ("costs.db", "read"), ("session_rows.db", "close"), ("costs.db", "close")],
    ids=["while a later record looks up its row", "during the own-row pass",
         "during the pass that ranks the rows kept", "during cost ranking",
         "in cleanup after a survivor", "in cleanup of the cost store"],
)
def test_a_failure_while_iterating_own_rows_answers_empty_and_closes_every_store(
    store, step, tmp_path, capsys, monkeypatch
):
    import sqlite3

    real = sqlite3.connect
    opened: dict[str, list[bool]] = {}

    def connect(path, *args, **kwargs):
        name = Path(str(path)).name
        closed = opened.setdefault(name, [])
        failing = step if name == store else "none"
        return _FailingDatabase(real(path, *args, **kwargs), failing, closed)

    home = home_of(tmp_path, FAILURE_STREAM)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    monkeypatch.setattr(sqlite3, "connect", connect)
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")

    assert transcript_notes.matched_sessions([A, D], reader) == ()
    with pytest.raises(sqlite3.OperationalError):
        stream_usage.agent_session_matches((A, D), reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert store in opened
    assert all(closed for closed in opened.values()), opened


# ── Where `agents` stops, the old answer stays ───────────────────────────────

OVERSIZED = 10**400


def stopper() -> str:
    return line("O", agent="oversized", cost=OVERSIZED, on_record=True, on_resource=False)


def lookup_outcome(home: Path, asked: list[str], capsys) -> tuple:
    """The facade's value or the name of what it raised, and the wrapper's answer, silent."""
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    try:
        facade = ("value", stream_usage.agent_session_matches(tuple(asked), reader))
    except Exception as failure:  # the test records what is raised
        facade = ("raised", type(failure).__name__)
    return facade, matched(home, asked, capsys)


# Recorded from the product commit before this change, asked `[A, D]`; never computed from this
# tree. A's own row overflows, a value too large for a float stops `agents`, and the old answer is
# kept, a raised failure included.
STOPPING_BESIDE_AN_OWN_ROW_FAILURE = {
    "oversized first": ([stopper(), worker(A, BIG), worker(A, BIG), reviewer(D, 0.5)],
                        (("raised", "OverflowError"), ())),
    "oversized last": ([worker(A, BIG), worker(A, BIG), reviewer(D, 0.5), stopper()],
                       (("raised", "OverflowError"), ())),
}


@pytest.mark.parametrize("resident", [None, 2])
@pytest.mark.parametrize("name", sorted(STOPPING_BESIDE_AN_OWN_ROW_FAILURE))
def test_a_resource_only_own_row_failure_beside_a_stopping_oversized_value_keeps_the_stopped_answer(
    name, resident, tmp_path, capsys, monkeypatch
):
    stream, expected = STOPPING_BESIDE_AN_OWN_ROW_FAILURE[name]
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    home = home_of(tmp_path, [*stream, *padding(6)], f"{name}-{resident}")

    assert lookup_outcome(home, [A, D], capsys) == expected


# ── What stays where it was ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["stream one", "stream two"])
@pytest.mark.parametrize("place", ["first", "last"])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
@pytest.mark.parametrize("resident", [None, 2])
def test_a_stopping_value_keeps_the_old_answer_for_both_streams(
    name, place, reversed_lines, resident, tmp_path, capsys, monkeypatch
):
    stream = BOTH_WAYS_ONE if name == "stream one" else BOTH_WAYS_TWO
    expected = (A,) if name == "stream one" else ()
    if resident is not None:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
    base = stream[::-1] if reversed_lines else stream
    lines = [stopper(), *base, *padding(6)] if place == "first" else [*base, *padding(6), stopper()]
    home = home_of(tmp_path, lines, f"{name}-{place}-{reversed_lines}-{resident}")

    assert command(
        home, "agents", "--dir", str(home / ".ka-telemetry"), "--where", f"session.id={A}"
    ).returncode != 0
    assert matched(home, [A], capsys) == expected


# Sessions named one way, with the ids they are asked as and the answers they have at the product
# commit before this change, asked alone and beside stream (1) or (2), whose own answer moves.
ONE_WAY_SESSIONS = {
    "resource-only, overflowing": ("X", [worker("X", BIG), worker("X", BIG)],
                                   {"alone": (), "one": (), "two": ()}),
    "resource-only, clean": ("Y", [line("Y", agent="y1")],
                             {"alone": ("Y",), "one": ("Y",), "two": ()}),
    "record-only, clean": ("Z", [named_on_record("Z", 0.25)],
                           {"alone": ("Z",), "one": ("Z",), "two": ("Z",)}),
    "record-only, overflowing": ("W", [named_on_record("W", BIG), named_on_record("W", BIG)],
                                 {"alone": (), "one": (), "two": ()}),
}


@pytest.mark.parametrize("name", sorted(ONE_WAY_SESSIONS))
@pytest.mark.parametrize("beside", ["alone", "one", "two"])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_a_session_named_only_one_way_keeps_its_answer_on_every_stream(
    name, beside, reversed_lines, tmp_path, capsys
):
    session, lines, answers = ONE_WAY_SESSIONS[name]
    both_ways = {"one": BOTH_WAYS_ONE, "two": BOTH_WAYS_TWO}.get(beside, [])
    stream = [*(both_ways[::-1] if reversed_lines else both_ways), *lines]
    home = home_of(tmp_path, stream, f"{name}-{beside}-{reversed_lines}")

    assert matched(home, [session], capsys) == answers[beside]
    # Asked beside the both-ways id, its own answer is the one thing that does not decide this
    # one's.
    beside_a = tuple(item for item in matched(home, [A, session], capsys) if item != A)
    assert beside_a == answers[beside]


def structured_on_record(cost: float, value: dict) -> str:
    """A request of A's resource whose own record holds `value` for `session.id`."""
    export = json.loads(line(A, agent="reviewer", cost=cost))
    record = export["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append(attribute("session.id", value))
    return json.dumps(export)


def test_a_record_precedence_and_structured_session_values_keep_their_answers(tmp_path, capsys):
    # A record naming A in both places counts as named on the record: with a request only the
    # resource names, A is named both ways and is judged on its own requests.
    home = home_of(tmp_path, [worker(A, BIG, on_record=True), worker(A, BIG)], "precedence")
    assert matched(home, [A], capsys) == (A,)
    assert not own_requests_are_left_out(agents_output(home, A))
    # Named in both places and nowhere else, its two rows are one group, and they cannot be added.
    home = home_of(tmp_path, [worker(A, BIG, on_record=True),
                              reviewer(A, BIG, on_record=True)], "precedence-alone")
    assert matched(home, [A], capsys) == ()
    assert own_requests_are_left_out(agents_output(home, A))
    # A `session.id` held as a list on the record is outside the new judgement.
    home = home_of(tmp_path, [structured_on_record(BIG, A_LIST), worker(A, BIG)], "list-one")
    assert matched(home, [A], capsys) == (A,)
    assert not own_requests_are_left_out(agents_output(home, A))
    home = home_of(tmp_path, [structured_on_record(0.5, A_LIST), worker(A, BIG), worker(A, BIG)],
                   "list-two")
    assert matched(home, [A], capsys) == ()
    assert own_requests_are_left_out(agents_output(home, A))


# ── runs and steps ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("report_name", ["runs", "steps"])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_runs_and_steps_print_the_pointer_on_stream_one(report_name, reversed_lines, tmp_path):
    session = RUN_SESSION if report_name == "runs" else FLOW_SESSION
    stream = [named_on_record(session, BIG), worker(session, BIG)]
    home = home_of(tmp_path, stream[::-1] if reversed_lines else stream, "with-telemetry")
    bare = tmp_path / "bare" / "home"
    bare.mkdir(parents=True)

    report = run_report(home, report_name)
    without = run_report(bare, report_name)

    assert (report.returncode, report.stderr) == (0, "")
    assert after_the_no_cost_line(report) == [NO_COST_LINE, pointer_line(session)]
    body = [item for item in report.stdout.splitlines() if not names_pointer_or_stream(item)]
    assert body == [
        item for item in without.stdout.splitlines() if not names_pointer_or_stream(item)
    ]


@pytest.mark.parametrize("report_name", ["runs", "steps"])
@pytest.mark.parametrize("reversed_lines", [False, True], ids=["written", "reversed"])
def test_runs_and_steps_print_no_pointer_on_stream_two(report_name, reversed_lines, tmp_path):
    session = RUN_SESSION if report_name == "runs" else FLOW_SESSION
    stream = [named_on_record(session, 0.5), worker(session, BIG), worker(session, BIG)]
    home = home_of(tmp_path, stream[::-1] if reversed_lines else stream)

    report = run_report(home, report_name)

    assert (report.returncode, report.stderr) == (0, "")
    assert after_the_no_cost_line(report) == [NO_COST_LINE]
    assert session not in "".join(item for item in report.stdout.splitlines() if POINTER in item)


# ── Failures and the memory bound of the added judgement ─────────────────────

# A is named on a record and by the resource, both clean; D is clean. Rows are pushed out of memory,
# so each store opens, and every one of them is written and read back.
BOTH_WAYS_FAILURE_STREAM = [
    named_on_record(A, 0.25), worker(A, 0.25), line(D, agent="tester", cost=0.5),
    *own_padding((A, D), 3), *padding(6),
]


def _count_the_stores(monkeypatch, store: str, step: str) -> dict[str, list[bool]]:
    import sqlite3

    real = sqlite3.connect
    opened: dict[str, list[bool]] = {}

    def connect(path, *args, **kwargs):
        name = Path(str(path)).name
        closed = opened.setdefault(name, [])
        failing = step if name == store else "none"
        return _FailingDatabase(real(path, *args, **kwargs), failing, closed)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return opened


def test_a_both_ways_session_survives_with_every_store_closed(tmp_path, capsys, monkeypatch):
    home = home_of(tmp_path, BOTH_WAYS_FAILURE_STREAM)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    opened = _count_the_stores(monkeypatch, "none", "none")

    assert matched(home, [A, D], capsys) == (A, D)
    assert {"session_rows.db", "costs.db"} <= set(opened)
    assert all(closed for closed in opened.values()), opened


@pytest.mark.parametrize(
    ("store", "step"),
    [("session_rows.db", "read"), ("session_rows.db", "pass 1"), ("session_rows.db", "pass 2"),
     ("costs.db", "read"), ("session_rows.db", "close"), ("costs.db", "close"),
     ("session_rows.db", "write"), ("costs.db", "write")],
    ids=["while a later record looks up its row", "during the own-request pass",
         "during the pass that ranks the rows kept", "during cost ranking",
         "in cleanup after a survivor", "in cleanup of the cost store",
         "while writing a row", "while writing a cost"],
)
def test_a_failure_in_the_added_judgement_answers_empty_for_the_whole_call(
    store, step, tmp_path, capsys, monkeypatch
):
    import sqlite3

    home = home_of(tmp_path, BOTH_WAYS_FAILURE_STREAM)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    opened = _count_the_stores(monkeypatch, store, step)
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")

    assert transcript_notes.matched_sessions([A, D], reader) == ()
    with pytest.raises(sqlite3.OperationalError):
        stream_usage.agent_session_matches((A, D), reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert store in opened
    assert all(closed for closed in opened.values()), opened


class _UntouchedFiles(stream_usage.Files):
    """A port that records every read and every scratch directory asked of it."""

    def __init__(self) -> None:
        super().__init__()
        self.touched: list[str] = []

    def temporary_directory(self):
        self.touched.append("scratch")
        return super().temporary_directory()

    def fold_outcome(self, path, new_fold):
        self.touched.append("read")
        return super().fold_outcome(path, new_fold)


def test_the_lookup_with_a_both_ways_session_keeps_the_missing_empty_and_malformed_outcomes(
    tmp_path, capsys
):
    both = home_of(tmp_path, BOTH_WAYS_ONE, "both")
    files = _UntouchedFiles()
    reader = stream_usage.Reader(files=files, directory=both / ".ka-telemetry")
    # An empty ask reads and allocates nothing, though the stream holds a session named both ways.
    assert transcript_notes.matched_sessions([], reader) == ()
    assert files.touched == []
    # A malformed line beside the records is skipped, and a stream of nothing else answers empty.
    garbled = home_of(tmp_path, ["not json", *BOTH_WAYS_ONE, '{"body": '], "garbled")
    assert matched(garbled, [A], capsys) == (A,)
    only_garbage = home_of(tmp_path, ["not json", '{"body": '], "garbage")
    assert matched(only_garbage, [A], capsys) == ()
    empty = home_of(tmp_path, [], "empty")
    assert matched(empty, [A], capsys) == ()
    missing = tmp_path / "missing" / "home"
    (missing / ".ka-telemetry").mkdir(parents=True)
    assert matched(missing, [A], capsys) == ()


@pytest.mark.skipif(os.geteuid() == 0, reason="a file root can read is not unreadable")
def test_an_unreadable_stream_holding_a_both_ways_session_answers_empty(tmp_path, capsys):
    home = home_of(tmp_path, BOTH_WAYS_ONE)
    stream = home / ".ka-telemetry" / "logs.jsonl"
    stream.chmod(0)
    try:
        assert matched(home, [A], capsys) == ()
    finally:
        stream.chmod(0o600)


# ── agents and check print what they printed before this change ──────────────

BASE_CAPTURES = Path(__file__).with_name("resource_own_row_base_captures.json")
CAPTURED_COMMANDS = ("agents", "agents --json", "check", "check --json")


def new_streams() -> dict[str, list[str]]:
    """Every stream first met in this file, by name. Two kinds are left out: the memory driver's,
    which is its row counts' and not a shape of its own, and the reports' stream (2), which is
    `stream two` under a transcript's session ids."""
    return {
        **{f"{figure} figure": figure_stream(figure) for figure in SUMMED},
        **{
            f"{name} model {kind}": stream
            for name, model in MODELS.items()
            for kind, stream in model_streams(model).items()
        },
        **{
            f"{name} with {shape}": SHAPES[shape](ANSWERS[name][0])
            for name in sorted(ANSWERS)
            for shape in sorted(SHAPES)
        },
        "zero cost numeric model": numeric_model_stream(0),
        "failing stores": FAILURE_STREAM,
        "mixed placement beside a resource-only id": [*MIXED_BESIDE_RESOURCE_ONLY, *padding(6)],
        "stopping last beside an own row failure": STOPPING_BESIDE_AN_OWN_ROW_FAILURE[
            "oversized last"][0],
        "stream one": STREAM_ONE,
        "stream two": STREAM_TWO,
        "stream three": STREAM_THREE,
        "unasked partner": [
            worker(A, BIG), worker(E, -BIG), worker(A, BIG), worker(E, -BIG), reviewer(D, 0.5),
        ],
        "overflow part way": [worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(A, -BIG)],
        "token figure": [
            worker(A, 0, figures={"input_tokens": BIG}),
            worker(D, 0, figures={"input_tokens": -BIG}),
            worker(A, 0, figures={"input_tokens": BIG}),
            worker(D, 0, figures={"input_tokens": -BIG}),
        ],
        "one overflowing row among clean ones": ONE_OVERFLOWING_ROW_AMONG_CLEAN_ONES,
        "clean numeric model": [worker(A, 0.5, model=NUMBER), reviewer(A, 0.5), reviewer(D, 0.5)],
        "structured model": [worker(A, 0.5, model=A_LIST), worker(D, 0.25)],
        "absent model": [worker(A, 0.5, model=NO_MODEL), worker(D, 0.25)],
        "mixed models in the group": [worker(A, 0.5), worker(D, 0.5, model=NUMBER)],
        "late named record": [
            worker(A, BIG), worker(A, BIG), *padding(40),
            worker(A, 0.5, on_record=True, on_resource=False),
        ],
        "stopping beside an own row failure": STOPPING_BESIDE_AN_OWN_ROW_FAILURE[
            "oversized first"][0],
        **both_ways_streams(),
    }


def both_ways_streams() -> dict[str, list[str]]:
    """Every stream first met by the tests of a session named both ways, by name."""
    streams = {
        "both ways stream one": BOTH_WAYS_ONE,
        "both ways stream two": BOTH_WAYS_TWO,
        "both ways stream one beside D": [*BOTH_WAYS_ONE, CLEAN_D],
        "both ways stream two beside D first": [CLEAN_D, *BOTH_WAYS_TWO],
        "both ways stream two beside D under worker": [*BOTH_WAYS_TWO, line(D, agent="worker")],
        "both ways total left out": [*BOTH_WAYS_ONE, reviewer(A, -BIG)],
        "both ways number and its text": [numbered_on_record(7, BIG), worker("7", BIG)],
        "both ways number, text and resource": [
            numbered_on_record(7, BIG), named_on_record("7", BIG), worker("7", BIG)],
        "both ways unasked cancelling partner": [
            named_on_record(A, 0.25),
            *RESOURCE_SIDE_FAILURES["one row's cost"],
            worker(E, -BIG),
            worker(E, -BIG),
        ],
        "both ways failure stores": BOTH_WAYS_FAILURE_STREAM,
        **{f"both ways a spelling left out, {name}": lines
           for name, lines in SPELLING_LEFT_OUT.items()},
        **{f"both ways costs the report adds, {name}": lines
           for name, lines in COSTS_THE_REPORT_ADDS.items()},
        **{f"both ways costs it cannot add, {name}": lines
           for name, lines in COSTS_THE_REPORT_CANNOT_ADD.items()},
        **{f"both ways the float not equal to itself {number}": lines
           for number, lines in enumerate((
               [not_a_number_on_record(BIG), worker("nan", BIG)],
               [not_a_number_on_record(BIG), not_a_number_on_record(BIG, agent="reviewer"),
                worker("nan", 0.5)],
           ))},
        "both ways record precedence": [worker(A, BIG, on_record=True), worker(A, BIG)],
        "both ways record precedence alone": [
            worker(A, BIG, on_record=True), reviewer(A, BIG, on_record=True)],
        "both ways list on the record, one": [structured_on_record(BIG, A_LIST), worker(A, BIG)],
        "both ways list on the record, two": [
            structured_on_record(0.5, A_LIST), worker(A, BIG), worker(A, BIG)],
        "both ways stopping first": [stopper(), *BOTH_WAYS_TWO],
        "both ways stopping last": [*BOTH_WAYS_ONE, stopper()],
        "both ways clean beside overflowing E": [
            named_on_record(A, 0.5), line(A, agent="a2", cost=0.5),
            line(E, agent="e1", cost=BIG), line(E, agent="e1", cost=BIG), line(R, agent="r1")],
        "both ways clean beside mixed models of E": [
            named_on_record(A, 0.5), line(A, agent="a2", cost=0.5),
            line(E, agent="e1", cost=0.25), line(E, agent="e1", cost=0.25, model=NUMBER),
            line(R, agent="r1")],
    }
    for name, resource_side in RESOURCE_SIDE_FAILURES.items():
        streams[f"both ways resource side {name}"] = [named_on_record(A, 0.25), *resource_side]
    for name, (record_side, _) in RECORD_SIDE.items():
        streams[f"both ways record side {name}"] = record_side
    for name, (session, one_way, _) in ONE_WAY_SESSIONS.items():
        streams[f"one way {name}"] = one_way
        streams[f"one way {name} beside stream one"] = [*BOTH_WAYS_ONE, *one_way]
        streams[f"one way {name} beside stream two"] = [*BOTH_WAYS_TWO, *one_way]
    for name, (stream, _, _) in MOVED_ANSWERS.items():
        for layout in ("40 ahead", "40 between"):
            streams[f"both ways {name} with {layout}"] = LAYOUTS[layout](stream)
    return streams


def test_new_streams_print_the_same_agents_and_check_output_as_the_base(tmp_path):
    captured = json.loads(BASE_CAPTURES.read_text())
    streams = new_streams()
    assert set(captured) == {f"{name}|{which}" for name in streams for which in CAPTURED_COMMANDS}
    for name, lines in streams.items():
        home = home_of(tmp_path, lines, name)
        for which in CAPTURED_COMMANDS:
            shown = command(home, *which.split(), "--dir", ".ka-telemetry")
            expected = captured[f"{name}|{which}"]

            assert shown.stdout == expected["stdout"], (name, which)
            assert shown.returncode == expected["status"], (name, which)
            last = shown.stderr.strip().splitlines()[-1:] or [""]
            assert last == [expected["last_error_line"]], (name, which)
