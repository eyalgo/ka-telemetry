"""Tests for `ka_telemetry.cli` — the one `ka-telemetry` command and its three subcommands.

The grammar is exercised in-process through `cli.main(argv)`: a usage error is a `SystemExit`
with code 2 and the parser's text on stderr. The installed command repeats help and one misuse in
`tests/test_package.py`.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from ka_telemetry import cli, flow_usage, run_usage

TOP_NEXT_STEP = "Run `ka-telemetry --help` to see the commands and what each one accepts."
SUBCOMMANDS = ("runs", "steps", "context")


def _next_step(command: str) -> str:
    return f"Run `ka-telemetry {command} --help` to see what it accepts."


def _argv(command: str, *rest: str) -> list[str]:
    """`command` with its required arguments, plus `rest` (context needs a transcript path)."""
    required = ["transcript.jsonl"] if command == "context" else []
    return [command, *required, *rest]


def _response(message_id: str, **classes: int) -> str:
    usage = {
        "input_tokens": classes.get("input_tokens", 0),
        "cache_read_input_tokens": classes.get("cache_read", 0),
        "cache_creation_input_tokens": classes.get("cache_creation", 0),
        "output_tokens": 999,
    }
    return json.dumps({"type": "assistant", "message": {"id": message_id, "usage": usage}})


def _transcript(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                _response("m1", input_tokens=10, cache_read=100, cache_creation=1000),
                _response("m2", input_tokens=20, cache_read=200, cache_creation=2000),
                _response("m3", input_tokens=30, cache_read=300, cache_creation=3000),
            ]
        )
        + "\n"
    )
    return path


def _usage_error(argv: list[str], capsys) -> str:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def test_help_names_runs_steps_and_context(capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])

    assert raised.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert text.startswith("usage: ka-telemetry")
    for words in (
        "Reads the transcripts Claude Code keeps on this machine",
        "tokens used by each background run, and by each run you name by session id",
        "tokens used by each step of a workflow run",
        "the current context size of one transcript",
    ):
        assert words in text
    # The promise is the last thing on the screen, in the instance's fixed words.
    assert text.endswith(
        (
            "This tool sends no telemetry and makes no network call except the ones the "
            "job you asked for requires."
        )
    )


def test_missing_subcommand_exits_2_with_usage_on_stderr(capsys):
    err = _usage_error([], capsys)

    assert err.startswith("usage: ka-telemetry")
    assert "ka-telemetry: error:" in err
    assert err.splitlines()[-1] == TOP_NEXT_STEP


def test_unknown_subcommand_exits_2(capsys):
    err = _usage_error(["frobnicate"], capsys)

    assert err.startswith("usage: ka-telemetry")
    assert err.splitlines()[-1] == TOP_NEXT_STEP


def test_unknown_flag_exits_2_on_each_subcommand(capsys):
    assert _next_step("runs") != TOP_NEXT_STEP
    for command in SUBCOMMANDS:
        err = _usage_error(_argv(command, "--bogus"), capsys)

        assert err.startswith(f"usage: ka-telemetry {command}")
        assert err.splitlines()[-1] == _next_step(command)
    assert _usage_error(["--bogus"], capsys).splitlines()[-1] == TOP_NEXT_STEP


def test_removed_run_logs_flag_exits_2(capsys):
    err = _usage_error(["runs", "--run-logs", "logs/"], capsys)

    assert "--run-logs" in err
    assert err.splitlines()[-1] == _next_step("runs")


@pytest.mark.parametrize(
    "argv",
    [
        ["runs", "--agents", "x.json"],
        ["runs", "--projects", "x"],
        ["runs", "--sess", "sid"],
        ["runs", "--js"],
        ["steps", "--projects", "x"],
        ["steps", "--w", "wf_x"],
        ["steps", "--js"],
        ["context", "transcript.jsonl", "--js"],
    ],
)
def test_abbreviated_flag_is_rejected_on_each_subcommand(argv, capsys):
    err = _usage_error(argv, capsys)

    assert "unrecognized arguments" in err


def test_abbreviated_help_flag_is_not_help(capsys):
    # `--he` is a prefix of `--help`: accepted, it would print the help screen and exit 0.
    err = _usage_error(["--he"], capsys)

    assert err.splitlines()[-1] == TOP_NEXT_STEP


def test_context_requires_a_transcript_path(capsys):
    for argv in (["context"], ["context", "--json"]):
        err = _usage_error(argv, capsys)

        assert "TRANSCRIPT" in err
        assert err.splitlines()[-1] == _next_step("context")


@pytest.mark.parametrize(
    ("argv", "command"),
    [
        (["runs", "--wf", "wf_x"], "runs"),
        (["runs", "--projects-root", "x", "--wf", "wf_x"], "runs"),
        (["steps", "--session", "sid"], "steps"),
        (["steps", "--agents-json", "x.json"], "steps"),
        (["context", "t.jsonl", "--projects-root", "x"], "context"),
        (["context", "t.jsonl", "--session", "sid"], "context"),
    ],
)
def test_runs_and_steps_flags_stay_separate(argv, command, capsys):
    err = _usage_error(argv, capsys)

    assert err.splitlines()[-1] == _next_step(command)


def test_runs_and_steps_flags_each_work_on_their_own_command(tmp_path, capsys):
    listing = tmp_path / "agents.json"
    listing.write_text("[]")

    assert cli.main(["runs", "--agents-json", str(listing), "--projects-root", str(tmp_path)]) == 0
    assert "No runs read." in capsys.readouterr().out
    assert cli.main(["steps", "--projects-root", str(tmp_path), "--wf", "wf_none"]) == 1
    assert "no workflow run found for --wf wf_none" in capsys.readouterr().err


def test_context_table_and_unknown_line(tmp_path, capsys):
    transcript = _transcript(tmp_path / "t.jsonl")

    assert cli.main(["context", str(transcript)]) == 0
    assert capsys.readouterr().out == _report(
        "Context size: 3330 tokens",
        FIGURES.format(files=1, records=3, lines=0),
        READ_LINE.format(file=transcript),
        COMPLETE,
    )

    assert cli.main(["context", "absent.jsonl"]) == 0
    assert capsys.readouterr().out == _report(
        (
            "Context size: unavailable — nothing was there when ka-telemetry went to read "
            "absent.jsonl. Run this command again with the path to a transcript file."
        ),
        FIGURES.format(files=0, records=0, lines=0),
        NOT_READ_NOTHING_THERE.format(file="absent.jsonl"),
        PARTIAL,
    )


def test_context_json_echoes_the_path_as_given_and_uses_null_for_unknown(tmp_path, capsys):
    transcript = _transcript(tmp_path / "t.jsonl")

    assert cli.main(["context", str(transcript), "--json"]) == 0
    assert capsys.readouterr().out == json.dumps(
        {
            "transcript": str(transcript),
            "context_size": 3330,
            "unreadable_lines": 0,
            "coverage": _coverage_object(files_read=1, records_read=3),
        },
        indent=2,
    ) + "\n"

    assert cli.main(["context", "./sub/../absent.jsonl", "--json"]) == 0
    assert capsys.readouterr().out == json.dumps(
        {
            "transcript": "./sub/../absent.jsonl",
            "context_size": None,
            "unreadable_lines": 0,
            "unavailable_reason": "file_missing",
            "coverage": _coverage_object(
                files_not_read=[{"file": "./sub/../absent.jsonl", "reason": NOTHING_THERE_REASON}]
            ),
        },
        indent=2,
    ) + "\n"


def test_context_json_equals_library_value(tmp_path, capsys):
    from ka_telemetry import context_gauge

    transcript = _transcript(tmp_path / "t.jsonl")
    cli.main(["context", str(transcript), "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert payload["context_size"] == context_gauge.current_context(transcript, run_usage.Files())


def test_human_and_json_outputs_share_one_reader_result(tmp_path, capsys):
    transcript = _transcript(tmp_path / "t.jsonl")
    cli.main(["context", str(transcript)])
    table = capsys.readouterr().out
    cli.main(["context", str(transcript), "--json"])
    payload = json.loads(capsys.readouterr().out)

    coverage = payload["coverage"]
    assert table == _report(
        f"Context size: {payload['context_size']} tokens",
        FIGURES.format(
            files=coverage["files_read"],
            records=coverage["records_read"],
            lines=coverage["unreadable_lines"],
        ),
        READ_LINE.format(file=transcript),
        COMPLETE,
    )
    assert coverage == _coverage_object(files_read=1, records_read=3)

    run_dir = tmp_path / "slug" / "sid-1" / "subagents" / "workflows" / "wf_one"
    run_dir.mkdir(parents=True)
    (run_dir / "journal.jsonl").write_text(
        json.dumps({"type": "started", "agentId": "a1"})
        + "\n"
        + json.dumps({"type": "result", "agentId": "a1", "result": "no step"})
        + "\n"
    )
    (run_dir / "agent-a1.jsonl").write_text(_response("m1", input_tokens=9) + "\n")
    cli.main(["steps", "--projects-root", str(tmp_path)])
    steps_table = capsys.readouterr().out
    cli.main(["steps", "--projects-root", str(tmp_path), "--json"])
    steps_json = json.loads(capsys.readouterr().out)
    spend = steps_json["runs"][0]["rows"][0]["spend"]
    assert f"input={spend[next(iter(spend))]['input']} " in steps_table


def test_runs_and_steps_output_is_the_readers_own(tmp_path, capsys):
    listing = tmp_path / "agents.json"
    listing.write_text("[]")
    runs_argv = ["--agents-json", str(listing), "--projects-root", str(tmp_path), "--json"]
    steps_argv = ["--projects-root", str(tmp_path)]

    run_usage.main(runs_argv)
    expected_runs = capsys.readouterr().out
    flow_usage.main(steps_argv)
    expected_steps = capsys.readouterr().out

    assert cli.main(["runs", *runs_argv]) == 0
    assert capsys.readouterr().out == expected_runs
    assert cli.main(["steps", *steps_argv]) == 0
    assert capsys.readouterr().out == expected_steps


def test_cli_adds_no_second_counting_or_grouping_path():
    tree = ast.parse(Path(cli.__file__).read_text())
    defined = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    called = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}

    assert not defined & {"usage_records", "spend_by_model", "merge_spend", "aggregate", "ledger"}
    assert {"run_usage.main", "flow_usage.main", "context_gauge.current_context"} <= called


# ── `context` states its size beside what it could not read ──

# The words are `change_text.md`'s of `2026-11-02_context-states-its-coverage`, whole strings.
FIGURES = "Transcripts read: {files}. Records read: {records}. Unreadable lines: {lines}."
READ_LINE = "ka-telemetry read {file} to its end, so no file was left unread."
NOT_READ_FAILED = (
    "Not read: {file} — ka-telemetry could not read it: {reason}. Check that this path "
    "names a readable transcript file, then run this command again."
)
NOTHING_THERE_REASON = "nothing was there when ka-telemetry went to read it"
NOT_READ_NOTHING_THERE = (
    (
        "Not read: {file} — nothing was there when ka-telemetry went to read it. Run this "
        "command again with the path to a transcript file."
    )
)
COMPLETE = "Everything the figures above come from was read, with no line unreadable."
PARTIAL = "The figures above leave out what this report could not read."
NOT_OPENED = (
    (
        "Context size: unavailable — ka-telemetry could not read {file}. Check that this "
        "path names a readable transcript file, then run this command again."
    )
)


def _report(*lines: str) -> str:
    """The whole output of a text report: each line, newline-terminated."""
    return "".join(f"{line}\n" for line in lines)


def _coverage_object(
    *, files_read: int = 0, records_read: int = 0, files_not_read=(), unreadable_lines: int = 0
) -> dict:
    return {
        "files_read": files_read,
        "records_read": records_read,
        "files_not_read": list(files_not_read),
        "unreadable_lines": unreadable_lines,
    }


BAD_JSON = "not json {"
LINES_SKIPPED_ONE = " — 1 unreadable line skipped in this transcript"
LINES_SKIPPED_MANY = " — {count} unreadable lines skipped in this transcript"


def _context_run(argv: list[str], capsys) -> tuple[int, str, str]:
    status = cli.main(["context", *argv])
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def _with_bad_lines(path: Path, count: int) -> Path:
    path.write_text(path.read_text() + "".join(f"{BAD_JSON}\n" for _ in range(count)))
    return path


@pytest.mark.parametrize("count", [0, 1, 3])
def test_context_text_and_json_with_zero_one_and_many_unreadable_lines(tmp_path, capsys, count):
    known = _with_bad_lines(_transcript(tmp_path / "known.jsonl"), count)
    unknown = tmp_path / "unknown.jsonl"
    unknown.write_text(f"{BAD_JSON}\n" * count)
    clause = {0: "", 1: LINES_SKIPPED_ONE}.get(count, LINES_SKIPPED_MANY.format(count=count))
    verdict = COMPLETE if count == 0 else PARTIAL

    status, out, err = _context_run([str(known)], capsys)
    assert (status, err) == (0, "")
    assert out == _report(
        f"Context size: 3330 tokens{clause}",
        FIGURES.format(files=1, records=3, lines=count),
        READ_LINE.format(file=known),
        verdict,
    )

    status, out, err = _context_run([str(unknown)], capsys)
    assert (status, err) == (0, "")
    assert out == _report(
        NO_USAGE_MESSAGE.format(path=unknown),
        FIGURES.format(files=1, records=0, lines=count),
        READ_LINE.format(file=unknown),
        verdict,
    )

    for transcript, size, records in ((known, 3330, 3), (unknown, None, 0)):
        status, out, err = _context_run([str(transcript), "--json"], capsys)
        payload = json.loads(out)
        assert (status, err) == (0, "")
        assert list(payload) == ["transcript", "context_size", "unreadable_lines",
                                 *(["unavailable_reason"] if size is None else []), "coverage"]
        assert (payload["context_size"], payload["unreadable_lines"]) == (size, count)
        assert payload["coverage"] == _coverage_object(
            files_read=1, records_read=records, unreadable_lines=count
        )


def test_context_directory_has_its_own_text_and_count_one(tmp_path, capsys):
    directory = tmp_path / "t.jsonl"
    directory.mkdir()

    status, out, err = _context_run([str(directory)], capsys)

    assert (status, err) == (0, "")
    assert out == _report(
        NOT_OPENED.format(file=directory),
        FIGURES.format(files=0, records=0, lines=0),
        NOT_READ_FAILED.format(file=directory, reason="Is a directory"),
        PARTIAL,
    )
    first_line = out.splitlines()[0]
    assert "no assistant usage read" not in out
    assert "unreadable line" not in first_line

    status, out, err = _context_run([str(directory), "--json"], capsys)

    assert (status, err) == (0, "")
    assert json.loads(out) == {
        "transcript": str(directory),
        "context_size": None,
        "unreadable_lines": 0,
        "unreadable_transcripts": 1,
        "unavailable_reason": "file_unreadable",
        "coverage": _coverage_object(
            files_not_read=[{"file": str(directory), "reason": "Is a directory"}]
        ),
    }
    assert list(json.loads(out)) == [
        "transcript", "context_size", "unreadable_lines", "unreadable_transcripts",
        "unavailable_reason", "coverage",
    ]


def test_context_echoes_a_non_normalized_path_as_given_in_the_new_cases(tmp_path, capsys):
    # CP-435: "`{path}` is the `TRANSCRIPT` argument as given" — in the unreadable-line case and
    # the could-not-open case too, not only the old ones. `./` and `..` are kept as typed; a
    # path rebuilt through `Path` would drop the `./`. The statement and `files_not_read` name the
    # file the same way.
    (tmp_path / "sub").mkdir()
    only_bad = tmp_path / "only-bad.jsonl"
    only_bad.write_text(f"{BAD_JSON}\n")
    (tmp_path / "dir.jsonl").mkdir()
    given_bad = f"{tmp_path}/./sub/../only-bad.jsonl"
    given_dir = f"{tmp_path}/./sub/../dir.jsonl"

    status, out, err = _context_run([given_bad], capsys)
    assert (status, err) == (0, "")
    assert out == _report(
        NO_USAGE_MESSAGE.format(path=given_bad),
        FIGURES.format(files=1, records=0, lines=1),
        READ_LINE.format(file=given_bad),
        PARTIAL,
    )

    status, out, err = _context_run([given_dir], capsys)
    assert (status, err) == (0, "")
    assert out == _report(
        NOT_OPENED.format(file=given_dir),
        FIGURES.format(files=0, records=0, lines=0),
        NOT_READ_FAILED.format(file=given_dir, reason="Is a directory"),
        PARTIAL,
    )

    for given in (given_bad, given_dir):
        status, out, err = _context_run([given, "--json"], capsys)
        assert (status, err) == (0, "")
        payload = json.loads(out)
        assert payload["transcript"] == given
        assert [entry["file"] for entry in payload["coverage"]["files_not_read"]] == (
            [given] if given == given_dir else []
        )


def test_context_absent_and_not_a_directory_keep_the_old_text(tmp_path, capsys):
    regular = tmp_path / "regular"
    regular.write_text("x")
    for given in ("absent.jsonl", f"{regular}/x.jsonl"):
        status, out, err = _context_run([given], capsys)
        assert (status, err) == (0, "")
        assert out == _report(
            MISSING_MESSAGE.format(path=given),
            FIGURES.format(files=0, records=0, lines=0),
            NOT_READ_NOTHING_THERE.format(file=given),
            PARTIAL,
        )

        status, out, err = _context_run([given, "--json"], capsys)
        assert (status, err) == (0, "")
        assert json.loads(out) == {
            "transcript": given,
            "context_size": None,
            "unreadable_lines": 0,
            "unavailable_reason": "file_missing",
            "coverage": _coverage_object(
                files_not_read=[{"file": given, "reason": NOTHING_THERE_REASON}]
            ),
        }


@pytest.mark.parametrize(
    ("text", "first_line", "records", "lines", "complete"),
    [
        ("", (
            "Context size: unavailable — no Claude Code usage was read from {path}. Check "
            "that you selected the transcript's format and supplied the intended path, "
            "then run this command again."
        ), 0, 0, True),
        (
            json.dumps({"type": "assistant", "message": {}}) + "\n",
            (
                "Context size: unavailable — no Claude Code usage was read from {path}. "
                "Check that you selected the transcript's format and supplied the "
                "intended path, then run this command again."
            ),
            1,
            0,
            True,
        ),
        (
            _response("m1") + "\n",
            "Context size: 0 tokens",
            1,
            0,
            True,
        ),
        (
            f"{BAD_JSON}\n[1, 2]\n",
            (
                "Context size: unavailable — no Claude Code usage was read from {path}. "
                "Check that you selected the transcript's format and supplied the "
                "intended path, then run this command again."
            ),
            0,
            2,
            False,
        ),
    ],
    ids=["empty", "no-usage", "zero-size-is-known", "all-rejected"],
)
def test_the_verdict_follows_read_completeness_not_size(
    tmp_path, capsys, text, first_line, records, lines, complete
):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(text)

    status, out, err = _context_run([str(transcript)], capsys)
    assert (status, err) == (0, "")
    assert out == _report(
        first_line.format(path=transcript),
        FIGURES.format(files=1, records=records, lines=lines),
        READ_LINE.format(file=transcript),
        COMPLETE if complete else PARTIAL,
    )

    status, out, err = _context_run([str(transcript), "--json"], capsys)
    assert (status, err) == (0, "")
    assert json.loads(out)["coverage"] == _coverage_object(
        files_read=1, records_read=records, unreadable_lines=lines
    )


def test_context_wiring_passes_selected_format_to_the_gauge():
    class ReadLinesOnly:
        def read_lines(self, path):
            return [_response("m1", input_tokens=2, cache_read=3, cache_creation=4)]

    assert cli.context_size_reader(Path("t.jsonl"), ReadLinesOnly()) == 9

    tree = ast.parse(Path(cli.__file__).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    scalar_calls = [c for c in calls if ast.unparse(c.func) == "context_gauge.current_context"]
    (rich_call,) = [c for c in calls if ast.unparse(c.func) == "context_gauge.read_context"]
    assert len(scalar_calls) == 1  # the one call is the helper's: nothing calls it to be seen
    assert {kw.arg: ast.unparse(kw.value) for kw in rich_call.keywords} == {
        "transcript_format": "args.format"
    }


NO_USAGE_MESSAGE = (
    "Context size: unavailable — no Claude Code usage was read from {path}. Check that "
    "you selected the transcript's format and supplied the intended path, then run this "
    "command again."
)
MISSING_MESSAGE = (
    "Context size: unavailable — nothing was there when ka-telemetry went to read {path}. "
    "Run this command again with the path to a transcript file."
)


def test_context_rejects_an_unsupported_format(capsys):
    err = _usage_error(["context", "absent.jsonl", "--format", "auto"], capsys)
    assert "invalid choice" in err and "auto" in err
