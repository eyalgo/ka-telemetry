"""The report commands' memory does not grow with the files they read.

`agents` and `check` read `logs.jsonl` and `metrics.jsonl` a line at a time, so the peak resident
set of a report over a file ten times larger is about the same as over a small one. The test
generates two pairs of the same shape, about 20 MB and about 200 MB of log, runs the real module
entry point on each as a child process, and holds the larger peak to 1.5 times the smaller.

The measuring is done by `tools/measure_stream_cost.py`, unchanged, and from a small fresh driver
process. A child forked from a large process starts from that process's resident size on Linux, so
measuring under pytest would set a floor that can hide growth (`tools/measure_stream_cost.py`,
`ChildProcesses`). The driver holds nothing but the script, and writes its data outside the
checkout.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = PRODUCT_ROOT / "tools" / "measure_stream_cost.py"

# Combined requests: `generate_pair` gives each file half, so the logs come to about 20 MB and
# 200 MB.
SMALL_REQUEST_BYTES = 40_000_000
LARGE_REQUEST_BYTES = 400_000_000
ALLOWED_GROWTH = 1.5

# Loads the script by path in a fresh interpreter and prints, as JSON, how each report fared on each
# size. It keeps no dataset of its own in memory: the script writes in batches.
DRIVER = """
import importlib.util
import json
import sys
import tempfile
import time
from pathlib import Path

script, checkout, *requests = sys.argv[1:]
spec = importlib.util.spec_from_file_location("measure_stream_cost", script)
module = importlib.util.module_from_spec(spec)
sys.modules["measure_stream_cost"] = module
spec.loader.exec_module(module)
storage = module.TemporaryStorage(parent=Path(tempfile.gettempdir()))
root = storage.make_root()
results = []
try:
    for requested in map(int, requests):
        directory = root / str(requested)
        storage.make_directory(directory)
        module.generate_pair(directory, requested, storage=storage)
        for report in module.REPORTS:
            run = module.measure_report(
                report,
                directory,
                checkout_root=Path(checkout),
                output_path=directory / (report + ".out"),
                processes=module.ChildProcesses(),
                clock=time.monotonic,
            )
            results.append(
                {
                    "report": report,
                    "requested": requested,
                    "status": run.status,
                    "peak": run.peak_resident_bytes,
                }
            )
        storage.remove_tree(directory)
finally:
    storage.remove_tree(root)
print(json.dumps(results))
"""


@pytest.fixture(scope="module")
def measured() -> dict[tuple[str, int], dict]:
    """Every report's run on both sizes, by `(report, requested bytes)`."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            DRIVER,
            str(SCRIPT),
            str(PRODUCT_ROOT),
            str(SMALL_REQUEST_BYTES),
            str(LARGE_REQUEST_BYTES),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    runs = {(run["report"], run["requested"]): run for run in json.loads(done.stdout)}
    assert set(runs) == {
        (report, size)
        for report in ("agents", "check")
        for size in (SMALL_REQUEST_BYTES, LARGE_REQUEST_BYTES)
    }
    return runs


def _peak(runs: dict, report: str, requested: int) -> int:
    """The measured peak of one run, which has to have exited cleanly with a figure."""
    run = runs[(report, requested)]
    assert run["status"] == 0, (report, requested, run)
    assert run["peak"] > 0, (report, requested, run)
    return run["peak"]


def _assert_peak_does_not_grow(runs: dict, report: str) -> None:
    small = _peak(runs, report, SMALL_REQUEST_BYTES)
    large = _peak(runs, report, LARGE_REQUEST_BYTES)
    assert large <= ALLOWED_GROWTH * small, (
        f"{report}: peak {large} bytes on the larger files against {small} on the smaller, "
        f"{large / small:.2f} times, over the {ALLOWED_GROWTH} allowed"
    )


def test_agents_peak_memory_does_not_grow_with_the_file(measured):
    _assert_peak_does_not_grow(measured, "agents")


def test_check_peak_memory_does_not_grow_with_the_file(measured):
    _assert_peak_does_not_grow(measured, "check")


