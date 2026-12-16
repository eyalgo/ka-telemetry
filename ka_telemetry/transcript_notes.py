"""ka_telemetry.transcript_notes — the lines the transcript reports end with about cost.

WHY THIS EXISTS
    `runs` and `steps` read tokens off transcripts, and a transcript carries no cost. Each report
    says so in one line, and where the telemetry stream holds agent rows for a session the report
    shows, points at the command that shows that session's cost. Two reports need the same lookup
    and the same words, so they live here once rather than in each report.

    A session is **matched** when `ka-telemetry agents --where session.id=<id>` would show at
    least one row for it. The stream reader answers that, through
    `stream_usage.agent_session_matches`: one read of `logs.jsonl` a line at a time, with the rows
    of every asked session built as `agents` builds them. This module duplicates none of it and
    names nothing private of it.

The lookup is best-effort, and says so: the stream only decides whether a pointer line prints.
Malformed JSON lines are skipped, so valid matching rows can still supply pointers. An absent,
empty or unreadable stream, and any failure while reading, deciding or cleaning up, all come to
the same answer, no match for any session asked, with nothing written to stderr. What `agents`
reads past (a list or an object as a model or a row key) takes no asked session's pointer away.
A session `agents` leaves out gets no pointer, and every other session asked keeps its own,
again with nothing written. Where `agents` stops on a single value too large for a float, the
answer is the one the lookup gave before lists and objects were read past: the asked sessions
kept, or no match for any session asked. On a stream holding such a value where `agents`
finishes, the answer can still leave out a session `agents` shows. Every tolerance here belongs
to this optional seam alone; the transcript readers never share it.

Imports: the standard library and `ka_telemetry.stream_usage`. Neither transcript reader is
imported here, so both may import this.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ka_telemetry import stream_usage

__version__ = stream_usage.__version__

NO_COST_LINE = (
    "This report carries no cost, because ka-telemetry never computes a cost from tokens."
)
POINTER_LINE = (
    "Run `ka-telemetry agents --where session.id={session_id}` to see Claude Code's cost "
    "estimate for session {session_id}."
)
SPAN_LINE = (
    "Span: wall-clock time from the first to the last model response counted for the run or step, "
    "not from when it started; one response reads 0s, and n/a means no counted response carried "
    "a readable time."
)


# The words of the coverage statement both transcript reports end with. They are
# `change_text.md`'s, verbatim; the figures lines differ between the reports and live with them.
NOTHING_THERE_REASON = "nothing was there when ka-telemetry went to read it"
CONTENT_UNUSABLE_REASON = "ka-telemetry could not use its content"
RUN_AGAIN = "Run this command again once it can be read."
NOT_READ_FAILED = "Not read: {file} — ka-telemetry could not read it: {reason}. " + RUN_AGAIN
NOT_READ_NOTHING_THERE = "Not read: {file} — " + NOTHING_THERE_REASON + "."
NOT_READ_UNUSABLE = "Not read: {file} — " + CONTENT_UNUSABLE_REASON + "."
COMPLETE_READ_LINE = "Everything the figures above come from was read, with no line unreadable."
PARTIAL_READ_LINE = "The figures above leave out what this report could not read."
STREAM_PURPOSE = (
    "To point at the per-agent report for each session that sent telemetry, ka-telemetry"
)
# The stream is always spelled with its `~`, whatever `HOME` holds: no option changes this path.
STREAM_NAME = "~/.ka-telemetry/logs.jsonl"
STREAM_READ_LINE = f"{STREAM_PURPOSE} read {STREAM_NAME}."
STREAM_NOTHING_THERE_LINE = f"{STREAM_PURPOSE} looked for {STREAM_NAME}, and nothing was there."
STREAM_COULD_NOT_LINE = (
    f"{STREAM_PURPOSE} tried to read {STREAM_NAME} and could not: {{reason}}. " + RUN_AGAIN
)


@dataclass(frozen=True)
class StreamRead:
    """What the one attempt to read the stream file came to: its state, and the reason the system
    gave when the read failed. `reason` is `None` for a read, and for a port that offers none."""

    state: stream_usage.ReadState
    reason: str | None = None


@dataclass(frozen=True)
class PointerReading:
    """The lookup's whole answer: the asked sessions that match, and `stream_read`, which is
    `None` when no attempt to read the stream file was made (no ids, or scratch storage failed
    first) and otherwise what that attempt came to."""

    matched_sessions: tuple[str, ...] = ()
    stream_read: StreamRead | None = None


def not_read_line(file: str, reason: str) -> str:
    """The statement's line for one file a report did not read: `reason` is the operating
    system's own words unless it is one of the two this module writes, which stand alone."""
    if reason == NOTHING_THERE_REASON:
        return NOT_READ_NOTHING_THERE.format(file=file)
    if reason == CONTENT_UNUSABLE_REASON:
        return NOT_READ_UNUSABLE.format(file=file)
    return NOT_READ_FAILED.format(file=file, reason=reason)


