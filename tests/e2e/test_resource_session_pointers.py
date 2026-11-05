"""A session named on the resource is judged on its own records, on the real command.

`runs` and `steps` point each session they show at `ka-telemetry agents --where session.id=<id>`,
and `transcript_notes.matched_sessions` decides which sessions get that pointer. A stream whose
`session.id` sits on the resource and on no record shares one row key between its sessions, so the
lookup used to add one session's costs to another's. It now judges every asked session's combined
cost on that session's own records, and everything that stops `agents` for the whole call is still
decided from the shared rows.

The file is self-contained: it writes its own streams with the real `Files` port and runs the real
`python -B -m ka_telemetry` entry point. Its shared comparison helper validates only the added
coverage before comparing the prior output bytes.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

from ka_telemetry import _stream_read, stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
A, D, E = "A", "D", "E"
BIG = 1e308
TEXT = {"stringValue": "claude-a"}
NUMBER = {"intValue": 7}


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def line(session: str | None, *, agent: str = "worker", cost: float = 0.5,
         model: dict = TEXT, on_record: bool = False, on_resource: bool = True,
         run: str | None = None, source: str | None = None, event: str = "api_request") -> str:
    """One `logs.jsonl` line holding one record. `session` goes on the resource by default, on the
    record when `on_record`, and the resource carries it when `on_resource`."""
    cost_value = {"intValue": cost} if isinstance(cost, int) else {"doubleValue": cost}
    attributes = [
        attribute("event.name", {"stringValue": event}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("cost_usd", cost_value),
        attribute("model", model),
    ]
    if run is not None:
        attributes.append(attribute("workflow.run_id", {"stringValue": run}))
    if source is not None:
        attributes.append(attribute("query_source", {"stringValue": source}))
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


def agents_exit(home: Path, session: str) -> int:
    directory = home / ".ka-telemetry"
    shown = command(home, "agents", "--dir", str(directory), "--where", f"session.id={session}")
    return shown.returncode


def matched(home: Path, sessions: list[str], capsys) -> tuple[str, ...]:
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    capsys.readouterr()
    answer = transcript_notes.matched_sessions(sessions, reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    return answer


def home_of(tmp_path: Path, lines: list[str], name: str = "stream") -> Path:
    return write_home(tmp_path / name, lines)


# ── The named stream and its variants ────────────────────────────────────────

OVERFLOW_AND_NEGATIVE = [worker(A, BIG), reviewer(A, BIG), worker(D, -BIG)]


def test_overflowing_session_loses_the_pointer_it_cannot_honour(tmp_path, capsys):
    home = home_of(tmp_path, OVERFLOW_AND_NEGATIVE)

    assert matched(home, [A, D], capsys) == (D,)
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


def test_reversed_ask_order_answers_the_same_survivor(tmp_path, capsys):
    home = home_of(tmp_path, OVERFLOW_AND_NEGATIVE)

    assert matched(home, [D, A], capsys) == (D,)


def test_overflowing_session_asked_alone_has_no_match(tmp_path, capsys):
    home = home_of(tmp_path, OVERFLOW_AND_NEGATIVE)

    assert matched(home, [A], capsys) == ()
    assert matched(home, [D], capsys) == (D,)


def test_resource_session_pointer_lookup_writes_nothing_to_stdout_or_stderr(tmp_path, capsys):
    home = home_of(tmp_path, OVERFLOW_AND_NEGATIVE)

    for asked in ([A, D], [D, A], [A], [D], [], ["nobody"]):
        capsys.readouterr()
        transcript_notes.matched_sessions(
            asked, stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
        )
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == ("", ""), asked


def test_session_wrongly_left_out_by_another_sessions_cost_keeps_its_place(tmp_path, capsys):
    home = home_of(tmp_path, [worker(A, BIG), reviewer(A, 0.5), reviewer(D, BIG)])

    assert matched(home, [A, D], capsys) == (A, D)
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


def test_session_wrongly_kept_by_another_sessions_cost_is_left_out(tmp_path, capsys):
    home = home_of(tmp_path, [worker(A, 0.5), worker(D, BIG), reviewer(D, BIG)])

    assert matched(home, [A, D], capsys) == (A,)
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


def test_three_asked_sessions_are_each_judged_on_their_own_records(tmp_path, capsys):
    home = home_of(
        tmp_path, [worker(A, BIG), reviewer(A, BIG), worker(D, -BIG), reviewer(E, -BIG)]
    )

    assert matched(home, [A, D, E], capsys) == (D, E)
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0
    assert agents_exit(home, E) == 0


RECORD_ON_D = [
    worker(A, BIG), reviewer(A, BIG), worker(D, -BIG, on_record=True, on_resource=False),
]


def test_session_id_on_the_record_wins_over_the_resource(tmp_path, capsys):
    first = home_of(tmp_path, RECORD_ON_D, "record-on-d")
    # A's two records name A on the resource; D's record carries D on the record and A on its
    # resource, so read resource first it would be A's third record, and A's costs would cancel.
    second = home_of(tmp_path, RECORD_WINS, "record-wins")

    assert matched(first, [A, D], capsys) == (D,)
    assert matched(second, [A, D], capsys) == (D,)
    for home in (first, second):
        assert agents_exit(home, A) == 0
        assert agents_exit(home, D) == 0


def _record_d_resource_a() -> str:
    """One record whose `session.id` is D on the record and A on its resource."""
    attributes = [
        attribute("event.name", {"stringValue": "api_request"}),
        attribute("agent.name", {"stringValue": "worker"}),
        attribute("cost_usd", {"doubleValue": -BIG}),
        attribute("model", TEXT),
        attribute("session.id", {"stringValue": D}),
    ]
    resource = [attribute("session.id", {"stringValue": A})]
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": resource}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


RECORD_WINS = [worker(A, BIG), reviewer(A, BIG), _record_d_resource_a()]


def _record_on(session: str, resource: str, model: dict) -> str:
    """One record whose `session.id` is `session` on the record and `resource` on its resource."""
    attributes = [
        attribute("event.name", {"stringValue": "api_request"}),
        attribute("agent.name", {"stringValue": "worker"}),
        attribute("cost_usd", {"doubleValue": 0.5}),
        attribute("model", model),
        attribute("session.id", {"stringValue": session}),
    ]
    scope = {"logRecords": [{"attributes": attributes}]}
    resource_attributes = [attribute("session.id", {"stringValue": resource})]
    export = {
        "resourceLogs": [{"resource": {"attributes": resource_attributes}, "scopeLogs": [scope]}]
    }
    return json.dumps({"body": export})


def test_a_records_own_session_left_out_is_left_out_alone_beside_a_resource_only_session(
    tmp_path, capsys
):
    # D names itself on its records and A on their shared resource. D's models are text and a
    # number, which `agents` leaves D out for; the record's own session wins, so A is not charged
    # for them, and the resource-only E beside it keeps its pointer.
    home = home_of(
        tmp_path,
        [
            _record_on(D, A, TEXT),
            _record_on(D, A, NUMBER),
            worker(E, 0.5),
        ],
    )

    assert agents_exit(home, E) == 0
    assert matched(home, [D, E], capsys) == (E,)


def test_the_named_stream_with_session_id_on_every_record_answers_as_before(tmp_path, capsys):
    home = home_of(tmp_path, ON_EVERY_RECORD)

    assert matched(home, [A, D], capsys) == (D,)


ON_EVERY_RECORD = [
    worker(A, BIG, on_record=True),
    reviewer(A, BIG, on_record=True),
    worker(D, -BIG, on_record=True),
]


def test_finite_costs_of_both_sessions_are_kept(tmp_path, capsys):
    home = home_of(tmp_path, [worker(A, 0.5), worker(D, 0.25)])

    assert matched(home, [A, D], capsys) == (A, D)
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


# ── What still keeps every pointer off ──────────────────────────────────────────


def test_shared_row_overflow_keeps_every_pointer_off_while_agents_finishes(tmp_path, capsys):
    home = home_of(tmp_path, [worker(A, BIG), worker(D, BIG), line("F", agent="other")])

    assert matched(home, [A, D], capsys) == ()
    assert matched(home, [A, D, "F"], capsys) == ()
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


def test_text_and_numeric_model_on_one_agent_keeps_every_pointer_off_while_agents_finishes(tmp_path, capsys):
    home = home_of(
        tmp_path, [worker(A, 0.5), worker(D, 0.5, model=NUMBER), line("F", agent="other")]
    )

    assert matched(home, [A, D], capsys) == ()
    assert matched(home, [A, D, "F"], capsys) == ()
    assert agents_exit(home, A) == 0
    assert agents_exit(home, D) == 0


def test_unasked_sessions_model_collision_keeps_the_pointer_off_while_agents_finishes(tmp_path, capsys):
    home = home_of(tmp_path, UNASKED_MODEL_COLLISION)

    assert matched(home, [A], capsys) == ()
    assert agents_exit(home, A) == 0


UNASKED_MODEL_COLLISION = [
    line(A, agent="lead"),
    line("B", agent="worker"),
    line("C", agent="worker", model=NUMBER),
]


# ── Rows inside one session ──────────────────────────────────────────────────


PLACEMENT: dict[str, list[str]] = {
    "placement": [worker(A, BIG), worker(A, BIG, on_record=True, on_resource=False)],
    "placement cancels": [worker(A, BIG), worker(A, -BIG, on_record=True, on_resource=False)],
    "varied run": [worker(A, BIG, run="r1"), worker(A, BIG, run="r2")],
    "varied source": [worker(A, BIG, source="s1"), worker(A, BIG, source="s2")],
    "same run": [worker(A, BIG, run="r1"), worker(A, -BIG, run="r1")],
}


def test_one_effective_session_keeps_its_record_placed_and_resource_only_rows_apart(
    tmp_path, capsys
):
    home = home_of(tmp_path, PLACEMENT["placement"], "placement")
    # The two rows' costs overflow only together: `agents` finishes, shows A's row and leaves only
    # the total out, and A's own requests are not left out, so the lookup keeps A's pointer.
    assert agents_exit(home, A) == 0
    assert matched(home, [A], capsys) == (A,)

    home = home_of(tmp_path, PLACEMENT["placement cancels"], "placement-cancels")
    assert agents_exit(home, A) == 0
    assert matched(home, [A], capsys) == (A,)

    for name in ("varied run", "varied source"):
        home = home_of(tmp_path, PLACEMENT[name], name.replace(" ", "-"))
        assert agents_exit(home, A) == 0
        assert matched(home, [A], capsys) == ()

    home = home_of(tmp_path, PLACEMENT["same run"], "same-run")
    assert agents_exit(home, A) == 0
    assert matched(home, [A], capsys) == (A,)


REPEATED = [
    worker("abc", 0), worker("ab", 0), worker("ov", BIG), reviewer("ov", BIG), worker(D, 0.5),
]


def test_repeated_and_absent_asked_ids_appear_once_in_first_asked_order(tmp_path, capsys):
    home = home_of(tmp_path, REPEATED)

    assert matched(home, ["abc", "zz", "ab", "abc", "ov", "a"], capsys) == ("abc", "ab")
    assert matched(home, ["a"], capsys) == ()
    assert matched(home, [D, "abc", D], capsys) == (D, "abc")


def test_the_cancelling_pin_now_expects_no_pointer(tmp_path, capsys):
    home = home_of(tmp_path, CANCELLING)

    assert matched(home, [A, D], capsys) == ()


# The shared row sums to zero at every step, so `agents` prints it; each session's own row overflows
# when its second record arrives, and `agents --where` leaves each session out for it.
CANCELLING = [worker(A, BIG), worker(D, -BIG), worker(A, BIG), worker(D, -BIG)]


# A's worker row builds, but its model is a number, which the text report reads past; A's two costs
# do not add, so `agents --where` leaves A out and shows D.
OWN_ROW_NOT_PRINTABLE = [worker(A, BIG, model=NUMBER), reviewer(A, BIG), reviewer(D, -BIG)]


def test_the_own_row_not_printable_pin_now_expects_d_only(tmp_path, capsys):
    home = home_of(tmp_path, OWN_ROW_NOT_PRINTABLE)

    assert matched(home, [A, D], capsys) == (D,)
    assert matched(home, [A], capsys) == ()


# ── Spill and late contributions ─────────────────────────────────────────────


def padding(count: int) -> list[str]:
    """Rows of a third session, each its own agent, enough to push earlier rows out of memory."""
    return [line("F", agent=f"filler-{n}", cost=0.25) for n in range(count)]


def late_streams() -> dict[str, tuple[list[str], tuple[str, ...]]]:
    return {
        "overflow, as asked": ([*OVERFLOW_AND_NEGATIVE, *padding(40)], (D,)),
        "padding first": ([*padding(40), *OVERFLOW_AND_NEGATIVE], (D,)),
        "late contribution cancels": (
            [worker(A, BIG), reviewer(A, BIG), worker(D, 0.5), *padding(40), worker(A, -BIG)],
            (A, D),
        ),
        "late contribution to an earlier row overflows": (
            [worker(A, BIG), worker(D, 0.5), *padding(40), worker(A, BIG)],
            (),
        ),
        "late incompatible model": (
            [worker(A, 0.5), worker(D, 0.5), *padding(40), worker(A, 0.5, model=NUMBER)],
            (),
        ),
        # The label is also the key of this stream's captures below. Its late row no longer stops
        # `agents`: the shared group it sits in is left out whole, and so are A and D with it.
        "late row of another session that stops agents": (
            [worker(A, BIG), reviewer(A, BIG), worker(D, 0.5), *padding(40),
             line("F", agent="late", cost=BIG), line("F", agent="late", cost=BIG)],
            (),
        ),
    }


@pytest.mark.parametrize("shape", sorted(late_streams()))
def test_late_contributions_to_an_earlier_row_survive_row_and_cost_spill(
    shape, tmp_path, capsys, monkeypatch
):
    lines, expected = late_streams()[shape]
    home = home_of(tmp_path, lines)

    unspilt = matched(home, [A, D], capsys)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    spilt = matched(home, [A, D], capsys)

    assert spilt == unspilt == expected


def own_padding(sessions: tuple[str, ...], count: int) -> list[str]:
    """Zero-cost rows of each asked session, each under an agent of its own, so every store the
    lookup keeps — the asked rows, the other sessions' rows and each session's own rows — holds
    more rows than a resident size of 2 and pushes rows out, and costs are written out too."""
    return [
        line(session, agent=f"own-{session}-{n}", cost=0)
        for n in range(count)
        for session in sessions
    ]


def spilt_streams() -> dict[str, tuple[list[str], list[str], tuple[str, ...]]]:
    """Each stream the answers above come from, with its first record ahead of the padding and every
    later record after it, so a late record meets a row that was pushed out: (stream, asked,
    answer)."""
    return {
        "named stream": (OVERFLOW_AND_NEGATIVE, [A, D], (D,)),
        "named stream, reversed": (OVERFLOW_AND_NEGATIVE, [D, A], (D,)),
        "named stream, A alone": (OVERFLOW_AND_NEGATIVE, [A], ()),
        "wrongly left out": ([worker(A, BIG), reviewer(A, 0.5), reviewer(D, BIG)], [A, D], (A, D)),
        "wrongly kept": ([worker(A, 0.5), worker(D, BIG), reviewer(D, BIG)], [A, D], (A,)),
        "three sessions": (
            [worker(A, BIG), reviewer(A, BIG), worker(D, -BIG), reviewer(E, -BIG)],
            [A, D, E],
            (D, E),
        ),
        "record on D": (RECORD_ON_D, [A, D], (D,)),
        "record wins": (RECORD_WINS, [A, D], (D,)),
        "on every record": (ON_EVERY_RECORD, [A, D], (D,)),
        "finite": ([worker(A, 0.5), worker(D, 0.25)], [A, D], (A, D)),
        "shared row overflow": (
            [worker(A, BIG), worker(D, BIG), line("F", agent="other")], [A, D, "F"], (),
        ),
        "model collision": (
            [worker(A, 0.5), worker(D, 0.5, model=NUMBER), line("F", agent="other")],
            [A, D, "F"],
            (),
        ),
        "unasked model collision": (UNASKED_MODEL_COLLISION, [A], ()),
    }


def spilt(stream: list[str], asked: list[str]) -> list[str]:
    sessions = tuple(dict.fromkeys(asked))
    return [stream[0], *own_padding(sessions, 3), *padding(3), *stream[1:]]


@pytest.mark.parametrize("shape", sorted(spilt_streams()))
def test_each_answer_holds_when_every_store_pushes_rows_out(shape, tmp_path, capsys, monkeypatch):
    stream, asked, expected = spilt_streams()[shape]
    home = home_of(tmp_path, spilt(stream, asked))

    unspilt = matched(home, asked, capsys)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    spilt_answer = matched(home, asked, capsys)

    assert spilt_answer == unspilt == expected


# ── Failures in the additional store ─────────────────────────────────────────

KNOWN_STORES = {"rows.db", "other_rows.db", "costs.db"}


class _FailingDatabase:
    """A scratch database that fails at one step and says whether it was closed."""

    def __init__(self, database, step: str, closed: list[bool]) -> None:
        self._database = database
        self._step = step
        self._closed = closed

    def __enter__(self):
        self._database.__enter__()
        return self

    def __exit__(self, *exc):
        return self._database.__exit__(*exc)

    def execute(self, sql, *args):
        import sqlite3

        writes = sql.startswith(("INSERT", "UPDATE"))
        reads = sql.startswith("SELECT")
        if (self._step == "write" and writes) or (self._step == "read" and reads):
            raise sqlite3.OperationalError(f"{self._step} refused")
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


STORE_FAILURE_STREAM = [
    *(line(D, agent=f"extra-{n}", cost=0.25) for n in range(3)),
    *OVERFLOW_AND_NEGATIVE,
    *padding(40),
]


@pytest.mark.parametrize("step", ["open", "write", "read", "close"])
def test_a_failure_in_the_additional_cost_row_store_is_silent_and_releases_every_store(
    step, tmp_path, capsys, monkeypatch
):
    import sqlite3

    real = sqlite3.connect
    opened: dict[str, list[bool]] = {}

    def connect(path, *args, **kwargs):
        name = Path(str(path)).name
        if name not in KNOWN_STORES and step == "open":
            raise sqlite3.OperationalError("open refused")
        failing_step = "none" if name in KNOWN_STORES else step
        closed = opened.setdefault(name, [])
        return _FailingDatabase(real(path, *args, **kwargs), failing_step, closed)

    home = home_of(tmp_path, STORE_FAILURE_STREAM)
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    monkeypatch.setattr(sqlite3, "connect", connect)
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")

    assert transcript_notes.matched_sessions([A, D], reader) == ()
    with pytest.raises(sqlite3.OperationalError):
        stream_usage.agent_session_matches((A, D), reader)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert opened
    assert all(closed for closed in opened.values()), opened


# ── The reports, and the surfaces that must not move ─────────────────────────

# Streams whose sessions the pointer lookup judges; the same ones the answers above come from.
MATRIX: dict[str, list[str]] = {
    "named stream": OVERFLOW_AND_NEGATIVE,
    "wrongly left out": [worker(A, BIG), reviewer(A, 0.5), reviewer(D, BIG)],
    "wrongly kept": [worker(A, 0.5), worker(D, BIG), reviewer(D, BIG)],
    "three sessions": [worker(A, BIG), reviewer(A, BIG), worker(D, -BIG), reviewer(E, -BIG)],
    "finite": [worker(A, 0.5), worker(D, 0.25)],
    "shared row overflow": [worker(A, BIG), worker(D, BIG), line("F", agent="other")],
    "model collision": [worker(A, 0.5), worker(D, 0.5, model=NUMBER), line("F", agent="other")],
    "record on D": RECORD_ON_D,
    "record wins": RECORD_WINS,
    "on every record": ON_EVERY_RECORD,
    "unasked model collision": UNASKED_MODEL_COLLISION,
    **PLACEMENT,
    "repeated ids": REPEATED,
    "cancelling": CANCELLING,
    "own row not printable": OWN_ROW_NOT_PRINTABLE,
}

# The streams that push rows out of memory are dozens of rows long, so their captures keep the
# SHA-256 of standard output in place of the text; it is equal exactly when the output is.
LONG_MATRIX: dict[str, list[str]] = {
    **{f"late: {name}": lines for name, (lines, _) in late_streams().items()},
    **{
        f"spilt: {name}": spilt(stream, asked)
        for name, (stream, asked, _) in spilt_streams().items()
    },
    "store failure": STORE_FAILURE_STREAM,
}

# What `agents` and `check` printed over each stream of the matrix at the product commit before
# this change (`646ae21`), taken once from a disposable clone and written here as they were:
# standard output whole, the last line of standard error (a failure's traceback carries paths and
# line numbers, its last line the error), and the exit status. Nothing else here is regenerated.
# The entries from `record on D` on, and every long capture, were taken the same way by the
# code-integrity review, which first reproduced every earlier entry with the same method.
# The 44 `agents` and `agents --json` entries of the 22 streams in `RELEASED` are the exception:
# `agents` stopped on them before the change that leaves out a session it cannot put together, and
# their output was taken by running that change's own code. So they say only what that code
# printed; `test_each_released_agents_capture_is_the_report_without_the_left_out_session` is what
# proves each one against the rules that output must keep. The 18 `check` and `check --json`
# entries of the 9 streams in `RELEASED_FOR_CHECK` are the same kind of exception, taken by running
# the code of the change that lets `check` leave such a session out;
# `test_each_released_check_capture_is_the_check_without_the_left_out_session` proves each of them.
# The one capture whose `agents` text report stopped on a number model and now finishes, reading
# past the model and naming the session whose models it could not use (test_models_not_used).
NOW_FINISHES: dict[tuple[str, str], tuple[int, str]] = {
    ('own row not printable', 'agents'): (
        0,
        "Session None's requests are counted in this report, but some of their models are not "
        "text, so ka-telemetry could not use those models and does not list them.",
    ),
}
CAPTURES: dict[tuple[str, str], tuple[str, str, int]] = {
    ('finite', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=None query_source=None agent=worker  requests'
            '=2  models=claude-a  cost_usd=0.750000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 0.750000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only \u2014 a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('finite', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 0.75,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.75,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            "y \\u2014 a Workflow step's own requests (query_source \\\"agent:builtin:workfl"
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            "  \"cost_estimate_note\": \"Every cost here is an estimate: Claude Code's own, "
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('finite', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('finite', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('model collision', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: some of their models are text and some are not, so ka-telemetry could not compare them.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('model collision', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [],\n'
            '      "models_not_compared": true\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('model collision', 'check'): (
        (
            "Session None's requests are left out of the totals check: some of their models are text and some are not, so ka-telemetry could not compare them.\n"
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('model collision', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [],\n'
            '      "models_not_compared": true\n'
            '    }\n'
            '  ],\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('named stream', 'agents'): (
        (
            '2 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=None query_source=None agent=reviewer  reques'
            'ts=1  models=claude-a  cost_usd=10000000000000000109790636294404554174049230'
            '9677311846336810682903157585404911491537163328978494688899061249669721172515'
            '6115902837431400883283070091981460460312716645029330271856974896995885590433'
            '3838446616500117842689762621294517762809119578670745812278397017178441510529'
            '1802893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            '  session=None workflow_run_id=None query_source=None agent=worker  requests'
            '=2  models=claude-a  cost_usd=0.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 100000000000000001097906362944045541740492309677311846336810'
            '6829031575854049114915371633289784946888990612496697211725156115902837431400'
            '8832830700919814604603127166450293302718569748969958855904333838446616500117'
            '8426897626212945177628091195786707458122783970171784415105291802893207873272'
            '974885715430223118336.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only \u2014 a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('named stream', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 1e+308,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "reviewer",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 1e+308,\n'
            '      "duration_ms": 0\n'
            '    },\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            "y \\u2014 a Workflow step's own requests (query_source \\\"agent:builtin:workfl"
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            "  \"cost_estimate_note\": \"Every cost here is an estimate: Claude Code's own, "
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('named stream', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('named stream', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('shared row overflow', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('shared row overflow', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('shared row overflow', 'check'): (
        (
            "Session None's requests are left out of the totals check: ka-telemetry could not add up their cost_usd values.\n"
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('shared row overflow', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('three sessions', 'agents'): (
        (
            '2 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=None query_source=None agent=worker  requests'
            '=2  models=claude-a  cost_usd=0.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            '  session=None workflow_run_id=None query_source=None agent=reviewer  reques'
            'ts=2  models=claude-a  cost_usd=0.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only \u2014 a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('three sessions', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 0.0,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    },\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "reviewer",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            "y \\u2014 a Workflow step's own requests (query_source \\\"agent:builtin:workfl"
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            "  \"cost_estimate_note\": \"Every cost here is an estimate: Claude Code's own, "
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('three sessions', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('three sessions', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('wrongly kept', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('wrongly kept', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('wrongly kept', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('wrongly kept', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('wrongly left out', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('wrongly left out', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('wrongly left out', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('wrongly left out', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('record on D', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            '  session=D workflow_run_id=None query_source=None agent=worker  requests=1  models=claude-a  cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: -100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=D  log_cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000  no metric export — possible causes, which ka-telemetry cannot tell apart: the session may have ended before Claude Code exported a cost metric for it; the session may still be running; the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric\n'
        ),
        '',
        0,
    ),
    ('record on D', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": -1e+308,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": -1e+308,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metric for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('record on D', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=D  log_cost_usd=-1000000000000000010979063629440455417404923096773'
            '1184633681068290315758540491149153716332897849468889906124966972117251561159'
            '0283743140088328307009198146046031271664502933027185697489699588559043338384'
            '4661650011784268976262129451776280911957867074581227839701717844151052918028'
            '93207873272974885715430223118336.000000  no metric export — possible causes,'
            ' which ka-telemetry cannot tell apart: the session may have ended before Cla'
            'ude Code exported a cost metric for it; the session may still be running; th'
            'e receiver (ka-telemetry receive) may not have been running when Claude Code'
            ' sent the cost metric\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
        ),
        '',
        0,
    ),
    ('record on D', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('record wins', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            '  session=D workflow_run_id=None query_source=None agent=worker  requests=1  models=claude-a  cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: -100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=D  log_cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000  no metric export — possible causes, which ka-telemetry cannot tell apart: the session may have ended before Claude Code exported a cost metric for it; the session may still be running; the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric\n'
        ),
        '',
        0,
    ),
    ('record wins', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": -1e+308,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": -1e+308,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metric for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('record wins', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=D  log_cost_usd=-1000000000000000010979063629440455417404923096773'
            '1184633681068290315758540491149153716332897849468889906124966972117251561159'
            '0283743140088328307009198146046031271664502933027185697489699588559043338384'
            '4661650011784268976262129451776280911957867074581227839701717844151052918028'
            '93207873272974885715430223118336.000000  no metric export — possible causes,'
            ' which ka-telemetry cannot tell apart: the session may have ended before Cla'
            'ude Code exported a cost metric for it; the session may still be running; th'
            'e receiver (ka-telemetry receive) may not have been running when Claude Code'
            ' sent the cost metric\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
        ),
        '',
        0,
    ),
    ('record wins', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('on every record', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session A's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            '  session=D workflow_run_id=None query_source=None agent=worker  requests=1  models=claude-a  cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: -100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=D  log_cost_usd=-100000000000000001097906362944045541740492309677311846336810682903157585404911491537163328978494688899061249669721172515611590283743140088328307009198146046031271664502933027185697489699588559043338384466165001178426897626212945177628091195786707458122783970171784415105291802893207873272974885715430223118336.000000  no metric export — possible causes, which ka-telemetry cannot tell apart: the session may have ended before Claude Code exported a cost metric for it; the session may still be running; the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric\n'
        ),
        '',
        0,
    ),
    ('on every record', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": -1e+308,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": -1e+308,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metric for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('on every record', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=A  log_cost_usd=inf  no metric export — possible causes, which ka-'
            'telemetry cannot tell apart: the session may have ended before Claude Code e'
            'xported a cost metric for it; the session may still be running; the receiver'
            ' (ka-telemetry receive) may not have been running when Claude Code sent the '
            'cost metric\n'
            '  session=D  log_cost_usd=-1000000000000000010979063629440455417404923096773'
            '1184633681068290315758540491149153716332897849468889906124966972117251561159'
            '0283743140088328307009198146046031271664502933027185697489699588559043338384'
            '4661650011784268976262129451776280911957867074581227839701717844151052918028'
            '93207873272974885715430223118336.000000  no metric export — possible causes,'
            ' which ka-telemetry cannot tell apart: the session may have ended before Cla'
            'ude Code exported a cost metric for it; the session may still be running; th'
            'e receiver (ka-telemetry receive) may not have been running when Claude Code'
            ' sent the cost metric\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
        ),
        '',
        0,
    ),
    ('on every record', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "log_cost_usd": Infinity,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    },\n'
            '    {\n'
            '      "session_id": "D",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('unasked model collision', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: some of their models are text and some are not, so ka-telemetry could not compare them.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('unasked model collision', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [],\n'
            '      "models_not_compared": true\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('unasked model collision', 'check'): (
        (
            "Session None's requests are left out of the totals check: some of their models are text and some are not, so ka-telemetry could not compare them.\n"
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('unasked model collision', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [],\n'
            '      "models_not_compared": true\n'
            '    }\n'
            '  ],\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('placement', 'agents'): (
        (
            "2 agent row(s), 0 unreadable line(s) skipped.\n"
            "The total cost_usd of the rows is left out of this report: ka-telemetry could not add "
            "up their cost_usd values.\n"
            "  session=None workflow_run_id=None query_source=None agent=worker  requests=1  models"
            "=claude-a  cost_usd=100000000000000001097906362944045541740492309677311846336810682903"
            "15758540491149153716332897849468889906124966972117251561159028374314008832830700919814"
            "60460312716645029330271856974896995885590433383844661650011784268976262129451776280911"
            "95786707458122783970171784415105291802893207873272974885715430223118336.000000\n"
            "    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n"
            "  session=A workflow_run_id=None query_source=None agent=worker  requests=1  models=cl"
            "aude-a  cost_usd=100000000000000001097906362944045541740492309677311846336810682903157"
            "58540491149153716332897849468889906124966972117251561159028374314008832830700919814604"
            "60312716645029330271856974896995885590433383844661650011784268976262129451776280911957"
            "86707458122783970171784415105291802893207873272974885715430223118336.000000\n"
            "    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n"
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code report"
            "ed it, or a total, mean or difference of those estimates. None is a bill.\n"
            "\n"
            "subagent_completed counts Agent-tool agents only — a Workflow step's own requests (que"
            'ry_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so thi'
            "s count does not cover them.\n"
            "No subagent_completed records read.\n"
            "\n"
            "No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check "
            "against.\n"
            "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
            "  session=A  log_cost_usd=100000000000000001097906362944045541740492309677311846336810"
            "68290315758540491149153716332897849468889906124966972117251561159028374314008832830700"
            "91981460460312716645029330271856974896995885590433383844661650011784268976262129451776"
            "28091195786707458122783970171784415105291802893207873272974885715430223118336.000000  "
            "no metric export — possible causes, which ka-telemetry cannot tell apart: the session "
            "may have ended before Claude Code exported a cost metric for it; the session may still"
            " be running; the receiver (ka-telemetry receive) may not have been running when Claude"
            " Code sent the cost metric\n"
        ),
        '',
        0,
    ),
    ('placement', 'agents --json'): (
        (
            "{\n"
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            "  },\n"
            '  "skipped_lines": 0,\n'
            '  "totals_not_added_up": [\n'
            "    {\n"
            '      "compare_side": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            "      ]\n"
            "    }\n"
            "  ],\n"
            '  "total_cost_usd": null,\n'
            '  "rows": [\n'
            "    {\n"
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            "      ],\n"
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 1e+308,\n'
            '      "duration_ms": 0\n'
            "    },\n"
            "    {\n"
            '      "session_id": "A",\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            "      ],\n"
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 1e+308,\n'
            '      "duration_ms": 0\n'
            "    }\n"
            "  ],\n"
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 '
            'a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") e'
            'mit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [\n'
            "    {\n"
            '      "session_id": "A",\n'
            '      "log_cost_usd": 1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metric for it",'
            "\n"
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when Claude Cod'
            'e sent the cost metric"\n'
            "      ]\n"
            "    }\n"
            "  ],\n"
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dol'
            "lars as Claude Code reported it, or a total, mean or difference of those estimates. No"
            'ne is a bill."\n'
            "}\n"
        ),
        '',
        0,
    ),
    ('placement', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=A  log_cost_usd=10000000000000000109790636294404554174049230967731'
            '1846336810682903157585404911491537163328978494688899061249669721172515611590'
            '2837431400883283070091981460460312716645029330271856974896995885590433383844'
            '6616500117842689762621294517762809119578670745812278397017178441510529180289'
            '3207873272974885715430223118336.000000  no metric export — possible causes, '
            'which ka-telemetry cannot tell apart: the session may have ended before Clau'
            'de Code exported a cost metric for it; the session may still be running; the'
            ' receiver (ka-telemetry receive) may not have been running when Claude Code '
            'sent the cost metric\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
        ),
        '',
        0,
    ),
    ('placement', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "log_cost_usd": 1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('placement cancels', 'agents'): (
        (
            '2 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=None query_source=None agent=worker  requests'
            '=1  models=claude-a  cost_usd=1000000000000000010979063629440455417404923096'
            '7731184633681068290315758540491149153716332897849468889906124966972117251561'
            '1590283743140088328307009198146046031271664502933027185697489699588559043338'
            '3844661650011784268976262129451776280911957867074581227839701717844151052918'
            '02893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            '  session=A workflow_run_id=None query_source=None agent=worker  requests=1 '
            ' models=claude-a  cost_usd=-100000000000000001097906362944045541740492309677'
            '3118463368106829031575854049114915371633289784946888990612496697211725156115'
            '9028374314008832830700919814604603127166450293302718569748969958855904333838'
            '4466165001178426897626212945177628091195786707458122783970171784415105291802'
            '893207873272974885715430223118336.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only — a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=A  log_cost_usd=-1000000000000000010979063629440455417404923096773'
            '1184633681068290315758540491149153716332897849468889906124966972117251561159'
            '0283743140088328307009198146046031271664502933027185697489699588559043338384'
            '4661650011784268976262129451776280911957867074581227839701717844151052918028'
            '93207873272974885715430223118336.000000  no metric export — possible causes,'
            ' which ka-telemetry cannot tell apart: the session may have ended before Cla'
            'ude Code exported a cost metric for it; the session may still be running; th'
            'e receiver (ka-telemetry receive) may not have been running when Claude Code'
            ' sent the cost metric\n'
        ),
        '',
        0,
    ),
    ('placement cancels', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 0.0,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 1e+308,\n'
            '      "duration_ms": 0\n'
            '    },\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": -1e+308,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            'y \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workfl'
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('placement cancels', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  session=A  log_cost_usd=-1000000000000000010979063629440455417404923096773'
            '1184633681068290315758540491149153716332897849468889906124966972117251561159'
            '0283743140088328307009198146046031271664502933027185697489699588559043338384'
            '4661650011784268976262129451776280911957867074581227839701717844151052918028'
            '93207873272974885715430223118336.000000  no metric export — possible causes,'
            ' which ka-telemetry cannot tell apart: the session may have ended before Cla'
            'ude Code exported a cost metric for it; the session may still be running; th'
            'e receiver (ka-telemetry receive) may not have been running when Claude Code'
            ' sent the cost metric\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
        ),
        '',
        0,
    ),
    ('placement cancels', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": [\n'
            '    {\n'
            '      "session_id": "A",\n'
            '      "log_cost_usd": -1e+308,\n'
            '      "metric_cost_usd": null,\n'
            '      "within_tolerance": null,\n'
            '      "possible_causes": [\n'
            '        "the session may have ended before Claude Code exported a cost metri'
            'c for it",\n'
            '        "the session may still be running",\n'
            '        "the receiver (ka-telemetry receive) may not have been running when '
            'Claude Code sent the cost metric"\n'
            '      ]\n'
            '    }\n'
            '  ],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('varied run', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('varied run', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('varied run', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('varied run', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('varied source', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('varied source', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('varied source', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('varied source', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('same run', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=r1 query_source=None agent=worker  requests=2'
            '  models=claude-a  cost_usd=0.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only — a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('same run', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 0.0,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": "r1",\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            'y \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workfl'
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('same run', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('same run', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('repeated ids', 'agents'): (
        (
            '0 agent row(s), 0 unreadable line(s) skipped.\n'
            "Session None's requests are left out of this report: ka-telemetry could not add up their cost_usd values.\n"
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill.\n"
            '\n'
            'subagent_completed counts Agent-tool agents only — a Workflow step\'s own requests (query_source "agent:builtin:workflow-subagent") emit no subagent_completed record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('repeated ids', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "left_out_sessions": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "figures_not_added_up": [\n'
            '        "cost_usd"\n'
            '      ],\n'
            '      "models_not_compared": false\n'
            '    }\n'
            '  ],\n'
            '  "total_cost_usd": 0,\n'
            '  "rows": [],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents only \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workflow-subagent\\") emit no subagent_completed record, so this count does not cover them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, in US dollars as Claude Code reported it, or a total, mean or difference of those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('repeated ids', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('repeated ids', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('cancelling', 'agents'): (
        (
            '1 agent row(s), 0 unreadable line(s) skipped.\n'
            '  session=None workflow_run_id=None query_source=None agent=worker  requests'
            '=4  models=claude-a  cost_usd=0.000000\n'
            '    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0\n'
            'Total cost_usd: 0.000000\n'
            "Every cost here is an estimate: Claude Code's own, in US dollars as Claude C"
            'ode reported it, or a total, mean or difference of those estimates. None is '
            'a bill.\n'
            '\n'
            "subagent_completed counts Agent-tool agents only — a Workflow step's own req"
            'uests (query_source "agent:builtin:workflow-subagent") emit no subagent_comp'
            'leted record, so this count does not cover them.\n'
            'No subagent_completed records read.\n'
            '\n'
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('cancelling', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 0.0,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 4,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            'y \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workfl'
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('cancelling', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('cancelling', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('own row not printable', 'agents --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "total_cost_usd": 1e+308,\n'
            '  "rows": [\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "worker",\n'
            '      "models": [\n'
            '        7\n'
            '      ],\n'
            '      "request_count": 1,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 1e+308,\n'
            '      "duration_ms": 0\n'
            '    },\n'
            '    {\n'
            '      "session_id": null,\n'
            '      "workflow_run_id": null,\n'
            '      "query_source": null,\n'
            '      "agent_name": "reviewer",\n'
            '      "models": [\n'
            '        "claude-a"\n'
            '      ],\n'
            '      "request_count": 2,\n'
            '      "input_tokens": 0,\n'
            '      "output_tokens": 0,\n'
            '      "cache_read_tokens": 0,\n'
            '      "cache_creation_tokens": 0,\n'
            '      "cost_usd": 0.0,\n'
            '      "duration_ms": 0\n'
            '    }\n'
            '  ],\n'
            '  "subagent_coverage_note": "subagent_completed counts Agent-tool agents onl'
            'y \\u2014 a Workflow step\'s own requests (query_source \\"agent:builtin:workfl'
            'ow-subagent\\") emit no subagent_completed record, so this count does not cov'
            'er them.",\n'
            '  "subagent_rows": [],\n'
            '  "metrics_check": [],\n'
            '  "cost_estimate_note": "Every cost here is an estimate: Claude Code\'s own, '
            'in US dollars as Claude Code reported it, or a total, mean or difference of '
            'those estimates. None is a bill."\n'
            '}\n'
        ),
        '',
        0,
    ),
    ('own row not printable', 'check'): (
        (
            'No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric'
            ' to check against.\n'
            'Totals check (claude_code.cost.usage vs summed cost_usd):\n'
            '  No sessions to check.\n'
        ),
        '',
        0,
    ),
    ('own row not printable', 'check --json'): (
        (
            '{\n'
            '  "unreadable_metric_lines": 0,\n'
            '  "metrics_file": {\n'
            '    "state": "nothing_received"\n'
            '  },\n'
            '  "skipped_lines": 0,\n'
            '  "metrics_check": []\n'
            '}\n'
        ),
        '',
        0,
    ),
}

LONG_CAPTURES: dict[tuple[str, str], tuple[str, str, int]] = {
    ('late: overflow, as asked', 'agents'): (
        '216ea1268a4197a3a9a6f32725cedc2435bdfa2af57032f66f84c085fe1346ec',
        '',
        0,
    ),
    ('late: overflow, as asked', 'agents --json'): (
        '1d528580dd33df4ef3b159170d080a3665cd6888ef76c28bc03afd99dc75f4df',
        '',
        0,
    ),
    ('late: overflow, as asked', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('late: overflow, as asked', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('late: padding first', 'agents'): (
        '216ea1268a4197a3a9a6f32725cedc2435bdfa2af57032f66f84c085fe1346ec',
        '',
        0,
    ),
    ('late: padding first', 'agents --json'): (
        '1d528580dd33df4ef3b159170d080a3665cd6888ef76c28bc03afd99dc75f4df',
        '',
        0,
    ),
    ('late: padding first', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('late: padding first', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('late: late contribution cancels', 'agents'): (
        '365f5ad3d2135d2ef829f8579ac64d817b0858d48821715234e8991eba8e1cca',
        '',
        0,
    ),
    ('late: late contribution cancels', 'agents --json'): (
        'b93146ee2897b25c76b42e882f174a9c05d36813ae8d8a7746df2e56f6b9fba4',
        '',
        0,
    ),
    ('late: late contribution cancels', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('late: late contribution cancels', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('late: late contribution to an earlier row overflows', 'agents'): (
        '4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd',
        '',
        0,
    ),
    ('late: late contribution to an earlier row overflows', 'agents --json'): (
        '9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f',
        '',
        0,
    ),
    ('late: late contribution to an earlier row overflows', 'check'): (
        'dfe63f15f6f006d632cae5e036f5f872b0509c017533724ec7db994361c12242',
        '',
        0,
    ),
    ('late: late contribution to an earlier row overflows', 'check --json'): (
        'f5c4afe0c90d1c3ee0289adea0e62402bb5fbe77727daffeb6ab74a7f4a015e1',
        '',
        0,
    ),
    ('late: late incompatible model', 'agents'): (
        '00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8',
        '',
        0,
    ),
    ('late: late incompatible model', 'agents --json'): (
        '717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d',
        '',
        0,
    ),
    ('late: late incompatible model', 'check'): (
        '049b4b090075337bc871855eacc4ed0f1dec58a41a337c89f4406a0b7f693704',
        '',
        0,
    ),
    ('late: late incompatible model', 'check --json'): (
        'df883df85bb11a149dd906d94c4243351f7f2b33e76f7f6f9cb4501b388cc820',
        '',
        0,
    ),
    ('late: late row of another session that stops agents', 'agents'): (
        '4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd',
        '',
        0,
    ),
    ('late: late row of another session that stops agents', 'agents --json'): (
        '9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f',
        '',
        0,
    ),
    ('late: late row of another session that stops agents', 'check'): (
        'dfe63f15f6f006d632cae5e036f5f872b0509c017533724ec7db994361c12242',
        '',
        0,
    ),
    ('late: late row of another session that stops agents', 'check --json'): (
        'f5c4afe0c90d1c3ee0289adea0e62402bb5fbe77727daffeb6ab74a7f4a015e1',
        '',
        0,
    ),
    ('spilt: named stream', 'agents'): (
        'c4690aad45eec461ccd765b653db94b8fe2095407e669d51825985cb09f067fb',
        '',
        0,
    ),
    ('spilt: named stream', 'agents --json'): (
        'e44d4880fd64ce8ed913b6ba958f265342cbc93c431db4b3b1276e375b24b32d',
        '',
        0,
    ),
    ('spilt: named stream', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: named stream', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: named stream, reversed', 'agents'): (
        '0aa0208485a7c9b19c3b69d5cf7db3ecf2ce8ef93ce78621cd121b414ea67bbe',
        '',
        0,
    ),
    ('spilt: named stream, reversed', 'agents --json'): (
        '41d7d7f6d9df1cbe3569314be291ab603b166413050380f366e0eb3e1ff007d2',
        '',
        0,
    ),
    ('spilt: named stream, reversed', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: named stream, reversed', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: named stream, A alone', 'agents'): (
        '82a1fc60a5a5c8a0c27a39c443effaf51ce61ebf8c8adec97819046f3eb35499',
        '',
        0,
    ),
    ('spilt: named stream, A alone', 'agents --json'): (
        '8a6047fc3df45e2661aff8e8710b1a5e7a336f0d460ea8c797fcbdfb7fdd19b1',
        '',
        0,
    ),
    ('spilt: named stream, A alone', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: named stream, A alone', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: wrongly left out', 'agents'): (
        '4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd',
        '',
        0,
    ),
    ('spilt: wrongly left out', 'agents --json'): (
        '9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f',
        '',
        0,
    ),
    ('spilt: wrongly left out', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: wrongly left out', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: wrongly kept', 'agents'): (
        '4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd',
        '',
        0,
    ),
    ('spilt: wrongly kept', 'agents --json'): (
        '9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f',
        '',
        0,
    ),
    ('spilt: wrongly kept', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: wrongly kept', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: three sessions', 'agents'): (
        '48b6b7cb74de7482db6d8e68b5022b4fbe73494c8357fba7a5bf338e80a7c5eb',
        '',
        0,
    ),
    ('spilt: three sessions', 'agents --json'): (
        '6907288005d0d001d48a0b1d86eec3b62625c1d6cb56b2c7e735c600071decf9',
        '',
        0,
    ),
    ('spilt: three sessions', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: three sessions', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: record on D', 'agents'): (
        '63377b01a2eddc90cef489d7d901f87f6811da9600f4cf842be51722a4ca0d0b',
        '',
        0,
    ),
    ('spilt: record on D', 'agents --json'): (
        '74319e2c95e5aed61d940245d20268f77872723cb48abe5bb6135c8c5df7ab2d',
        '',
        0,
    ),
    ('spilt: record on D', 'check'): (
        '9cd3e772dbabdcf4dd7bc08168ec6051fcecfd4199c54dc4449da1e8745ca414',
        '',
        0,
    ),
    ('spilt: record on D', 'check --json'): (
        'f32409bcfb3fa886570f13e3f49d20157aaf22630d110c0ed9e4fbc5ea684bbe',
        '',
        0,
    ),
    ('spilt: record wins', 'agents'): (
        '63377b01a2eddc90cef489d7d901f87f6811da9600f4cf842be51722a4ca0d0b',
        '',
        0,
    ),
    ('spilt: record wins', 'agents --json'): (
        '74319e2c95e5aed61d940245d20268f77872723cb48abe5bb6135c8c5df7ab2d',
        '',
        0,
    ),
    ('spilt: record wins', 'check'): (
        '9cd3e772dbabdcf4dd7bc08168ec6051fcecfd4199c54dc4449da1e8745ca414',
        '',
        0,
    ),
    ('spilt: record wins', 'check --json'): (
        'f32409bcfb3fa886570f13e3f49d20157aaf22630d110c0ed9e4fbc5ea684bbe',
        '',
        0,
    ),
    ('spilt: on every record', 'agents'): (
        '7cfd559b74f2e04860014fdb8d1abdd4d0cca620be657875e14d133038c9d59a',
        '',
        0,
    ),
    ('spilt: on every record', 'agents --json'): (
        '41905e6735509ca58a081b568529165320c36c2f477eb09bf6759843b40d1e2e',
        '',
        0,
    ),
    ('spilt: on every record', 'check'): (
        '4afd68939072b06950c3a3086f8a54b10799042f8191ff463892ab52cef067be',
        '',
        0,
    ),
    ('spilt: on every record', 'check --json'): (
        '0be933a1666aae6f1e725ca77f863be4db7b365b92b7511a16a015a5df9fe173',
        '',
        0,
    ),
    ('spilt: finite', 'agents'): (
        '5377ccdfb95d5b779cc870ae66d710abdd1ea5d8e14dc89ffa99d662ccb23196',
        '',
        0,
    ),
    ('spilt: finite', 'agents --json'): (
        'efc97ef10bd179bb90e7c0988d2e9176df6ab018bfbf0841af04eb222da8dea9',
        '',
        0,
    ),
    ('spilt: finite', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('spilt: finite', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
    ('spilt: shared row overflow', 'agents'): (
        '4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd',
        '',
        0,
    ),
    ('spilt: shared row overflow', 'agents --json'): (
        '9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f',
        '',
        0,
    ),
    ('spilt: shared row overflow', 'check'): (
        'dfe63f15f6f006d632cae5e036f5f872b0509c017533724ec7db994361c12242',
        '',
        0,
    ),
    ('spilt: shared row overflow', 'check --json'): (
        'f5c4afe0c90d1c3ee0289adea0e62402bb5fbe77727daffeb6ab74a7f4a015e1',
        '',
        0,
    ),
    ('spilt: model collision', 'agents'): (
        '00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8',
        '',
        0,
    ),
    ('spilt: model collision', 'agents --json'): (
        '717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d',
        '',
        0,
    ),
    ('spilt: model collision', 'check'): (
        '049b4b090075337bc871855eacc4ed0f1dec58a41a337c89f4406a0b7f693704',
        '',
        0,
    ),
    ('spilt: model collision', 'check --json'): (
        'df883df85bb11a149dd906d94c4243351f7f2b33e76f7f6f9cb4501b388cc820',
        '',
        0,
    ),
    ('spilt: unasked model collision', 'agents'): (
        '00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8',
        '',
        0,
    ),
    ('spilt: unasked model collision', 'agents --json'): (
        '717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d',
        '',
        0,
    ),
    ('spilt: unasked model collision', 'check'): (
        '049b4b090075337bc871855eacc4ed0f1dec58a41a337c89f4406a0b7f693704',
        '',
        0,
    ),
    ('spilt: unasked model collision', 'check --json'): (
        'df883df85bb11a149dd906d94c4243351f7f2b33e76f7f6f9cb4501b388cc820',
        '',
        0,
    ),
    ('store failure', 'agents'): (
        '0cebbd3da35af77d59b78a673d6d03886fecf3c6fafb715be40ab3145d5fe038',
        '',
        0,
    ),
    ('store failure', 'agents --json'): (
        'be1537f1202604a62465c322c7a4b639593e26e16d12aaff43a2a4db3885d94f',
        '',
        0,
    ),
    ('store failure', 'check'): (
        '313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d',
        '',
        0,
    ),
    ('store failure', 'check --json'): (
        '4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9',
        '',
        0,
    ),
}


PARITY = PRODUCT_ROOT / "tests" / "parity"
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
OTHER_SESSION = "15b8016a-f529-44fe-b6ea-1013fea8a4a8"
UNUSED_SESSION = "7ef055ef-5823-4b0d-845c-efc5b4fdab28"
NO_COST_LINE = (
    "This report carries no cost, because ka-telemetry never computes a cost from tokens."
)
POINTER = "ka-telemetry agents --where session.id="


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


def pointers_for(report: subprocess.CompletedProcess[str], session: str) -> list[str]:
    return [item for item in report.stdout.splitlines() if session in item and POINTER in item]


STATEMENT_OPENERS = (
    "The list of background runs was read from ",
    "Transcripts read: ",
    "Files read (journals, agent transcripts and meta files): ",
)


def before_the_statement(lines: list[str]) -> list[str]:
    """The report's lines up to the coverage statement it ends with. The statement names the
    stream's state, so it differs between a run with a stream and one without, and the pointer
    tests compare the lines that come before it."""
    for position, item in enumerate(lines):
        if item.startswith(STATEMENT_OPENERS):
            return lines[:position]
    return lines


def after_the_no_cost_line(report: subprocess.CompletedProcess[str]) -> list[str]:
    """The lines directly under the report's body, from the no-cost line on."""
    lines = report.stdout.splitlines()
    assert NO_COST_LINE in lines
    lines = before_the_statement(lines)
    return lines[lines.index(NO_COST_LINE):]


