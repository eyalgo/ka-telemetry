"""A `logs.jsonl` line whose containers are of the wrong kind is skipped whole, on the real command.

`agents`, `check`, `runs` and `steps` read the stream through `stream_usage.read_log_lines`, which
rejects a line holding a container of the wrong kind once, counts it among the unreadable lines and
reads on. These tests run the real `python -B -m ka_telemetry` entry point against this
checkout (the child's import path names it, so no installed copy is read), on scratch copies of
the reference stream and a `HOME` of their own.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
REFERENCE_STREAM = PRODUCT_ROOT / "tests" / "stream_parity"
WRONG_SHAPE_LINE = '{"signal": "logs", "body": {"resourceLogs": 5}}'
UNREADABLE_ROW = "{rows} agent row(s), {skipped} unreadable line(s) skipped."
CHECK_UNREADABLE = "Unreadable lines in logs.jsonl, skipped and left out of the totals check:"


def command(home: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """`ka-telemetry <argv>` as a child of this checkout, under `home` and with nothing on PATH."""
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


def scratch_stream(tmp_path: Path, name: str = "stream") -> Path:
    """A copy of the reference stream the test may append to."""
    scratch = tmp_path / name
    shutil.copytree(REFERENCE_STREAM, scratch)
    return scratch


def append_log_line(stream: Path, line: str) -> None:
    logs = stream / "logs.jsonl"
    text = logs.read_text(encoding="utf-8")
    assert text.endswith("\n"), "the reference stream ends in a newline"
    logs.write_text(text + line + "\n", encoding="utf-8")


def report(home: Path, job: str, stream: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return command(home, job, "--dir", str(stream), *options)


def assert_finished(done: subprocess.CompletedProcess[str]) -> None:
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    assert "Traceback" not in done.stdout


def lines_after_the_first(text: str) -> list[str]:
    return text.splitlines()[1:]


def test_agents_finishes_on_a_record_of_the_wrong_shape(tmp_path):
    stream = scratch_stream(tmp_path)
    baseline = report(tmp_path, "agents", stream)
    assert_finished(baseline)

    append_log_line(stream, WRONG_SHAPE_LINE)
    rerun = report(tmp_path, "agents", stream)

    assert_finished(rerun)
    assert baseline.stdout.splitlines()[0] == UNREADABLE_ROW.format(rows=16, skipped=1)
    assert rerun.stdout.splitlines()[0] == UNREADABLE_ROW.format(rows=16, skipped=2)
    assert lines_after_the_first(rerun.stdout) == lines_after_the_first(baseline.stdout)
    assert rerun.stdout.endswith("\n") == baseline.stdout.endswith("\n")


def test_check_finishes_on_a_record_of_the_wrong_shape(tmp_path):
    stream = scratch_stream(tmp_path)
    baseline = report(tmp_path, "check", stream)
    assert_finished(baseline)

    append_log_line(stream, WRONG_SHAPE_LINE)
    rerun = report(tmp_path, "check", stream)

    assert_finished(rerun)
    counted = f"{CHECK_UNREADABLE} 1."
    assert counted in baseline.stdout.splitlines()
    assert baseline.stdout.replace(counted, f"{CHECK_UNREADABLE} 2.") == rerun.stdout


# ── The options and the output forms ─────────────────────────────────────────

COMPARISON = ("kensai.arm", "two-arms-inline", "two-arms-subagent")
ONLY_IN_THE_REJECTED_LINE = "session-only-in-a-rejected-line"


def mixed_content_line() -> str:
    """A line holding a fully usable record, a matching label and a second resource whose
    `scopeLogs` is of the wrong kind, so the reader rejects the whole line."""

    def attribute(key: str, value: str) -> dict:
        return {"key": key, "value": {"stringValue": value}}

    record = {
        "attributes": [
            attribute("session.id", ONLY_IN_THE_REJECTED_LINE),
            attribute("event.name", "api_request"),
            attribute("model", "claude-opus-5-5"),
            attribute("query_source", "repl_main_thread"),
            attribute("kensai.arm", COMPARISON[1]),
            attribute("kensai.run_id", "run-only-in-a-rejected-line"),
            {"key": "cost_usd", "value": {"doubleValue": 99.0}},
        ]
    }
    export = {
        "resourceLogs": [
            {"resource": {"attributes": []}, "scopeLogs": [{"logRecords": [record]}]},
            {"resource": {"attributes": []}, "scopeLogs": {}},
        ]
    }
    return json.dumps({"signal": "logs", "body": export})


def with_lines(tmp_path: Path, name: str, lines: list[str]) -> Path:
    stream = scratch_stream(tmp_path, name)
    for line in lines:
        append_log_line(stream, line)
    return stream


def with_the_tally(text: str, was: int, now: int) -> str:
    """`text` with the first-line unreadable count moved from `was` to `now`, nothing else."""
    old, new = f"{was} unreadable line(s) skipped", f"{now} unreadable line(s) skipped"
    first, _, rest = text.partition("\n")
    assert old in first
    return first.replace(old, new) + "\n" + rest


def parsed_without_the_tally(text: str) -> dict:
    document = json.loads(text)
    document.pop("skipped_lines")
    return document


def test_the_json_forms_differ_only_in_the_skipped_count(tmp_path):
    for job in ("agents", "check"):
        baseline = report(tmp_path, job, scratch_stream(tmp_path, f"{job}-base"), "--json")
        assert_finished(baseline)
        for bad_lines in (1, 3):
            pair = [WRONG_SHAPE_LINE, mixed_content_line()]
            stream = with_lines(tmp_path, f"{job}-{bad_lines}", pair * bad_lines)
            rerun = report(tmp_path, job, stream, "--json")

            assert_finished(rerun)
            before, after = json.loads(baseline.stdout), json.loads(rerun.stdout)
            assert after["skipped_lines"] == before["skipped_lines"] + 2 * bad_lines
            assert parsed_without_the_tally(rerun.stdout) == parsed_without_the_tally(
                baseline.stdout
            )


def readable_only_stream(tmp_path: Path, lines: list[str]) -> Path:
    """The reference stream without its one unreadable line, then `lines` appended."""
    from ka_telemetry import stream_usage

    stream = scratch_stream(tmp_path, "readable")
    logs = stream / "logs.jsonl"
    kept = [
        line
        for line in logs.read_text(encoding="utf-8").splitlines()
        if line.strip() and stream_usage.read_log_lines([line]).skipped == 0
    ]
    logs.write_text("".join(f"{line}\n" for line in [*kept, *lines]), encoding="utf-8")
    return stream


def test_check_prints_the_unreadable_line_count_when_it_was_zero_before(tmp_path):
    clean = report(tmp_path, "check", readable_only_stream(tmp_path, []))
    assert_finished(clean)
    assert CHECK_UNREADABLE not in clean.stdout

    stream = readable_only_stream(tmp_path / "again", [WRONG_SHAPE_LINE])
    rerun = report(tmp_path, "check", stream)

    assert_finished(rerun)
    counted = f"{CHECK_UNREADABLE} 1."
    assert counted in rerun.stdout.splitlines()
    assert rerun.stdout.replace(counted + "\n", "", 1) == clean.stdout


def test_a_stream_of_only_rejected_lines_finishes_in_both_formats(tmp_path):
    stream = tmp_path / "only-bad"
    stream.mkdir()
    (stream / "logs.jsonl").write_text(
        f"{WRONG_SHAPE_LINE}\n{mixed_content_line()}\n", encoding="utf-8"
    )

    for job in ("agents", "check"):
        text = report(tmp_path, job, stream)
        as_json = report(tmp_path, job, stream, "--json")

        assert_finished(text)
        assert_finished(as_json)
        document = json.loads(as_json.stdout)
        assert document["skipped_lines"] == 2
        if job == "agents":
            assert document["rows"] == []
            assert text.stdout.splitlines()[0].startswith("0 agent row(s), 2 unreadable line(s)")
        else:
            assert f"{CHECK_UNREADABLE} 2." in text.stdout.splitlines()


OPTION_SETS = (
    ("--where", "session.id=ee5d2a51-f34e-42e0-b38b-fa8dd8c5b593"),
    ("--prefix", "kensai"),
    ("--compare", *COMPARISON),
    ("--prefix", "kensai", "--where", "kensai.arm=two-arms-inline"),
    ("--prefix", "kensai", "--compare", *COMPARISON),
    ("--where", "query_source=repl_main_thread", "--compare", *COMPARISON),
    ("--prefix", "kensai", "--where", "query_source=repl_main_thread", "--compare", *COMPARISON),
    ("--where", f"session.id={ONLY_IN_THE_REJECTED_LINE}"),
    ("--prefix", "kensai", "--where", "kensai.run_id=run-only-in-a-rejected-line"),
)


def test_where_prefix_and_compare_over_a_stream_with_rejected_lines(tmp_path):
    clean = scratch_stream(tmp_path, "clean")
    rejected = with_lines(tmp_path, "rejected", [mixed_content_line(), WRONG_SHAPE_LINE])

    for options in OPTION_SETS:
        for form in ((), ("--json",)):
            baseline = report(tmp_path, "agents", clean, *options, *form)
            rerun = report(tmp_path, "agents", rejected, *options, *form)

            assert_finished(baseline)
            assert_finished(rerun)
            if form:
                before, after = json.loads(baseline.stdout), json.loads(rerun.stdout)
                assert after["skipped_lines"] == before["skipped_lines"] + 2, options
                assert parsed_without_the_tally(rerun.stdout) == parsed_without_the_tally(
                    baseline.stdout
                ), options
            else:
                assert rerun.stdout == with_the_tally(baseline.stdout, 1, 3), options
    for job_form in ((), ("--json",)):
        baseline = report(tmp_path, "check", clean, *job_form)
        rerun = report(tmp_path, "check", rejected, *job_form)
        assert_finished(rerun)
        if job_form:
            assert parsed_without_the_tally(rerun.stdout) == parsed_without_the_tally(
                baseline.stdout
            )
        else:
            counted = f"{CHECK_UNREADABLE} 1."
            assert baseline.stdout.replace(counted, f"{CHECK_UNREADABLE} 3.") == rerun.stdout


def test_a_filter_matching_only_the_rejected_line_shows_no_row_for_it(tmp_path):
    rejected = with_lines(tmp_path, "rejected", [mixed_content_line()])

    only_it = f"session.id={ONLY_IN_THE_REJECTED_LINE}"
    shown = report(tmp_path, "agents", rejected, "--where", only_it)

    assert_finished(shown)
    assert ONLY_IN_THE_REJECTED_LINE not in shown.stdout
    assert shown.stdout.splitlines()[0].startswith("0 agent row(s), 2 unreadable line(s)")


# ── runs and steps keep their cost pointers ──────────────────────────────────

PARITY = PRODUCT_ROOT / "tests" / "parity"
AGENTS_JSON = PARITY / "agents.json"
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
OTHER_RUN_SESSION = "15b8016a-f529-44fe-b6ea-1013fea8a4a8"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
POINTER = "ka-telemetry agents --where session.id="


def request_line_for(session_id: str, *, rejected: bool = False) -> str:
    """The reference stream's first line, for `session_id`. `rejected` adds a second resource
    whose `resource` is of the wrong kind, so the reader rejects the whole line."""
    with (REFERENCE_STREAM / "logs.jsonl").open(encoding="utf-8") as logs:
        line = json.loads(logs.readline())
    for resource in line["body"]["resourceLogs"]:
        for scope in resource["scopeLogs"]:
            for log_record in scope["logRecords"]:
                for attribute in log_record["attributes"]:
                    if attribute["key"] == "session.id":
                        attribute["value"]["stringValue"] = session_id
    if rejected:
        line["body"]["resourceLogs"].append({"resource": [], "scopeLogs": []})
    return json.dumps(line)


def home_with_stream(root: Path, name: str, lines: list[str]) -> Path:
    home = root / name
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    return home


def transcript_report(home: Path, job: str) -> subprocess.CompletedProcess[str]:
    if job == "runs":
        return command(
            home,
            "runs",
            "--agents-json",
            str(AGENTS_JSON),
            "--projects-root",
            str(PARITY / "projects"),
        )
    return command(home, "steps", "--projects-root", str(PARITY / "projects"))


def pointer_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if POINTER in line]


def test_runs_keeps_its_pointers_beside_a_rejected_line(tmp_path):
    usable = request_line_for(RUN_SESSION)
    baseline = transcript_report(home_with_stream(tmp_path, "base", [usable]), "runs")
    assert_finished(baseline)
    assert f"{POINTER}{RUN_SESSION}" in baseline.stdout, "the baseline has a pointer to keep"

    for name, lines in (
        ("before", [WRONG_SHAPE_LINE, usable]),
        ("after", [usable, WRONG_SHAPE_LINE]),
        ("both", [WRONG_SHAPE_LINE, usable, WRONG_SHAPE_LINE]),
    ):
        rerun = transcript_report(home_with_stream(tmp_path, name, lines), "runs")

        assert_finished(rerun)
        assert rerun.stdout == baseline.stdout, name


def test_steps_keeps_its_pointers_beside_a_rejected_line(tmp_path):
    usable = request_line_for(FLOW_SESSION)
    baseline = transcript_report(home_with_stream(tmp_path, "base", [usable]), "steps")
    assert_finished(baseline)
    assert f"{POINTER}{FLOW_SESSION}" in baseline.stdout, "the baseline has a pointer to keep"

    for name, lines in (
        ("before", [WRONG_SHAPE_LINE, usable]),
        ("after", [usable, WRONG_SHAPE_LINE]),
        ("both", [WRONG_SHAPE_LINE, usable, WRONG_SHAPE_LINE]),
    ):
        rerun = transcript_report(home_with_stream(tmp_path, name, lines), "steps")

        assert_finished(rerun)
        assert rerun.stdout == baseline.stdout, name


def test_a_session_whose_only_record_is_in_a_rejected_line_gets_no_pointer(tmp_path):
    kept, lost = request_line_for(RUN_SESSION), request_line_for(OTHER_RUN_SESSION, rejected=True)
    both_usable = [kept, request_line_for(OTHER_RUN_SESSION)]
    control = transcript_report(home_with_stream(tmp_path, "control", both_usable), "runs")
    assert_finished(control)
    assert len(pointer_lines(control.stdout)) == 2, "both sessions point when both lines read"

    rerun = transcript_report(home_with_stream(tmp_path, "rejected", [kept, lost]), "runs")

    assert_finished(rerun)
    assert pointer_lines(rerun.stdout) == [
        line for line in pointer_lines(control.stdout) if RUN_SESSION in line
    ]
    assert OTHER_RUN_SESSION not in "".join(pointer_lines(rerun.stdout))


# ── A log attribute key that is an array or an object ────────────────────────
#
# A key that is an array or an object cannot index the flattened attributes, and used to stop
# `agents` and `check` with a traceback. The line is skipped whole and counted like a line that is
# not JSON (CP-762, CP-766, CP-767, CP-770).

NON_JSON_LINE = "garbage {"
FORMS = pytest.param((), id="text"), pytest.param(("--json",), id="json")
JOBS = ("agents", "check")
OTHER_SESSION = "S2"
KEY_LINE_OPENS_AGENTS = "0 agent row(s), 1 unreadable line(s) skipped."
KEY_LINE_OPENS_CHECK = f"{CHECK_UNREADABLE} 1."


def attribute_entry(key: object, value: str = "x") -> dict:
    return {"key": key, "value": {"stringValue": value}}


def request_record(session: str = OTHER_SESSION, *extra: dict) -> dict:
    """An `api_request` record for `session` costing 2.0, with `extra` attributes appended."""
    return {
        "attributes": [
            attribute_entry("event.name", "api_request"),
            attribute_entry("session.id", session),
            attribute_entry("model", "m"),
            {"key": "cost_usd", "value": {"doubleValue": 2.0}},
            *extra,
        ]
    }


def export_line(*records: dict, resource_attributes: list | None = None) -> str:
    resource = {"attributes": resource_attributes or []}
    scope = {"logRecords": list(records)}
    body = {"resourceLogs": [{"resource": resource, "scopeLogs": [scope]}]}
    return json.dumps({"signal": "logs", "body": body})


def key_line(bad_key: object, *, place: str = "record") -> str:
    """One `api_request` record for `S2` carrying one attribute whose `key` is `bad_key`, on the
    record or on its resource."""
    bad = attribute_entry(bad_key)
    if place == "resource":
        return export_line(request_record(), resource_attributes=[bad])
    return export_line(request_record(OTHER_SESSION, bad))


def stream_holding(tmp_path: Path, name: str, lines: list[str]) -> Path:
    """A stream directory whose `logs.jsonl` holds exactly `lines`."""
    stream = tmp_path / name
    stream.mkdir()
    (stream / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return stream


def run_over(tmp_path: Path, job: str, lines: list[str], *options: str):
    """`job` over a directory of `lines`; the directory is the same each time so its name, which
    a report may print, is not a difference between two runs."""
    stream = tmp_path / "held"
    stream.mkdir(exist_ok=True)
    (stream / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return report(tmp_path, job, stream, *options)


def assert_same_output(left: subprocess.CompletedProcess[str], right) -> None:
    assert (left.returncode, left.stdout, left.stderr) == (
        right.returncode,
        right.stdout,
        right.stderr,
    )


def assert_a_key_line_finishes_like_a_non_json_line(tmp_path: Path, bad_key: object, job, form):
    lone = run_over(tmp_path, job, [key_line(bad_key)], *form)
    like_garbage = run_over(tmp_path, job, [NON_JSON_LINE], *form)
    assert_finished(lone)
    assert_same_output(lone, like_garbage)
    if form:
        assert json.loads(lone.stdout)["skipped_lines"] == 1
    elif job == "agents":
        assert lone.stdout.splitlines()[0] == KEY_LINE_OPENS_AGENTS
    else:
        assert lone.stdout.splitlines()[0] == KEY_LINE_OPENS_CHECK

    clean = scratch_stream(tmp_path, "clean")
    with_line = with_lines(tmp_path, "with-line", [key_line(bad_key)])
    in_place = with_lines(tmp_path, "in-place", [NON_JSON_LINE])
    baseline = report(tmp_path, job, clean, *form)
    rerun = report(tmp_path, job, with_line, *form)
    assert_finished(baseline)
    assert_finished(rerun)
    assert_same_output(rerun, report(tmp_path, job, in_place, *form))
    if form:
        assert json.loads(rerun.stdout)["skipped_lines"] == (
            json.loads(baseline.stdout)["skipped_lines"] + 1
        )
        assert parsed_without_the_tally(rerun.stdout) == parsed_without_the_tally(baseline.stdout)
    elif job == "agents":
        assert rerun.stdout == with_the_tally(baseline.stdout, 1, 2)
    else:
        counted = f"{CHECK_UNREADABLE} 1."
        assert baseline.stdout.replace(counted, f"{CHECK_UNREADABLE} 2.") == rerun.stdout


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("job", JOBS)
def test_agents_and_check_finish_on_a_log_attribute_key_that_is_an_array(tmp_path, job, form):
    assert_a_key_line_finishes_like_a_non_json_line(tmp_path, [], job, form)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("job", JOBS)
def test_agents_and_check_finish_on_a_log_attribute_key_that_is_an_object(tmp_path, job, form):
    assert_a_key_line_finishes_like_a_non_json_line(tmp_path, {}, job, form)


def test_a_valid_record_on_its_own_line_reports_the_same_figures_beside_a_bad_key_line(tmp_path):
    valid = export_line(request_record())
    alone = run_over(tmp_path, "agents", [valid])
    assert_finished(alone)
    row = "requests=1  models=m  cost_usd=2.000000"
    assert row in alone.stdout
    assert alone.stdout.splitlines()[0] == "1 agent row(s), 0 unreadable line(s) skipped."

    for bad_key in ([], {}):
        for lines in ([valid, key_line(bad_key)], [key_line(bad_key), valid]):
            beside = run_over(tmp_path, "agents", lines)

            assert_finished(beside)
            assert row in beside.stdout
            assert beside.stdout == with_the_tally(alone.stdout, 0, 1)


def test_a_bad_key_on_a_resource_attribute_skips_the_line_and_counts_one(tmp_path):
    for bad_key in (["k"], {"a": 1}):
        for job in JOBS:
            lone = run_over(tmp_path, job, [key_line(bad_key, place="resource")])
            like_garbage = run_over(tmp_path, job, [NON_JSON_LINE])

            assert_finished(lone)
            assert_same_output(lone, like_garbage)
    agents = run_over(tmp_path, "agents", [key_line(["k"], place="resource")])
    assert agents.stdout.splitlines()[0] == KEY_LINE_OPENS_AGENTS


def test_one_line_holding_a_valid_and_a_bad_record_reports_neither(tmp_path):
    bad_record = request_record("S3", attribute_entry([]))
    line = export_line(request_record(), bad_record)

    shown = run_over(tmp_path, "agents", [line])

    assert_finished(shown)
    assert shown.stdout.splitlines()[0] == KEY_LINE_OPENS_AGENTS
    assert "session=S2" not in shown.stdout and "session=S3" not in shown.stdout


def test_counts_rise_by_one_per_bad_log_line_for_a_zero_start_an_existing_count_several_lines_and_only_bad_files(  # noqa: E501
    tmp_path,
):
    bad_lines = [key_line([]), key_line({}, place="resource"), key_line(["k"])]
    valid = export_line(request_record("S4"))
    cases = {
        "zero start": (readable_only_stream(tmp_path / "zero", []), 0),
        "existing count": (scratch_stream(tmp_path, "existing"), 1),
    }
    for name, (stream, existing) in cases.items():
        for several in (1, 3):
            appended = stream_copy_with(tmp_path, f"{name}-{several}", stream, bad_lines[:several])
            replaced = stream_copy_with(
                tmp_path, f"{name}-{several}-garbage", stream, [NON_JSON_LINE] * several
            )
            for job in JOBS:
                document = json.loads(report(tmp_path, job, appended, "--json").stdout)
                assert document["skipped_lines"] == existing + several, (name, several)
                assert_same_output(
                    report(tmp_path, job, appended), report(tmp_path, job, replaced)
                )
    for lines in ([*bad_lines, valid], [valid, *bad_lines, valid], bad_lines):
        as_garbage = [NON_JSON_LINE if line in bad_lines else line for line in lines]
        for job in JOBS:
            shown = run_over(tmp_path, job, lines, "--json")
            assert_finished(shown)
            assert json.loads(shown.stdout)["skipped_lines"] == len(bad_lines)
            assert_same_output(
                run_over(tmp_path, job, lines), run_over(tmp_path, job, as_garbage)
            )


def stream_copy_with(tmp_path: Path, name: str, stream: Path, lines: list[str]) -> Path:
    """A copy of `stream` with `lines` appended to its `logs.jsonl`."""
    copy = tmp_path / name
    shutil.copytree(stream, copy)
    for line in lines:
        append_log_line(copy, line)
    return copy


@pytest.mark.parametrize("job", ("runs", "steps"))
def test_runs_and_steps_keep_the_cost_pointer_beside_a_bad_key_line(tmp_path, job):
    session = RUN_SESSION if job == "runs" else FLOW_SESSION
    usable = request_line_for(session)
    for bad_key in ([], {}):
        for place in ("record", "resource"):
            bad = bad_key_pointer_line(session, bad_key, place)
            expected = transcript_report(
                home_with_stream(
                    tmp_path, f"garbage-{place}-{type(bad_key).__name__}", [NON_JSON_LINE, usable]
                ),
                job,
            )
            assert_finished(expected)
            assert f"{POINTER}{session}" in expected.stdout
            for name, lines in (("before", [bad, usable]), ("after", [usable, bad])):
                rerun = transcript_report(
                    home_with_stream(tmp_path, f"{name}-{place}-{type(bad_key).__name__}", lines),
                    job,
                )

                assert_finished(rerun)
                assert rerun.stdout == expected.stdout, (name, place, bad_key)


def bad_key_pointer_line(session: str, bad_key: object, place: str) -> str:
    """`request_line_for(session)` with one more attribute whose `key` is `bad_key`."""
    line = json.loads(request_line_for(session))
    resource_log = line["body"]["resourceLogs"][0]
    holder = (
        resource_log["resource"]
        if place == "resource"
        else resource_log["scopeLogs"][0]["logRecords"][0]
    )
    holder.setdefault("attributes", []).append(attribute_entry(bad_key))
    return json.dumps(line)


# ── A metrics line whose cost path or datapoint key cannot be read ───────────
#
# A value of the wrong kind on the way to a cost datapoint, or a datapoint attribute `key` that is
# an array or an object, used to stop `agents` and `check`. The line is skipped whole and counted
# in `metrics.jsonl`'s own unreadable count (CP-763, CP-764, CP-766, CP-770).

RESOURCE_METRICS_OF_FIVE = '{"signal": "metrics", "body": {"resourceMetrics": 5}}'
COST_SUM_OF_FIVE = json.dumps(
    {
        "signal": "metrics",
        "body": {
            "resourceMetrics": [
                {"scopeMetrics": [{"metrics": [{"name": "claude_code.cost.usage", "sum": 5}]}]}
            ]
        },
    }
)
BAD_COST_DATAPOINT_KEY = json.dumps(
    {
        "signal": "metrics",
        "body": {
            "resourceMetrics": [
                {
                    "scopeMetrics": [
                        {
                            "metrics": [
                                {
                                    "name": "claude_code.cost.usage",
                                    "sum": {
                                        "dataPoints": [
                                            {
                                                "attributes": [
                                                    attribute_entry([], "x"),
                                                    attribute_entry("session.id", "S2"),
                                                ],
                                                "asDouble": 1.0,
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    ]
                }
            ]
        },
    }
)
METRICS_COUNT_IN_AGENTS = (
    " Unreadable lines in metrics.jsonl, also skipped and left out of the totals check:"
)
METRICS_COUNT_IN_CHECK = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check:"
)


def append_metrics_line(stream: Path, line: str) -> None:
    metrics = stream / "metrics.jsonl"
    text = metrics.read_text(encoding="utf-8")
    assert text.endswith("\n"), "the reference stream's metrics end in a newline"
    metrics.write_text(text + line + "\n", encoding="utf-8")


def metrics_copy(tmp_path: Path, name: str, lines: list[str]) -> Path:
    stream = scratch_stream(tmp_path, name)
    for line in lines:
        append_metrics_line(stream, line)
    return stream


def assert_a_metrics_line_finishes_like_a_non_json_line(tmp_path: Path, bad_line: str, job, form):
    clean = scratch_stream(tmp_path, "clean")
    bad = metrics_copy(tmp_path, "bad", [bad_line])
    like_garbage = metrics_copy(tmp_path, "garbage", [NON_JSON_LINE])
    baseline = report(tmp_path, job, clean, *form)
    rerun = report(tmp_path, job, bad, *form)

    assert_finished(baseline)
    assert_finished(rerun)
    assert_same_output(rerun, report(tmp_path, job, like_garbage, *form))
    if form:
        before, after = json.loads(baseline.stdout), json.loads(rerun.stdout)
        assert before["unreadable_metric_lines"] == 0
        assert after["unreadable_metric_lines"] == 1
        before.pop("unreadable_metric_lines")
        after.pop("unreadable_metric_lines")
        assert after == before
    elif job == "agents":
        first, _, rest = baseline.stdout.partition("\n")
        assert first == UNREADABLE_ROW.format(rows=16, skipped=1)
        assert rerun.stdout == f"{first}{METRICS_COUNT_IN_AGENTS} 1.\n{rest}"
    else:
        assert rerun.stdout == f"{METRICS_COUNT_IN_CHECK} 1.\n{baseline.stdout}"


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("job", JOBS)
def test_agents_and_check_finish_on_a_metrics_line_with_resource_metrics_of_five(
    tmp_path, job, form
):
    assert_a_metrics_line_finishes_like_a_non_json_line(
        tmp_path, RESOURCE_METRICS_OF_FIVE, job, form
    )


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("job", JOBS)
def test_the_same_four_commands_finish_on_a_cost_metric_whose_sum_is_five(tmp_path, job, form):
    assert_a_metrics_line_finishes_like_a_non_json_line(tmp_path, COST_SUM_OF_FIVE, job, form)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("job", JOBS)
def test_the_same_four_commands_finish_on_a_bad_cost_datapoint_key(tmp_path, job, form):
    assert_a_metrics_line_finishes_like_a_non_json_line(tmp_path, BAD_COST_DATAPOINT_KEY, job, form)


def test_metrics_counts_rise_by_one_per_bad_line_from_zero_from_positive_and_across_several_lines(
    tmp_path,
):
    bad_lines = [RESOURCE_METRICS_OF_FIVE, COST_SUM_OF_FIVE, BAD_COST_DATAPOINT_KEY]
    reference_valid = (REFERENCE_STREAM / "metrics.jsonl").read_text(encoding="utf-8").splitlines()
    valid = reference_valid[0]
    layouts = {
        "bad then valid": [*bad_lines, valid],
        "valid then bad": [valid, *bad_lines],
        "bad between valid": [valid, *bad_lines, valid],
        "only bad": bad_lines,
    }
    for name, lines in layouts.items():
        for job in JOBS:
            bad_stream = tmp_path / f"{name}-bad"
            like_garbage = tmp_path / f"{name}-garbage"
            for stream, content in (
                (bad_stream, lines),
                (like_garbage, [NON_JSON_LINE if line in bad_lines else line for line in lines]),
            ):
                stream.mkdir(exist_ok=True)
                shutil.copy(REFERENCE_STREAM / "logs.jsonl", stream / "logs.jsonl")
                (stream / "metrics.jsonl").write_text(
                    "".join(f"{line}\n" for line in content), encoding="utf-8"
                )
            shown = report(tmp_path, job, bad_stream, "--json")
            assert_finished(shown)
            assert json.loads(shown.stdout)["unreadable_metric_lines"] == len(bad_lines), name
            assert_same_output(
                report(tmp_path, job, bad_stream), report(tmp_path, job, like_garbage)
            )
    # From a positive count: the reference metrics already hold none, so start from one bad line.
    start = metrics_copy(tmp_path, "positive", [NON_JSON_LINE])
    more = metrics_copy(tmp_path, "positive-more", [NON_JSON_LINE, *bad_lines])
    for job in JOBS:
        counts = [
            json.loads(report(tmp_path, job, stream, "--json").stdout)["unreadable_metric_lines"]
            for stream in (start, more)
        ]
        assert counts == [1, 1 + len(bad_lines)]
    # Both files bad together: the metrics notice comes before the logs notice in `check`.
    both = metrics_copy(tmp_path, "both", [RESOURCE_METRICS_OF_FIVE])
    append_log_line(both, key_line([]))
    checked = report(tmp_path, "check", both)
    assert_finished(checked)
    lines = checked.stdout.splitlines()
    assert lines[0] == f"{METRICS_COUNT_IN_CHECK} 1."
    assert lines[1] == f"{CHECK_UNREADABLE} 2."


@pytest.mark.parametrize("job", ("runs", "steps"))
def test_a_bad_metrics_line_changes_no_run_or_step_pointer(tmp_path, job):
    session = RUN_SESSION if job == "runs" else FLOW_SESSION
    usable = request_line_for(session)
    without = transcript_report(home_with_stream(tmp_path, "without", [usable]), job)
    assert_finished(without)
    assert f"{POINTER}{session}" in without.stdout

    home = home_with_stream(tmp_path, "with", [usable])
    (home / ".ka-telemetry" / "metrics.jsonl").write_text(
        f"{RESOURCE_METRICS_OF_FIVE}\n{COST_SUM_OF_FIVE}\n{BAD_COST_DATAPOINT_KEY}\n",
        encoding="utf-8",
    )
    rerun = transcript_report(home, job)

    assert_finished(rerun)
    assert rerun.stdout == without.stdout
