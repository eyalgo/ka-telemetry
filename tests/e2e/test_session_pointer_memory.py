"""The session-pointer read's memory does not grow with the file it reads.

`runs` and `steps` point each session they show at its cost through
`transcript_notes.matched_sessions`, which reads `logs.jsonl`. The read folds the file a line at a
time, so its peak resident set over a file ten times larger is about the same as over a small one.
The test generates `logs.jsonl` at about 20 MB and about 200 MB with the generator in
`tools/measure_stream_cost.py`, runs the script's session-pointer read (`matched_sessions` in a
child process of its own) on each, and holds the larger peak to 1.5 times the smaller.

The child exits 0 only when every asked session matched, so a read that gave "no match" for a
failure cannot pass as a small one. The measuring is done by the script, unchanged, and from a small
fresh driver process: a child forked from a large process starts from that process's resident size
on Linux, so measuring under pytest would set a floor that can hide growth
(`tools/measure_stream_cost.py`, `ChildProcesses`).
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

# Loads the script by path in a fresh interpreter and prints, as JSON, how the session-pointer read
# fared on each size. It keeps no dataset of its own in memory: the script writes in batches.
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
        run = module.measure_report(
            module.SESSION_POINTER_READ,
            directory,
            checkout_root=Path(checkout),
            output_path=directory / "session-pointers.out",
            processes=module.ChildProcesses(),
            clock=time.monotonic,
        )
        results.append(
            {"requested": requested, "status": run.status, "peak": run.peak_resident_bytes}
        )
        storage.remove_tree(directory)
finally:
    storage.remove_tree(root)
print(json.dumps(results))
"""


@pytest.fixture(scope="module")
def measured() -> dict[int, dict]:
    """The session-pointer read's run on both sizes, by requested bytes."""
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
    runs = {run["requested"]: run for run in json.loads(done.stdout)}
    assert set(runs) == {SMALL_REQUEST_BYTES, LARGE_REQUEST_BYTES}
    return runs


def test_session_pointer_peak_memory_does_not_grow_with_the_file(measured):
    small = measured[SMALL_REQUEST_BYTES]["peak"]
    large = measured[LARGE_REQUEST_BYTES]["peak"]

    assert large <= ALLOWED_GROWTH * small, (
        f"peak {large} bytes on the larger file against {small} on the smaller, "
        f"{large / small:.2f} times, over the {ALLOWED_GROWTH} allowed"
    )


def test_each_session_pointer_run_exits_zero_with_a_positive_peak(measured):
    for requested, run in sorted(measured.items()):
        assert run["status"] == 0, (requested, run)
        assert run["peak"] > 0, (requested, run)
