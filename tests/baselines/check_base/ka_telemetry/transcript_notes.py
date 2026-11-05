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
empty or unreadable stream, a row `agents` cannot build, an unasked session whose `model` values
`agents` could not build, and any failure while reading, deciding or cleaning up all come to the
same answer, no match for any session asked, with nothing written to stderr. A session whose
rows each build but whose finished row costs cannot be added together is left out alone: it gets
no pointer and the other sessions asked keep theirs, again with nothing written. It keeps its
pointer when `agents` would stop on the stream whatever its costs. That tolerance belongs to this
optional seam alone; the transcript readers never share it.

Imports: the standard library and `ka_telemetry.stream_usage`. Neither transcript reader is
imported here, so both may import this.
"""

from __future__ import annotations

from collections.abc import Iterable

from ka_telemetry import stream_usage

__version__ = "0.2.0"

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


def matched_sessions(session_ids: Iterable[str], reader: stream_usage.Reader) -> tuple[str, ...]:
    """The distinct ids among `session_ids`, in first-occurrence order, that `reader`'s stream
    holds at least one agent row for — the same `session.id` filter `agents --where` applies,
    with no label prefix.

    Best-effort by contract: `logs.jsonl` is read once, a line at a time, so what it holds in
    memory is bounded by the ids asked and by a fixed working set across resident rows, scratch
    rows and collision candidates. With the asked ids fixed, file length and the number of rows,
    models or colliding keys do not grow that working set. Individual line, key and row sizes
    are not capped. No metrics are read and no process is started. Malformed JSON lines are skipped;
    valid matching rows can still supply pointers. A row `agents` cannot build for any asked
    session, an unasked session's `model` values that `agents` could not build, and anything
    else that goes wrong reading, deciding or cleaning up — an exception included — answer "no
    match" for the whole call and print nothing. A session whose rows each build but whose
    finished row costs cannot be added together is omitted from the answer by itself, and the
    other asked sessions keep their place; that prints nothing either. It is kept when `agents`
    would stop on the stream whatever its costs. Nothing is read when no id is asked about.
    """
    asked = tuple(dict.fromkeys(session_ids))
    if not asked:
        return ()
    try:
        return stream_usage.agent_session_matches(asked, reader)
    except Exception:
        return ()


def note_lines(matched: Iterable[str]) -> tuple[str, ...]:
    """The note block: the no-cost line, then one pointer line for each id in `matched`, in the
    order given. Pure — no I/O — and no line carries a trailing newline."""
    return (NO_COST_LINE, *(POINTER_LINE.format(session_id=sid) for sid in matched))


def append_notes(report: str, matched: Iterable[str]) -> str:
    """`report` with the note block directly under it — no blank line between — ending in one
    newline. Pure: the one place both text reports join their body to the block."""
    return report.rstrip("\n") + "\n" + "\n".join(note_lines(matched)) + "\n"
