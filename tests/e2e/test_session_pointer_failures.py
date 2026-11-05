"""A pointer line appears only where `agents` shows the session, on the real command.

`runs` and `steps` point each session they show at `ka-telemetry agents --where session.id=<id>`,
so a session that command cannot show must get no pointer. Two one-session streams are such
sessions: a row whose two costs overflow when added, and a row whose model is text in one record
and a number in another. `agents` now finishes on them and names the session as left out; the
pointer lookup still excludes them. Neither is a record `agents` cannot read on its own; each is
a row it cannot build from records it reads one by one.

The file is self-contained: it writes its own streams and uses only `matched_sessions`, a real
file port and the commands.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ka_telemetry import stream_usage, transcript_notes

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
PARITY = PRODUCT_ROOT / "tests" / "parity"
AGENTS_JSON = PARITY / "agents.json"
RUN_SESSION = "a839285c-263f-40a6-8801-71f49d00cc68"
FLOW_SESSION = "174d0111-bfa9-4539-92d9-5560e0ab4c36"
NO_COST = "carries no cost"
POINTER = "ka-telemetry agents --where session.id="
# What the two reports print over the parity projects: the line that shows the report was printed.
RUNS_COVERAGE = "Coverage: 3 read / 0 unreadable / 3 total (3 listed, 0 named)"
STEPS_COVERAGE = (
    "  Coverage: 9 with a step / 1 without / 0 started with no result / "
    "0 agent files with no journal entry at all"
)


def _line(session: str, *, cost: float = 0.5, model: object = "claude-a") -> str:
    """One `logs.jsonl` line: one `api_request` for `session`, in one row."""

    def attribute(key: str, value: dict) -> dict:
        return {"key": key, "value": value}

    model_value = {"intValue": model} if isinstance(model, int) else {"stringValue": model}
    record = {
        "attributes": [
            attribute("session.id", {"stringValue": session}),
            attribute("event.name", {"stringValue": "api_request"}),
            attribute("agent.name", {"stringValue": "worker"}),
            attribute("model", model_value),
            attribute("cost_usd", {"doubleValue": cost}),
        ]
    }
    scope = {"logRecords": [record]}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def _overflowing(session: str) -> list[str]:
    return [_line(session, cost=1e308), _line(session, cost=1e308)]


def _mixed_models(session: str) -> list[str]:
    return [_line(session, model="claude-a"), _line(session, model=7)]


REJECTED_STREAMS = {"overflowing costs": _overflowing, "text and number models": _mixed_models}


def _home(root: Path, name: str, lines: list[str]) -> Path:
    home = root / name
    (home / ".ka-telemetry").mkdir(parents=True)
    (home / ".ka-telemetry" / "logs.jsonl").write_text("".join(f"{line}\n" for line in lines))
    return home


def _command(home: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", *argv],
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(PRODUCT_ROOT)},
    )


@pytest.mark.parametrize("shape", sorted(REJECTED_STREAMS))
def test_the_two_one_session_streams_leave_agents_finished_and_get_no_pointer(
    shape, tmp_path, capsys
):
    session = RUN_SESSION
    home = _home(tmp_path, "home", REJECTED_STREAMS[shape](session))
    directory = home / ".ka-telemetry"

    shown = _command(home, "agents", "--dir", str(directory), "--where", f"session.id={session}")
    assert shown.returncode == 0, shown
    assert shown.stderr == ""

    reader = stream_usage.Reader(files=stream_usage.Files(), directory=directory)
    capsys.readouterr()
    assert transcript_notes.matched_sessions([session], reader) == ()
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("shape", sorted(REJECTED_STREAMS))
def test_runs_and_steps_keep_the_report_and_the_no_cost_line_without_a_pointer(shape, tmp_path):
    lines = [*REJECTED_STREAMS[shape](RUN_SESSION), *REJECTED_STREAMS[shape](FLOW_SESSION)]
    home = _home(tmp_path, "home", lines)

    runs = _command(
        home, "runs", "--agents-json", str(AGENTS_JSON), "--projects-root", str(PARITY / "projects")
    )
    steps = _command(home, "steps", "--projects-root", str(PARITY / "projects"))

    for report, coverage in ((runs, RUNS_COVERAGE), (steps, STEPS_COVERAGE)):
        assert report.returncode == 0, report
        assert coverage in report.stdout
        assert NO_COST in report.stdout
        assert POINTER not in report.stdout
        assert report.stderr == ""


# ── A stream that cannot be read, or holds lines it skips ────────────────────

UNREADABLE_STREAMS = ["absent", "empty", "malformed only", "unreadable"]


def _stream_home(root: Path, shape: str) -> Path:
    """A home whose `logs.jsonl` is `shape`; `unreadable` is a file the user cannot open."""
    home = root / "home"
    (home / ".ka-telemetry").mkdir(parents=True)
    logs = home / ".ka-telemetry" / "logs.jsonl"
    if shape == "empty":
        logs.write_text("")
    elif shape == "malformed only":
        logs.write_text('not json\n{"body": \n')
    elif shape == "unreadable":
        logs.write_text(_line(RUN_SESSION) + "\n")
        logs.chmod(0)
    return home


@pytest.mark.parametrize("shape", UNREADABLE_STREAMS)
def test_an_absent_empty_or_unreadable_stream_prints_no_pointer_and_nothing_on_stderr(
    shape, tmp_path, capsys
):
    if shape == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads a file whatever its mode, so the file is not unreadable to it")
    home = _stream_home(tmp_path, shape)
    try:
        reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")
        capsys.readouterr()
        assert transcript_notes.matched_sessions([RUN_SESSION, FLOW_SESSION], reader) == ()
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == ("", "")

        runs = _command(
            home,
            "runs", "--agents-json", str(AGENTS_JSON), "--projects-root", str(PARITY / "projects"),
        )
        steps = _command(home, "steps", "--projects-root", str(PARITY / "projects"))
    finally:
        logs = home / ".ka-telemetry" / "logs.jsonl"
        if logs.exists():
            logs.chmod(0o600)

    for report, coverage in ((runs, RUNS_COVERAGE), (steps, STEPS_COVERAGE)):
        assert report.returncode == 0, report
        assert coverage in report.stdout
        assert NO_COST in report.stdout
        assert POINTER not in report.stdout
        assert report.stderr == ""


def test_valid_records_beside_skipped_malformed_lines_keep_their_pointer(tmp_path, capsys):
    lines = [_line(RUN_SESSION), "not json", _line(FLOW_SESSION), '{"body": ']
    home = _home(tmp_path, "home", lines)
    reader = stream_usage.Reader(files=stream_usage.Files(), directory=home / ".ka-telemetry")

    capsys.readouterr()
    assert transcript_notes.matched_sessions([FLOW_SESSION, RUN_SESSION], reader) == (
        FLOW_SESSION,
        RUN_SESSION,
    )
    assert capsys.readouterr() == ("", "")
    runs = _command(
        home, "runs", "--agents-json", str(AGENTS_JSON), "--projects-root", str(PARITY / "projects")
    )
    steps = _command(home, "steps", "--projects-root", str(PARITY / "projects"))

    assert runs.returncode == steps.returncode == 0
    assert f"{POINTER}{RUN_SESSION}" in runs.stdout
    assert f"{POINTER}{FLOW_SESSION}" in steps.stdout
