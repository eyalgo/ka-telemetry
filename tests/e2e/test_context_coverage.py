"""End-to-end proof that `ka-telemetry context` states its whole coverage, in text and `--json`.

Every case drives the real command as a child process under an empty `HOME` and an empty `PATH`,
from a scratch directory, and names the transcript by a relative path so the path the report
prints is the argument as typed. The words are `change_text.md`'s of the change
`2026-11-02_context-states-its-coverage`, pinned here as whole strings: a test that built them from
the product's own constants would agree with the product whatever it printed.

A case that needs a file the process cannot open (mode 000) is skipped when the suite runs as root.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
PARITY = PRODUCT_ROOT / "tests" / "parity" / "projects"
REFERENCE = PARITY / "-home-user-work-demo" / "a839285c-263f-40a6-8801-71f49d00cc68.jsonl"
NO_USAGE = PARITY / "-home-user-code-reader" / "7ef055ef-5823-4b0d-845c-efc5b4fdab28.jsonl"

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
NO_USAGE_FIRST = (
    "Context size: unavailable — no Claude Code usage was read from {file}. Check that "
    "you selected the transcript's format and supplied the intended path, then run this "
    "command again."
)
BASE_MEMBERS = ["transcript", "context_size", "unreadable_lines"]
COVERAGE_MEMBERS = ["files_read", "records_read", "files_not_read", "unreadable_lines"]
BAD_JSON = "not json"


def run(scratch: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """`python3 -m ka_telemetry <argv>` in `scratch`, under an empty home and an empty `PATH`."""
    home = scratch / "home"
    path = scratch / "empty-path"
    home.mkdir(exist_ok=True)
    path.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", *argv],
        capture_output=True,
        text=True,
        check=False,
        cwd=scratch,
        env={"HOME": str(home), "PATH": str(path), "PYTHONPATH": str(PRODUCT_ROOT)},
    )


def reference_copy(scratch: Path, name: str = "copy.jsonl", *appended: str) -> str:
    """A scratch copy of the reference transcript, `appended` lines added; its name."""
    copy = scratch / name
    shutil.copyfile(REFERENCE, copy)
    if appended:
        with copy.open("a", encoding="utf-8") as handle:
            handle.writelines(f"{line}\n" for line in appended)
    return name


def report(scratch: Path, name: str):
    """Both forms of the report on `name`, each checked for exit 0 and an empty stderr."""
    as_text = run(scratch, "context", name)
    as_json = run(scratch, "context", name, "--json")
    for done in (as_text, as_json):
        assert (done.returncode, done.stderr) == (0, ""), name
        assert "Traceback" not in done.stdout
    return as_text.stdout, json.loads(as_json.stdout)


def statement(text: str) -> list[str]:
    """The lines the report adds after its first line."""
    return text.splitlines()[1:]


# ── A clean copy ────────────────────────────────────────────────────────────────────────────────


def test_context_text_on_a_clean_copy_states_its_coverage(tmp_path):
    name = reference_copy(tmp_path)

    done = run(tmp_path, "context", name)

    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == "\n".join(
        [
            "Context size: 34224 tokens",
            FIGURES.format(files=1, records=7, lines=0),
            READ_LINE.format(file=name),
            COMPLETE,
        ]
    ) + "\n"


def test_context_json_on_a_clean_copy_carries_the_coverage_object(tmp_path):
    name = reference_copy(tmp_path)

    done = run(tmp_path, "context", name, "--json")

    assert (done.returncode, done.stderr) == (0, "")
    d = json.loads(done.stdout)
    assert list(d) == [*BASE_MEMBERS, "coverage"]
    assert (d["transcript"], d["context_size"], d["unreadable_lines"]) == (name, 34224, 0)
    assert list(d["coverage"]) == COVERAGE_MEMBERS
    assert d["coverage"] == {
        "files_read": 1,
        "records_read": 7,
        "files_not_read": [],
        "unreadable_lines": 0,
    }


# ── A file not read ─────────────────────────────────────────────────────────────────────────────


def test_context_text_on_a_directory_names_it_with_is_a_directory(tmp_path):
    (tmp_path / "dir.jsonl").mkdir()

    done = run(tmp_path, "context", "dir.jsonl")

    assert (done.returncode, done.stderr) == (0, "")
    assert "Traceback" not in done.stdout
    assert done.stdout == "\n".join(
        [
            NOT_OPENED.format(file="dir.jsonl"),
            FIGURES.format(files=0, records=0, lines=0),
            NOT_READ_FAILED.format(file="dir.jsonl", reason="Is a directory"),
            PARTIAL,
        ]
    ) + "\n"
    assert COMPLETE not in done.stdout


def test_context_json_on_a_directory_names_it_with_is_a_directory(tmp_path):
    (tmp_path / "dir.jsonl").mkdir()

    done = run(tmp_path, "context", "dir.jsonl", "--json")

    assert (done.returncode, done.stderr) == (0, "")
    d = json.loads(done.stdout)
    assert list(d) == [*BASE_MEMBERS, "unreadable_transcripts", "unavailable_reason", "coverage"]
    assert (d["context_size"], d["unreadable_lines"], d["unreadable_transcripts"]) == (None, 0, 1)
    assert d["coverage"] == {
        "files_read": 0,
        "records_read": 0,
        "files_not_read": [{"file": "dir.jsonl", "reason": "Is a directory"}],
        "unreadable_lines": 0,
    }


def test_context_text_and_json_on_a_mode_000_copy_name_permission_denied(tmp_path, seal):
    name = reference_copy(tmp_path, "locked.jsonl")
    seal(tmp_path / name)

    text, d = report(tmp_path, name)

    assert text == "\n".join(
        [
            NOT_OPENED.format(file=name),
            FIGURES.format(files=0, records=0, lines=0),
            NOT_READ_FAILED.format(file=name, reason="Permission denied"),
            PARTIAL,
        ]
    ) + "\n"
    assert d["unreadable_transcripts"] == 1
    assert d["coverage"]["files_not_read"] == [{"file": name, "reason": "Permission denied"}]
    assert (d["coverage"]["files_read"], d["coverage"]["records_read"]) == (0, 0)


def test_context_on_a_missing_path_names_the_nothing_there_statement(tmp_path):
    text, d = report(tmp_path, "absent.jsonl")

    assert text == "\n".join(
        [
            MISSING_MESSAGE.format(path="absent.jsonl"),
            FIGURES.format(files=0, records=0, lines=0),
            NOT_READ_NOTHING_THERE.format(file="absent.jsonl"),
            PARTIAL,
        ]
    ) + "\n"
    assert list(d) == [*BASE_MEMBERS, "unavailable_reason", "coverage"]
    assert d["coverage"] == {
        "files_read": 0,
        "records_read": 0,
        "files_not_read": [{"file": "absent.jsonl", "reason": NOTHING_THERE_REASON}],
        "unreadable_lines": 0,
    }


def test_context_on_a_path_through_a_regular_file_is_treated_as_missing(tmp_path):
    name = reference_copy(tmp_path)
    through = f"{name}/x.jsonl"

    text, d = report(tmp_path, through)

    assert text == "\n".join(
        [
            MISSING_MESSAGE.format(path=through),
            FIGURES.format(files=0, records=0, lines=0),
            NOT_READ_NOTHING_THERE.format(file=through),
            PARTIAL,
        ]
    ) + "\n"
    assert "unreadable_transcripts" not in d
    assert d["coverage"]["files_not_read"] == [{"file": through, "reason": NOTHING_THERE_REASON}]


def test_context_names_a_non_normalised_path_as_typed(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "dir.jsonl").mkdir()
    typed = "./sub/../dir.jsonl"

    text, d = report(tmp_path, typed)

    assert NOT_READ_FAILED.format(file=typed, reason="Is a directory") in statement(text)
    assert NOT_OPENED.format(file=typed) == text.splitlines()[0]
    assert d["coverage"]["files_not_read"] == [{"file": typed, "reason": "Is a directory"}]


# ── Unreadable lines ────────────────────────────────────────────────────────────────────────────

WRONG_KIND_LINES = ['"x"', "5"]


@pytest.mark.parametrize("wrong_kind", WRONG_KIND_LINES, ids=["string", "integer"])
def test_context_text_counts_appended_bad_lines(tmp_path, wrong_kind):
    name = reference_copy(tmp_path, "copy.jsonl", BAD_JSON, wrong_kind)

    done = run(tmp_path, "context", name)

    assert (done.returncode, done.stderr) == (0, "")
    assert "Traceback" not in done.stdout
    assert done.stdout == "\n".join(
        [
            "Context size: 34224 tokens — 2 unreadable lines skipped in this transcript",
            FIGURES.format(files=1, records=7, lines=2),
            READ_LINE.format(file=name),
            PARTIAL,
        ]
    ) + "\n"
    assert COMPLETE not in done.stdout


@pytest.mark.parametrize("wrong_kind", WRONG_KIND_LINES, ids=["string", "integer"])
def test_context_json_counts_appended_bad_lines(tmp_path, wrong_kind):
    name = reference_copy(tmp_path, "copy.jsonl", BAD_JSON, wrong_kind)

    done = run(tmp_path, "context", name, "--json")

    assert (done.returncode, done.stderr) == (0, "")
    d = json.loads(done.stdout)
    assert (d["context_size"], d["unreadable_lines"]) == (34224, 2)
    assert d["coverage"] == {
        "files_read": 1,
        "records_read": 7,
        "files_not_read": [],
        "unreadable_lines": 2,
    }


def test_context_on_one_invalid_line_file_reports_zero_records_and_one_unreadable(tmp_path):
    (tmp_path / "one.jsonl").write_text("not json {\n")

    text, d = report(tmp_path, "one.jsonl")

    assert text == "\n".join(
        [
            NO_USAGE_FIRST.format(file="one.jsonl"),
            FIGURES.format(files=1, records=0, lines=1),
            READ_LINE.format(file="one.jsonl"),
            PARTIAL,
        ]
    ) + "\n"
    assert d["coverage"] == {
        "files_read": 1,
        "records_read": 0,
        "files_not_read": [],
        "unreadable_lines": 1,
    }


# ── The verdict follows read completeness, never size ───────────────────────────────────────────


def test_empty_and_no_usage_files_read_completely_in_both_forms(tmp_path):
    (tmp_path / "empty.jsonl").write_text("")
    shutil.copyfile(NO_USAGE, tmp_path / "nousage.jsonl")

    for name, records in (("empty.jsonl", 0), ("nousage.jsonl", 6)):
        text, d = report(tmp_path, name)

        assert text == "\n".join(
            [
                NO_USAGE_FIRST.format(file=name),
                FIGURES.format(files=1, records=records, lines=0),
                READ_LINE.format(file=name),
                COMPLETE,
            ]
        ) + "\n"
        assert d["context_size"] is None
        assert d["coverage"] == {
            "files_read": 1,
            "records_read": records,
            "files_not_read": [],
            "unreadable_lines": 0,
        }


def test_all_rejected_file_is_read_but_not_complete_in_both_forms(tmp_path):
    (tmp_path / "rejected.jsonl").write_text(f"{BAD_JSON}\n\"x\"\n5\n")

    text, d = report(tmp_path, "rejected.jsonl")

    assert FIGURES.format(files=1, records=0, lines=3) in statement(text)
    assert READ_LINE.format(file="rejected.jsonl") in statement(text)
    assert PARTIAL in statement(text) and COMPLETE not in text
    assert d["coverage"] == {
        "files_read": 1,
        "records_read": 0,
        "files_not_read": [],
        "unreadable_lines": 3,
    }
    assert d["unreadable_lines"] == 3


# ── What the added lines hold, and what they do not ─────────────────────────────────────────────


def inputs(scratch: Path) -> dict[str, str]:
    """One input per state the statement has: clean, partial, directory and nothing-there."""
    (scratch / "dir.jsonl").mkdir()
    return {
        "clean": reference_copy(scratch),
        "partial": reference_copy(scratch, "partial.jsonl", BAD_JSON),
        "directory": "dir.jsonl",
        "missing": "absent.jsonl",
    }


def test_the_statement_appears_exactly_once_per_report(tmp_path):
    for label, name in inputs(tmp_path).items():
        text, _ = report(tmp_path, name)
        as_json = run(tmp_path, "context", name, "--json").stdout

        lines = statement(text)
        assert sum(line.startswith("Transcripts read:") for line in lines) == 1, label
        assert sum(line in (COMPLETE, PARTIAL) for line in lines) == 1, label
        assert len(lines) == 3, label
        assert as_json.count('"coverage"') == 1, label


def test_the_added_lines_carry_no_cost_and_no_spend_word(tmp_path):
    for label, name in inputs(tmp_path).items():
        text, _ = report(tmp_path, name)
        assert len(statement(text)) == 3, label
        added = " ".join(statement(text)).lower()

        for word in ("cost", "spend", "spent", "$", "€", "£"):
            assert word not in added, (label, word)


def figures_of(text: str) -> tuple[int, int, int]:
    matched = re.search(
        r"^Transcripts read: (\d+)\. Records read: (\d+)\. Unreadable lines: (\d+)\.$",
        text,
        flags=re.MULTILINE,
    )
    assert matched, text
    return tuple(int(group) for group in matched.groups())  # type: ignore[return-value]


def test_text_and_json_state_the_same_figures_file_and_reason(tmp_path):
    for label, name in inputs(tmp_path).items():
        text, d = report(tmp_path, name)
        coverage = d["coverage"]

        assert figures_of(text) == (
            coverage["files_read"],
            coverage["records_read"],
            coverage["unreadable_lines"],
        ), label
        for unread in coverage["files_not_read"]:
            assert unread["file"] == name, label
            assert unread["reason"] in text or unread["reason"] == NOTHING_THERE_REASON, label
            assert f"Not read: {name} — " in text, label
        if not coverage["files_not_read"]:
            assert READ_LINE.format(file=name) in text, label
            assert "Not read:" not in text, label


# ── Usage errors and the other commands ─────────────────────────────────────────────────────────


def test_context_help_describes_format_selection_and_json_output(tmp_path):
    done = run(tmp_path, "context", "--help")

    assert done.returncode == 0
    assert done.stderr == ""
    assert "a line of text" not in done.stdout
    assert "--format {claude,codex}" in done.stdout
    assert "Omitting this option selects claude." in done.stdout
    json_lines = [line for line in done.stdout.splitlines() if line.strip().startswith("--json")]
    assert len(json_lines) == 1
    assert json_lines[0].split(None, 1)[1] == "Print the result as JSON instead of text."


@pytest.mark.parametrize(
    "argv",
    [["context"], ["context", "absent.jsonl", "--no-such-flag"]],
    ids=["no-argument", "unknown-flag"],
)
def test_context_with_no_argument_or_an_unknown_flag_exits_two_with_parser_text(tmp_path, argv):
    done = run(tmp_path, *argv)

    assert done.returncode == 2
    assert done.stdout == ""
    assert done.stderr.rstrip("\n").endswith(
        "Run `ka-telemetry context --help` to see what it accepts."
    )


from e2e.test_transcript_reports import (
    world, _command, _fresh, _transcript, _append, BAD_LINE,
    RUN_FIGURES, COMPLETE_READ, PARTIAL_READ,
)


def _context_text(world, path: str) -> subprocess.CompletedProcess[str]:
    return _command(world, world["E"], "context", path)


def test_context_command_on_every_case_of_the_station(world, tmp_path):
    root = _fresh(world, tmp_path)
    clean = _transcript(root)
    dirty = tmp_path / "dirty.jsonl"
    shutil.copyfile(clean, dirty)
    _append(dirty, BAD_LINE, "[1, 2]")
    only_bad = tmp_path / "only-bad.jsonl"
    only_bad.write_text(f"{BAD_LINE}\n")
    directory = tmp_path / "directory.jsonl"
    directory.mkdir()
    missing = str(tmp_path / "missing.jsonl")
    under_file = f"{clean}/x.jsonl"
    base_members = ["transcript", "context_size", "unreadable_lines"]
    old_unknown = (
        "Context size: unavailable — no Claude Code usage was read from {path}. Check "
        "that you selected the transcript's format and supplied the intended path, then "
        "run this command again."
    )
    nothing_there = "nothing was there when ka-telemetry went to read it"
    next_action = "Run this command again with the path to a transcript file."

    def read(path, records, lines):
        figures = RUN_FIGURES.format(files=1, records=records, lines=lines)
        verdict = COMPLETE_READ if lines == 0 else PARTIAL_READ
        read_line = f"ka-telemetry read {path} to its end, so no file was left unread."
        return [figures, read_line, verdict], {
            "files_read": 1, "records_read": records, "files_not_read": [],
            "unreadable_lines": lines,
        }

    def not_read(path, reason, line):
        return [RUN_FIGURES.format(files=0, records=0, lines=0), line, PARTIAL_READ], {
            "files_read": 0, "records_read": 0,
            "files_not_read": [{"file": str(path), "reason": reason}], "unreadable_lines": 0,
        }

    cases = [
        (clean, "Context size: 34224 tokens", 34224, 0, base_members, read(clean, 7, 0)),
        (
            dirty,
            "Context size: 34224 tokens — 2 unreadable lines skipped in this transcript",
            34224,
            2,
            base_members,
            read(dirty, 7, 2),
        ),
        (
            only_bad,
            old_unknown.format(path=only_bad),
            None,
            1,
            base_members,
            read(only_bad, 0, 1),
        ),
        (
            directory,
            NOT_OPENED.format(file=directory),
            None,
            0,
            [*base_members, "unreadable_transcripts"],
            not_read(
                directory,
                "Is a directory",
                NOT_READ_FAILED.format(file=directory, reason="Is a directory"),
            ),
        ),
        (
            missing,
            MISSING_MESSAGE.format(path=missing),
            None,
            0,
            base_members,
            not_read(
                missing, nothing_there, f"Not read: {missing} — {nothing_there}. {next_action}"
            ),
        ),
        (
            under_file,
            MISSING_MESSAGE.format(path=under_file),
            None,
            0,
            base_members,
            not_read(
                under_file,
                nothing_there,
                f"Not read: {under_file} — {nothing_there}. {next_action}",
            ),
        ),
    ]

    for path, first_line, size, lines, members, (statement_lines, coverage) in cases:
        as_text = _context_text(world, str(path))
        as_json = _command(world, world["E"], "context", str(path), "--json")

        assert (as_text.returncode, as_text.stderr) == (0, "")
        assert as_text.stdout == "\n".join([first_line, *statement_lines]) + "\n"
        assert (as_json.returncode, as_json.stderr) == (0, "")
        payload = json.loads(as_json.stdout)
        assert list(payload) == [
            *members, *(["unavailable_reason"] if size is None else []), "coverage"
        ]
        if size is None:
            expected_reason = ("file_unreadable" if str(path) == str(directory) else
                               "no_usage" if str(path) == str(only_bad) else "file_missing")
            assert payload["unavailable_reason"] == expected_reason
        assert (payload["transcript"], payload["context_size"], payload["unreadable_lines"]) == (
            str(path),
            size,
            lines,
        )
        assert payload["coverage"] == coverage
        assert list(payload["coverage"]) == [
            "files_read", "records_read", "files_not_read", "unreadable_lines",
        ]
        if "unreadable_transcripts" in payload:
            assert payload["unreadable_transcripts"] == 1



NO_USAGE_MESSAGE = (
    "Context size: unavailable — no Claude Code usage was read from {path}. Check that "
    "you selected the transcript's format and supplied the intended path, then run this "
    "command again."
)
MISSING_MESSAGE = (
    "Context size: unavailable — nothing was there when ka-telemetry went to read {path}. "
    "Run this command again with the path to a transcript file."
)


def codex_line(**usage):
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": usage, "total_token_usage": {"input_tokens": 999999},
    }}})


def test_context_explicit_format_has_no_path_heuristic(tmp_path):
    name = "claude.jsonl"
    (tmp_path / name).write_text(codex_line(input_tokens=42, cached_input_tokens=90,
                                          output_tokens=70) + "\n")
    for options, size in (((), None), (("--format", "claude"), None),
                          (("--format", "codex"), 42)):
        text = run(tmp_path, "context", name, *options)
        done = run(tmp_path, "context", name, *options, "--json")
        assert (text.returncode, text.stderr, done.returncode, done.stderr) == (0, "", 0, "")
        payload = json.loads(done.stdout)
        assert payload["context_size"] == size
        if size is None:
            assert payload["unavailable_reason"] == "no_usage"
            assert "no Claude Code usage was read" in text.stdout
            assert "transcript_format" not in payload
        else:
            assert text.stdout.splitlines()[0] == "Latest measured request input: 42 tokens"
            assert payload["transcript_format"] == "codex"
            assert payload["measurement"] == "latest_request_input"
            assert "unavailable_reason" not in payload


@pytest.mark.parametrize("format", ["claude", "codex"])
def test_context_formats_report_zero_and_each_reason(tmp_path, format):
    def event(**usage):
        if format == "codex":
            return codex_line(**usage)
        return json.dumps({"type": "assistant", "message": {"usage": usage}})

    cases = [
        ("zero", event(input_tokens=0), 0, None, 1, 1, "0 tokens"),
        ("missing-input", event(input_tokens=12) + "\n" + event(output_tokens=9),
         None, "latest_usage_missing_input", 1, 2, "has no usable input"),
        ("no-usage", '{}', None, "no_usage", 1, 1, "usage was read"),
        ("missing", None, None, "file_missing", 0, 0, "nothing was there"),
        ("directory", None, None, "file_unreadable", 0, 0, "could not read"),
    ]
    (tmp_path / "directory").mkdir()
    for name, content, size, reason, files, records, words in cases:
        if content is not None:
            (tmp_path / name).write_text(content + "\n")
        text = run(tmp_path, "context", name, "--format", format)
        done = run(tmp_path, "context", name, "--format", format, "--json")
        assert (text.returncode, text.stderr, done.returncode, done.stderr) == (0, "", 0, "")
        payload = json.loads(done.stdout)
        assert payload["context_size"] == size
        assert payload.get("unavailable_reason") == reason
        assert words in text.stdout.splitlines()[0]
        coverage = payload["coverage"]
        assert (coverage["files_read"], coverage["records_read"]) == (files, records)
        assert FIGURES.format(files=files, records=records, lines=0) in text.stdout
        assert (COMPLETE if files else PARTIAL) in text.stdout
        if reason == "file_unreadable":
            assert payload["unreadable_transcripts"] == 1
            assert coverage["files_not_read"] == [{"file": name, "reason": "Is a directory"}]
            assert "Is a directory" in text.stdout


def test_codex_coverage_includes_readable_records_without_usage(tmp_path):
    (tmp_path / "t").write_text('{}\n' + codex_line(input_tokens=42) + "\nnot json\n")
    text = run(tmp_path, "context", "t", "--format", "codex")
    done = run(tmp_path, "context", "t", "--format", "codex", "--json")
    assert (text.returncode, text.stderr, done.returncode, done.stderr) == (0, "", 0, "")
    payload = json.loads(done.stdout)
    assert payload["context_size"] == 42
    assert payload["coverage"] == {
        "files_read": 1, "records_read": 2, "files_not_read": [], "unreadable_lines": 1,
    }
    assert text.stdout.splitlines()[0] == (
        "Latest measured request input: 42 tokens — 1 unreadable line skipped in this transcript"
    )
    assert PARTIAL in text.stdout
