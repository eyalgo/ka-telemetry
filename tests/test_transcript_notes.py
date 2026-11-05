"""Tests for `ka_telemetry.transcript_notes`: the optional stream match lookup and the pure note
block the two transcript reports end with.

The lookup is held to the one rule that decides whether a pointer prints: a session matches when
`ka-telemetry agents --where session.id=<id>` would show at least one row for it. Every stream
failure is a "no match", never an exception and never a line on stderr. The reader's file port is a
hand-written fake handed to the reader, so no test patches the module under test.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from ka_telemetry import _stream_read, stream_usage, transcript_notes

STREAM_DIRECTORY = Path("/stream")
LOGS_PATH = STREAM_DIRECTORY / "logs.jsonl"
SESSION_A = "a839285c-263f-40a6-8801-71f49d00cc68"
SESSION_B = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
SESSION_C = "15b8016a-f529-44fe-b6ea-1013fea8a4a8"
NO_COST_LINE = (
    "This report carries no cost, because ka-telemetry never computes a cost from tokens."
)


def _pointer(session_id: str) -> str:
    return (
        f"Run `ka-telemetry agents --where session.id={session_id}` to see Claude Code's cost "
        f"estimate for session {session_id}."
    )


def _log_line(session_id: str, *, event: str = "api_request", cost: float = 0.5) -> str:
    """One `logs.jsonl` line holding a single log record of `event` for `session_id`."""

    def attribute(key: str, value: dict) -> dict:
        return {"key": key, "value": value}

    record = {
        "attributes": [
            attribute("session.id", {"stringValue": session_id}),
            attribute("event.name", {"stringValue": event}),
            attribute("cost_usd", {"doubleValue": cost}),
        ]
    }
    scope = {"logRecords": [record]}
    body = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": body})


@dataclass(frozen=True)
class _Folded:
    """What the port's line-by-line read answers: its state and, when it read, the fold."""

    state: stream_usage.ReadState
    fold: object = None


class FakeStreamFiles:
    """The stream reader's file port as the lookup reaches it: `read_outcome`, the line-by-line
    `fold_outcome`, and `temporary_directory`, which hands out a real scratch directory. Each
    answers with what it was built with, and every path it is asked for is recorded."""

    def __init__(self, lines=(), *, state=stream_usage.ReadState.READ, error=None):
        self._outcome = stream_usage.ReadOutcome(state=state, lines=tuple(lines))
        self._error = error
        self.read_paths: list[Path] = []
        self.scratch_allocations = 0

    def read_outcome(self, path: Path) -> stream_usage.ReadOutcome:
        self.read_paths.append(path)
        if self._error is not None:
            raise self._error
        return self._outcome

    def temporary_directory(self):
        self.scratch_allocations += 1
        return tempfile.TemporaryDirectory()

    def fold_outcome(self, path: Path, new_fold) -> _Folded:
        self.read_paths.append(path)
        if self._error is not None:
            raise self._error
        if self._outcome.state is not stream_usage.ReadState.READ:
            return _Folded(state=self._outcome.state)
        fold = new_fold()
        for line in self._outcome.lines:
            fold.add_line(line)
        return _Folded(state=stream_usage.ReadState.READ, fold=fold)


def _reader(files: FakeStreamFiles) -> stream_usage.Reader:
    return stream_usage.Reader(files=files, directory=STREAM_DIRECTORY)


def _matched(session_ids, *lines, **files_options):
    files = FakeStreamFiles(lines, **files_options)
    return transcript_notes.matched_sessions(session_ids, _reader(files)), files


# ── matched_sessions: what counts as a match ─────────────────────────────────


def test_match_is_an_agent_row_for_the_session():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_A))

    assert matched == (SESSION_A,)


def test_match_uses_the_filter_agents_where_uses_and_no_prefix():
    reader_lines = (_log_line(SESSION_A),)
    records = stream_usage.read_log_lines(list(reader_lines)).records

    selected = stream_usage.agent_rows(records, (("session.id", SESSION_A),))
    matched, _ = _matched([SESSION_A], *reader_lines)

    assert bool(selected) is True
    assert matched == (SESSION_A,)


def test_zero_cost_api_request_still_matches():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_A, cost=0))

    assert matched == (SESSION_A,)


def test_session_with_only_a_completed_agent_event_does_not_match():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_A, event="subagent_completed"))

    assert matched == ()


def test_another_sessions_rows_do_not_match():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_B))

    assert matched == ()


def test_a_session_id_that_only_contains_the_asked_one_does_not_match():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_A + "-extra"))

    assert matched == ()


def test_matches_keep_input_order_and_repeat_once():
    matched, _ = _matched(
        [SESSION_A, SESSION_B, SESSION_A],
        _log_line(SESSION_B, cost=9.0),
        _log_line(SESSION_A, cost=0.1),
    )

    assert matched == (SESSION_A, SESSION_B)


def test_a_session_asked_for_twice_and_unmatched_is_not_returned():
    matched, _ = _matched([SESSION_C, SESSION_A, SESSION_C], _log_line(SESSION_A))

    assert matched == (SESSION_A,)


def test_only_the_sessions_asked_for_are_checked():
    matched, _ = _matched(
        [SESSION_A], _log_line(SESSION_A), _log_line(SESSION_B), _log_line(SESSION_C)
    )

    assert matched == (SESSION_A,)


# ── matched_sessions: a stream that is not there, or not readable, is no match ─


def test_absent_directory_absent_or_empty_logs_yield_no_matches(capsys):
    for state in (stream_usage.ReadState.NOTHING_RECEIVED, stream_usage.ReadState.READ):
        matched, _ = _matched([SESSION_A], state=state)

        assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_logs_holding_only_non_json_lines_yield_no_matches():
    matched, _ = _matched([SESSION_A], "not json {", "also not json")

    assert matched == ()


def test_mixed_valid_and_bad_lines_match_on_the_valid_ones():
    matched, _ = _matched(
        [SESSION_A, SESSION_B], "not json {", _log_line(SESSION_A), "[1, 2]", _log_line(SESSION_C)
    )

    assert matched == (SESSION_A,)