def test_runs_report_leaves_the_pointer_out_for_the_overflowing_session_and_keeps_the_usable_one(
    tmp_path,
):
    stream = [worker(RUN_SESSION, BIG), reviewer(RUN_SESSION, BIG), worker(OTHER_SESSION, -BIG)]
    home = home_of(tmp_path, stream)

    report = run_report(home, "runs")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [NO_COST_LINE, pointer_line(OTHER_SESSION)]
    assert not pointers_for(report, RUN_SESSION)


def test_steps_report_prints_no_pointer_for_the_overflowing_session(tmp_path):
    stream = [worker(FLOW_SESSION, BIG), reviewer(FLOW_SESSION, BIG)]
    home = home_of(tmp_path, stream)

    report = run_report(home, "steps")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [NO_COST_LINE]
    assert POINTER not in report.stdout


def test_surviving_sessions_keep_their_pointer_lines_in_report_order(tmp_path):
    stream = [
        worker(RUN_SESSION, BIG), reviewer(RUN_SESSION, BIG),
        worker(OTHER_SESSION, 0.5), worker(UNUSED_SESSION, 0.25),
    ]
    home = home_of(tmp_path, stream)

    report = run_report(home, "runs")

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert after_the_no_cost_line(report) == [
        NO_COST_LINE, pointer_line(OTHER_SESSION), pointer_line(UNUSED_SESSION),
    ]


