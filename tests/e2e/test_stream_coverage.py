"""`agents` and `check` count the forms they once walked past, and state their coverage.

Command tests run the real `python -B -m ka_telemetry` entry point against this checkout (the
child's import path names it, so no installed copy is read), on a scratch copy of the reference
stream and a `HOME` of its own. A form is appended to the copy as one line, and the count the two
reports state is held to the copy's own count plus one. Independent committed opening captures also
drive tests of the report proof itself; those tests damage data without patching a publisher.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
REFERENCE_STREAM = PRODUCT_ROOT / "tests" / "stream_parity"
AGENTS_FIRST_LINE = "{rows} agent row(s), {skipped} unreadable line(s) skipped."


def command(home: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """`ka-telemetry <argv>` as a child of this checkout, under `home` and with nothing on PATH."""
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    # Text mode would hide CR/LF damage before the full-output assertion sees it.
    # https://docs.python.org/3.14/library/subprocess.html#frequently-used-arguments
    done = subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", *argv],
        capture_output=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(PRODUCT_ROOT)},
    )
    return subprocess.CompletedProcess(
        done.args, done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
    )


def scratch_copy(tmp_path: Path, name: str = "stream") -> Path:
    """A copy of the `tests/stream_parity` files the test may append to."""
    scratch = tmp_path / name
    shutil.copytree(REFERENCE_STREAM, scratch)
    return scratch


def append_line(stream: Path, file_name: str, line: str) -> None:
    path = stream / file_name
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n"), "the reference stream ends in a newline"
    path.write_text(text + line + "\n", encoding="utf-8")


def run(home: Path, job: str, stream: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return command(home, job, "--dir", str(stream), *options)


def assert_finished(done: subprocess.CompletedProcess[str]) -> None:
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    assert "Traceback" not in done.stdout


def logs_line(body: dict) -> str:
    return json.dumps({"signal": "logs", "body": body})


def attribute(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": value}}


def good_record() -> dict:
    return {"attributes": [attribute("event.name", "api_request"), attribute("session.id", "s")]}


# One case per logs form of CP-969 and CP-970: the line to append.
LOG_FORMS = {
    "resourceLogs holds 5": logs_line({"resourceLogs": [5]}),
    "scopeLogs holds 5": logs_line({"resourceLogs": [{"scopeLogs": [5]}]}),
    "logRecords holds 5": logs_line({"resourceLogs": [{"scopeLogs": [{"logRecords": [5]}]}]}),
    "record attributes hold 5": logs_line(
        {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"attributes": [5]}]}]}]}
    ),
    "record attributes hold a keyless object": logs_line(
        {
            "resourceLogs": [
                {
                    "scopeLogs": [
                        {"logRecords": [{"attributes": [{"value": {"stringValue": "v"}}]}]}
                    ]
                }
            ]
        }
    ),
}


def skipped_lines(stream: Path, home: Path, job: str) -> tuple[int, str]:
    """The logs count `job` states in `--json`, and its text output."""
    as_json = run(home, job, stream, "--json")
    as_text = run(home, job, stream)
    assert_finished(as_json)
    assert_finished(as_text)
    return json.loads(as_json.stdout)["skipped_lines"], base_command_output(as_text)


@pytest.mark.parametrize("form", sorted(LOG_FORMS))
def test_each_log_form_appended_to_a_parity_copy_is_counted_unreadable_by_both_reports(
    form, tmp_path
):
    stream = scratch_copy(tmp_path)
    own = {job: skipped_lines(stream, tmp_path, job) for job in ("agents", "check")}
    append_line(stream, "logs.jsonl", LOG_FORMS[form])

    for job in ("agents", "check"):
        before_count, before_text = own[job]
        after_count, after_text = skipped_lines(stream, tmp_path, job)

        assert after_count == before_count + 1, job
        if job == "agents":
            assert after_text.splitlines()[0] == AGENTS_FIRST_LINE.format(
                rows=16, skipped=before_count + 1
            )
            assert after_text.splitlines()[1:] == before_text.splitlines()[1:]
        else:
            counted = f"{before_count}."
            assert after_text == before_text.replace(
                f"skipped and left out of the totals check: {counted}",
                f"skipped and left out of the totals check: {before_count + 1}.",
            )


# ── metrics forms (CP-971, CP-972, CP-973) ───────────────────────────────────

METRIC_PLACES = ("resourceMetrics", "scopeMetrics", "metrics", "dataPoints", "sum")


def metrics_line(place: str, value) -> str:
    """One `metrics.jsonl` line holding one cost metric with `value` at `place`."""
    point = {"attributes": [attribute("session.id", "s")], "asDouble": 1.0}
    summed = {"dataPoints": [point]}
    metric = {"name": "claude_code.cost.usage", "sum": summed}
    scope = {"metrics": [metric]}
    resource = {"scopeMetrics": [scope]}
    body = {"resourceMetrics": [resource]}
    holders = {
        "resourceMetrics": (body, "resourceMetrics"),
        "scopeMetrics": (resource, "scopeMetrics"),
        "metrics": (scope, "metrics"),
        "dataPoints": (summed, "dataPoints"),
        "sum": (metric, "sum"),
    }
    holder, key = holders[place]
    holder[key] = value
    return json.dumps({"signal": "metrics", "body": body})


def metric_counts(stream: Path, home: Path, job: str) -> tuple[int, str]:
    as_json = run(home, job, stream, "--json")
    as_text = run(home, job, stream)
    assert_finished(as_json)
    assert_finished(as_text)
    return json.loads(as_json.stdout)["unreadable_metric_lines"], as_text.stdout


def states_metric_count(text: str, count: int) -> bool:
    """Whether `text` says `count` lines of `metrics.jsonl` were unreadable: `agents` joins the
    statement to its first line with `also`, `check` prints it alone."""
    return (
        re.search(
            rf"Unreadable lines in metrics\.jsonl, (also )?skipped and left out of the totals "
            rf"check: {count}\.",
            text,
        )
        is not None
    )


def append_metrics_form_and_compare(tmp_path: Path, place: str, value, expected_rise: int) -> None:
    stream = scratch_copy(tmp_path)
    own = {job: metric_counts(stream, tmp_path, job) for job in ("agents", "check")}
    append_line(stream, "metrics.jsonl", metrics_line(place, value))
    for job in ("agents", "check"):
        before_count, before_text = own[job]
        after_count, after_text = metric_counts(stream, tmp_path, job)

        assert after_count == before_count + expected_rise, (job, place, value)
        if expected_rise:
            assert states_metric_count(after_text, before_count + expected_rise)
        else:
            assert after_text == before_text


@pytest.mark.parametrize("value", [0, ""], ids=repr)
@pytest.mark.parametrize("place", METRIC_PLACES)
def test_each_metrics_place_holding_zero_or_an_empty_string_is_counted_by_both_reports(
    place, value, tmp_path
):
    append_metrics_form_and_compare(tmp_path, place, value, 1)


@pytest.mark.parametrize("value", [5, "x"], ids=repr)
@pytest.mark.parametrize("place", METRIC_PLACES)
def test_five_and_x_at_each_metrics_place_are_counted_once_after_the_change(
    place, value, tmp_path
):
    # `5` at all five places and `"x"` at `sum` were counted before this change; `"x"` at the
    # other four places is counted from it.
    append_metrics_form_and_compare(tmp_path, place, value, 1)


def test_counts_are_the_same_under_where_prefix_and_compare(tmp_path):
    stream = scratch_copy(tmp_path)
    append_line(stream, "logs.jsonl", LOG_FORMS["logRecords holds 5"])
    append_line(stream, "metrics.jsonl", metrics_line("resourceMetrics", ""))
    plain = json.loads(run(tmp_path, "agents", stream, "--json").stdout)
    option_sets = [
        ("--where", "session.id=nothing-has-this-id"),
        ("--prefix", "kensai"),
        ("--compare", "kensai.arm", "a", "b"),
        ("--where", "session.id=x", "--prefix", "kensai", "--compare", "kensai.arm", "a", "b"),
    ]
    for options in option_sets:
        done = run(tmp_path, "agents", stream, "--json", *options)
        assert_finished(done)
        document = json.loads(done.stdout)

        assert document["skipped_lines"] == plain["skipped_lines"]
        assert document["unreadable_metric_lines"] == plain["unreadable_metric_lines"] == 1

    checked = run(tmp_path, "check", stream, "--json")
    assert_finished(checked)
    assert json.loads(checked.stdout)["skipped_lines"] == plain["skipped_lines"]
    assert json.loads(checked.stdout)["unreadable_metric_lines"] == 1


def test_counts_survive_a_stream_with_no_cost_point_left_after_the_rejection(tmp_path):
    stream = scratch_copy(tmp_path)
    (stream / "metrics.jsonl").write_text(metrics_line("sum", 0) + "\n", encoding="utf-8")

    done = run(tmp_path, "agents", stream, "--json", "--where", "session.id=nothing")

    assert_finished(done)
    assert json.loads(done.stdout)["unreadable_metric_lines"] == 1


# ── what each report states when a file cannot be read (CP-962 to CP-968) ────

IS_A_DIRECTORY = "Is a directory"
JOBS = ("agents", "check")


def make_directory_at(stream: Path, file_name: str) -> None:
    """Make the file unreadable by putting a directory at its path, which holds under root too."""
    path = stream / file_name
    if path.is_dir():
        return
    path.unlink(missing_ok=True)
    path.mkdir()


def metrics_unreadable_with_one_bad_log_line(tmp_path: Path) -> Path:
    """`metrics.jsonl` is a directory; `logs.jsonl` holds the copy's one unreadable line."""
    stream = scratch_copy(tmp_path, "metrics-unreadable")
    make_directory_at(stream, "metrics.jsonl")
    return stream