@pytest.mark.parametrize(
    "state", [stream_usage.ReadState.UNOPENABLE, stream_usage.ReadState.UNINSPECTABLE]
)
def test_unopenable_logs_yield_no_matches(state, capsys):
    matched, _ = _matched([SESSION_A], state=state)

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_file_port_that_raises_a_permission_error_yields_no_matches(capsys):
    matched, _ = _matched([SESSION_A], error=PermissionError(13, "Permission denied"))

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_malformed_nested_stream_shapes_yield_no_matches_silently(capsys):
    # A line the decoder cannot even strip: the failure is inside the optional lookup, so it
    # is swallowed there rather than reaching the report.
    files = FakeStreamFiles((5,))

    matched = transcript_notes.matched_sessions([SESSION_A], _reader(files))

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_an_attribute_list_of_the_wrong_type_is_skipped_and_the_valid_line_still_matches(capsys):
    scope = {"logRecords": [{"attributes": 3}]}
    broken = json.dumps({"body": {"resourceLogs": [{"scopeLogs": [scope]}]}})

    matched, _ = _matched([SESSION_A], broken, _log_line(SESSION_A))

    assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def _line_with_wrong_kind_at(place: str, value, session_id: str = SESSION_A) -> str:
    """`_log_line(session_id)` with the container at `place` replaced by `value`."""
    line = json.loads(_log_line(session_id))
    entry = line["body"]["resourceLogs"][0]
    scope = entry["scopeLogs"][0]
    holders = {
        "resourceLogs": (line["body"], "resourceLogs"),
        "resource": (entry, "resource"),
        "scopeLogs": (entry, "scopeLogs"),
        "resource.attributes": (entry["resource"], "attributes"),
        "logRecords": (scope, "logRecords"),
        "record.attributes": (scope["logRecords"][0], "attributes"),
    }
    holder, key = holders[place]
    holder[key] = value
    return json.dumps(line)


WRONG_KIND_PLACES = (
    ("resourceLogs", 5),
    ("resource", []),
    ("scopeLogs", "x"),
    ("resource.attributes", {}),
    ("logRecords", 0),
    ("record.attributes", False),
)


@pytest.mark.parametrize(("place", "value"), WRONG_KIND_PLACES, ids=lambda item: repr(item))
def test_a_valid_line_on_either_side_of_a_rejected_one_still_matches(place, value, capsys):
    rejected = _line_with_wrong_kind_at(place, value)

    before, _ = _matched([SESSION_A], rejected, _log_line(SESSION_A))
    after, _ = _matched([SESSION_A], _log_line(SESSION_A), rejected)
    both, _ = _matched([SESSION_A], _log_line(SESSION_A), rejected, _log_line(SESSION_A))

    assert before == after == both == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize(("place", "value"), WRONG_KIND_PLACES, ids=lambda item: repr(item))
def test_several_asked_sessions_are_each_judged_on_their_accepted_lines(place, value, capsys):
    matched, _ = _matched(
        [SESSION_A, SESSION_B, SESSION_C],
        _log_line(SESSION_A),
        _line_with_wrong_kind_at(place, value, SESSION_B),
        _log_line(SESSION_C),
    )

    assert matched == (SESSION_A, SESSION_C)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize(("place", "value"), WRONG_KIND_PLACES, ids=lambda item: repr(item))
def test_a_stream_whose_only_apparent_match_is_in_a_rejected_line_matches_nothing(
    place, value, capsys
):
    matched, _ = _matched([SESSION_A], _line_with_wrong_kind_at(place, value))

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_wrong_shaped_lines_are_skipped_and_the_valid_later_line_still_matches():
    wrong_shapes = [
        json.dumps({"body": {"resourceLogs": "x"}}),
        json.dumps({"body": {"resourceLogs": [1, {"scopeLogs": [None, {"logRecords": "y"}]}]}}),
    ]

    matched, _ = _matched([SESSION_A], *wrong_shapes, _log_line(SESSION_A))

    assert matched == (SESSION_A,)


# ── A line whose attribute key is an array or an object is skipped whole ──────

_BAD_KEY_PLACES = ("record", "resource")
_BAD_KEYS = ([], ["k"], {}, {"a": 1})


def _bad_key_line(session_id: str, place: str, bad_key) -> str:
    """`_log_line(session_id)` with one attribute whose `key` is `bad_key`, on the record or on
    the resource."""
    line = json.loads(_log_line(session_id))
    resource_log = line["body"]["resourceLogs"][0]
    holder = (
        resource_log["scopeLogs"][0]["logRecords"][0]
        if place == "record"
        else resource_log["resource"]
    )
    holder["attributes"].append({"key": bad_key, "value": {"stringValue": "x"}})
    return json.dumps(line)


@pytest.mark.parametrize("place", _BAD_KEY_PLACES)
@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_session_on_a_valid_line_keeps_its_pointer_beside_a_bad_key_line(place, bad_key, capsys):
    bad = _bad_key_line(SESSION_B, place, bad_key)

    for lines in ((bad, _log_line(SESSION_A)), (_log_line(SESSION_A), bad)):
        matched, _ = _matched([SESSION_A], *lines)

        assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("place", _BAD_KEY_PLACES)