def error_of(stderr_lines: list[str]) -> str:
    """The last line of a failure, with the two types of an unorderable pair in a fixed order: which
    comes first depends on the order the process happened to hash its strings in."""
    last = stderr_lines[-1] if stderr_lines else ""
    return re.sub(
        r"between instances of '(\w+)' and '(\w+)'",
        lambda found: "between instances of " + " and ".join(sorted(found.groups())),
        last,
    )


CAPTURED_COMMANDS = ("agents", "agents --json", "check", "check --json")


def captured_run(
    tmp_path: Path, name: str, lines: list[str], which: str
) -> subprocess.CompletedProcess[str]:
    home = home_of(tmp_path, lines, re.sub(r"\W+", "-", f"{name}-{which}"))
    return command(home, *which.split(), "--dir", ".ka-telemetry")


def test_agents_and_check_output_is_unchanged_on_resource_only_streams(tmp_path):
    # Every stream the lookup's answers above come from has every command captured.
    assert set(CAPTURES) | set(NOW_FINISHES) == {
        (name, which) for name in MATRIX for which in CAPTURED_COMMANDS
    }
    for (name, which), (status, notice) in NOW_FINISHES.items():
        shown = captured_run(tmp_path, name, MATRIX[name], which)

        assert (shown.returncode, shown.stderr) == (status, ""), (name, which)
        assert notice in shown.stdout.splitlines(), (name, which)
    assert set(LONG_CAPTURES) == {
        (name, which) for name in LONG_MATRIX for which in CAPTURED_COMMANDS
    }
    for (name, which), (stdout, error_line, status) in CAPTURES.items():
        shown = captured_run(tmp_path, name, MATRIX[name], which)

        assert shown.stdout == stdout, (name, which)
        assert shown.returncode == status, (name, which)
        stderr_lines = shown.stderr.strip().splitlines()
        assert error_of(stderr_lines) == error_of([error_line]), (name, which)
    for (name, which), (digest, error_line, status) in LONG_CAPTURES.items():
        shown = captured_run(tmp_path, name, LONG_MATRIX[name], which)

        assert hashlib.sha256(shown.stdout.encode()).hexdigest() == digest, (name, which)
        assert shown.returncode == status, (name, which)
        stderr_lines = shown.stderr.strip().splitlines()
        assert error_of(stderr_lines) == error_of([error_line]), (name, which)