def logs_unreadable_with_one_bad_metrics_line(tmp_path: Path) -> Path:
    """`logs.jsonl` is a directory; `metrics.jsonl` holds one line that is not JSON."""
    stream = scratch_copy(tmp_path, "logs-unreadable")
    make_directory_at(stream, "logs.jsonl")
    append_line(stream, "metrics.jsonl", "this is not json")
    return stream


# The coverage line, as `change_text.md` gives it, for the examples below. Test data, copied.
LINE_METRICS_NOT_READ = (
    "Coverage: 1 of 2 files read. Not read: metrics.jsonl (Is a directory). "
    "Unreadable lines in logs.jsonl: 1."
)
LINE_LOGS_NOT_READ = (
    "Coverage: 1 of 2 files read. Not read: logs.jsonl (Is a directory). "
    "Unreadable lines in metrics.jsonl: 1."
)
LINE_BOTH_NOT_READ = (
    "Coverage: 0 of 2 files read. Not read: logs.jsonl (Is a directory) and "
    "metrics.jsonl (Is a directory). Unreadable lines: 0."
)
LINE_LOGS_NOT_READ_METRICS_ABSENT = (
    "Coverage: 0 of 2 files read. Not read: logs.jsonl (Is a directory). "
    "No metrics.jsonl was found. Unreadable lines: 0."
)


def entry(file_name: str, state: str = "unopenable", reason: str | None = IS_A_DIRECTORY) -> dict:
    return {"file": file_name, "state": state, "reason": reason}


def json_document(done: subprocess.CompletedProcess[str]) -> dict:
    """The one JSON document a run printed: the whole of its standard output."""
    assert_finished(done)
    return json.loads(done.stdout)


def assert_states_coverage(
    stream: Path, home: Path, job: str, *, line: str, coverage: dict
) -> tuple[str, dict]:
    """`job` in text and in `--json` on `stream`: exit 0, empty stderr, the coverage line last in
    text and the `coverage` member last in the one JSON document. Returns both outputs."""
    as_text = base_command_result(run(home, job, stream))
    assert_finished(as_text)
    assert as_text.stdout.endswith("\n")
    assert as_text.stdout.splitlines()[-1] == line
    document = json_document(base_command_result(run(home, job, stream, "--json")))
    assert list(document)[-1] == "coverage"
    assert document["coverage"] == coverage
    return as_text.stdout, document


@pytest.mark.parametrize("job", JOBS)
def test_metrics_unreadable_with_one_unreadable_log_line_states_all_three_facts(job, tmp_path):
    stream = metrics_unreadable_with_one_bad_log_line(tmp_path)

    text, document = assert_states_coverage(
        stream,
        tmp_path,
        job,
        line=LINE_METRICS_NOT_READ,
        coverage={
            "files_read": 1,
            "files_not_read": [entry("metrics.jsonl")],
            "unreadable_records": 1,
        },
    )

    # Everything the report printed before is still printed, and `metrics.jsonl` is still stated.
    assert "could not read it: Is a directory" in text
    assert document["metrics_file"]["state"] == "unopenable"
    assert document["metrics_file"]["reason"] == IS_A_DIRECTORY
    assert document["skipped_lines"] == 1


@pytest.mark.parametrize("job", JOBS)
def test_logs_unreadable_with_one_unreadable_metrics_line_states_all_three_facts_and_prints_no_rows(  # noqa: E501
    job, tmp_path
):
    stream = logs_unreadable_with_one_bad_metrics_line(tmp_path)

    text, document = assert_states_coverage(
        stream,
        tmp_path,
        job,
        line=LINE_LOGS_NOT_READ,
        coverage={
            "files_read": 1,
            "files_not_read": [entry("logs.jsonl")],
            "unreadable_records": 1,
        },
    )

    assert "agent row(s)" not in text and "Totals check" not in text
    assert list(document) == ["state", "directory", "message", "reason", "coverage"]
    assert document["state"] == "unopenable"
    assert len(text.splitlines()) == 2  # the statement the report always made, and the line


@pytest.mark.parametrize("job", JOBS)
def test_both_files_unreadable_states_zero_read_both_reasons_logs_first_and_count_zero(
    job, tmp_path
):
    stream = scratch_copy(tmp_path, "both")
    make_directory_at(stream, "logs.jsonl")
    make_directory_at(stream, "metrics.jsonl")

    assert_states_coverage(
        stream,
        tmp_path,
        job,
        line=LINE_BOTH_NOT_READ,
        coverage={
            "files_read": 0,
            "files_not_read": [entry("logs.jsonl"), entry("metrics.jsonl")],
            "unreadable_records": 0,
        },
    )


@pytest.mark.parametrize("job", JOBS)
def test_unreadable_logs_with_absent_metrics_names_logs_with_its_reason_and_metrics_as_not_there(
    job, tmp_path
):
    stream = scratch_copy(tmp_path, "absent")
    make_directory_at(stream, "logs.jsonl")
    (stream / "metrics.jsonl").unlink()

    assert_states_coverage(
        stream,
        tmp_path,
        job,
        line=LINE_LOGS_NOT_READ_METRICS_ABSENT,
        coverage={
            "files_read": 0,
            "files_not_read": [entry("logs.jsonl"), entry("metrics.jsonl", "nothing_received", None)],
            "unreadable_records": 0,
        },
    )


@pytest.mark.parametrize("job", JOBS)
def test_empty_readable_metrics_beside_unreadable_logs_counts_one_file_read(job, tmp_path):
    stream = scratch_copy(tmp_path, "empty-metrics")
    make_directory_at(stream, "logs.jsonl")
    (stream / "metrics.jsonl").write_text("", encoding="utf-8")

    document = json_document(base_command_result(run(tmp_path, job, stream, "--json")))

    assert document["coverage"] == {
        "files_read": 1,
        "files_not_read": [entry("logs.jsonl")],
        "unreadable_records": 0,
    }


@pytest.mark.parametrize("job", JOBS)
def test_text_and_json_state_the_same_facts_and_unreadable_records_equals_the_two_counts(
    job, tmp_path
):
    stream = metrics_unreadable_with_one_bad_log_line(tmp_path)
    append_line(stream, "logs.jsonl", LOG_FORMS["logRecords holds 5"])

    text = base_command_result(run(tmp_path, job, stream))
    document = json_document(base_command_result(run(tmp_path, job, stream, "--json")))

    assert document["skipped_lines"] == 2 and document["unreadable_metric_lines"] == 0
    assert document["coverage"]["unreadable_records"] == (
        document["skipped_lines"] + document["unreadable_metric_lines"]
    )
    assert text.stdout.splitlines()[-1] == LINE_METRICS_NOT_READ.replace("logs.jsonl: 1", "logs.jsonl: 2")


# Arrangements where no file cannot be read, and neither form gains a byte (CP-968, Examples 6-7).
NO_COVERAGE_ARRANGEMENTS = {
    "both read": lambda stream: None,
    "both read, metrics empty": lambda stream: (stream / "metrics.jsonl").write_text(""),
    "both read, damaged": lambda stream: append_line(stream, "logs.jsonl", "{not json"),
    "logs read, metrics absent": lambda stream: (stream / "metrics.jsonl").unlink(),
    "logs absent, metrics read": lambda stream: (stream / "logs.jsonl").unlink(),
    "logs absent, metrics absent": lambda stream: [
        (stream / "logs.jsonl").unlink(),
        (stream / "metrics.jsonl").unlink(),
    ],
    "logs absent, metrics unreadable": lambda stream: [
        (stream / "logs.jsonl").unlink(),
        make_directory_at(stream, "metrics.jsonl"),
    ],
}


@pytest.mark.parametrize("arrangement", sorted(NO_COVERAGE_ARRANGEMENTS))
@pytest.mark.parametrize("job", JOBS)
def test_no_byte_is_added_when_no_file_cannot_be_read(job, arrangement, tmp_path):
    stream = scratch_copy(tmp_path)
    NO_COVERAGE_ARRANGEMENTS[arrangement](stream)

    as_text = base_command_result(run(tmp_path, job, stream))
    as_json = base_command_result(run(tmp_path, job, stream, "--json"))

    assert_finished(as_text)
    assert "Coverage:" not in as_text.stdout
    assert "coverage" not in json_document(as_json)
    if arrangement.startswith("logs absent"):
        # Absent logs never read `metrics.jsonl`: nothing about it appears, even when unreadable.
        assert "could not read it" not in as_text.stdout


# ── composes with the other notices, in order (CP-962, CP-966) ───────────────