def test_each_run_exits_zero_with_a_positive_peak(measured):
    for report, requested in sorted(measured):
        run = measured[(report, requested)]
        assert run["status"] == 0, (report, requested, run)
        assert run["peak"] > 0, (report, requested, run)


# ── Unreadable logs: the metrics read that states the coverage keeps no session ──────────────────
#
# With `logs.jsonl` unreadable (a directory at its path), both commands still read `metrics.jsonl`
# to its end to count its unreadable lines. The file here holds a different session id on every
# line, so a read that kept one entry per session would grow with the file; the count-only read
# keeps a counter. Same measurement, same bound.

# Metrics lines are about 300 bytes each; the two sizes are about 20 MB and about 200 MB.
SMALL_METRICS_BYTES = 20_000_000
LARGE_METRICS_BYTES = 200_000_000

UNREADABLE_LOGS_DRIVER = """
import importlib.util
import json
import sys
import tempfile
import time
from pathlib import Path

script, checkout, *sizes = sys.argv[1:]
spec = importlib.util.spec_from_file_location("measure_stream_cost", script)
module = importlib.util.module_from_spec(spec)
sys.modules["measure_stream_cost"] = module
spec.loader.exec_module(module)
storage = module.TemporaryStorage(parent=Path(tempfile.gettempdir()))
root = storage.make_root()
BATCH = 2000


def metrics_line(number):
    point = {
        "attributes": [{"key": "session.id", "value": {"stringValue": f"session-{number:012d}"}}],
        "asDouble": 0.25,
    }
    metric = {"name": "claude_code.cost.usage", "sum": {"dataPoints": [point]}}
    body = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"signal": "metrics", "body": body, "padding": "x" * 80}) + "\\n"


def write_metrics(path, size):
    written = 0
    number = 0
    with storage.open_for_write(path) as handle:
        while written < size:
            batch = "".join(metrics_line(number + step) for step in range(BATCH)).encode()
            handle.write(batch)
            written += len(batch)
            number += BATCH


results = []
try:
    for size in map(int, sizes):
        directory = root / str(size)
        storage.make_directory(directory)
        (directory / "logs.jsonl").mkdir()
        write_metrics(directory / "metrics.jsonl", size)
        for report in module.REPORTS:
            run = module.measure_report(
                report,
                directory,
                checkout_root=Path(checkout),
                output_path=directory / (report + ".out"),
                processes=module.ChildProcesses(),
                clock=time.monotonic,
            )
            results.append(
                {"report": report, "size": size, "status": run.status, "peak": run.peak_resident_bytes}
            )
        storage.remove_tree(directory)
finally:
    storage.remove_tree(root)
print(json.dumps(results))
"""


@pytest.fixture(scope="module")
def measured_with_unreadable_logs() -> dict[tuple[str, int], dict]:
    """Every report's run on both metrics sizes beside an unreadable `logs.jsonl`."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            UNREADABLE_LOGS_DRIVER,
            str(SCRIPT),
            str(PRODUCT_ROOT),
            str(SMALL_METRICS_BYTES),
            str(LARGE_METRICS_BYTES),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    runs = {(run["report"], run["size"]): run for run in json.loads(done.stdout)}
    assert set(runs) == {
        (report, size)
        for report in ("agents", "check")
        for size in (SMALL_METRICS_BYTES, LARGE_METRICS_BYTES)
    }
    return runs


@pytest.mark.parametrize("report", ["agents", "check"])
def test_memory_stays_bounded_with_unreadable_logs_as_metrics_grows_with_distinct_session_ids(
    measured_with_unreadable_logs, report
):
    small = measured_with_unreadable_logs[(report, SMALL_METRICS_BYTES)]
    large = measured_with_unreadable_logs[(report, LARGE_METRICS_BYTES)]

    for run in (small, large):
        assert run["status"] == 0, (report, run)
        assert run["peak"] > 0, (report, run)
    assert large["peak"] <= ALLOWED_GROWTH * small["peak"], (
        f"{report}: peak {large['peak']} bytes on the larger metrics file against "
        f"{small['peak']} on the smaller, over the {ALLOWED_GROWTH} allowed"
    )