def read_verdict_line(everything_was_read: bool) -> str:
    """The statement's line saying the figures are whole, or that they leave something out."""
    return COMPLETE_READ_LINE if everything_was_read else PARTIAL_READ_LINE


def stream_line(stream_read: StreamRead) -> str:
    """The statement's line naming the stream a report read for its pointers, with the state the
    one attempt came to. The state never enters the figures or the verdict."""
    if stream_read.state is stream_usage.ReadState.READ:
        return STREAM_READ_LINE
    if stream_read.state is stream_usage.ReadState.NOTHING_RECEIVED:
        return STREAM_NOTHING_THERE_LINE
    return STREAM_COULD_NOT_LINE.format(reason=stream_read.reason or "")


class _FoldObserver:
    """The reader's file port with its line-by-line read observed: every call is delegated to the
    port it wraps, and the outcome's state and reason are kept. It keeps neither the lines nor the
    fold, so the lookup's bounded memory gains one state and one reason."""

    def __init__(self, files: Any) -> None:
        self._files = files
        self.observed: StreamRead | None = None

    def fold_outcome(self, path: Path, new_fold: Any) -> Any:
        outcome = self._files.fold_outcome(path, new_fold)
        self.observed = StreamRead(state=outcome.state, reason=getattr(outcome, "reason", None))
        return outcome

    def __getattr__(self, name: str) -> Any:
        return getattr(self._files, name)


def read_pointer_report(session_ids: Iterable[str], reader: stream_usage.Reader) -> PointerReading:
    """`matched_sessions`' answer together with the state of the stream read it came from.

    Best-effort by the same contract as `matched_sessions`: anything that goes wrong reading,
    deciding or cleaning up answers "no match" for the whole call and prints nothing. The state
    is the one the actual read attempt came to, so a read that succeeded stays a read when matching
    or scratch cleanup fails after it, and a scratch failure before any attempt leaves
    `stream_read` as `None`. Nothing is read, stat-ed or started to recover a reason."""
    asked = tuple(dict.fromkeys(session_ids))
    if not asked:
        return PointerReading()
    observer = _FoldObserver(reader.files)
    try:
        matches = stream_usage.agent_session_matches(
            asked, stream_usage.Reader(files=observer, directory=reader.directory)
        )
    except Exception:
        matches = ()
    return PointerReading(matched_sessions=matches, stream_read=observer.observed)


def matched_sessions(session_ids: Iterable[str], reader: stream_usage.Reader) -> tuple[str, ...]:
    """The distinct ids among `session_ids`, in first-occurrence order, that `reader`'s stream
    holds at least one agent row for — the same `session.id` filter `agents --where` applies,
    with no label prefix.

    Best-effort by contract: `logs.jsonl` is read once, a line at a time, so what it holds in
    memory is bounded by the ids asked and by a fixed working set across resident rows, scratch
    rows and collision candidates. With the asked ids fixed, file length and the number of rows,
    models or colliding keys do not grow that working set. Individual line, key and row sizes
    are not capped. No metrics are read and no process is started. Malformed JSON lines are skipped;
    valid matching rows can still supply pointers. Anything that goes wrong reading, deciding or
    cleaning up — an exception included — answers "no match" for the whole call and prints
    nothing. A list or an object as a model or a row key takes no asked session's place. A
    session `agents` leaves out is left out of the answer by itself, and the other asked
    sessions keep their place; that prints nothing either. Where `agents` stops on a single value
    too large for a float the answer is the one the lookup gave before lists and objects were
    read past: the asked sessions kept, or "no match" for the whole call. On a stream holding
    such a value where `agents` finishes, the answer can still leave out a session `agents`
    shows. Nothing is read when no id is asked about.
    """
    return read_pointer_report(session_ids, reader).matched_sessions


def note_lines(matched: Iterable[str]) -> tuple[str, ...]:
    """The note block: the no-cost line, then one pointer line for each id in `matched`, in the
    order given. Pure — no I/O — and no line carries a trailing newline."""
    return (NO_COST_LINE, *(POINTER_LINE.format(session_id=sid) for sid in matched))


def append_notes(report: str, matched: Iterable[str]) -> str:
    """`report` with the note block directly under it — no blank line between — ending in one
    newline. Pure: the one place both text reports join their body to the block."""
    return report.rstrip("\n") + "\n" + "\n".join(note_lines(matched)) + "\n"