def request_line(session: str, *, cost: float = 0.5, **attributes: dict) -> str:
    """One `logs.jsonl` line holding one request of `session`; `attributes` are further OTLP
    attributes by key, each given as the OTLP value."""
    record = [
        attribute("event.name", "api_request"),
        attribute("session.id", session),
        {"key": "cost_usd", "value": {"doubleValue": cost}},
        {"key": "model", "value": {"stringValue": "claude-a"}},
        *({"key": key, "value": value} for key, value in attributes.items()),
    ]
    scope = {"logRecords": [{"attributes": record}]}
    return logs_line({"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]})


def stream_with_notices(tmp_path: Path) -> Path:
    """A directory whose `metrics.jsonl` is unreadable, and whose logs leave session B out (costs
    that cannot be added), read past a structured model on A and a structured row key on C."""
    stream = tmp_path / "notices"
    stream.mkdir()
    lines = [
        request_line("A", model={"stringValue": ["m"]}),
        request_line("B", cost=1e308),
        request_line("B", cost=1e308),
        request_line("C", **{"workflow.run_id": {"stringValue": ["x"]}}),
    ]
    (stream / "logs.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    make_directory_at(stream, "metrics.jsonl")
    return stream


NOTICE_MEMBERS = ("left_out_sessions", "models_not_used", "row_keys_not_used")


@pytest.mark.parametrize("job", JOBS)
def test_coverage_composes_with_a_recovered_session_model_and_key_notices_and_keeps_every_other_line_and_member_in_order(  # noqa: E501
    job, tmp_path
):
    stream = stream_with_notices(tmp_path)

    document = json_document(base_command_result(run(tmp_path, job, stream, "--json")))
    as_text = base_command_result(run(tmp_path, job, stream))

    assert_finished(as_text)
    names = list(document)
    assert [name for name in names if name in NOTICE_MEMBERS] == list(NOTICE_MEMBERS)
    assert names[-1] == "coverage"
    assert names.index("left_out_sessions") < names.index("models_not_used")
    assert names.index("models_not_used") < names.index("row_keys_not_used")
    assert document["coverage"]["files_not_read"] == [entry("metrics.jsonl")]
    lines = as_text.stdout.splitlines()
    assert lines[-1].startswith("Coverage: ")
    assert sum(line.startswith("Coverage: ") for line in lines) == 1
    left_out = next(n for n, line in enumerate(lines) if "Session B's requests are left out" in line)
    models = next(n for n, line in enumerate(lines) if "some of their models are not text" in line)
    keys = next(n for n, line in enumerate(lines) if "could not use some requests' " in line)
    assert left_out < models < keys < len(lines) - 1


# ── the whole-coverage statement and member, on every report (CP-1022 to CP-1035) ────────────────
#
# The expected words are `change_text.md`'s, copied here as test data. No expectation below is
# captured from the code under test.

FIGURES = "Files read: {files}. Records read: {records}. Unreadable lines: {unreadable}."
BOTH_READ = (
    "ka-telemetry read logs.jsonl and metrics.jsonl to their end, so no file was left unread."
)
ALL_READ = "Everything the figures above come from was read, with no line unreadable."
PARTIAL = "The figures above leave out what this report could not read."
NOTHING_THERE = "nothing was there when ka-telemetry went to read it"
NOTHING_LOOKED = "nothing was there when ka-telemetry looked for it"
NOT_CHECKED = (
    "ka-telemetry did not read it, because a cost metric is only checked against the costs of "
    "requests, and this directory holds no requests"
)

REFERENCE_STATEMENT = [FIGURES.format(files=2, records=33, unreadable=1), BOTH_READ, PARTIAL]
CLEAN_STATEMENT = [FIGURES.format(files=2, records=33, unreadable=0), BOTH_READ, ALL_READ]
PARTIAL_STATEMENT = [
    FIGURES.format(files=1, records=26, unreadable=1),
    "ka-telemetry read logs.jsonl to its end.",
    "Not read: metrics.jsonl — ka-telemetry could not read it: Is a directory.",
    PARTIAL,
]
SECOND_PARTIAL_STATEMENT = [
    FIGURES.format(files=1, records=7, unreadable=1),
    "ka-telemetry read metrics.jsonl to its end.",
    "Not read: logs.jsonl — ka-telemetry could not read it: Is a directory.",
    PARTIAL,
]
BOTH_DIRECTORIES_STATEMENT = [
    FIGURES.format(files=0, records=0, unreadable=0),
    "Not read: logs.jsonl — ka-telemetry could not read it: Is a directory.",
    "Not read: metrics.jsonl — ka-telemetry could not read it: Is a directory. "
    "Run this command again once it can be read.",
    PARTIAL,
]
LOGS_ALONE_STATEMENT = [
    FIGURES.format(files=1, records=26, unreadable=1),
    "ka-telemetry read logs.jsonl to its end.",
    f"Not read: metrics.jsonl — {NOTHING_THERE}.",
    PARTIAL,
]
EMPTY_DIRECTORY_STATEMENT = [
    FIGURES.format(files=0, records=0, unreadable=0),
    f"Not read: logs.jsonl — {NOTHING_THERE}.",
    f"Not read: metrics.jsonl — {NOTHING_LOOKED}.",
]
METRICS_ONLY_STATEMENT = [
    FIGURES.format(files=0, records=0, unreadable=0),
    f"Not read: logs.jsonl — {NOTHING_THERE}.",
    f"Not read: metrics.jsonl — {NOT_CHECKED}.",
]

COVERAGE_KEYS = ["files_read", "records_read", "files_not_read", "unreadable_lines"]
NEEDS_A_NORMAL_USER = pytest.mark.skipif(
    hasattr(__import__("os"), "geteuid") and __import__("os").geteuid() == 0,
    reason="root reads a file whatever its mode",
)


def clean_copy(tmp_path: Path) -> Path:
    """The reference stream with line 2 of `logs.jsonl`, its one unreadable line, removed."""
    stream = scratch_copy(tmp_path, "clean")
    path = stream / "logs.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    del lines[1]
    path.write_text("".join(lines), encoding="utf-8")
    return stream


def partial_copy(tmp_path: Path) -> Path:
    return metrics_unreadable_with_one_bad_log_line(tmp_path)


def second_partial_copy(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "second-partial")
    make_directory_at(stream, "logs.jsonl")
    append_line(stream, "metrics.jsonl", "not json")
    return stream


def reference_stream(tmp_path: Path) -> Path:
    return REFERENCE_STREAM


def empty_directory(tmp_path: Path) -> Path:
    stream = tmp_path / "empty"
    stream.mkdir()
    return stream


def metrics_only_file(tmp_path: Path) -> Path:
    stream = tmp_path / "metrics-only-file"
    stream.mkdir()
    shutil.copy(REFERENCE_STREAM / "metrics.jsonl", stream / "metrics.jsonl")
    return stream


def metrics_only_directory(tmp_path: Path) -> Path:
    stream = tmp_path / "metrics-only-directory"
    stream.mkdir()
    (stream / "metrics.jsonl").mkdir()
    return stream


def metrics_only_denied(tmp_path: Path) -> Path:
    stream = metrics_only_file(tmp_path)
    (stream / "metrics.jsonl").chmod(0)
    return stream


def statement_of(stdout: str) -> list[str]:
    """The statement a text report ends with: from its one figures line to the last line."""
    lines = stdout.splitlines()
    starts = [n for n, line in enumerate(lines) if line.startswith("Files read: ")]
    assert len(starts) == 1, f"the statement is printed once, found {len(starts)}"
    return lines[starts[0] :]


TEXT_INPUTS = {
    "clean copy": (clean_copy, CLEAN_STATEMENT),
    "reference": (reference_stream, REFERENCE_STATEMENT),
    "partial copy": (partial_copy, PARTIAL_STATEMENT),
    "second partial copy": (second_partial_copy, SECOND_PARTIAL_STATEMENT),
}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(TEXT_INPUTS))
def test_text_states_coverage_on_clean_reference_and_two_partial_inputs(job, name, tmp_path):
    make, statement = TEXT_INPUTS[name]
    stream = make(tmp_path)

    done = run(tmp_path, job, stream)

    assert_finished(done)
    assert statement_of(done.stdout) == statement
    assert done.stdout.splitlines()[-len(statement) :] == statement
    assert "Coverage:" not in done.stdout
    if job == "agents":
        first = done.stdout.splitlines()[0]
        if name != "second partial copy":
            skipped = 0 if name == "clean copy" else 1
            assert first == f"16 agent row(s), {skipped} unreadable line(s) skipped."


JSON_INPUTS = {
    "reference": (
        reference_stream,
        {"files_read": 2, "records_read": 33, "files_not_read": [], "unreadable_lines": 1},
    ),
    "clean copy": (
        clean_copy,
        {"files_read": 2, "records_read": 33, "files_not_read": [], "unreadable_lines": 0},
    ),
    "partial copy": (
        partial_copy,
        {
            "files_read": 1,
            "records_read": 26,
            "files_not_read": [{"file": "metrics.jsonl", "reason": "Is a directory"}],
            "unreadable_lines": 1,
        },
    ),
    "second partial copy": (
        second_partial_copy,
        {
            "files_read": 1,
            "records_read": 7,
            "files_not_read": [{"file": "logs.jsonl", "reason": "Is a directory"}],
            "unreadable_lines": 1,
        },
    ),
    "empty directory": (
        empty_directory,
        {
            "files_read": 0,
            "records_read": 0,
            "files_not_read": [
                {"file": "logs.jsonl", "reason": NOTHING_THERE},
                {"file": "metrics.jsonl", "reason": NOTHING_LOOKED},
            ],
            "unreadable_lines": 0,
        },
    ),
}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(JSON_INPUTS))
def test_json_carries_exact_four_key_coverage_last(job, name, tmp_path):
    make, expected = JSON_INPUTS[name]
    stream = make(tmp_path)
    opening = _matrix_document(name, job, stream)

    document = json_document(run(tmp_path, job, stream, "--json"))

    _assert_whole_report(document, opening, expected)
    assert "coverage" in document
    assert list(document)[-1] == "coverage"
    assert document["coverage"] == expected
    assert list(document["coverage"]) == COVERAGE_KEYS
    assert all(list(item) == ["file", "reason"] for item in document["coverage"]["files_not_read"])
    assert [item["file"] for item in document["coverage"]["files_not_read"]] == sorted(
        (item["file"] for item in expected["files_not_read"]),
        key=("logs.jsonl", "metrics.jsonl").index
    )
    assert "unreadable_records" not in document["coverage"]
    assert "state" not in document["coverage"]
    if name == "empty directory":
        assert list(document)[:-1] == ["state", "directory", "message", "checks"]
    elif name != "second partial copy":  # its document is the could-not-read one, with no counts
        assert "skipped_lines" in document


def text_facts(stdout: str) -> dict:
    """Figures and reasons read off a text statement: the words after `Not read: {file} — `, with
    the full stop and the next action cut, and the could-not-read prefix cut."""
    lines = statement_of(stdout)
    figures = re.fullmatch(
        r"Files read: (\d+)\. Records read: (\d+)\. Unreadable lines: (\d+)\.", lines[0]
    )
    assert figures, lines[0]
    reasons = []
    for line in lines[1:]:
        found = re.fullmatch(r"Not read: (\S+) — (.*)", line)
        if not found:
            continue
        rest = found.group(2).removesuffix(" Run this command again once it can be read.")
        rest = rest.removesuffix(".").removeprefix("ka-telemetry could not read it: ")
        reasons.append({"file": found.group(1), "reason": rest})
    files, records, unreadable = map(int, figures.groups())
    return {
        "files_read": files,
        "records_read": records,
        "files_not_read": reasons,
        "unreadable_lines": unreadable,
    }


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(JSON_INPUTS))
def test_text_and_json_state_the_same_facts_and_reasons(job, name, tmp_path):
    make, _ = JSON_INPUTS[name]
    stream = make(tmp_path)

    as_text = run(tmp_path, job, stream)
    document = json_document(run(tmp_path, job, stream, "--json"))

    assert_finished(as_text)
    assert text_facts(as_text.stdout) == document["coverage"]