# ── The released captures, proved from the streams rather than from the code ──────────────────────

# The 22 streams on which `agents` now finishes by leaving one session out: for each, that session
# and what it is named for, worked out by hand from the change's rules (CP-748 to CP-750) and the
# stream as written above, never from what the command prints. Almost every stream carries its
# `session.id` on the resource only, so its requests are the one session `None` (CP-748). A cost
# overflow is within one row, or across the session's rows added highest cost first (CP-749); a
# models failure is a text model and a number in one row (CP-750).
_COST = (("cost_usd",), False)
_MODELS = ((), True)
RELEASED: dict[str, tuple[str | None, tuple[tuple[str, ...], bool]]] = {
    "model collision": (None, _MODELS),  # worker row: text and 7
    "shared row overflow": (None, _COST),  # worker row: 1e308 + 1e308
    "wrongly kept": (None, _COST),  # rows of 1e308 and 1e308
    "wrongly left out": (None, _COST),  # rows of 1e308 and 1e308
    "record on D": (None, _COST),  # A's two resource-only rows; D's own record stands alone
    "record wins": (None, _COST),  # the same, D on the record and A on its resource
    "on every record": (A, _COST),  # A's worker and reviewer rows, on the record
    "unasked model collision": (None, _MODELS),  # B's text and C's 7 share the worker row
    "varied run": (None, _COST),  # two rows, one per run
    "varied source": (None, _COST),  # two rows, one per source
    "repeated ids": (None, _COST),  # ov's worker and reviewer rows
    "late: late contribution to an earlier row overflows": (None, _COST),
    "late: late incompatible model": (None, _MODELS),
    "late: late row of another session that stops agents": (None, _COST),
    "spilt: wrongly left out": (None, _COST),
    "spilt: wrongly kept": (None, _COST),
    "spilt: record on D": (None, _COST),
    "spilt: record wins": (None, _COST),
    "spilt: on every record": (A, _COST),
    "spilt: shared row overflow": (None, _COST),
    "spilt: model collision": (None, _MODELS),
    "spilt: unasked model collision": (None, _MODELS),
}
_LEFT_OUT_TEXT = {
    _COST: (
        "Session {session}'s requests are left out of this report: ka-telemetry could not add up"
        " their cost_usd values."
    ),
    _MODELS: (
        "Session {session}'s requests are left out of this report: some of their models are text"
        " and some are not, so ka-telemetry could not compare them."
    ),
}


