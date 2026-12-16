"""cli — the one `ka-telemetry` command: `runs`, `steps`, `context`, `receive`, `agents`, `check`,
`turn-on`.

`runs`, `steps`, `receive`, `agents`, `check` and `turn-on` hand their arguments to the module's
own `main`, so each keeps its own parser and nothing is parsed twice. `context` is the one command
with no `main` of its own: it wires the filesystem port here, calls `context_gauge.read_context`
with the explicitly selected transcript format, and prints the size, what could not be
read and the coverage the reading observed. No counting, grouping, parsing or storing is done in
this module.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ka_telemetry import (
    context_gauge,
    flow_usage,
    receiver,
    run_usage,
    stream_usage,
    transcript_notes,
    turn_on,
)

_NETWORK_PROMISE = (
    "This tool sends no telemetry and makes no network call except the ones the job you "
    "asked for requires."
)


def _top_parser() -> run_usage.CommandParser:
    """The parser for `ka-telemetry` itself. It lists the commands and rejects what is not one;
    a command's own arguments belong to the command's parser, built where the command is run."""
    parser = run_usage.CommandParser(
        prog="ka-telemetry",
        next_step="Run `ka-telemetry --help` to see the commands and what each one accepts.",
        description=(
            "Reads the transcripts Claude Code keeps on this machine and reports the tokens "
            "they record: per background run, per workflow step, and the current context size "
            "of one transcript. Those three reports show no cost, because ka-telemetry counts "
            "tokens and does not price them. It also receives the telemetry Claude Code can "
            "send as OpenTelemetry over HTTP in JSON, writes it to files on this machine, and "
            "reads those files for a per-agent report of tokens, cost and duration, and for a "
            "totals check that holds each session's request costs against Claude Code's cost "
            "metric. Every cost in those two comes from what Claude Code reported; "
            "ka-telemetry never computes a cost from tokens."
        ),
        epilog=_NETWORK_PROMISE,
    )
    commands = parser.add_subparsers(
        title="commands",
        dest="command",
        required=True,
        metavar="{runs,steps,context,receive,agents,check,turn-on}",
        parser_class=argparse.ArgumentParser,
    )
    commands.add_parser(
        "runs",
        add_help=False,
        help="tokens used by each background run, and by each run you name by session id",
    )
    commands.add_parser(
        "steps", add_help=False, help="tokens used by each step of a workflow run"
    )
    commands.add_parser(
        "context", add_help=False, help="the current context size of one transcript"
    )
    commands.add_parser(
        "receive",
        add_help=False,
        help="receive the telemetry Claude Code sends and write it to files on this machine",
    )
    commands.add_parser(
        "agents",
        add_help=False,
        help="tokens, cost and duration per agent, read from the received telemetry",
    )
    commands.add_parser(
        "check",
        add_help=False,
        help="each session's request costs checked against Claude Code's cost metric",
    )
    commands.add_parser(
        "turn-on",
        add_help=False,
        help="write the keys that make Claude Code send its telemetry to the receiver on this "
        "machine into a Claude Code settings file, remove them, or print them for one run",
    )
    return parser


def _context_parser() -> run_usage.CommandParser:
    parser = run_usage.CommandParser(
        prog="ka-telemetry context",
        next_step="Run `ka-telemetry context --help` to see what it accepts.",
        description=(
            "Reports a measurement from one transcript. For Claude Code, the context "
            "size is the input, cache-read and cache-write tokens of the latest "
            "response with usage, added together when at least one of those counts is "
            "usable. Output tokens are not part of it. For Codex, the latest measured "
            "request input is the input count of the latest accepted usage record, "
            "with nothing added. A recorded zero is a measurement. If the measurement "
            "is unavailable, the report explains why. The report also states whether "
            "the transcript was read, how many records were read and how many lines "
            "were unreadable."
        ),
    )
    parser.add_argument(
        "transcript",
        metavar="TRANSCRIPT",
        help="Read the transcript at this path.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print the result as JSON instead of text."
    )
    parser.add_argument(
        "--format", choices=[item.value for item in context_gauge.ContextFormat],
        default="claude",
        help=(
            "Select claude for Claude Code or codex for Codex. Omitting this option "
            "selects claude. The format is not detected from the path or contents."
        ),
    )
    return parser


def build_files() -> run_usage.Files:
    """The filesystem port the context command reads through."""
    return run_usage.Files()


def context_size_reader(path: Path, files: run_usage.Files) -> int | None:
    """Legacy scalar adapter; the format-aware command delegates directly to the gauge."""
    return context_gauge.current_context(path, files)


_CONTEXT_KNOWN = {
    ("claude", 0): (
        "Context size: {size} tokens"
    ),
    ("claude", 1): (
        "Context size: {size} tokens — 1 unreadable line skipped in this transcript"
    ),
    ("claude", 2): (
        "Context size: {size} tokens — {line_count} unreadable lines skipped in this "
        "transcript"
    ),
    ("codex", 0): (
        "Latest measured request input: {size} tokens"
    ),
    ("codex", 1): (
        "Latest measured request input: {size} tokens — 1 unreadable line skipped in "
        "this transcript"
    ),
    ("codex", 2): (
        "Latest measured request input: {size} tokens — {line_count} unreadable lines "
        "skipped in this transcript"
    ),
}

_CONTEXT_UNAVAILABLE = {
    ("claude", "file_missing"): (
        "Context size: unavailable — nothing was there when ka-telemetry went to read "
        "{path}. Run this command again with the path to a transcript file."
    ),
    ("claude", "file_unreadable"): (
        "Context size: unavailable — ka-telemetry could not read {path}. Check that "
        "this path names a readable transcript file, then run this command again."
    ),
    ("claude", "no_usage"): (
        "Context size: unavailable — no Claude Code usage was read from {path}. Check "
        "that you selected the transcript's format and supplied the intended path, "
        "then run this command again."
    ),
    ("claude", "latest_usage_missing_input"): (
        "Context size: unavailable — the latest Claude Code response with usage in "
        "{path} has no usable input, cache-read or cache-write count. Read a "
        "transcript whose latest response with usage includes at least one of those "
        "counts; an earlier response's count is not used."
    ),
    ("codex", "file_missing"): (
        "Latest measured request input: unavailable — nothing was there when "
        "ka-telemetry went to read {path}. Run this command again with the path to a "
        "transcript file."
    ),
    ("codex", "file_unreadable"): (
        "Latest measured request input: unavailable — ka-telemetry could not read "
        "{path}. Check that this path names a readable transcript file, then run this "
        "command again."
    ),
    ("codex", "no_usage"): (
        "Latest measured request input: unavailable — no Codex usage was read from "
        "{path}. Check that you selected the transcript's format and supplied the "
        "intended path, then run this command again."
    ),
    ("codex", "latest_usage_missing_input"): (
        "Latest measured request input: unavailable — the latest accepted Codex usage "
        "record in {path} has no usable input count. Read a transcript whose latest "
        "accepted usage record includes input; an earlier record's input is not used."
    ),
}


_CONTEXT_FIGURES = (
    "Transcripts read: {files_read}. Records read: {records_read}. Unreadable lines: "
    "{unreadable_lines}."
)
_CONTEXT_FILE_READ = "ka-telemetry read {file} to its end, so no file was left unread."
_CONTEXT_NOT_READ_FAILED = (
    "Not read: {file} — ka-telemetry could not read it: {reason}. Check that this "
    "path names a readable transcript file, then run this command again."
)
_CONTEXT_NOT_READ_NOTHING_THERE = (
    "Not read: {file} — nothing was there when ka-telemetry went to read it. Run this "
    "command again with the path to a transcript file."
)


def _context_first_line(reading: context_gauge.ContextReading, transcript: str) -> str:
    selected = reading.transcript_format.value
    if reading.context_size is None:
        return _CONTEXT_UNAVAILABLE[(selected, reading.unavailable_reason.value)].format(
            path=transcript
        )
    count = min(reading.unreadable_lines, 2)
    return _CONTEXT_KNOWN[(selected, count)].format(
        size=reading.context_size, line_count=reading.unreadable_lines
    )


def _context_statement(reading: context_gauge.ContextReading, transcript: str) -> list[str]:
    """The three lines that follow the first: the figures, the file read or not read, and whether
    everything was read. The file is named by `transcript`, the argument as typed."""
    coverage = reading.file_coverage
    lines = [
        _CONTEXT_FIGURES.format(
            files_read=coverage.files_read,
            records_read=coverage.records_read,
            unreadable_lines=reading.unreadable_lines,
        )
    ]
    for unread in coverage.files_not_read:
        if unread.reason == transcript_notes.NOTHING_THERE_REASON:
            lines.append(_CONTEXT_NOT_READ_NOTHING_THERE.format(file=transcript))
        else:
            lines.append(_CONTEXT_NOT_READ_FAILED.format(file=transcript, reason=unread.reason))
    if not coverage.files_not_read:
        lines.append(_CONTEXT_FILE_READ.format(file=transcript))
    everything_was_read = coverage.files_read == 1 and reading.unreadable_lines == 0
    lines.append(transcript_notes.read_verdict_line(everything_was_read))
    return lines


def _context_text(reading: context_gauge.ContextReading, transcript: str) -> str:
    lines = [_context_first_line(reading, transcript), *_context_statement(reading, transcript)]
    return "\n".join(lines)


def _context_coverage(reading: context_gauge.ContextReading, transcript: str) -> dict:
    coverage = reading.file_coverage
    return {
        "files_read": coverage.files_read,
        "records_read": coverage.records_read,
        "files_not_read": [
            {"file": transcript, "reason": unread.reason} for unread in coverage.files_not_read
        ],
        "unreadable_lines": reading.unreadable_lines,
    }


def _context(argv: list[str]) -> int:
    args = _context_parser().parse_args(argv)
    reading = context_gauge.read_context(
        Path(args.transcript), build_files(), transcript_format=args.format
    )

    if args.json:
        payload = {
            "transcript": args.transcript,
            "context_size": reading.context_size,
            "unreadable_lines": reading.unreadable_lines,
        }
        if reading.unreadable_transcripts:
            payload["unreadable_transcripts"] = reading.unreadable_transcripts
        if reading.transcript_format is context_gauge.ContextFormat.CODEX:
            payload["transcript_format"] = "codex"
            payload["measurement"] = "latest_request_input"
        if reading.unavailable_reason is not None:
            payload["unavailable_reason"] = reading.unavailable_reason.value
        payload["coverage"] = _context_coverage(reading, args.transcript)
        print(json.dumps(payload, indent=2))
    else:
        print(_context_text(reading, args.transcript))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command, rest = (args[0], args[1:]) if args else (None, [])

    if command == "runs":
        return run_usage.main(rest)
    if command == "steps":
        return flow_usage.main(rest)
    if command == "context":
        return _context(rest)
    if command == "receive":
        return receiver.main(rest)
    if command == "agents":
        return stream_usage.main(rest)
    if command == "check":
        return stream_usage.check_main(rest)
    if command == "turn-on":
        return turn_on.main(rest)

    # Nothing to run: a help request, or a usage error (no command, an unknown one, a stray flag).
    _top_parser().parse_args(args)
    return 0