def reason_of(done_json: dict, file_name: str) -> str | None:
    for item in done_json["coverage"]["files_not_read"]:
        if item["file"] == file_name:
            return item["reason"]
    return None


def both_directories(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "both-directories")
    make_directory_at(stream, "logs.jsonl")
    make_directory_at(stream, "metrics.jsonl")
    return stream


def logs_failed_metrics_absent(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "logs-failed-metrics-absent")
    make_directory_at(stream, "logs.jsonl")
    (stream / "metrics.jsonl").unlink()
    return stream


def logs_read_metrics_absent(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "logs-read-metrics-absent")
    (stream / "metrics.jsonl").unlink()
    return stream


def metrics_denied(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "metrics-denied")
    (stream / "metrics.jsonl").chmod(0)
    return stream


def logs_denied(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "logs-denied")
    (stream / "logs.jsonl").chmod(0)
    return stream


def logs_behind_a_locked_directory(tmp_path: Path) -> Path:
    stream = scratch_copy(tmp_path, "logs-uninspectable")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "logs.jsonl").write_text("{}\n", encoding="utf-8")
    locked.chmod(0)
    (stream / "logs.jsonl").unlink()
    (stream / "logs.jsonl").symlink_to(locked / "logs.jsonl")
    return stream


def restore_modes(tmp_path: Path) -> None:
    for path in tmp_path.rglob("*"):
        try:
            path.chmod(0o755 if path.is_dir() else 0o644)
        except OSError:
            pass


UNREADABLE_CASES = {
    "both directories": (both_directories, BOTH_DIRECTORIES_STATEMENT, 0, False),
    "logs failed, metrics absent": (
        logs_failed_metrics_absent,
        [
            FIGURES.format(files=0, records=0, unreadable=0),
            "Not read: logs.jsonl — ka-telemetry could not read it: Is a directory.",
            f"Not read: metrics.jsonl — {NOTHING_THERE}.",
            PARTIAL,
        ],
        0,
        False,
    ),
    "logs read, metrics absent": (logs_read_metrics_absent, LOGS_ALONE_STATEMENT, 1, False),
    "metrics denied": (
        metrics_denied,
        [
            FIGURES.format(files=1, records=26, unreadable=1),
            "ka-telemetry read logs.jsonl to its end.",
            "Not read: metrics.jsonl — ka-telemetry could not read it: Permission denied.",
            PARTIAL,
        ],
        1,
        True,
    ),
    "logs denied": (
        logs_denied,
        [
            FIGURES.format(files=1, records=7, unreadable=0),
            "ka-telemetry read metrics.jsonl to its end.",
            "Not read: logs.jsonl — ka-telemetry could not read it: Permission denied.",
            PARTIAL,
        ],
        1,
        True,
    ),
    "logs uninspectable": (
        logs_behind_a_locked_directory,
        [
            FIGURES.format(files=1, records=7, unreadable=0),
            "ka-telemetry read metrics.jsonl to its end.",
            "Not read: logs.jsonl — ka-telemetry could not read it: Permission denied.",
            PARTIAL,
        ],
        1,
        True,
    ),
}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(UNREADABLE_CASES))
def test_unreadable_states_keep_their_documents_and_name_each_unread_file(job, name, tmp_path):
    make, statement, files_read, needs_user = UNREADABLE_CASES[name]
    if needs_user and hasattr(__import__("os"), "geteuid") and __import__("os").geteuid() == 0:
        pytest.skip("root reads a file whatever its mode")
    stream = make(tmp_path)
    try:
        as_text = run(tmp_path, job, stream)
        document = json_document(run(tmp_path, job, stream, "--json"))
    finally:
        restore_modes(tmp_path)

    assert_finished(as_text)
    assert statement_of(as_text.stdout) == statement
    assert "Coverage:" not in as_text.stdout and ALL_READ not in as_text.stdout
    assert document["coverage"]["files_read"] == files_read
    assert text_facts(as_text.stdout) == document["coverage"]
    if name.startswith("logs ") and name != "logs read, metrics absent":
        # `logs.jsonl` could not be read: its document keeps its state, message and reason.
        assert list(document) == ["state", "directory", "message", "reason", "coverage"]
        assert document["state"] in ("unopenable", "uninspectable")
    elif name == "both directories":
        assert list(document) == ["state", "directory", "message", "reason", "coverage"]
    else:
        assert "metrics_file" in document and "state" not in document["coverage"]


NOTHING_RECEIVED_BASE_PREFIX = "No stream at "


NOTHING_INPUTS = {
    "empty directory": (empty_directory, EMPTY_DIRECTORY_STATEMENT, False),
    "metrics-only file": (metrics_only_file, METRICS_ONLY_STATEMENT, False),
    "metrics-only directory": (metrics_only_directory, METRICS_ONLY_STATEMENT, False),
    "metrics-only denied file": (metrics_only_denied, METRICS_ONLY_STATEMENT, True),
}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(NOTHING_INPUTS))
def test_nothing_received_keeps_four_lines_and_adds_coverage(job, name, tmp_path):
    make, statement, needs_user = NOTHING_INPUTS[name]
    if needs_user and hasattr(__import__("os"), "geteuid") and __import__("os").geteuid() == 0:
        pytest.skip("root reads a file whatever its mode")
    stream = make(tmp_path)
    try:
        as_text = run(tmp_path, job, stream)
        document = json_document(run(tmp_path, job, stream, "--json"))
    finally:
        restore_modes(tmp_path)

    assert_finished(as_text)
    lines = as_text.stdout.splitlines()
    assert len(lines) == 4 + len(statement)
    assert lines[0].startswith(NOTHING_RECEIVED_BASE_PREFIX)
    assert lines[1] == "This directory holds no requests received from Claude Code yet."
    assert lines[2].startswith("Check ") and lines[3].startswith("Check ")
    assert lines[4:] == statement
    assert list(document) == ["state", "directory", "message", "checks", "coverage"]
    assert document["state"] == "nothing_received"
    assert document["coverage"]["files_read"] == 0
    assert text_facts(as_text.stdout) == document["coverage"]


EMPTY_AND_UNREADABLE = {
    "empty logs beside metrics": ("", None, (2, 7, 0, [])),
    "empty logs, no metrics": ("", "absent", (1, 0, 0, ["metrics.jsonl"])),
    "empty logs beside failing metrics": ("", "directory", (1, 0, 0, ["metrics.jsonl"])),
    "all-unreadable logs": ("not json\n[1]\n", None, (2, 7, 2, [])),
    "empty metrics": (None, "", (2, 26, 1, [])),
    "all-unreadable metrics": (None, "x\ny\n", (2, 26, 3, [])),
}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("name", sorted(EMPTY_AND_UNREADABLE))
def test_empty_and_all_unreadable_files_are_read_files(job, name, tmp_path):
    logs_text, metrics_text, (files_read, records, unreadable, not_read) = EMPTY_AND_UNREADABLE[
        name
    ]
    stream = scratch_copy(tmp_path)
    if logs_text is not None:
        (stream / "logs.jsonl").write_text(logs_text, encoding="utf-8")
    if metrics_text == "absent":
        (stream / "metrics.jsonl").unlink()
    elif metrics_text == "directory":
        make_directory_at(stream, "metrics.jsonl")
    elif metrics_text is not None:
        (stream / "metrics.jsonl").write_text(metrics_text, encoding="utf-8")

    as_text = run(tmp_path, job, stream)
    document = json_document(run(tmp_path, job, stream, "--json"))

    assert_finished(as_text)
    assert "Coverage:" not in as_text.stdout
    assert {
        "files_read": document["coverage"]["files_read"],
        "records_read": document["coverage"]["records_read"],
        "unreadable_lines": document["coverage"]["unreadable_lines"],
        "not_read": [item["file"] for item in document["coverage"]["files_not_read"]],
    } == {
        "files_read": files_read,
        "records_read": records,
        "unreadable_lines": unreadable,
        "not_read": not_read,
    }
    assert text_facts(as_text.stdout) == document["coverage"]
    if logs_text == "":
        # An empty `logs.jsonl` is a read file with no records, not a missing one.
        assert "Not read: logs.jsonl" not in as_text.stdout
        if job == "agents":
            assert as_text.stdout.splitlines()[0] == "0 agent row(s), 0 unreadable line(s) skipped."


COVERAGE_OPTIONS = [
    (),
    ("--where", "session.id=6547733b-af89-40a8-a524-2df28af94cae"),
    ("--where", "session.id=nothing-matches-this"),
    ("--prefix", "kensai"),
    ("--compare", "kensai.arm", "two-arms-inline", "two-arms-subagent"),
    (
        "--prefix",
        "kensai",
        "--where",
        "session.id=6547733b-af89-40a8-a524-2df28af94cae",
        "--compare",
        "kensai.arm",
        "two-arms-inline",
        "two-arms-subagent",
    ),
]