def requests_removed(lines: list[str], session: str | None) -> list[str]:
    """`lines` with every `api_request` record of `session` deleted and every line kept: the stream
    CP-751 holds the report to. `None` is the requests that carry no `session.id` of their own."""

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


def test_the_released_streams_are_the_ones_whose_agents_captures_finish_now():
    captures = {**CAPTURES, **LONG_CAPTURES}
    assert len(RELEASED) == 22
    for name in RELEASED:
        for which in ("agents", "agents --json"):
            assert captures[(name, which)][1:] == ("", 0), (name, which)


@pytest.mark.parametrize("name", sorted(RELEASED))
def test_each_released_agents_capture_is_the_report_without_the_left_out_session(name, tmp_path):
    lines = {**MATRIX, **LONG_MATRIX}[name]
    session, (figures, models) = RELEASED[name]
    removed = requests_removed(lines, session)

    # Text: the report of the stream without the session's requests, its line under the first line.
    shown = captured_run(tmp_path, name, lines, "agents")
    alone = captured_run(tmp_path, f"{name} removed", removed, "agents")
    assert (shown.returncode, shown.stderr) == (0, ""), shown
    assert alone.returncode == 0, alone
    first, rest = alone.stdout.split("\n", 1)
    notice = _LEFT_OUT_TEXT[(figures, models)].format(session=session)
    assert shown.stdout == f"{first}\n{notice}\n{rest}"

    # JSON: the same document, with the one `left_out_sessions` member after `skipped_lines`.
    shown = captured_run(tmp_path, name, lines, "agents --json")
    alone = captured_run(tmp_path, f"{name} removed", removed, "agents --json")
    assert (shown.returncode, shown.stderr) == (0, ""), shown
    payload, expected = json.loads(shown.stdout), json.loads(alone.stdout)
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "left_out_sessions"
    assert payload.pop("left_out_sessions") == [
        {
            "session_id": session,
            "figures_not_added_up": list(figures),
            "models_not_compared": models,
        }
    ]
    assert (payload, list(payload)) == (expected, list(expected))