@pytest.mark.parametrize("bad_key", _BAD_KEYS, ids=repr)
def test_a_session_only_on_a_rejected_key_line_gets_no_pointer(place, bad_key, capsys):
    matched, _ = _matched(
        [SESSION_A, SESSION_B], _log_line(SESSION_B), _bad_key_line(SESSION_A, place, bad_key)
    )

    assert matched == (SESSION_B,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("place", _BAD_KEY_PLACES)
def test_a_stream_of_only_bad_key_lines_matches_nothing(place, capsys):
    lines = [_bad_key_line(SESSION_A, place, bad_key) for bad_key in _BAD_KEYS]

    matched, _ = _matched([SESSION_A], *lines)

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


# ── matched_sessions: a record agents cannot build a row from is no match ─────


def _log_line_carrying(session_id: str, key: str, value: dict) -> str:
    """`_log_line(session_id)` with one more record attribute, `key`, carrying the OTLP `value`."""
    line = json.loads(_log_line(session_id))
    record = line["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append({"key": key, "value": value})
    return json.dumps(line)


def test_a_record_whose_row_key_agents_reads_past_keeps_the_pointer(capsys):
    # `agents --where session.id=<B>` reads past the list `workflow.run_id` and shows a row for B,
    # so the lookup keeps B's pointer and the pointer of the session asked with it.
    matched, _ = _matched(
        [SESSION_A, SESSION_B],
        _log_line(SESSION_A),
        _log_line(SESSION_B),
        _log_line_carrying(SESSION_B, "workflow.run_id", {"stringValue": ["run"]}),
    )

    assert matched == (SESSION_A, SESSION_B)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_later_record_whose_model_agents_reads_past_keeps_the_pointer(capsys):
    # The session already matched on its first record; its later record holds a model `agents`
    # reads past, and the session keeps its pointer.
    matched, _ = _matched(
        [SESSION_A, SESSION_B],
        _log_line(SESSION_A),
        _log_line(SESSION_B),
        _log_line_carrying(SESSION_B, "model", {"stringValue": {"name": "m"}}),
    )

    assert matched == (SESSION_A, SESSION_B)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


# ── An asked session's own structured values: `agents` reads past them ───────

LIST_VALUE = {"stringValue": ["m"]}
OBJECT_VALUE = {"stringValue": {"n": "x"}}
EMPTY_LIST_VALUE = {"stringValue": []}
EMPTY_OBJECT_VALUE = {"stringValue": {}}
TEXT_MODEL = {"stringValue": "claude-a"}
STRUCTURED_VALUES = {
    "list": LIST_VALUE,
    "object": OBJECT_VALUE,
    "empty list": EMPTY_LIST_VALUE,
    "empty object": EMPTY_OBJECT_VALUE,
}


def _line_with(session_id: str, attributes: dict, *, cost: float = 0.5) -> str:
    """`_log_line(session_id)` with each of `attributes` (key -> OTLP value) added to its record."""
    line = json.loads(_log_line(session_id, cost=cost))
    record = line["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    for key, value in attributes.items():
        record["attributes"].append({"key": key, "value": value})
    return json.dumps(line)


def _model_layouts(structured: dict) -> dict[str, list[str]]:
    """The records of one asked session `A` whose `model` is `structured` on some of them."""

    def line(model, agent="worker"):
        return _line_with(SESSION_A, {"model": model, "agent.name": {"stringValue": agent}})

    return {
        "alone": [line(structured)],
        "on every record": [line(structured), line(structured, "reviewer")],
        "after text": [line(TEXT_MODEL), line(structured)],
        "before text": [line(structured), line(TEXT_MODEL)],
        "between text": [line(TEXT_MODEL), line(structured), line(TEXT_MODEL)],
    }


@pytest.mark.parametrize("shape", ["list", "object"])
@pytest.mark.parametrize("layout", list(_model_layouts(LIST_VALUE)))
def test_an_asked_sessions_structured_model_keeps_its_pointer(shape, layout, capsys):
    lines = _model_layouts(STRUCTURED_VALUES[shape])[layout]

    matched, _ = _matched([SESSION_A], *lines)

    assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("shape", sorted(STRUCTURED_VALUES))
def test_an_asked_sessions_structured_row_key_keeps_its_pointer(shape):
    value = STRUCTURED_VALUES[shape]
    lines = [
        _line_with(SESSION_A, {"workflow.run_id": value}),
        _line_with(SESSION_A, {}),
        _line_with(SESSION_A, {"workflow.run_id": {"stringValue": "run"}}),
    ]

    matched, _ = _matched([SESSION_A], *lines)

    assert matched == (SESSION_A,)


# `session.id` is a row key too, but a session whose own records hold it structured cannot be
# selected by `agents --where session.id=<id>`, so no asked session is selectable on it.
SELECTABLE_ROW_KEYS = [key for key in _stream_read._ROW_KEYS if key != "session.id"]


@pytest.mark.parametrize("key", SELECTABLE_ROW_KEYS)
@pytest.mark.parametrize("shape", sorted(STRUCTURED_VALUES))
def test_every_row_key_agents_reads_past_keeps_the_asked_sessions_pointer(key, shape):
    matched, _ = _matched([SESSION_A], _line_with(SESSION_A, {key: STRUCTURED_VALUES[shape]}))

    assert matched == (SESSION_A,)


@pytest.mark.parametrize("attributes", [{"model": LIST_VALUE}, {"workflow.run_id": OBJECT_VALUE}])
def test_a_structured_value_on_one_asked_session_keeps_a_clean_asked_sessions_pointer(attributes):
    lines = [_line_with(SESSION_A, attributes), _log_line(SESSION_B)]

    matched, _ = _matched([SESSION_A, SESSION_B], *lines)

    assert matched == (SESSION_A, SESSION_B)


def test_the_answer_keeps_the_order_first_asked():
    lines = [
        _log_line(SESSION_B),
        _line_with(SESSION_A, {"model": LIST_VALUE}),
        _line_with(SESSION_C, {"workflow.run_id": LIST_VALUE}),
    ]
    asked = [SESSION_C, SESSION_A, "absent", SESSION_B, SESSION_A, SESSION_C]

    matched, _ = _matched(asked, *lines)

    assert matched == (SESSION_C, SESSION_A, SESSION_B)
    assert _matched([SESSION_A, SESSION_B, SESSION_C], *lines)[0] == (
        SESSION_A,
        SESSION_B,
        SESSION_C,
    )


def test_a_model_agents_reads_past_in_a_session_not_asked_for_keeps_the_pointer(capsys):
    # `agents --where session.id=<A>` reads past the unasked session's list model and shows a row
    # for `A`, so `A` keeps its pointer and the lookup prints nothing.
    matched, _ = _matched(
        [SESSION_A],
        _log_line(SESSION_A),
        _log_line_carrying(SESSION_C, "model", {"stringValue": ["m"]}),
    )

    assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize(
    "model", [{"stringValue": {"name": "m"}}, {"stringValue": ["m"]}], ids=["object", "list"]
)
def test_one_unasked_structured_model_takes_no_pointer_from_any_asked_session(model, capsys):
    matched, _ = _matched(
        [SESSION_A, SESSION_B],
        _log_line(SESSION_A),
        _log_line(SESSION_B),
        _log_line_carrying(SESSION_C, "model", model),
    )

    assert matched == (SESSION_A, SESSION_B)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_lone_numeric_model_on_an_unasked_session_keeps_the_pointer():
    matched, _ = _matched(
        [SESSION_A],
        _log_line(SESSION_A),
        _log_line_carrying(SESSION_C, "model", {"intValue": 7}),
    )

    assert matched == (SESSION_A,)


def _overflowing_lines(session_id: str) -> list[str]:
    """Two records of one row whose costs cannot be added: `agents` leaves its session out."""
    return [_log_line(session_id, cost=1e308), _log_line(session_id, cost=1e308)]


def test_a_mixed_report_gives_the_pointer_to_the_foldable_session_alone(capsys):
    # `agents` leaves B out for its row and shows A: B gets no pointer and A keeps its own.
    matched, _ = _matched(
        [SESSION_A, SESSION_B], _log_line(SESSION_A), *_overflowing_lines(SESSION_B)
    )

    assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_pointer_still_appears_for_an_asked_session_in_a_file_where_an_unasked_one_cannot_fold():
    matched, _ = _matched(
        [SESSION_A],
        _log_line(SESSION_A),
        *_overflowing_lines(SESSION_C),
        _log_line_carrying(SESSION_C, "workflow.run_id", {"stringValue": ["run"]}),
    )

    assert matched == (SESSION_A,)


def test_the_lookup_reads_the_stream_through_the_public_port_and_its_scratch():
    files = FakeStreamFiles([_log_line(SESSION_A), _log_line(SESSION_B)])

    matched = transcript_notes.matched_sessions([SESSION_A, SESSION_B], _reader(files))

    assert matched == (SESSION_A, SESSION_B)
    assert files.scratch_allocations == 1


def test_no_ids_allocate_no_scratch():
    files = FakeStreamFiles([_log_line(SESSION_A)])

    assert transcript_notes.matched_sessions([], _reader(files)) == ()
    assert files.scratch_allocations == 0


def test_a_row_whose_key_holds_nan_gives_no_pointer_when_agents_cannot_fold_it(capsys):
    # JSON reads every `NaN` as one shared float, so `agents` folds these two records into one row
    # and stops on their costs, however many rows of the session lie between them.
    nan_row = json.loads(_log_line(SESSION_A, cost=1e308))
    record = nan_row["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    record["attributes"].append({"key": "workflow.run_id", "value": {"doubleValue": math.nan}})
    spread = [
        _log_line_carrying(SESSION_A, "agent.name", {"stringValue": f"agent-{n}"})
        for n in range(_stream_read._RESIDENT_ROWS * 2)
    ]

    matched, _ = _matched([SESSION_A], json.dumps(nan_row), *spread, json.dumps(nan_row))

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


class _FailingScratch:
    """A scratch context that fails where it is told to: when it is entered, or when it cleans up
    after a real directory it handed out."""

    def __init__(self, *, on_enter: Exception | None = None, on_exit: Exception | None = None):
        self._on_enter = on_enter
        self._on_exit = on_exit
        self._directory = tempfile.TemporaryDirectory()

    def __enter__(self) -> str:
        if self._on_enter is not None:
            self._directory.cleanup()
            raise self._on_enter
        return self._directory.__enter__()

    def __exit__(self, *exc) -> bool:
        self._directory.__exit__(*exc)
        if self._on_exit is not None:
            raise self._on_exit
        return False


class _FailingScratchFiles(FakeStreamFiles):
    """`FakeStreamFiles` whose scratch directory fails as the given context says."""

    def __init__(self, lines, scratch: _FailingScratch):
        super().__init__(lines)
        self._scratch = scratch

    def temporary_directory(self):
        self.scratch_allocations += 1
        return self._scratch


@pytest.mark.parametrize("where", ["allocation", "cleanup"])
def test_a_scratch_that_fails_yields_no_matches_silently(where, capsys):
    refused = OSError(f"scratch {where} refused")
    scratch = _FailingScratch(
        on_enter=refused if where == "allocation" else None,
        on_exit=refused if where == "cleanup" else None,
    )
    files = _FailingScratchFiles([_log_line(SESSION_A)], scratch)

    assert transcript_notes.matched_sessions([SESSION_A], _reader(files)) == ()
    assert files.scratch_allocations == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


# ── matched_sessions: what the lookup reads and starts ────────────────────────


def test_logs_are_read_once_for_many_sessions():
    files = FakeStreamFiles([_log_line(SESSION_A), _log_line(SESSION_B)])

    transcript_notes.matched_sessions([SESSION_A, SESSION_B, SESSION_C], _reader(files))

    assert files.read_paths == [LOGS_PATH]


def test_empty_session_list_does_no_read():
    files = FakeStreamFiles([_log_line(SESSION_A)])

    matched = transcript_notes.matched_sessions([], _reader(files))

    assert (matched, files.read_paths) == ((), [])


def test_lookup_consults_no_metrics_and_starts_no_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the lookup started a process")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    files = FakeStreamFiles([_log_line(SESSION_A)])

    matched = transcript_notes.matched_sessions([SESSION_A], _reader(files))

    assert matched == (SESSION_A,)
    assert [p.name for p in files.read_paths] == ["logs.jsonl"]


def test_lookup_accepts_any_iterable_of_ids():
    matched, _ = _matched(iter([SESSION_B, SESSION_A]), _log_line(SESSION_A), _log_line(SESSION_B))

    assert matched == (SESSION_B, SESSION_A)


# ── note_lines: the pure block ────────────────────────────────────────────────


def test_note_lines_is_one_no_cost_line_then_one_pointer_per_id_in_order():
    lines = transcript_notes.note_lines([SESSION_B, SESSION_A])

    assert lines == (NO_COST_LINE, _pointer(SESSION_B), _pointer(SESSION_A))
    assert sum("carries no cost" in line for line in lines) == 1
    assert lines[1].count(f"ka-telemetry agents --where session.id={SESSION_B}") == 1


def test_no_cost_line_names_neither_the_command_nor_a_session_id():
    no_cost = transcript_notes.note_lines([SESSION_A])[0]

    assert "ka-telemetry agents" not in no_cost
    assert SESSION_A not in no_cost


def test_note_lines_with_no_ids_is_the_no_cost_line_alone():
    assert transcript_notes.note_lines([]) == (NO_COST_LINE,)


def test_note_lines_does_no_io_and_has_no_trailing_newline(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("note_lines touched the filesystem")

    monkeypatch.setattr(Path, "open", refuse)
    monkeypatch.setattr(Path, "read_text", refuse)

    lines = transcript_notes.note_lines([SESSION_A, SESSION_B])

    assert all(not line.endswith("\n") and "\n" not in line for line in lines)
    assert isinstance(lines, tuple)


def test_append_notes_puts_the_block_directly_under_the_report_with_one_final_newline():
    joined = transcript_notes.append_notes("first\nlast\n\n", [SESSION_A])

    assert joined == "\n".join(["first", "last", NO_COST_LINE, _pointer(SESSION_A)]) + "\n"
    assert transcript_notes.append_notes("", []) == "\n" + NO_COST_LINE + "\n"


# ── The sentence both transcript reports print about what their time covers ──


def test_span_line_is_one_unindented_line():
    line = transcript_notes.SPAN_LINE

    assert isinstance(line, str)
    assert line != ""
    assert "\n" not in line and "\r" not in line
    assert line == line.strip()


def test_span_line_matches_first_last_response_pattern():
    assert re.search(r"first .*last .*response", transcript_notes.SPAN_LINE, re.IGNORECASE)


@pytest.mark.parametrize("word", ["sum", "total", "duration", "cost"])
def test_span_line_does_not_claim_a_sum_total_duration_or_cost(word):
    assert word not in transcript_notes.SPAN_LINE.lower()


def test_span_line_claims_no_time_before_the_first_response():
    lowered = transcript_notes.SPAN_LINE.lower()

    # The span runs from the first counted response to the last, in that order, and the sentence
    # words no earlier start: nothing says it covers time "before" or "prior to" the first response.
    assert lowered.index("first") < lowered.index("last") < lowered.index("response")
    for earlier_start in ("before the first", "prior to", "since the start", "including the time"):
        assert earlier_start not in lowered


def test_note_lines_and_append_notes_are_unchanged_by_the_constant():
    assert transcript_notes.note_lines([SESSION_A]) == (NO_COST_LINE, _pointer(SESSION_A))
    assert transcript_notes.SPAN_LINE not in transcript_notes.note_lines([SESSION_A, SESSION_B])
    assert transcript_notes.append_notes("report", [SESSION_A]) == (
        "report\n" + NO_COST_LINE + "\n" + _pointer(SESSION_A) + "\n"
    )


# ── A session whose rows overflow their combined cost leaves no pointer ───────


def _two_overflowing_rows(session_id: str) -> list[str]:
    """Two rows of one session, told apart by `agent.name`, whose costs cannot be added."""
    return [
        _log_line_carrying(session_id, "agent.name", {"stringValue": name}).replace(
            '"doubleValue": 0.5', '"doubleValue": 1e308'
        )
        for name in ("worker", "reviewer")
    ]


def test_two_rows_that_overflow_their_combined_cost_leave_no_pointer(capsys):
    matched, _ = _matched([SESSION_A], *_two_overflowing_rows(SESSION_A))

    assert matched == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_only_the_overflowing_session_loses_its_pointer(capsys):
    matched, _ = _matched(
        [SESSION_A, SESSION_C], *_two_overflowing_rows(SESSION_A), _log_line(SESSION_C)
    )

    assert matched == (SESSION_C,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_an_unasked_session_overflowing_across_rows_changes_nothing():
    matched, _ = _matched([SESSION_A], _log_line(SESSION_A), *_two_overflowing_rows(SESSION_B))

    assert matched == (SESSION_A,)


def test_a_stream_holding_both_forms_leaves_the_pointer_of_the_clean_session_alone(capsys):
    matched, _ = _matched(
        [SESSION_A, SESSION_C],
        *_two_overflowing_rows(SESSION_A),
        _log_line(SESSION_C),
        _log_line_carrying(SESSION_B, "model", {"stringValue": ["m"]}),
    )

    assert matched == (SESSION_C,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


# ── An unasked session's models: `agents` leaves it out or reads past them ────

NUMBER_MODELS = {
    "integer": {"intValue": 7},
    "double": {"doubleValue": 7.5},
    "boolean": {"boolValue": True},
    "numeric string": {"intValue": "7"},
}


@pytest.mark.parametrize("order", ["text first", "number first"])
@pytest.mark.parametrize("kind", sorted(NUMBER_MODELS))
def test_an_unasked_sessions_text_and_number_models_leave_the_pointer_in_place(
    kind, order, capsys
):
    models = [TEXT_MODEL, NUMBER_MODELS[kind]]
    models = models if order == "text first" else models[::-1]

    matched, _ = _matched(
        [SESSION_A],
        _log_line(SESSION_A),
        *(_line_with(SESSION_C, {"model": model}) for model in models),
    )

    assert matched == (SESSION_A,)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("position", ["before", "between", "after"])
@pytest.mark.parametrize("models", [[LIST_VALUE], [OBJECT_VALUE], [TEXT_MODEL, LIST_VALUE]])
def test_an_unasked_sessions_structured_model_leaves_the_pointer_in_place(
    models, position, capsys
):
    unasked = [_line_with(SESSION_C, {"model": model}) for model in models]
    lines = {
        "before": [*unasked, _log_line(SESSION_A), _log_line(SESSION_B)],
        "between": [_log_line(SESSION_A), *unasked, _log_line(SESSION_B)],
        "after": [_log_line(SESSION_A), _log_line(SESSION_B), *unasked],
    }[position]

    matched, _ = _matched([SESSION_B, "absent", SESSION_A, SESSION_B], *lines)

    assert matched == (SESSION_B, SESSION_A)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_own_structured_values_beside_an_unasked_mixed_session_keep_the_pointer():
    own = _line_with(SESSION_A, {"model": LIST_VALUE, "workflow.run_id": OBJECT_VALUE})

    matched, _ = _matched(
        [SESSION_A],
        own,
        _line_with(SESSION_C, {"model": TEXT_MODEL}),
        _line_with(SESSION_C, {"model": NUMBER_MODELS["integer"]}),
    )

    assert matched == (SESSION_A,)


def test_an_overflowing_asked_session_beside_clean_b_and_an_unasked_list_model_answers_b_alone():
    matched, _ = _matched(
        [SESSION_A, SESSION_B],
        *_two_overflowing_rows(SESSION_A),
        _log_line(SESSION_B),
        _line_with(SESSION_C, {"model": LIST_VALUE}),
    )

    assert matched == (SESSION_B,)


def test_a_text_and_number_model_in_one_row_of_an_unasked_session_leaves_out_its_other_rows():
    # The unasked session is left out by `agents` for its models, so a cost too large for a float
    # on another of its rows no longer stops the command, and the overflowing asked session is
    # left out; with the models in rows of their own the session stays and its cost stops `agents`.
    stopper = _line_with(SESSION_C, {"agent.name": {"stringValue": "stopper"}}).replace(
        '"doubleValue": 0.5', '"intValue": ' + str(10**400)
    )
    same_row = [
        _line_with(SESSION_C, {"model": TEXT_MODEL}),
        _line_with(SESSION_C, {"model": NUMBER_MODELS["integer"]}),
    ]
    own_rows = [
        _line_with(SESSION_C, {"model": TEXT_MODEL, "agent.name": {"stringValue": "one"}}),
        _line_with(
            SESSION_C, {"model": NUMBER_MODELS["integer"], "agent.name": {"stringValue": "two"}}
        ),
    ]
    asked = [SESSION_A, SESSION_B]
    overflowing = [*_two_overflowing_rows(SESSION_A), _log_line(SESSION_B)]

    assert _matched(asked, *overflowing, *same_row, stopper)[0] == (SESSION_B,)
    assert _matched(asked, *overflowing, *own_rows, stopper)[0] == (SESSION_A, SESSION_B)


# ── An asked session `agents` leaves out, the owner-ruled blockers and the stopped stream ────


def _too_large_cost_line(session_id: str) -> str:
    """A cost too large for a float: `agents` stops on it for every session."""
    return _line_with(session_id, {"agent.name": {"stringValue": "stopper"}}).replace(
        '"doubleValue": 0.5', '"intValue": ' + str(10**400)
    )


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(_two_overflowing_rows(SESSION_A), id="two rows"),
        pytest.param(_overflowing_lines(SESSION_A), id="one row"),
    ],
)
def test_an_asked_session_with_two_overflowing_costs_gets_no_pointer(lines, capsys):
    matched, _ = _matched([SESSION_A], *lines)

    assert matched == ()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("extra", ["nothing", "a list run id", "a structured model"])
def test_an_asked_session_with_text_and_number_models_gets_no_pointer(extra, capsys):
    listed = extra == "a list run id"
    lines = [
        _line_with(
            SESSION_A,
            {"model": TEXT_MODEL, **({"workflow.run_id": LIST_VALUE} if listed else {})},
        ),
        _line_with(SESSION_A, {"model": NUMBER_MODELS["integer"]}),
    ]
    if extra == "a structured model":
        lines.append(
            _line_with(SESSION_A, {"model": LIST_VALUE, "agent.name": {"stringValue": "other"}})
        )

    matched, _ = _matched([SESSION_A], *lines)

    assert matched == ()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "unasked",
    [
        pytest.param(_overflowing_lines(SESSION_C), id="a row whose costs overflow"),
        pytest.param(
            [_line_with(SESSION_C, {"workflow.run_id": LIST_VALUE})], id="a structured key"
        ),
    ],
)
def test_an_overflowing_session_beside_an_unasked_blocker_agents_recovers_from_gets_no_pointer(
    unasked, capsys
):
    # The owner-ruled cases: `agents` finishes and leaves `A` out, where the lookup kept it.
    matched, _ = _matched([SESSION_A], *_two_overflowing_rows(SESSION_A), *unasked)

    assert matched == ()
    assert capsys.readouterr() == ("", "")


def test_an_overflowing_session_beside_a_cost_too_large_for_a_float_keeps_its_old_answer():
    matched, _ = _matched(
        [SESSION_A], *_two_overflowing_rows(SESSION_A), _too_large_cost_line(SESSION_C)
    )

    assert matched == (SESSION_A,)


@pytest.mark.parametrize("model", ["an unasked list model", "an unasked text and number model"])
def test_a_structured_value_beside_a_stopping_cost_is_answered_as_it_was_before(model, capsys):
    # `agents` stops on the cost, so the lookup fails the call as it did, silently at the helper.
    unasked = {
        "an unasked list model": [_line_with(SESSION_B, {"model": LIST_VALUE})],
        "an unasked text and number model": [
            _line_with(SESSION_B, {"model": TEXT_MODEL}),
            _line_with(SESSION_B, {"model": NUMBER_MODELS["integer"]}),
        ],
    }[model]
    lines = [*_two_overflowing_rows(SESSION_A), _too_large_cost_line(SESSION_C), *unasked]

    matched, _ = _matched([SESSION_A], *lines)

    assert matched == ()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("beside", ["nothing", "an unasked list model"])
def test_an_asked_rows_own_one_row_failure_leaves_only_its_session_out(beside, capsys):
    extra = [_line_with(SESSION_C, {"model": LIST_VALUE})] if beside != "nothing" else []

    matched, _ = _matched(
        [SESSION_A, SESSION_B], *_overflowing_lines(SESSION_A), _log_line(SESSION_B), *extra
    )

    assert matched == (SESSION_B,)
    assert capsys.readouterr() == ("", "")


# ── The lookup invents no match ──────────────────────────────────────────────

_TOLERATED_BESIDE = {
    "an unasked list model": [_line_with(SESSION_C, {"model": LIST_VALUE})],
    "an unasked text and number model": [
        _line_with(SESSION_C, {"model": TEXT_MODEL}),
        _line_with(SESSION_C, {"model": NUMBER_MODELS["integer"]}),
    ],
    "an unasked structured key": [_line_with(SESSION_C, {"workflow.run_id": LIST_VALUE})],
    "an own list model": [_line_with(SESSION_B, {"model": LIST_VALUE})],
}


@pytest.mark.parametrize("beside", sorted(_TOLERATED_BESIDE))
def test_a_session_seen_only_on_other_records_gets_no_pointer(beside, capsys):
    only_a_result = _log_line(SESSION_A, event="tool_result")
    lines = [only_a_result, _log_line(SESSION_B, cost=0), *_TOLERATED_BESIDE[beside]]

    matched, _ = _matched([SESSION_A, SESSION_B, "absent"], *lines)

    # An accepted zero-cost request still matches, and `A`, seen on a `tool_result` only, and the
    # id that is not on the stream never do, whatever sits beside them.
    assert matched == (SESSION_B,)
    assert capsys.readouterr() == ("", "")


# The streams of sessions named on the resource only: `agents` shares one row key between them, and
# holds every request that names no session on the record as one group that it leaves out whole when
# a row of it cannot be built. The lookup leaves such a session out with the group, each answer held
# by its own stream.
def _on_resource(session_id: str, *, agent: str, cost: float = 0.5, model: dict | None = None):
    line = json.loads(_log_line(session_id, cost=cost))
    scope = line["body"]["resourceLogs"][0]["scopeLogs"][0]
    resource = line["body"]["resourceLogs"][0]["resource"]
    record = scope["logRecords"][0]
    placed = [attribute for attribute in record["attributes"] if attribute["key"] == "session.id"]
    record["attributes"] = [a for a in record["attributes"] if a["key"] != "session.id"]
    record["attributes"].append({"key": "agent.name", "value": {"stringValue": agent}})
    record["attributes"].append({"key": "model", "value": model or TEXT_MODEL})
    resource["attributes"].extend(placed)
    return json.dumps(line)


_RESOURCE_ONLY = {
    "an unasked model collision": (
        [
            _on_resource(SESSION_A, agent="lead"),
            _on_resource(SESSION_B, agent="worker"),
            _on_resource(SESSION_C, agent="worker", model=NUMBER_MODELS["integer"]),
        ],
        (),
        [SESSION_A],
    ),
    "a shared row that overflows": (
        [
            _on_resource(SESSION_A, agent="worker", cost=1e308),
            _on_resource(SESSION_B, agent="worker", cost=1e308),
            _on_resource(SESSION_C, agent="other"),
        ],
        (),
        [SESSION_A, SESSION_B],
    ),
    "a late row of another session in a group agents leaves out": (
        [
            _on_resource(SESSION_A, agent="worker", cost=1e308),
            _on_resource(SESSION_A, agent="reviewer", cost=1e308),
            _on_resource(SESSION_B, agent="worker"),
            _on_resource(SESSION_C, agent="late", cost=1e308),
            _on_resource(SESSION_C, agent="late", cost=1e308),
        ],
        (),
        [SESSION_A, SESSION_B],
    ),
}


@pytest.mark.parametrize("name", sorted(_RESOURCE_ONLY))
def test_a_session_whose_id_is_only_on_the_resource_is_judged_with_the_shared_group(name, capsys):
    lines, expected, asked = _RESOURCE_ONLY[name]

    matched, _ = _matched(asked, *lines)

    assert matched == expected
    assert capsys.readouterr() == ("", "")


# ── A session named only on the resource is judged as `agents` judges the shared group ──────────

_R = SESSION_B


def _resource_stream(kind: str, *, reverse: bool = False) -> list[str]:
    """`A` on its record, then two requests of one agent naming `R` only on the resource: costing
    `1e308` each (stream one) or holding the model text and the number 7 (stream two)."""
    if kind == "one":
        pair = [_on_resource(_R, agent="worker", cost=1e308) for _ in range(2)]
    else:
        pair = [
            _on_resource(_R, agent="worker", model=TEXT_MODEL),
            _on_resource(_R, agent="worker", model=NUMBER_MODELS["integer"]),
        ]
    return [_log_line(SESSION_A, cost=0.25), *(pair[::-1] if reverse else pair)]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["one", "two"])
def test_a_resource_only_session_agents_leaves_out_takes_no_pointer_from_a(kind, reverse, capsys):
    lines = _resource_stream(kind, reverse=reverse)

    for asked, expected in (
        ([SESSION_A], (SESSION_A,)),
        ([SESSION_A, _R], (SESSION_A,)),
        ([_R, SESSION_A], (SESSION_A,)),
        ([_R], ()),
    ):
        matched, _ = _matched(asked, *lines)
        assert matched == expected, asked
        assert capsys.readouterr() == ("", "")


def test_a_clean_resource_only_session_keeps_its_pointer_beside_a(capsys):
    lines = [_log_line(SESSION_A, cost=0.25), _on_resource(_R, agent="worker")]

    for asked, expected in (
        ([SESSION_A, _R], (SESSION_A, _R)),
        ([_R, SESSION_A], (_R, SESSION_A)),
        ([_R], (_R,)),
        ([SESSION_A], (SESSION_A,)),
    ):
        matched, _ = _matched(asked, *lines)
        assert matched == expected, asked
        assert capsys.readouterr() == ("", "")


def test_a_repeated_asked_id_appears_once_in_first_asked_order(capsys):
    matched, _ = _matched([_R, SESSION_A, _R], *_resource_stream("two"))

    assert matched == (SESSION_A,)
    matched, _ = _matched(
        [SESSION_C, _R, SESSION_C, "nobody", _R],
        _on_resource(_R, agent="worker"),
        _on_resource(SESSION_C, agent="other"),
    )
    assert matched == (SESSION_C, _R)
    assert capsys.readouterr() == ("", "")


def test_a_cleanup_that_fails_on_stream_two_discards_the_surviving_a(capsys):
    class _FailsToClean(FakeStreamFiles):
        def temporary_directory(self):
            self.scratch_allocations += 1
            directory = tempfile.TemporaryDirectory()

            class _Context:
                def __enter__(self_inner):
                    return directory.name

                def __exit__(self_inner, *exc):
                    directory.cleanup()
                    raise OSError("cleanup refused")

            return _Context()

    files = _FailsToClean(_resource_stream("two"))

    assert transcript_notes.matched_sessions([SESSION_A], _reader(files)) == ()
    assert capsys.readouterr() == ("", "")


def test_no_asked_ids_touches_no_stream_and_no_scratch():
    files = FakeStreamFiles(_resource_stream("two"))

    assert transcript_notes.matched_sessions([], _reader(files)) == ()
    assert (files.read_paths, files.scratch_allocations) == ([], 0)


def test_the_lookup_reads_one_stream_once_and_starts_no_process(monkeypatch, capsys):
    def spawned(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", spawned)
    files = FakeStreamFiles(_resource_stream("two"))

    assert transcript_notes.matched_sessions([SESSION_A, _R], _reader(files)) == (SESSION_A,)
    assert files.read_paths == [LOGS_PATH]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["not json", "{", "[]"],
    ],
)
def test_empty_or_malformed_only_streams_answer_empty(lines, capsys):
    matched, _ = _matched([SESSION_A], *lines)

    assert matched == ()
    assert capsys.readouterr() == ("", "")


def test_valid_a_beside_malformed_lines_still_matches_and_a_missing_stream_answers_empty(capsys):
    matched, _ = _matched([SESSION_A], "not json", _log_line(SESSION_A), "{")
    assert matched == (SESSION_A,)
    missing, _ = _matched([SESSION_A], state=stream_usage.ReadState.NOTHING_RECEIVED)
    assert missing == ()
    assert capsys.readouterr() == ("", "")


def test_records_that_are_not_requests_never_contribute_or_reject(capsys):
    not_requests = _on_resource(_R, agent="worker", cost=1e308).replace(
        '"api_request"', '"tool_result"'
    )
    lines = [_log_line(SESSION_A), not_requests, not_requests]

    matched, _ = _matched([SESSION_A, _R], *lines)

    assert matched == (SESSION_A,)
    assert capsys.readouterr() == ("", "")


# ── read_pointer_report: the matches together with the state of the stream attempt ───────────


@dataclass(frozen=True)
class _FoldedWithReason:
    """A fold outcome as the real port answers it: state, fold and the system's reason."""

    state: stream_usage.ReadState
    fold: object = None
    reason: str | None = None


class _ReasonedFiles(FakeStreamFiles):
    """`FakeStreamFiles` whose fold outcome carries a state, the reason the system gave, and the
    lines it fed to the fold before the read failed. It counts the calls made to it."""

    def __init__(self, *, state, reason=None, fed_before_failing=(), lines=()):
        super().__init__(lines)
        self._state = state
        self._reason = reason
        self._fed_before_failing = tuple(fed_before_failing)
        self.fold_calls = 0
        self.read_outcome_calls = 0

    def read_outcome(self, path: Path) -> stream_usage.ReadOutcome:
        self.read_outcome_calls += 1
        return super().read_outcome(path)

    def fold_outcome(self, path: Path, new_fold) -> _FoldedWithReason:
        self.fold_calls += 1
        self.read_paths.append(path)
        fold = new_fold()
        for line in self._fed_before_failing:
            fold.add_line(line)
        if self._state is stream_usage.ReadState.READ:
            return _FoldedWithReason(state=self._state, fold=fold)
        return _FoldedWithReason(state=self._state, reason=self._reason)


class _BrokenMatchFiles(FakeStreamFiles):
    """A port whose read succeeds and whose fold then fails when it is asked for its matches."""

    class _Broken:
        def add_line(self, line):
            return None

        def matches(self):
            raise RuntimeError("matching failed after the read")

        def close(self):
            return None

    def fold_outcome(self, path: Path, new_fold) -> _Folded:
        self.read_paths.append(path)
        return _Folded(state=stream_usage.ReadState.READ, fold=self._Broken())


def test_pointer_reading_reports_read_when_the_stream_is_read():
    files = FakeStreamFiles([_log_line(SESSION_B), _log_line(SESSION_A)])

    asked = [SESSION_A, SESSION_B, SESSION_C]

    reading = transcript_notes.read_pointer_report(asked, _reader(files))

    assert reading.stream_read == transcript_notes.StreamRead(state=stream_usage.ReadState.READ)
    assert reading.matched_sessions == (SESSION_A, SESSION_B)


def test_pointer_reading_reports_nothing_received_for_an_absent_stream():
    files = _ReasonedFiles(state=stream_usage.ReadState.NOTHING_RECEIVED)

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read == transcript_notes.StreamRead(
        state=stream_usage.ReadState.NOTHING_RECEIVED
    )
    assert reading.matched_sessions == ()


def test_pointer_reading_keeps_the_os_reason_for_an_unopenable_stream(tmp_path):
    (tmp_path / stream_usage.LOGS_FILE).mkdir()
    reader = stream_usage.build_reader(tmp_path)

    reading = transcript_notes.read_pointer_report([SESSION_A], reader)

    assert reading.matched_sessions == ()
    assert reading.stream_read == transcript_notes.StreamRead(
        state=stream_usage.ReadState.UNOPENABLE, reason="Is a directory"
    )


def test_pointer_reading_reports_uninspectable_with_its_reason():
    files = _ReasonedFiles(state=stream_usage.ReadState.UNINSPECTABLE, reason="Input/output error")

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read == transcript_notes.StreamRead(
        state=stream_usage.ReadState.UNINSPECTABLE, reason="Input/output error"
    )


def test_one_actual_fold_and_no_second_read_stat_or_process(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the lookup started a process")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    files = _ReasonedFiles(state=stream_usage.ReadState.UNOPENABLE, reason="Permission denied")

    transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert files.fold_calls == 1
    assert files.read_outcome_calls == 0
    assert files.read_paths == [LOGS_PATH]


def test_a_legacy_fake_outcome_without_a_reason_is_not_a_failed_lookup():
    files = FakeStreamFiles([_log_line(SESSION_A)])

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read is not None
    assert reading.stream_read.reason is None
    assert reading.stream_read.state is stream_usage.ReadState.READ
    assert reading.matched_sessions == (SESSION_A,)


def test_a_late_match_failure_keeps_the_read_state_and_no_partial_matches(capsys):
    files = _BrokenMatchFiles()

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read == transcript_notes.StreamRead(state=stream_usage.ReadState.READ)
    assert reading.matched_sessions == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_a_cleanup_failure_after_a_successful_read_keeps_the_read_state():
    scratch = _FailingScratch(on_exit=OSError("scratch cleanup refused"))
    files = _FailingScratchFiles([_log_line(SESSION_A)], scratch)

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read == transcript_notes.StreamRead(state=stream_usage.ReadState.READ)
    assert reading.stream_read.reason is None
    assert reading.matched_sessions == ()


def test_a_scratch_failure_before_any_file_attempt_leaves_stream_read_absent():
    scratch = _FailingScratch(on_enter=OSError("scratch allocation refused"))
    files = _FailingScratchFiles([_log_line(SESSION_A)], scratch)

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.stream_read is None
    assert reading.matched_sessions == ()
    assert files.read_paths == []


def test_a_late_file_read_failure_keeps_the_failed_outcome_and_no_matches():
    files = _ReasonedFiles(
        state=stream_usage.ReadState.UNINSPECTABLE,
        reason="Input/output error",
        fed_before_failing=[_log_line(SESSION_A)],
    )

    reading = transcript_notes.read_pointer_report([SESSION_A], _reader(files))

    assert reading.matched_sessions == ()
    assert reading.stream_read == transcript_notes.StreamRead(
        state=stream_usage.ReadState.UNINSPECTABLE, reason="Input/output error"
    )


def test_empty_ids_touch_neither_stream_nor_scratch():
    files = _ReasonedFiles(state=stream_usage.ReadState.READ)

    reading = transcript_notes.read_pointer_report([], _reader(files))

    assert reading == transcript_notes.PointerReading(matched_sessions=(), stream_read=None)
    assert (files.fold_calls, files.scratch_allocations, files.read_paths) == (0, 0, [])


def test_matched_sessions_still_returns_the_same_tuple_as_before():
    lines = [_log_line(SESSION_B), _log_line(SESSION_A)]
    asked = [SESSION_C, SESSION_A, SESSION_B, SESSION_A]

    answer = transcript_notes.matched_sessions(asked, _reader(FakeStreamFiles(lines)))

    assert answer == (SESSION_A, SESSION_B)
    assert isinstance(answer, tuple)
    reading = transcript_notes.read_pointer_report(asked, _reader(FakeStreamFiles(lines)))
    assert answer == reading.matched_sessions
    assert transcript_notes.matched_sessions([], _reader(FakeStreamFiles(lines))) == ()
    broken = transcript_notes.matched_sessions([SESSION_A], _reader(_BrokenMatchFiles()))
    assert broken == ()


def test_note_lines_and_append_notes_bytes_are_unchanged():
    import inspect

    assert transcript_notes.note_lines([SESSION_A, SESSION_B]) == (
        NO_COST_LINE,
        _pointer(SESSION_A),
        _pointer(SESSION_B),
    )
    assert transcript_notes.append_notes("body\n\n", [SESSION_A]) == (
        f"body\n{NO_COST_LINE}\n{_pointer(SESSION_A)}\n"
    )
    assert list(inspect.signature(transcript_notes.note_lines).parameters) == ["matched"]
    append_parameters = inspect.signature(transcript_notes.append_notes).parameters
    assert list(append_parameters) == ["report", "matched"]