@pytest.mark.parametrize("name", ["clean copy", "partial copy", "reference"])
def test_coverage_is_invariant_under_where_prefix_and_compare(name, tmp_path):
    make, statement = TEXT_INPUTS[name]
    stream = make(tmp_path)

    for options in COVERAGE_OPTIONS:
        as_text = run(tmp_path, "agents", stream, *options)
        document = json_document(run(tmp_path, "agents", stream, "--json", *options))
        assert_finished(as_text)
        assert statement_of(as_text.stdout) == statement, options
        assert document["coverage"] == json_document(run(tmp_path, "agents", stream, "--json"))[
            "coverage"
        ], options


@pytest.mark.parametrize("job", JOBS)
def test_usage_error_prints_no_coverage(job, tmp_path):
    done = run(tmp_path, job, REFERENCE_STREAM, "--bogus")

    assert done.returncode == 2
    assert done.stdout == ""
    assert "unrecognized arguments: --bogus" in done.stderr
    assert "Files read" not in done.stderr and "coverage" not in done.stderr.lower()
    if job == "agents":
        refused = run(tmp_path, "agents", REFERENCE_STREAM, "--where", "no-equals-sign")
        assert refused.returncode != 0 and refused.stdout == ""


def base_output(printed: str, directory: Path | None) -> str:
    """CP-1037: validate the addition against the scratch sources, then compare all old bytes.

    Rejection counts remain independently pinned by each caller's original assertions. Source
    line counts are read from the fixture rather than selected rows or the coverage under test.
    The legacy failed-file statement/member is restored solely for the pre-existing oracle.
    """
    is_json = printed.startswith("{")
    document = json.loads(printed) if is_json else None
    if directory is None:
        if document is not None and "directory" in document:
            directory = Path(document["directory"])
        else:
            found = re.search(r"No stream at (.+) — no logs.jsonl there\.", printed)
            assert found, "the comparison must name its scratch source"
            directory = Path(found.group(1))
    actual = document["coverage"] if is_json else text_facts(printed)
    assert list(actual) == COVERAGE_KEYS
    assert all(type(actual[key]) is int for key in (
        "files_read", "records_read", "unreadable_lines"
    ))
    assert all(list(item) == ["file", "reason"] for item in actual["files_not_read"])
    outcomes = {}
    for name in ("logs.jsonl", "metrics.jsonl"):
        path = Path(directory) / name
        if name == "metrics.jsonl" and outcomes["logs.jsonl"][0] == "nothing_received":
            try:
                path.stat()
                missing = False
            except (FileNotFoundError, NotADirectoryError):
                missing = True
            except OSError:
                missing = False
            outcomes[name] = ("nothing_received" if missing else "not_read_without_requests", 0,
                              NOTHING_LOOKED if missing else NOT_CHECKED)
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, NotADirectoryError):
            outcomes[name] = ("nothing_received", 0, NOTHING_THERE)
        except OSError as exc:
            try:
                path.stat()
                state = "unopenable"
            except OSError:
                state = "uninspectable"
            outcomes[name] = (state, 0, exc.strerror)
        else:
            outcomes[name] = ("read", sum(bool(line.strip()) for line in lines), None)
    unreadable = actual["unreadable_lines"]
    if document is not None and "skipped_lines" in document:
        assert unreadable == document["skipped_lines"] + document["unreadable_metric_lines"]
    elif not is_json and "agent row(s)," in printed:
        logs_skipped = int(re.search(r"agent row\(s\), (\d+) unreadable", printed).group(1))
        metric_count = re.search(r"Unreadable lines in metrics.jsonl,.*?: (\d+)\.", printed)
        assert unreadable == logs_skipped + (int(metric_count.group(1)) if metric_count else 0)
    elif not is_json and outcomes["logs.jsonl"][0] == "read":
        counts = [re.search(rf"Unreadable lines in {name},.*?: (\d+)\.", printed)
                  for name in ("logs.jsonl", "metrics.jsonl")]
        assert unreadable == sum(int(count.group(1)) if count else 0 for count in counts)
    expected = {
        "files_read": sum(state == "read" for state, _, _ in outcomes.values()),
        "records_read": sum(count for _, count, _ in outcomes.values()) - unreadable,
        "files_not_read": [{"file": name, "reason": reason}
                           for name, (state, _, reason) in outcomes.items() if state != "read"],
        "unreadable_lines": unreadable,
    }
    assert actual == expected
    absent_logs = outcomes["logs.jsonl"][0] == "nothing_received"
    failed = any(state in ("unopenable", "uninspectable") for state, _, _ in outcomes.values())
    legacy_entries = [{"file": name, "state": state,
                       "reason": reason if state in ("unopenable", "uninspectable") else None}
                      for name, (state, _, reason) in outcomes.items() if state != "read"]
    if is_json:
        assert list(document)[-1] == "coverage"
        assert printed == json.dumps(document, indent=2) + "\n"
        del document["coverage"]
        if failed:
            document["coverage"] = {"files_read": actual["files_read"],
                                    "files_not_read": legacy_entries,
                                    "unreadable_records": unreadable}
        return json.dumps(document, indent=2) + "\n"
    statement = [FIGURES.format(files=actual["files_read"], records=actual["records_read"],
                               unreadable=unreadable)]
    read_files = [name for name, (state, _, _) in outcomes.items() if state == "read"]
    if len(read_files) == 2:
        statement.append(BOTH_READ)
    elif read_files:
        statement.append(f"ka-telemetry read {read_files[0]} to its end.")
    for item in actual["files_not_read"]:
        name, reason = item["file"], item["reason"]
        if outcomes[name][0] in ("unopenable", "uninspectable"):
            line = f"Not read: {name} — ka-telemetry could not read it: {reason}."
            if name == "metrics.jsonl" and outcomes["logs.jsonl"][0] != "read":
                line += " Run this command again once it can be read."
        else:
            line = f"Not read: {name} — {reason}."
        statement.append(line)
    if not absent_logs:
        statement.append(ALL_READ if actual["files_read"] == 2 and unreadable == 0 else PARTIAL)
    assert statement_of(printed) == statement
    suffix = "\n".join(statement) + "\n"
    assert printed.endswith(suffix)
    assert printed.count("Files read:") == 1
    base = printed[:-len(suffix)]
    if failed:
        errors = [f"{item['file']} ({item['reason']})" for item in legacy_entries
                  if item["reason"] is not None]
        line = (
            f"Coverage: {actual['files_read']} of 2 files read. "
            f"Not read: {' and '.join(errors)}. "
        )
        if outcomes["metrics.jsonl"][0] == "nothing_received":
            line += "No metrics.jsonl was found. "
        if len(read_files) == 1:
            line += f"Unreadable lines in {read_files[0]}: {unreadable}."
        else:
            line += f"Unreadable lines: {unreadable}."
        base += line + "\n"
    return base


def base_command_output(
    done: subprocess.CompletedProcess[str], *, cwd: Path | None = None,
    home: Path | None = None
) -> str:
    """Validate only agents/check reports; other commands and parser errors keep their bytes."""
    args = list(done.args)
    module_command = "-m" in args and args[args.index("-m") + 1] == "ka_telemetry"
    installed_command = Path(str(args[0])).name == "ka-telemetry"
    if not (module_command or installed_command):
        return done.stdout
    if done.returncode != 0 or "--help" in args or not any(
        job in args for job in JOBS
    ):
        return done.stdout
    if "--dir" in args:
        directory = Path(args[args.index("--dir") + 1])
    else:
        directory = home / ".ka-telemetry" if home is not None else None
    if directory is not None and str(directory).startswith("~"):
        directory = None
    if directory is not None and not directory.is_absolute():
        assert cwd is not None, "a relative source needs the command's working directory"
        directory = cwd / directory
    return base_output(done.stdout, directory)