# The 9 streams on which `check` now finishes by leaving one session out (the 18 `check` captures of
# the change `2026-10-28_check-finishes-on-values-it-cannot-sum`, its spec's Gap 6): for each, that
# session and what it is named for, worked out by hand from that change's rules (CP-774 to CP-776)
# and the stream as written above, never from what the command prints. Every one carries its
# `session.id` on the resource only, so its requests are the one session `None` (CP-774). A cost
# fails within one row only, never across rows (CP-775); a models failure is a text model and a
# number in one row (CP-776).
RELEASED_FOR_CHECK: dict[str, tuple[str | None, tuple[tuple[str, ...], bool]]] = {
    "model collision": (None, _MODELS),  # worker row: text and 7
    "shared row overflow": (None, _COST),  # worker row: 1e308 + 1e308
    "unasked model collision": (None, _MODELS),  # B's text and C's 7 share the worker row
    "late: late contribution to an earlier row overflows": (None, _COST),  # worker: 1e308 twice
    "late: late incompatible model": (None, _MODELS),  # worker row: text and a late 7
    "late: late row of another session that stops agents": (None, _COST),  # late row: 1e308 twice
    "spilt: shared row overflow": (None, _COST),
    "spilt: model collision": (None, _MODELS),
    "spilt: unasked model collision": (None, _MODELS),
}
_CHECK_LEFT_OUT_TEXT = {
    _COST: (
        "Session {session}'s requests are left out of the totals check: ka-telemetry could not add"
        " up their cost_usd values."
    ),
    _MODELS: (
        "Session {session}'s requests are left out of the totals check: some of their models are"
        " text and some are not, so ka-telemetry could not compare them."
    ),
}


def test_the_released_streams_are_the_ones_whose_check_captures_finish_now():
    captures = {**CAPTURES, **LONG_CAPTURES}
    assert len(RELEASED_FOR_CHECK) == 9
    for name in RELEASED_FOR_CHECK:
        for which in ("check", "check --json"):
            assert captures[(name, which)][1:] == ("", 0), (name, which)


@pytest.mark.parametrize("name", sorted(RELEASED_FOR_CHECK))
def test_each_released_check_capture_is_the_check_without_the_left_out_session(name, tmp_path):
    lines = {**MATRIX, **LONG_MATRIX}[name]
    session, (figures, models) = RELEASED_FOR_CHECK[name]
    removed = requests_removed(lines, session)

    # Text: the check of the stream without the session's requests, its line first, since none of
    # these streams has an unreadable line for it to follow (CP-777, CP-779).
    shown = captured_run(tmp_path, name, lines, "check")
    alone = captured_run(tmp_path, f"{name} removed", removed, "check")
    assert (shown.returncode, shown.stderr) == (0, ""), shown
    assert alone.returncode == 0, alone
    assert not alone.stdout.startswith("Unreadable lines"), alone.stdout
    notice = _CHECK_LEFT_OUT_TEXT[(figures, models)].format(session=session)
    assert shown.stdout == f"{notice}\n{alone.stdout}"

    # JSON: the same document, with the one `left_out_sessions` member after `skipped_lines`.
    shown = captured_run(tmp_path, name, lines, "check --json")
    alone = captured_run(tmp_path, f"{name} removed", removed, "check --json")
    assert (shown.returncode, shown.stderr) == (0, ""), shown
    payload, expected = json.loads(shown.stdout), json.loads(alone.stdout)
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "left_out_sessions"
    assert payload.pop("left_out_sessions") == [
        {
            "session_id": session,
            "figures_not_added_up": list(figures),
            "models_not_compared": models,
        }
    ]
    assert (payload, list(payload)) == (expected, list(expected))


def test_whole_call_rejections_are_unchanged_for_missing_empty_unreadable_and_malformed_logs(
    tmp_path, capsys
):
    valid = [worker(A, 0.5)]
    streams = {
        "absent": (None, ()),
        "empty": ("", ()),
        "malformed only": ("not json\n{\n", ()),
        "mixed malformed and valid": ("not json\n" + valid[0] + "\n{\n", (A,)),
        "not api_request": (reviewer_event(A) + "\n", ()),
    }
    for name, (text, expected) in streams.items():
        home = tmp_path / name.replace(" ", "-") / "home"
        (home / ".ka-telemetry").mkdir(parents=True)
        if text is not None:
            (home / ".ka-telemetry" / "logs.jsonl").write_text(text)
        assert matched(home, [A, D], capsys) == expected, name

    # A `logs.jsonl` that cannot be read as a file, whoever runs the test (a mode of 0 does not stop
    # the superuser of a container).
    unreadable = tmp_path / "unreadable" / "home"
    (unreadable / ".ka-telemetry" / "logs.jsonl").mkdir(parents=True)
    assert matched(unreadable, [A, D], capsys) == ()


def reviewer_event(session: str) -> str:
    """A record that is not an `api_request`, so the lookup does not count it."""
    return line(session, agent="reviewer", cost=BIG, event="tool_result")


# ── The shared request group, judged as `agents` judges it ───────────────────

R, S, B = "R", "S", "B"
NOT_A_SESSION = None


def group_left_out(home: Path, session: str) -> bool:
    """Whether `agents --where session.id=<session>` exits 0 and leaves the shared group out."""
    directory = home / ".ka-telemetry"
    shown = command(home, "agents", "--dir", str(directory), "--where", f"session.id={session}")
    return shown.returncode == 0 and "Session None's requests are left out of this report:" in shown.stdout


def record_a() -> str:
    return line(A, cost=0.25, on_record=True, on_resource=False)


SHARED_GROUP_STREAMS: dict[str, tuple[list[str], dict[tuple[str, ...], tuple[str, ...]]]] = {
    "clean R beside S costing 1e308 twice": (
        [record_a(), line(R, agent="x"), line(S, agent="worker", cost=BIG),
         line(S, agent="worker", cost=BIG)],
        {(R,): (), (A, R): (A,), (A,): (A,)},
    ),
    "clean R and text-then-number S under one agent": (
        [record_a(), line(R, agent="worker"), line(S, agent="worker", model=NUMBER)],
        {(A,): (A,), (R,): ()},
    ),
    "two clean resource-only sessions": (
        [line(R, agent="x"), line(S, agent="y")],
        {(R, S): (R, S)},
    ),
    "requests naming no session anywhere": (
        [record_a(), line(NOT_A_SESSION, agent="worker"),
         line(NOT_A_SESSION, agent="worker", model=NUMBER)],
        {(A,): (A,)},
    ),
}


@pytest.mark.parametrize("shape", sorted(SHARED_GROUP_STREAMS))
@pytest.mark.parametrize("spilling", [False, True])
def test_the_lookup_follows_agents_on_the_shared_group_of_real_streams(
    shape, spilling, tmp_path, capsys, monkeypatch
):
    lines, answers = SHARED_GROUP_STREAMS[shape]
    home = home_of(tmp_path, lines)
    if spilling:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)

    for asked, expected in answers.items():
        assert matched(home, list(asked), capsys) == expected, asked
    # `agents` leaves the group out wherever the lookup removes a resource-only session for it.
    removed = [session for asked, expected in answers.items() for session in asked
               if session in (R, S) and session not in expected]
    for session in removed:
        assert group_left_out(home, session)


BOTH_WAYS_ID = "Q"


@pytest.mark.parametrize("shape", sorted(SHARED_GROUP_STREAMS))
@pytest.mark.parametrize("spilling", [False, True])
def test_the_shared_group_answers_stay_beside_a_session_named_both_ways(
    shape, spilling, tmp_path, capsys, monkeypatch
):
    # CP-944: the ids of each shape keep their answers with a clean session named both ways on the
    # stream, and asked beside it. The answers are the ones the test above pins.
    lines, answers = SHARED_GROUP_STREAMS[shape]
    beside = [
        line(BOTH_WAYS_ID, agent="q-record", cost=0.25, on_record=True, on_resource=False),
        line(BOTH_WAYS_ID, agent="q-resource", cost=0.25),
    ]
    home = home_of(tmp_path, [*lines, *beside])
    if spilling:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)

    for asked, expected in answers.items():
        assert matched(home, list(asked), capsys) == expected, asked
        with_both_ways = matched(home, [*asked, BOTH_WAYS_ID], capsys)
        assert tuple(item for item in with_both_ways if item != BOTH_WAYS_ID) == expected, asked


def agents_shows(home: Path, session: str) -> bool:
    directory = home / ".ka-telemetry"
    shown = command(home, "agents", "--dir", str(directory), "--where", f"session.id={session}")
    return shown.returncode == 0 and f"session={session} " in shown.stdout


def test_a_session_on_a_record_and_the_resource_keeps_its_place_beside_a_rejected_group(
    tmp_path, capsys
):
    # A names itself on one record and only through the resource on another, and S puts the shared
    # group out of the report: `agents` still shows A's row from its own record, and so does the
    # lookup. The resource-only R beside it goes with the group.
    home = home_of(
        tmp_path,
        [
            record_a(),
            line(A, agent="resource-side", cost=0.25),
            line(R, agent="x"),
            line(S, agent="worker", cost=BIG),
            line(S, agent="worker", cost=BIG),
        ],
    )

    assert agents_shows(home, A)
    assert group_left_out(home, R)
    assert matched(home, [A], capsys) == (A,)
    assert matched(home, [R, A], capsys) == (A,)
    assert matched(home, [R], capsys) == ()


def test_other_sessions_take_nothing_from_a_clean_both_ways_session(tmp_path, capsys):
    # A is named on a record and by the resource, both clean. E's two requests put the shared group
    # out of the report, whether their costs cannot be added or their models are text and a number;
    # `agents --where session.id=A` still shows A's row, and the lookup keeps A's pointer, beside a
    # resource-only id too, which goes with the group.
    clean_a = [worker(A, 0.5, on_record=True, on_resource=False), line(A, agent="a2", cost=0.5)]
    streams = {
        "overflowing": [line(E, agent="e1", cost=BIG), line(E, agent="e1", cost=BIG)],
        "mixed models": [
            line(E, agent="e1", cost=0.25),
            line(E, agent="e1", cost=0.25, model=NUMBER),
        ],
    }
    for name, other in streams.items():
        home = home_of(tmp_path, [*clean_a, *other, line(R, agent="r1")], name.replace(" ", "-"))

        assert group_left_out(home, A), name
        assert matched(home, [A], capsys) == (A,), name
        assert matched(home, [A, R], capsys) == (A,), name
        assert matched(home, [R, A], capsys) == (A,), name


# ── A record whose own `session.id` names no session is in the shared group ──
#
# The group is every request that names no session on the record itself. A `session.id` holding
# null, a list or an object names none: `agents` holds such a record in `Session None` with the rest.

NAMES_NO_SESSION = {
    "null": {},
    "a list": {"arrayValue": {"values": [{"stringValue": "x"}]}},
    "an object": {"kvlistValue": {"values": [attribute("x", {"stringValue": "y"})]}},
}


def naming_no_session(value: dict, **options) -> str:
    """One line whose record carries `session.id` holding `value`, with no id on the resource."""
    export = json.loads(line(None, **options))
    record = export["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append(attribute("session.id", value))
    return json.dumps(export)


NO_SESSION_REJECTIONS = {
    "its own row costing 1e308 twice": lambda value: [
        line(R, agent="x"),
        naming_no_session(value, agent="worker", cost=BIG),
        naming_no_session(value, agent="worker", cost=BIG),
    ],
    "its own row of text and number models": lambda value: [
        line(R, agent="x"),
        naming_no_session(value, agent="worker"),
        naming_no_session(value, agent="worker", model=NUMBER),
    ],
    "the other half of the row of a resource-only request": lambda value: [
        line(R, agent="worker"),
        naming_no_session(value, agent="worker", model=NUMBER),
    ],
}


@pytest.mark.parametrize("spilling", [False, True])
@pytest.mark.parametrize("shape", sorted(NO_SESSION_REJECTIONS))
@pytest.mark.parametrize("form", sorted(NAMES_NO_SESSION))
def test_a_record_naming_no_session_rejects_the_group_it_is_in(
    form, shape, spilling, tmp_path, capsys, monkeypatch
):
    home = home_of(tmp_path, [record_a(), *NO_SESSION_REJECTIONS[shape](NAMES_NO_SESSION[form])])
    if spilling:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)

    assert group_left_out(home, R)
    assert agents_shows(home, A)
    assert matched(home, [R], capsys) == ()
    assert matched(home, [A, R], capsys) == (A,)
    assert matched(home, [R, A], capsys) == (A,)
    assert matched(home, [A], capsys) == (A,)


@pytest.mark.parametrize("form", sorted(NAMES_NO_SESSION))
def test_a_clean_record_naming_no_session_takes_nothing_away(form, tmp_path, capsys):
    home = home_of(
        tmp_path,
        [record_a(), line(R, agent="x"), naming_no_session(NAMES_NO_SESSION[form], agent="worker")],
    )

    assert not group_left_out(home, R)
    assert matched(home, [A, R], capsys) == (A, R)
    assert matched(home, [R], capsys) == (R,)


# ── `runs` and `steps` print the pointer of the session `agents` keeps ───────
#
# The transcript's own session is named on its record; `R` is named on the resource only, and its
# requests are the shared group `agents` leaves out. The commands print A's pointer and none for R.

REPORT_SESSION = {"runs": RUN_SESSION, "steps": FLOW_SESSION}
RESOURCE_ONLY_STREAMS = {
    "stream one: R costing 1e308 twice": lambda: [
        line(R, agent="worker", cost=BIG), line(R, agent="worker", cost=BIG)
    ],
    "stream two: R with a text and a number model": lambda: [
        line(R, agent="worker", model=TEXT), line(R, agent="worker", model=NUMBER)
    ],
}


def stream_with_resource_only(name: str, session: str, *, reverse: bool) -> list[str]:
    group = RESOURCE_ONLY_STREAMS[name]()
    return [line(session, cost=0.25, on_record=True, on_resource=False),
            *(group[::-1] if reverse else group)]


@pytest.mark.parametrize("name", sorted(RESOURCE_ONLY_STREAMS))
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("command_name", ["runs", "steps"])
def test_runs_and_steps_print_a_pointer_on_stream_one_and_two_in_either_order(
    command_name, reverse, name, tmp_path
):
    session = REPORT_SESSION[command_name]
    home = home_of(tmp_path, stream_with_resource_only(name, session, reverse=reverse))

    report = run_report(home, command_name)

    assert report.returncode == 0, report
    assert report.stderr == ""
    assert pointers_for(report, session) == [pointer_line(session)]
    assert after_the_no_cost_line(report) == [NO_COST_LINE, pointer_line(session)]


@pytest.mark.parametrize("name", sorted(RESOURCE_ONLY_STREAMS))
@pytest.mark.parametrize("command_name", ["runs", "steps"])
def test_runs_and_steps_print_no_pointer_for_the_resource_only_session(
    command_name, name, tmp_path
):
    session = REPORT_SESSION[command_name]
    home = home_of(tmp_path, stream_with_resource_only(name, session, reverse=False))

    report = run_report(home, command_name)

    assert report.returncode == 0, report
    assert f"{POINTER}{R}`" not in report.stdout
    assert f"for session {R}." not in report.stdout


@pytest.mark.parametrize("name", sorted(RESOURCE_ONLY_STREAMS))
@pytest.mark.parametrize("command_name", ["runs", "steps"])
def test_the_transcript_report_the_no_cost_line_and_coverage_are_preserved(
    command_name, name, tmp_path
):
    # The report of the stream that also holds the resource-only group is the report of the stream
    # holding A alone, line for line: the group changes the pointer lookup and nothing printed.
    session = REPORT_SESSION[command_name]
    alone = home_of(
        tmp_path, [line(session, cost=0.25, on_record=True, on_resource=False)], "alone"
    )
    beside = home_of(
        tmp_path, stream_with_resource_only(name, session, reverse=False), "beside"
    )

    expected = run_report(alone, command_name)
    report = run_report(beside, command_name)

    assert (report.returncode, report.stderr) == (expected.returncode, expected.stderr) == (0, "")
    assert report.stdout == expected.stdout
    assert NO_COST_LINE in report.stdout.splitlines()


# ── What this change leaves as it was: the oversized value and the other reports ──────────────────

# An integer no float can hold: `agents` stops on it unless it leaves its session out.
OVERSIZED = 10**400


@pytest.mark.parametrize("spilling", [False, True])
def test_a_shared_row_too_large_only_once_added_up_keeps_the_answer_it_had(
    spilling, tmp_path, capsys, monkeypatch
):
    # The value too large for a float sits in one request of the row, an ordinary cost in the other,
    # and only the whole row cannot be added: `agents` stops. The answer stays the one the lookup
    # gave before this change, recorded from the merge base. It never saw the row whole, so it read
    # on, and `B`, left out for its models, took nothing with it.
    home = home_of(
        tmp_path,
        [
            line(None, agent="reviewer", cost=OVERSIZED),
            line(R, agent="reviewer", cost=0.25),
            line(B, agent="reviewer", on_record=True, on_resource=False),
            line(B, agent="reviewer", model=NUMBER, on_record=True, on_resource=False),
        ],
    )
    if spilling:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)

    assert agents_exit(home, R) == 1
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    assert stream_usage.agent_session_matches((R,), reader) == (R,)
    assert matched(home, [R], capsys) == (R,)


def test_an_oversized_resource_only_cost_keeps_its_session(tmp_path, capsys):
    # One request of R costing more than a float can hold: `agents` stops on it for the session it
    # shows, and the lookup keeps R as it did (CP-915).
    home = home_of(tmp_path, [record_a(), line(R, agent="worker", cost=OVERSIZED)])

    assert matched(home, [A, R], capsys) == (A, R)
    assert agents_exit(home, R) == 1