def base_command_result(
    done: subprocess.CompletedProcess[str], *, cwd: Path | None = None, current: bool = True,
    home: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Keep exit/stderr/argv intact while validating the sole CP-1037 output addition."""
    if not current:
        return done
    return subprocess.CompletedProcess(
        done.args, done.returncode, base_command_output(done, cwd=cwd, home=home), done.stderr
    )


def base_document(document: dict, directory: Path) -> dict:
    """The exact prior document, after validating the ordered addition against its source."""
    return json.loads(base_output(json.dumps(document, indent=2) + "\n", directory))


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("damage", ["records", "unreadable", "file", "duplicate", "missing"])
def test_base_comparison_rejects_a_changed_coverage_addition(job, as_json, damage, tmp_path):
    stream = reference_stream(tmp_path)
    done = run(tmp_path, job, stream, *(["--json"] if as_json else []))
    assert_finished(done)
    base_output(done.stdout, stream)
    if as_json:
        document = json.loads(done.stdout)
        if damage == "records":
            document["coverage"]["records_read"] += 1
        elif damage == "unreadable":
            document["coverage"]["unreadable_lines"] += 1
        elif damage == "file":
            document["coverage"]["files_not_read"] = [{"file": "logs.jsonl", "reason": "wrong"}]
        elif damage == "missing":
            del document["coverage"]
        damaged = json.dumps(document, indent=2) + "\n"
        if damage == "duplicate":
            damaged = (
                damaged[:-3] + ',\n  "coverage": '
                + json.dumps(document["coverage"]) + "\n}\n"
            )
    else:
        damaged = {
            "records": done.stdout.replace("Records read: 33", "Records read: 34"),
            "unreadable": done.stdout.replace("Unreadable lines: 1.", "Unreadable lines: 2."),
            "file": done.stdout.replace(BOTH_READ, "ka-telemetry read other.jsonl to its end."),
            "duplicate": done.stdout + "\n".join(REFERENCE_STATEMENT) + "\n",
            "missing": done.stdout.replace("\n".join(REFERENCE_STATEMENT) + "\n", ""),
        }[damage]
    with pytest.raises((AssertionError, KeyError)):
        base_output(damaged, stream)


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("damage", ["boolean count", "coverage keys", "entry keys"])
def test_base_comparison_keeps_integer_counts_and_key_order(job, damage, tmp_path):
    stream = partial_copy(tmp_path) if damage == "entry keys" else reference_stream(tmp_path)
    done = run(tmp_path, job, stream, "--json")
    assert_finished(done)
    document = json.loads(done.stdout)
    if damage == "boolean count":
        document["coverage"]["unreadable_lines"] = True
    elif damage == "coverage keys":
        document["coverage"] = dict(reversed(list(document["coverage"].items())))
    else:
        item = document["coverage"]["files_not_read"][0]
        document["coverage"]["files_not_read"][0] = {
            "reason": item["reason"], "file": item["file"]
        }
    with pytest.raises(AssertionError):
        base_output(json.dumps(document, indent=2) + "\n", stream)


_OPENING_COMMIT = (
    "65e98f0efeec9bf964cd284c8610da952e008800"  # test-isolation: allowed — metadata, no history
)
_DIRECTORY_TOKEN = "<<INPUT_DIRECTORY>>"
_CAPTURE_PAIRS = [(name, job, form) for name in JSON_INPUTS for job in JOBS
                  for form in ("text", "json")]


def test_opening_captures_cover_exactly_the_report_matrix():
    captures = _load_opening_captures()
    _validate_opening_captures(captures)
    assert captures["opening_commit"] == _OPENING_COMMIT
    assert len(captures["captures"]) == 20
    for damage in ("missing", "extra", "duplicate", "identity", "source", "builders",
                   "command", "stdout kind", "stderr kind", "status kind"):
        broken = json.loads(json.dumps(captures))
        if damage == "missing":
            broken["captures"].pop()
        elif damage == "extra":
            broken["captures"].append(dict(broken["captures"][0], case="unknown"))
        elif damage == "duplicate":
            broken["captures"].append(broken["captures"][0])
        elif damage == "identity":
            broken["opening_commit"] = "wrong identity"
        elif damage in ("source", "builders"):
            broken["provenance"][damage] = "wrong provenance"
        elif damage == "command":
            broken["captures"][0]["argv"].append("--wrong")
        else:
            field = {"stdout kind": "stdout", "stderr kind": "stderr",
                     "status kind": "returncode"}[damage]
            broken["captures"][0][field] = False
        with pytest.raises(AssertionError):
            _validate_opening_captures(broken)


def test_opening_expectations_do_not_depend_on_actual_reports(tmp_path):
    first = _opening_result("empty directory", "check", "json", tmp_path)
    second = _opening_result("empty directory", "check", "json", tmp_path)
    actual = json.loads(first["stdout"])
    actual["message"] = "damaged actual"
    first["stdout"] = "damaged expectation instance"
    assert second == _opening_result("empty directory", "check", "json", tmp_path)
    assert json.loads(second["stdout"])["message"] != actual["message"]


@pytest.mark.parametrize("name,job,form", _CAPTURE_PAIRS)
def test_opening_directory_slots_bind_every_declared_occurrence(name, job, form, tmp_path):
    capture = _capture_for(_load_opening_captures(), name, job, form)
    result = _instantiate_capture(capture, tmp_path)
    assert _DIRECTORY_TOKEN not in result["stdout"]
    assert len(capture["directory_slots"]) == capture["stdout"].count(_DIRECTORY_TOKEN)
    if not capture["directory_slots"]:
        assert result["stdout"] == capture["stdout"]
    elif form == "json":
        document = json.loads(result["stdout"])
        for slot in capture["directory_slots"]:
            value = document
            for key in slot["path"]:
                value = value[key]
            assert str(tmp_path) in value
    else:
        for slot in capture["directory_slots"]:
            assert str(tmp_path) in result["stdout"].splitlines(keepends=True)[slot["line"]]


@pytest.mark.parametrize("form", ["text", "json"])
@pytest.mark.parametrize("damage", ["missing", "additional", "duplicate", "target", "occurrence",
                                   "unresolved"])
def test_directory_slot_errors_are_rejected(form, damage, tmp_path):
    capture = _capture_for(_load_opening_captures(), "empty directory", "check", form)
    assert capture["directory_slots"]
    if damage == "missing":
        capture["directory_slots"].pop()
    elif damage == "additional":
        capture["directory_slots"].append({"path": ["unknown"], "occurrence": 0}
                                          if form == "json" else {"line": 9999, "occurrence": 0})
    elif damage == "duplicate":
        capture["directory_slots"].append(capture["directory_slots"][0])
    elif damage == "target":
        capture["directory_slots"][0].update({"path": ["coverage"]} if form == "json"
                                             else {"line": 9999})
    elif damage == "occurrence":
        capture["directory_slots"][0]["occurrence"] = 9999
    else:
        capture["stdout"] += _DIRECTORY_TOKEN
    with pytest.raises(AssertionError):
        _instantiate_capture(capture, tmp_path)


@pytest.mark.parametrize("form", ["text", "json"])
def test_directory_binding_keeps_json_escaping_and_raw_output(form, tmp_path):
    directory = tmp_path / "space \"quote\" back\\slash café"
    capture = _capture_for(_load_opening_captures(), "empty directory", "check", form)
    expected = _instantiate_capture(capture, directory)
    replacement = json.dumps(str(directory))[1:-1] if form == "json" else str(directory)
    assert expected["stdout"] == capture["stdout"].replace(_DIRECTORY_TOKEN, replacement)
    if form == "json":
        assert json.loads(expected["stdout"])["directory"] == str(directory)
    repeated = {"form": form, "stderr": "", "returncode": 0}
    repeated["stdout"] = (json.dumps({"message": f"{_DIRECTORY_TOKEN} / {_DIRECTORY_TOKEN}"})
                          if form == "json" else f"{_DIRECTORY_TOKEN} / {_DIRECTORY_TOKEN}\n")
    repeated["directory_slots"] = [dict(path=["message"], occurrence=n) if form == "json"
                                    else dict(line=0, occurrence=n) for n in range(2)]
    bound = _instantiate_capture(repeated, directory)
    assert bound["stdout"].count(replacement) == 2


@pytest.mark.parametrize("name,job,form", _CAPTURE_PAIRS)
def test_complete_command_results_equal_opening_captures(name, job, form, tmp_path):
    stream = JSON_INPUTS[name][0](tmp_path)
    expected = _opening_result(name, job, form, stream)
    done = run(tmp_path, job, stream, *(["--json"] if form == "json" else []))
    _assert_command_result(done, expected)


@pytest.mark.parametrize("form", ["text", "json"])
@pytest.mark.parametrize("damage", ["word", "whitespace", "directory", "stderr", "status",
                                   "coverage"])
def test_complete_command_comparison_rejects_non_directory_damage(form, damage, tmp_path):
    expected = _opening_result("empty directory", "check", form, tmp_path)
    done = subprocess.CompletedProcess([], expected["returncode"], expected["stdout"],
                                       expected["stderr"])
    _assert_command_result(done, expected)
    if damage == "word":
        done.stdout = done.stdout.replace("no requests received", "some requests received")
    elif damage == "whitespace":
        done.stdout += " "
    elif damage == "directory":
        replacement = json.dumps(str(tmp_path))[1:-1] if form == "json" else str(tmp_path)
        done.stdout = done.stdout.replace(replacement, "wrong directory", 1)
    elif damage == "stderr":
        done.stderr = "unexpected error"
    elif damage == "status":
        done.returncode = 1
    elif form == "json":
        document = json.loads(done.stdout)
        del document["coverage"]
        done.stdout = json.dumps(document, indent=2) + "\n"
    else:
        done.stdout = done.stdout[:done.stdout.index("Files read:")]
    assert (done.stdout, done.stderr, done.returncode) != (
        expected["stdout"], expected["stderr"], expected["returncode"])
    with pytest.raises(AssertionError):
        _assert_command_result(done, expected)


def _validate_opening_captures(data: dict) -> None:
    assert data["opening_commit"] == _OPENING_COMMIT
    assert data["provenance"]["source"] == "disposable clone checked out at opening_commit"
    assert data["provenance"]["builders"] == "opening tests/e2e/test_stream_coverage.py JSON_INPUTS"
    pairs = [(item["case"], item["job"], item["form"]) for item in data["captures"]]
    assert len(pairs) == len(set(pairs)) == len(_CAPTURE_PAIRS)
    assert set(pairs) == set(_CAPTURE_PAIRS)
    for item in data["captures"]:
        assert type(item["stdout"]) is str and type(item["stderr"]) is str
        assert type(item["returncode"]) is int
        options = ["--json"] if item["form"] == "json" else []
        assert item["argv"] == ["<python>", "-B", "-m", "ka_telemetry", item["job"],
                                "--dir", _DIRECTORY_TOKEN, *options]


def _load_opening_captures() -> dict:
    data = json.loads(Path(__file__).with_name("stream_coverage_opening_reports.json")
                      .read_text(encoding="utf-8"))
    _validate_opening_captures(data)
    return data


def _capture_for(data: dict, name: str, job: str, form: str) -> dict:
    matches = [item for item in data["captures"]
               if (item["case"], item["job"], item["form"]) == (name, job, form)]
    assert len(matches) == 1
    return matches[0]


def _opening_result(name: str, job: str, form: str, directory: Path) -> dict:
    return _instantiate_capture(_capture_for(_load_opening_captures(), name, job, form), directory)


def _assert_command_result(done: subprocess.CompletedProcess[str], expected: dict) -> None:
    assert done.returncode == expected["returncode"]
    assert done.stderr == expected["stderr"]
    assert done.stdout == expected["stdout"]


def _directory_slots(value, path: tuple = ()) -> list[dict]:
    slots = []
    if isinstance(value, dict):
        for key, child in value.items():
            slots.extend(_directory_slots(child, (*path, key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            slots.extend(_directory_slots(child, (*path, index)))
    elif isinstance(value, str):
        slots.extend({"path": list(path), "occurrence": occurrence}
                     for occurrence in range(value.count(_DIRECTORY_TOKEN)))
    return slots


def _instantiate_capture(capture: dict, directory: Path) -> dict:
    assert capture["form"] in ("text", "json")
    for slot in capture["directory_slots"]:
        assert type(slot["occurrence"]) is int
        if capture["form"] == "json":
            assert all(type(key) in (str, int) for key in slot["path"])
        else:
            assert type(slot["line"]) is int
    if capture["form"] == "json":
        try:
            slots = _directory_slots(json.loads(capture["stdout"]))
        except json.JSONDecodeError as error:
            raise AssertionError("invalid captured JSON") from error
    else:
        slots = [{"line": line, "occurrence": occurrence}
                 for line, text in enumerate(capture["stdout"].splitlines(keepends=True))
                 for occurrence in range(text.count(_DIRECTORY_TOKEN))]
    assert capture["directory_slots"] == slots, "directory slot declarations must be exact"
    assert len(slots) == capture["stdout"].count(_DIRECTORY_TOKEN)
    assert _DIRECTORY_TOKEN not in capture["stderr"]
    assert _DIRECTORY_TOKEN not in str(directory)
    replacement = (json.dumps(str(directory))[1:-1] if capture["form"] == "json"
                   else str(directory))
    return {"stdout": capture["stdout"].replace(_DIRECTORY_TOKEN, replacement),
            "stderr": capture["stderr"], "returncode": capture["returncode"]}


@pytest.mark.parametrize("damage", ["json key", "escaped token", "stderr", "directory",
                                   "boolean occurrence", "boolean path", "boolean line", "form"])
def test_directory_binding_rejects_undeclared_or_ambiguous_slots(damage, tmp_path):
    form = "text" if damage == "boolean line" else "json"
    capture = _capture_for(_load_opening_captures(), "empty directory", "check", form)
    directory = tmp_path
    if damage == "json key":
        document = json.loads(capture["stdout"])
        document[_DIRECTORY_TOKEN] = "not a declared value"
        capture["stdout"] = json.dumps(document, indent=2) + "\n"
    elif damage == "escaped token":
        capture["stdout"] = capture["stdout"].replace(
            _DIRECTORY_TOKEN, r"\u003c\u003cINPUT_DIRECTORY>>", 1)
    elif damage == "stderr":
        capture["stderr"] = _DIRECTORY_TOKEN
    elif damage == "directory":
        directory = tmp_path / _DIRECTORY_TOKEN
    elif damage == "boolean occurrence":
        capture["directory_slots"][0]["occurrence"] = False
    elif damage == "boolean path":
        capture["directory_slots"][1]["path"][1] = True
    elif damage == "boolean line":
        capture["directory_slots"][0]["line"] = False
    else:
        capture["form"] = "yaml"
    with pytest.raises(AssertionError):
        _instantiate_capture(capture, directory)


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("form", ["text", "json"])
def test_complete_command_results_preserve_directory_carriage_returns(job, form, tmp_path):
    home = tmp_path / "space \"quote\" back\\slash café\r\nnext"
    home.mkdir()
    stream = empty_directory(home)
    expected = _opening_result("empty directory", job, form, stream)

    done = run(home, job, stream, *(["--json"] if form == "json" else []))

    _assert_command_result(done, expected)
    assert done.stdout.encode("utf-8") == expected["stdout"].encode("utf-8")


_JSON_PAIRS = [(name, job) for name in JSON_INPUTS for job in JOBS]


def _matrix_document(name: str, job: str, directory: Path) -> dict:
    return json.loads(_opening_result(name, job, "json", directory)["stdout"])


def _expect_report_rejection(actual: dict, expected: dict, coverage: dict, identity: str) -> None:
    try:
        _assert_whole_report(actual, expected, coverage)
    except AssertionError:
        return
    pytest.fail(f"{identity}: the whole-report proof accepted the damaged report")


def _exercise_prior_damages(name: str, job: str, directory: Path, kinds: set[str]) -> None:
    expected = _matrix_document(name, job, directory)
    coverage = JSON_INPUTS[name][1]
    _assert_whole_report(expected, expected, coverage)
    before = json.dumps(expected)
    damages = [damage for damage in _prior_damage_inventory(expected) if damage.kind.value in kinds]
    assert damages, (name, job, kinds)
    for damage in damages:
        actual = _apply_report_damage(expected, damage)
        identity = f"{name}/{job}/{damage.kind.value}/{damage.path!r}/{damage.positions!r}"
        assert json.dumps(actual) != before, f"{identity}: an unchanged copy is not a mutation"
        assert json.dumps(actual["coverage"]) == json.dumps(expected["coverage"]), identity
        _expect_report_rejection(actual, expected, coverage, identity)
        assert json.dumps(expected) == before, f"{identity}: the expectation was modified"


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_whole_report_proof_rejects_each_missing_or_changed_prior_member(name, job, tmp_path):
    _exercise_prior_damages(name, job, tmp_path, {"remove", "value"})


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_whole_report_proof_rejects_extra_members_and_wrong_value_kinds(name, job, tmp_path):
    _exercise_prior_damages(name, job, tmp_path, {"extra", "kind", "shorten", "extend"})


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_whole_report_proof_rejects_each_observable_order_change(name, job, tmp_path):
    _exercise_prior_damages(name, job, tmp_path, {"reorder"})


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_discrimination_inventory_covers_the_expected_tree(name, job, tmp_path):
    expected = _matrix_document(name, job, tmp_path)
    required = set()
    required_orders = set()
    applicability = {}
    pending = [((), expected)]
    while pending:
        path, value = pending.pop()
        if isinstance(value, dict):
            keys = [key for key in value if path or key != "coverage"]
            required.add(("extra", path))
            for left in range(len(keys)):
                for right in range(left + 1, len(keys)):
                    required_orders.add(("reorder", path, (left, right)))
            applicability[path] = ("observable" if len(keys) > 1
                                   else "singleton" if keys else "empty")
            for key in keys:
                child_path = (*path, key)
                required.update({("remove", child_path), ("value", child_path)})
                pending.append((child_path, value[key]))
        elif isinstance(value, list):
            required.add(("extend", path))
            if value:
                required.add(("shorten", path))
            distinct = len({json.dumps(item) for item in value})
            status = ("empty" if not value else "singleton" if len(value) == 1
                      else "all-equal" if distinct == 1 else "observable")
            applicability[path] = status
            for left in range(len(value)):
                for right in range(left + 1, len(value)):
                    if json.dumps(value[left]) != json.dumps(value[right]):
                        required_orders.add(("reorder", path, (left, right)))
            for index, item in enumerate(value):
                child_path = (*path, index)
                required.add(("value", child_path))
                pending.append((child_path, item))
        else:
            required.add(("kind", path))
    damages = _prior_damage_inventory(expected)
    actual = [(damage.kind.value, damage.path, damage.positions) for damage in damages]
    required = {(kind, path, None) for kind, path in required} | required_orders
    assert len(actual) == len(set(actual)), (name, job, "duplicate mutation identity")
    assert set(actual) == required, (name, job, set(actual) ^ required)
    assert {path: status.value for path, status in _order_applicability(expected).items()} == (
        applicability
    )
    for damage in damages:
        changed = _apply_report_damage(expected, damage)
        assert json.dumps(changed) != json.dumps(expected), (name, job, damage)
        assert json.dumps(changed["coverage"]) == json.dumps(expected["coverage"])


@pytest.mark.parametrize("items,status", [([], "empty"), (["one"], "singleton"),
                                          (["same", "same"], "all-equal"),
                                          ([0, False], "observable"),
                                          ([{"a": 1, "b": 2}, {"b": 2, "a": 1}], "observable")])
def test_order_inventory_records_unobservable_and_kind_sensitive_lists(items, status):
    expected = {"items": items, "coverage": JSON_INPUTS["empty directory"][1]}
    assert _order_applicability(expected)[("items",)].value == status
    swaps = [damage for damage in _prior_damage_inventory(expected)
             if damage.kind.value == "reorder" and damage.path == ("items",)]
    assert len(swaps) == (1 if status == "observable" else 0)
    if swaps:
        changed = _apply_report_damage(expected, swaps[0])
        _assert_whole_report(expected, expected, expected["coverage"])
        _expect_report_rejection(changed, expected, expected["coverage"], repr(swaps[0]))


# The members the change's plan names, by matrix case: `skipped_lines` wherever the report counts,
# and the state documents' own members. The empty directory is the Nothing received yet document,
# and the second partial copy the could-not-read one (as `both directories` is above).
_NAMED_PRIOR_MEMBERS = {
    "reference": ("skipped_lines",),
    "clean copy": ("skipped_lines",),
    "partial copy": ("skipped_lines",),
    "second partial copy": ("state", "directory", "message", "reason"),
    "empty directory": ("state", "directory", "message", "checks"),
}


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_discrimination_names_skipped_lines_and_state_members(name, job, tmp_path):
    expected = _matrix_document(name, job, tmp_path)
    coverage = JSON_INPUTS[name][1]
    targets = {(damage.kind, damage.path) for damage in _prior_damage_inventory(expected)}
    for member in _NAMED_PRIOR_MEMBERS[name]:
        for kind in (_DamageKind.REMOVE, _DamageKind.VALUE):
            assert (kind, (member,)) in targets, (name, job, member, kind.value)
            actual = _apply_report_damage(expected, _ReportDamage((member,), kind))
            _expect_report_rejection(actual, expected, coverage, f"{name}/{job}/{member}")
    if "checks" in _NAMED_PRIOR_MEMBERS[name]:
        checks = expected["checks"]
        assert len(checks) == 2 and checks[0] != checks[1], (name, job)
        assert (_DamageKind.REORDER, ("checks",)) in targets
        for index in range(len(checks)):
            assert (_DamageKind.VALUE, ("checks", index)) in targets


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_whole_report_proof_keeps_complete_final_coverage(name, job, tmp_path):
    expected = _matrix_document(name, job, tmp_path)
    coverage = JSON_INPUTS[name][1]
    _assert_whole_report(expected, expected, coverage)
    assert list(expected)[-1] == "coverage"
    assert list(expected["coverage"]) == COVERAGE_KEYS
    assert all(type(expected["coverage"][key]) is int
               for key in ("files_read", "records_read", "unreadable_lines"))
    assert all(list(item) == ["file", "reason"] for item in expected["coverage"]["files_not_read"])
    assert expected["coverage"] == coverage
    both_wrong = json.loads(json.dumps(expected))
    both_wrong["coverage"]["records_read"] += 1
    _expect_report_rejection(both_wrong, both_wrong, coverage, f"{name}/{job}/independent counts")
    both_nonfinal = {"coverage": expected["coverage"],
                     **{key: value for key, value in expected.items() if key != "coverage"}}
    _expect_report_rejection(both_nonfinal, both_nonfinal, coverage, f"{name}/{job}/final position")


@pytest.mark.parametrize("name,job", _JSON_PAIRS)
def test_whole_report_proof_rejects_each_coverage_regression(name, job, tmp_path):
    expected = _matrix_document(name, job, tmp_path)
    coverage = JSON_INPUTS[name][1]
    _assert_whole_report(expected, expected, coverage)
    wrapper = {"addition": expected["coverage"], "coverage": expected["coverage"]}
    damages = [damage for damage in _prior_damage_inventory(wrapper)
               if damage.path and damage.path[0] == "addition"]
    assert damages
    prior = {key: value for key, value in expected.items() if key != "coverage"}
    for damage in damages:
        translated = _ReportDamage(("coverage", *damage.path[1:]), damage.kind, damage.positions)
        actual = _apply_report_damage(expected, translated)
        identity = f"{name}/{job}/coverage/{damage.kind.value}/{translated.path!r}"
        assert json.dumps(actual) != json.dumps(expected), identity
        assert json.dumps({key: value for key, value in actual.items() if key != "coverage"}) == (
            json.dumps(prior)
        ), identity
        _expect_report_rejection(actual, expected, coverage, identity)
    for forbidden in ("state", "unreadable_records"):
        actual = json.loads(json.dumps(expected))
        actual["coverage"][forbidden] = 0
        _expect_report_rejection(actual, expected, coverage, f"{name}/{job}/{forbidden}")
    actual = {"coverage": expected["coverage"], **prior}
    _expect_report_rejection(actual, expected, coverage, f"{name}/{job}/nonfinal coverage")


@pytest.mark.parametrize("rule", ["scalar kind", "object keys", "list length", "scalar value",
                                  "list position", "coverage final", "independent coverage"])
def test_whole_report_rules_discriminate_independently(rule):
    coverage = JSON_INPUTS["empty directory"][1]
    expected = {"first": 0, "second": 0, "items": [0, 1], "coverage": coverage}
    _assert_whole_report(expected, expected, coverage)
    actual = json.loads(json.dumps(expected))
    if rule == "scalar kind":
        actual["first"] = False
    elif rule == "object keys":
        actual = {"second": 0, "first": 0, "items": [0, 1], "coverage": coverage}
    elif rule == "list length":
        actual["items"].append(2)
    elif rule == "scalar value":
        actual["first"] = 1
    elif rule == "list position":
        actual["items"].reverse()
    elif rule == "coverage final":
        actual = {"coverage": coverage, "first": 0, "second": 0, "items": [0, 1]}
        expected = json.loads(json.dumps(actual))
    else:
        actual["coverage"]["records_read"] += 1
        expected = json.loads(json.dumps(actual))
    _expect_report_rejection(actual, expected, coverage, rule)


def _assert_ordered_tree(actual, expected, path: tuple = ()) -> None:
    assert type(actual) is type(expected), (path, "JSON kind", type(actual), type(expected))
    if isinstance(expected, dict):
        assert list(actual) == list(expected), (path, "ordered members")
        for (key, value), found in zip(expected.items(), actual.values()):
            _assert_ordered_tree(found, value, (*path, key))
    elif isinstance(expected, list):
        assert len(actual) == len(expected), (path, "list length")
        for index, (found, value) in enumerate(zip(actual, expected)):
            _assert_ordered_tree(found, value, (*path, index))
    else:
        assert actual == expected, (path, "JSON value", actual, expected)


def _assert_whole_report(actual: dict, expected: dict, coverage: dict) -> None:
    _assert_ordered_tree(actual, expected)
    assert list(actual)[-1:] == ["coverage"], "coverage is the final member"
    _assert_ordered_tree(actual["coverage"], coverage, ("coverage",))


class _DamageKind(Enum):
    REMOVE = "remove"
    VALUE = "value"
    EXTRA = "extra"
    KIND = "kind"
    SHORTEN = "shorten"
    EXTEND = "extend"
    REORDER = "reorder"


class _OrderKind(Enum):
    EMPTY = "empty"
    SINGLETON = "singleton"
    ALL_EQUAL = "all-equal"
    OBSERVABLE = "observable"


@dataclass(frozen=True)
class _ReportDamage:
    path: tuple[str | int, ...]
    kind: _DamageKind
    positions: tuple[int, int] | None = None


_UNEXPECTED_MEMBER = "__unexpected_member__"
_CHANGED_STRING = "<changed>"


def _prior_members(value: dict, path: tuple) -> list[str]:
    return [key for key in value if path or key != "coverage"]


def _prior_nodes(value, path: tuple = ()):
    yield path, value
    if isinstance(value, dict):
        for key in _prior_members(value, path):
            yield from _prior_nodes(value[key], (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _prior_nodes(child, (*path, index))


def _observable_pairs(values: list) -> tuple[tuple[int, int], ...]:
    pairs = []
    for left in range(len(values)):
        for right in range(left + 1, len(values)):
            if json.dumps(values[left]) != json.dumps(values[right]):
                pairs.append((left, right))
    return tuple(pairs)


def _order_applicability(expected: dict) -> dict[tuple, _OrderKind]:
    applicability = {}
    for path, value in _prior_nodes(expected):
        if isinstance(value, dict):
            size = len(_prior_members(value, path))
            applicability[path] = (_OrderKind.OBSERVABLE if size > 1
                                   else _OrderKind.SINGLETON if size else _OrderKind.EMPTY)
        elif isinstance(value, list):
            if not value:
                status = _OrderKind.EMPTY
            elif len(value) == 1:
                status = _OrderKind.SINGLETON
            elif not _observable_pairs(value):
                status = _OrderKind.ALL_EQUAL
            else:
                status = _OrderKind.OBSERVABLE
            applicability[path] = status
    return applicability


def _prior_damage_inventory(expected: dict) -> tuple[_ReportDamage, ...]:
    damages = []
    for path, value in _prior_nodes(expected):
        if isinstance(value, dict):
            members = _prior_members(value, path)
            for key in members:
                damages.append(_ReportDamage((*path, key), _DamageKind.REMOVE))
                damages.append(_ReportDamage((*path, key), _DamageKind.VALUE))
            damages.append(_ReportDamage(path, _DamageKind.EXTRA))
            for left in range(len(members)):
                for right in range(left + 1, len(members)):
                    damages.append(_ReportDamage(path, _DamageKind.REORDER, (left, right)))
        elif isinstance(value, list):
            for index in range(len(value)):
                damages.append(_ReportDamage((*path, index), _DamageKind.VALUE))
            damages.append(_ReportDamage(path, _DamageKind.EXTEND))
            if value:
                damages.append(_ReportDamage(path, _DamageKind.SHORTEN))
            for positions in _observable_pairs(value):
                damages.append(_ReportDamage(path, _DamageKind.REORDER, positions))
        else:
            damages.append(_ReportDamage(path, _DamageKind.KIND))
    return tuple(damages)


def _node_at(document, path: tuple):
    for key in path:
        document = document[key]
    return document


def _different_value(value):
    if type(value) is bool:
        return not value
    if type(value) is int:
        return value + 1
    if type(value) is float:
        return 0.0 if value != 0.0 else 1.0
    if isinstance(value, str):
        return value + _CHANGED_STRING
    return _CHANGED_STRING if value is None else None


def _different_kind(value):
    if type(value) is bool:
        return int(value)
    if type(value) in (int, float):
        return bool(value)
    return 0 if value is None else None


def _apply_report_damage(expected: dict, damage: _ReportDamage) -> dict:
    actual = deepcopy(expected)
    if damage.kind is _DamageKind.REMOVE:
        del _node_at(actual, damage.path[:-1])[damage.path[-1]]
    elif damage.kind in (_DamageKind.VALUE, _DamageKind.KIND):
        parent = _node_at(actual, damage.path[:-1])
        key = damage.path[-1]
        parent[key] = (_different_value(parent[key]) if damage.kind is _DamageKind.VALUE
                       else _different_kind(parent[key]))
    else:
        target = _node_at(actual, damage.path)
        if damage.kind is _DamageKind.EXTRA:
            assert _UNEXPECTED_MEMBER not in target
            members = list(target.items())
            at = len(members) - 1 if not damage.path and "coverage" in target else len(members)
            members.insert(at, (_UNEXPECTED_MEMBER, None))
            target.clear()
            target.update(members)
        elif damage.kind is _DamageKind.SHORTEN:
            target.pop()
        elif damage.kind is _DamageKind.EXTEND:
            target.append(None)
        else:
            assert damage.kind is _DamageKind.REORDER and damage.positions is not None
            left, right = damage.positions
            if isinstance(target, dict):
                members = list(target.items())
                members[left], members[right] = members[right], members[left]
                target.clear()
                target.update(members)
            else:
                target[left], target[right] = target[right], target[left]
    return actual