def stopping_streams() -> dict[str, list[str]]:
    """Streams on which `agents` stops for an oversized value, each holding shared rows that cannot
    be built, asked (R) or not (S), the oversized row before and after them."""
    stopper = line("O", agent="oversized", cost=OVERSIZED, on_record=True, on_resource=False)
    shared = {
        "asked R, text and number models": [
            line(R, agent="worker", model=TEXT), line(R, agent="worker", model=NUMBER)
        ],
        "asked R, costs overflowing": [
            line(R, agent="worker", cost=BIG), line(R, agent="worker", cost=BIG)
        ],
        "unasked S, text and number models": [
            line(R, agent="x"), line(S, agent="worker", model=TEXT),
            line(S, agent="worker", model=NUMBER),
        ],
        "unasked S, costs overflowing": [
            line(R, agent="x"), line(S, agent="worker", cost=BIG), line(S, agent="worker", cost=BIG)
        ],
    }
    streams = {}
    for name, rows in shared.items():
        streams[f"{name}, oversized first"] = [record_a(), stopper, *rows, *padding(40)]
        streams[f"{name}, oversized last"] = [record_a(), *rows, *padding(40), stopper]
    return streams


def lookup_outcome(home: Path, asked: list[str], capsys) -> tuple:
    """The facade's value or the name of what it raised, and the wrapper's answer, silent."""
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
    try:
        facade = ("value", stream_usage.agent_session_matches(tuple(asked), reader))
    except Exception as failure:  # the test records what is raised
        facade = ("raised", type(failure).__name__)
    return facade, matched(home, asked, capsys)


# What the lookup answered on each stopping stream at the commit before this change, asked
# `[A, R]`: recorded from that commit, never computed from this tree.
STOPPING_ANSWERS: dict[str, tuple] = {
    "asked R, costs overflowing, oversized first": (
        ("raised", "OverflowError"),
        (),
    ),
    "asked R, costs overflowing, oversized last": (
        ("raised", "OverflowError"),
        (),
    ),
    "asked R, text and number models, oversized first": (
        ("raised", "TypeError"),
        (),
    ),
    "asked R, text and number models, oversized last": (
        ("raised", "TypeError"),
        (),
    ),
    "unasked S, costs overflowing, oversized first": (
        ("value", ("A", "R")),
        ("A", "R"),
    ),
    "unasked S, costs overflowing, oversized last": (
        ("value", ("A", "R")),
        ("A", "R"),
    ),
    "unasked S, text and number models, oversized first": (
        ("raised", "TypeError"),
        (),
    ),
    "unasked S, text and number models, oversized last": (
        ("raised", "TypeError"),
        (),
    ),
}


@pytest.mark.parametrize("spilling", [False, True])
def test_oversized_stopping_streams_keep_the_answer_they_had(
    spilling, tmp_path, capsys, monkeypatch
):
    streams = stopping_streams()
    assert set(STOPPING_ANSWERS) == set(streams)
    if spilling:
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    for name, lines in streams.items():
        home = home_of(tmp_path, lines, re.sub(r"\W+", "-", name))

        assert lookup_outcome(home, [A, R], capsys) == STOPPING_ANSWERS[name], name


UNCHANGED_STREAMS: dict[str, list[str]] = {
    "stream one": stream_with_resource_only("stream one: R costing 1e308 twice", A, reverse=False),
    "stream two": stream_with_resource_only(
        "stream two: R with a text and a number model", A, reverse=False
    ),
    "stream two reversed": stream_with_resource_only(
        "stream two: R with a text and a number model", A, reverse=True
    ),
    **{f"shared group: {name}": lines for name, (lines, _) in SHARED_GROUP_STREAMS.items()},
}
UNCHANGED_COMMANDS = (
    "agents", "agents --json", "agents --where session.id=A", "agents --where session.id=A --json",
    "agents --where session.id=R", "agents --where session.id=R --json", "check", "check --json",
)
# The stdout digest, the last line of stderr and the exit status of each command on each stream, as
# the commit before this change printed them: recorded from that commit and never regenerated.
UNCHANGED_CAPTURES: dict[str, dict[str, tuple[str, str, int]]] = {
    "shared group: clean R and text-then-number S under one agent": {
        "agents": (
            "f0ac3daf932753fd38e286860a13f903b7445f4b46fda0aaa0a18210ca715d90",
            "",
            0,
        ),
        "agents --json": (
            "a19dff97beb06cc4fb47347b0e43c0627f4ca3642d35114f9d2c65b076540b78",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d",
            "",
            0,
        ),
        "check": (
            "ec0698c6f16040100f3f48d56bfc265601b89758bf47b795f10b9a86f2a57f9b",
            "",
            0,
        ),
        "check --json": (
            "1d1ff45e13b89b6402cb82b33eed1a04f4b08d36e0d478c2d4dfcf0a54af2d66",
            "",
            0,
        ),
    },
    "shared group: clean R beside S costing 1e308 twice": {
        "agents": (
            "aeba6400817581f677da98126e672f30692b993101e35d303bf9211af39c6cb1",
            "",
            0,
        ),
        "agents --json": (
            "2e6563c29b846d7a77302e7cac311ade2436076ee3bff3410c934a3014dafc41",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f",
            "",
            0,
        ),
        "check": (
            "0e390eb95cf239c1f157f5f986b83a1802bf14353b96269186a445f47bee2d10",
            "",
            0,
        ),
        "check --json": (
            "d268b3f93b3cb02b8a187ea07e9f0d0b3cd67709dac6e26202d452f9b2a2a90d",
            "",
            0,
        ),
    },
    "shared group: requests naming no session anywhere": {
        "agents": (
            "f0ac3daf932753fd38e286860a13f903b7445f4b46fda0aaa0a18210ca715d90",
            "",
            0,
        ),
        "agents --json": (
            "a19dff97beb06cc4fb47347b0e43c0627f4ca3642d35114f9d2c65b076540b78",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "18b72b18741a6bb034a0899a04cc64ec5e0cf278363aea0b61edceb83b7f0106",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "c3ab89422e1812c00e667de87e56fedb708bdc8247636f55dea6b8c0ac4e3e83",
            "",
            0,
        ),
        "check": (
            "ec0698c6f16040100f3f48d56bfc265601b89758bf47b795f10b9a86f2a57f9b",
            "",
            0,
        ),
        "check --json": (
            "1d1ff45e13b89b6402cb82b33eed1a04f4b08d36e0d478c2d4dfcf0a54af2d66",
            "",
            0,
        ),
    },
    "shared group: two clean resource-only sessions": {
        "agents": (
            "3801a8ffedcf4f332c4177bb594d99325eb34fb023c9ea1df06310fc80149a0a",
            "",
            0,
        ),
        "agents --json": (
            "076b53268ab900b274725def6ae7d415fe00e1d1729b59bdfc50619498c19370",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "18b72b18741a6bb034a0899a04cc64ec5e0cf278363aea0b61edceb83b7f0106",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "c3ab89422e1812c00e667de87e56fedb708bdc8247636f55dea6b8c0ac4e3e83",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "e9865062b70e714b0cfb37d7736f5415fe1d21e441fdac6a30df280e9fee465b",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "d4d367d3b01824a3541b6b4912f68f38ea74a2eed61ab46eea2edc0c42d1dce1",
            "",
            0,
        ),
        "check": (
            "313ecb00e69aff4961bdbd13c72495846aab7cde204a0f2d4b026ca5443a575d",
            "",
            0,
        ),
        "check --json": (
            "4fcfc598179568a7977e77a217be9cf602f2c5e193ea42711c6cb081b03fb5f9",
            "",
            0,
        ),
    },
    "stream one": {
        "agents": (
            "aeba6400817581f677da98126e672f30692b993101e35d303bf9211af39c6cb1",
            "",
            0,
        ),
        "agents --json": (
            "2e6563c29b846d7a77302e7cac311ade2436076ee3bff3410c934a3014dafc41",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "4805fe54c53ec3e90d151f391043b59258770745a2f8fa1a8cd7ee86c748abbd",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "9c723ad5ea13781c69ae0f45ee1f2b503d3e1435ecf15cb9f19d86376b2c255f",
            "",
            0,
        ),
        "check": (
            "0e390eb95cf239c1f157f5f986b83a1802bf14353b96269186a445f47bee2d10",
            "",
            0,
        ),
        "check --json": (
            "d268b3f93b3cb02b8a187ea07e9f0d0b3cd67709dac6e26202d452f9b2a2a90d",
            "",
            0,
        ),
    },
    "stream two": {
        "agents": (
            "f0ac3daf932753fd38e286860a13f903b7445f4b46fda0aaa0a18210ca715d90",
            "",
            0,
        ),
        "agents --json": (
            "a19dff97beb06cc4fb47347b0e43c0627f4ca3642d35114f9d2c65b076540b78",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d",
            "",
            0,
        ),
        "check": (
            "ec0698c6f16040100f3f48d56bfc265601b89758bf47b795f10b9a86f2a57f9b",
            "",
            0,
        ),
        "check --json": (
            "1d1ff45e13b89b6402cb82b33eed1a04f4b08d36e0d478c2d4dfcf0a54af2d66",
            "",
            0,
        ),
    },
    "stream two reversed": {
        "agents": (
            "f0ac3daf932753fd38e286860a13f903b7445f4b46fda0aaa0a18210ca715d90",
            "",
            0,
        ),
        "agents --json": (
            "a19dff97beb06cc4fb47347b0e43c0627f4ca3642d35114f9d2c65b076540b78",
            "",
            0,
        ),
        "agents --where session.id=A": (
            "b0ec93c7e77aa8ae17131eb9a43075f2a3a9c9aa4ce6c5a5f999f1f3c76ab940",
            "",
            0,
        ),
        "agents --where session.id=A --json": (
            "8d6dc0343eeb71c4477c0fd6ab5f78dc4fcd6bd5c8bf09d5ff879bcb0f0007f6",
            "",
            0,
        ),
        "agents --where session.id=R": (
            "00e7c488788764c9e651f60ff9fefb1ff0ba00752455913edbf1b808de17cca8",
            "",
            0,
        ),
        "agents --where session.id=R --json": (
            "717eb878ef2a9bc391749a6787d9257f33ab735a85b2731edf089bb10aa7ca7d",
            "",
            0,
        ),
        "check": (
            "ec0698c6f16040100f3f48d56bfc265601b89758bf47b795f10b9a86f2a57f9b",
            "",
            0,
        ),
        "check --json": (
            "1d1ff45e13b89b6402cb82b33eed1a04f4b08d36e0d478c2d4dfcf0a54af2d66",
            "",
            0,
        ),
    },
}


def test_agents_filtered_agents_and_check_print_the_same_on_every_new_stream(tmp_path):
    assert set(UNCHANGED_CAPTURES) == set(UNCHANGED_STREAMS)
    assert all(set(shown) == set(UNCHANGED_COMMANDS) for shown in UNCHANGED_CAPTURES.values())
    for name, which, (digest, error_line, status) in (
        (name, which, found)
        for name, captured in UNCHANGED_CAPTURES.items()
        for which, found in captured.items()
    ):
        shown = captured_run(tmp_path, name, UNCHANGED_STREAMS[name], which)

        assert hashlib.sha256(shown.stdout.encode()).hexdigest() == digest, (name, which)
        assert shown.returncode == status, (name, which)
        assert error_of(shown.stderr.strip().splitlines()) == error_of([error_line]), (name, which)
