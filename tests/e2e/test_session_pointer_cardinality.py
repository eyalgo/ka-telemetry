"""The session-pointer lookup's memory does not grow with how many rows or models a file has.

`test_session_pointer_memory.py` holds the read to a file whose records repeat four fixed shapes, so
the rows the lookup builds stay four however long the file is. A stream whose records each carry a
new `agent.name` has a row for every record, and one row can meet a new model on every record. The
lookup validates every row of the sessions it is asked about, and it must do that in the space of a
fixed working set, whatever the number of rows or models.

Each case runs the lookup in a child process of its own, over a file a small fresh driver writes in
batches, at 30,000 and 120,000 records, four times apart. Both counts sit past the lookup's fixed
working-set ceiling, so filling that working set cannot be mistaken for growth with the input.
The larger peak resident size is held to 1.25 times the smaller. A stand-in lookup keeps every
record it reads and must exceed the same bound, proving it still rejects growth. The child exits 0 only
when every asked session matched, so a lookup that answered "no match" for a failure cannot pass as
a small one. The driver loads the measuring script's process port, so the figure is read the way the
script reads it: from a small process, because a child forked from a large one starts from that
process's resident size on Linux.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = PRODUCT_ROOT / "tools" / "measure_stream_cost.py"

SESSIONS = ("s0", "s1", "s2", "s3")
SMALL_COUNT = 30_000
LARGE_COUNT = 120_000
ALLOWED_GROWTH = 1.25


def growth_is_bounded(small: int, large: int) -> bool:
    return large <= ALLOWED_GROWTH * small

MATCHED = 0
NO_MATCH = 3

# What the measured child runs, by absolute interpreter with no site and no environment, from the
# checkout: the lookup through the facade (`facade`) or through the note helper (`notes`).
CHILD = """
import sys
from pathlib import Path

from ka_telemetry import stream_usage, transcript_notes

entry, directory, *sessions = sys.argv[1:]
if entry == "retaining":
    with (Path(directory) / "logs.jsonl").open("rb") as handle:
        retained = list(handle)
    sys.exit(0)
reader = stream_usage.Reader(files=stream_usage.Files(), directory=Path(directory))
try:
    if entry == "notes":
        matched = transcript_notes.matched_sessions(sessions, reader)
    else:
        matched = stream_usage.agent_session_matches(tuple(sessions), reader)
except Exception as failure:
    print("raised", type(failure).__name__)
    sys.exit(4)
print("matched" if matched == tuple(sessions) else "unmatched", len(matched))
sys.exit(0 if matched == tuple(sessions) else 3)
"""

# Writes each file in batches so the driver holds no dataset, runs the child over it and reports
# how it ended. A spec is `shape:count`: `rows` is a new `agent.name` on each of `count` records,
# `models` a new model on each, in one row for each asked session, and `late-rows` /
# `late-models` are those followed by two records that make the last row or model unusable.
# `structured-model` and `structured-key` open with one record of every asked session whose model
# (or `workflow.run_id`) is a list, and then hold `count` clean records of unasked sessions, each
# with a session, an agent and a model of its own. `unasked-mixed` and `unasked-structured` open
# with one clean record of every asked session and then hold, for each of `count` unasked sessions,
# a text and a number model in one row, or a list model. `left-out-overflow`, `left-out-mixed`,
# `left-out-keys` and `left-out-models` open with one clean record of every asked session but the
# second, and then hold `count` clean records of unasked sessions; the second asked session is left
# out by `agents`, by records of 1e308 in one row, by a text and a number model in one row, by that
# pair across run ids equal in Python, colliding in `hash` or holding NaN, or by a new model on each
# of `count` records ending in a number. Its rejected rows sit at the start, in the middle and at
# the end of the file, so they cross scratch eviction and reload. `shared-rows` opens with one clean
# record of every asked session, and then holds `count` requests that name no session on the record,
# each under a resource-only session and an agent of its own (the shared group grows while the ask
# stays fixed); `shared-late-bad` is that, followed by two requests of one unasked resource-only
# session whose row cannot be built, so the whole group is left out at the very end.
DRIVER = """
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

script, checkout, entry, child, sessions, *specs = sys.argv[1:]
sessions = sessions.split(",")
spec = importlib.util.spec_from_file_location("measure_stream_cost", script)
module = importlib.util.module_from_spec(spec)
sys.modules["measure_stream_cost"] = module
spec.loader.exec_module(module)


def attribute(key, kind, value):
    return {"key": key, "value": {kind: value}}


def line(session, agent, model, cost=0.0125, model_kind="stringValue", run=None,
         run_kind="stringValue", on_resource=False):
    named = [attribute("session.id", "stringValue", session)]
    record = [
        *([] if on_resource else named),
        attribute("event.name", "stringValue", "api_request"),
        attribute("agent.name", "stringValue", agent),
        attribute("model", model_kind, model),
        attribute("input_tokens", "intValue", 120),
        attribute("output_tokens", "intValue", 480),
        attribute("cost_usd", "doubleValue", cost),
    ]
    if run is not None:
        record.append(attribute("workflow.run_id", run_kind, run))
    export = {"resourceLogs": [{"resource": {"attributes": named if on_resource else []},
                                "scopeLogs": [{"logRecords": [{"attributes": record}]}]}]}
    return json.dumps({"body": export}, separators=(",", ":")) + "\\n"


def write(path, shape, count):
    with path.open("w") as handle:
        batch = []
        if shape == "structured-model":
            batch += [line(s, "agent-fixed", ["m"]) for s in sessions]
        if shape == "structured-key":
            batch += [line(s, "agent-fixed", "model-fixed", run=["r"]) for s in sessions]
        if shape.startswith("unasked-"):
            batch += [line(s, "agent-fixed", "model-fixed") for s in sessions]
        if shape.startswith("left-out-"):
            batch += [line(s, "agent-fixed", "model-fixed") for s in sessions if s != sessions[1]]
        if shape.startswith("shared-"):
            batch += [line(s, "agent-fixed", "model-fixed") for s in sessions]
        for n in range(count):
            session = sessions[n % len(sessions)]
            if shape.startswith("shared-"):
                batch.append(line(f"resource-{n}", f"agent-{n}", "model-fixed", on_resource=True))
                if len(batch) >= 2000:
                    handle.write("".join(batch))
                    batch = []
                continue
            if shape.startswith("left-out-"):
                bad = sessions[1]
                batch.append(line(f"unasked-{n}", "agent-fixed", "model-fixed"))
                if shape == "left-out-overflow" and n in (0, count // 2, count - 1):
                    batch.append(line(bad, "agent-fixed", "model-fixed", cost=1e308))
                elif shape == "left-out-mixed" and n in (0, count // 2, count - 1):
                    batch.append(line(bad, "agent-fixed", "m"))
                    batch.append(line(bad, "agent-fixed", 7, model_kind="intValue"))
                elif shape == "left-out-keys" and n in (0, count // 2, count - 1):
                    for text_run, number_run, kind in (
                        (1, 1.0, "doubleValue"),  # one row: 1 == 1.0
                        (-1, -1, "intValue"),  # beside -2, whose hash is the same
                        (float("nan"), float("nan"), "doubleValue"),  # one row: one shared NaN
                    ):
                        text_kind = "intValue" if isinstance(text_run, int) else "doubleValue"
                        batch.append(line(bad, "agent-fixed", "m", run=text_run,
                                          run_kind=text_kind))
                        batch.append(line(bad, "agent-fixed", -2, model_kind="intValue", run=-2,
                                          run_kind="intValue"))
                        batch.append(line(bad, "agent-fixed", 7, model_kind="intValue",
                                          run=number_run, run_kind=kind))
                elif shape == "left-out-models":
                    batch.append(line(bad, "agent-fixed", f"model-{n}"))
                    if n == count - 1:
                        batch.append(line(bad, "agent-fixed", 7, model_kind="intValue"))
                if len(batch) >= 2000:
                    handle.write("".join(batch))
                    batch = []
                continue
            if shape == "unasked-mixed":
                batch.append(line(f"unasked-{n}", "agent-fixed", "m"))
                batch.append(line(f"unasked-{n}", "agent-fixed", 7, model_kind="intValue"))
            elif shape == "unasked-structured":
                batch.append(line(f"unasked-{n}", "agent-fixed", ["m"]))
            elif shape.startswith("structured-"):
                batch.append(line(f"unasked-{n}", "agent-fixed", f"model-{n}"))
            elif shape in ("rows", "late-rows"):
                batch.append(line(session, f"agent-{n}", "model-fixed"))
            else:
                batch.append(line(session, "agent-fixed", f"model-{n}"))
            if len(batch) == 2000:
                handle.write("".join(batch))
                batch = []
        if shape == "late-rows":
            batch += [line(sessions[0], "late", "model-fixed", cost=1e308)] * 2
        if shape == "late-models":
            batch.append(line(sessions[0], "agent-fixed", 7, model_kind="intValue"))
        if shape == "shared-late-bad":
            batch.append(line("resource-late", "agent-late", "m", on_resource=True))
            batch.append(line("resource-late", "agent-late", 7, model_kind="intValue",
                              on_resource=True))
        handle.write("".join(batch))


processes = module.ChildProcesses()
root = Path(tempfile.mkdtemp(prefix="pointer-cardinality-"))
results = []
try:
    for spec_text in specs:
        shape, count = spec_text.split(":")
        directory = root / spec_text.replace(":", "-")
        directory.mkdir()
        write(directory / "logs.jsonl", shape, int(count))
        out = directory / "child.out"
        argv = [str(Path(sys.executable).absolute()), "-E", "-S", "-B", "-c", child,
                entry, str(directory), *sessions]
        pid = processes.start(argv, cwd=Path(checkout), stdout_path=out)
        ended = processes.wait(pid)
        status = ended.wait_status >> 8 if ended.wait_status & 0x7F == 0 else 128
        results.append({
            "spec": spec_text,
            "status": status,
            "peak": module.peak_bytes_from_maxrss(ended.max_resident_raw, platform=sys.platform),
            "output": out.read_text(),
        })
        shutil.rmtree(directory)
finally:
    shutil.rmtree(root, ignore_errors=True)
print(json.dumps(results))
"""


def measure(entry: str, *specs: str) -> dict[str, dict]:
    """The child's run for each `shape:count` spec, by spec, each from a fresh driver process."""
    done = subprocess.run(
        [
            sys.executable, "-I", "-c", DRIVER, str(SCRIPT), str(PRODUCT_ROOT), entry, CHILD,
            ",".join(SESSIONS), *specs,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    runs = {run["spec"]: run for run in json.loads(done.stdout)}
    assert set(runs) == set(specs)
    return runs


def assert_growth_is_bounded(runs: dict[str, dict], shape: str) -> None:
    small, large = runs[f"{shape}:{SMALL_COUNT}"], runs[f"{shape}:{LARGE_COUNT}"]
    for run in (small, large):
        assert run["status"] == MATCHED and run["peak"] > 0, run
        assert run["output"].startswith(f"matched {len(SESSIONS)}"), run
    assert growth_is_bounded(small["peak"], large["peak"]), (
        f"peak {large['peak']} bytes at {LARGE_COUNT} {shape} against {small['peak']} at "
        f"{SMALL_COUNT}, {large['peak'] / small['peak']:.2f} times, over the "
        f"{ALLOWED_GROWTH} allowed"
    )


LEFT_OUT_SHAPES = ("left-out-overflow", "left-out-mixed", "left-out-keys", "left-out-models")


@pytest.fixture(scope="module")
def facade_runs() -> dict[str, dict]:
    return measure(
        "facade",
        f"rows:{SMALL_COUNT}",
        f"rows:{LARGE_COUNT}",
        f"models:{SMALL_COUNT}",
        f"models:{LARGE_COUNT}",
        f"late-rows:{LARGE_COUNT}",
        f"late-models:{LARGE_COUNT}",
        f"structured-model:{SMALL_COUNT}",
        f"structured-model:{LARGE_COUNT}",
        f"structured-key:{SMALL_COUNT}",
        f"structured-key:{LARGE_COUNT}",
        f"unasked-mixed:{SMALL_COUNT}",
        f"unasked-mixed:{LARGE_COUNT}",
        f"unasked-structured:{SMALL_COUNT}",
        f"unasked-structured:{LARGE_COUNT}",
        *(f"{shape}:{count}" for shape in LEFT_OUT_SHAPES for count in (SMALL_COUNT, LARGE_COUNT)),
    )


def test_peak_memory_does_not_grow_with_distinct_row_keys(facade_runs):
    assert_growth_is_bounded(facade_runs, "rows")


def test_peak_memory_does_not_grow_with_distinct_models_in_one_row(facade_runs):
    assert_growth_is_bounded(facade_runs, "models")


@pytest.mark.parametrize("shape", ["structured-model", "structured-key"])
def test_the_structured_asked_session_answer_does_not_grow_with_the_stream(facade_runs, shape):
    assert_growth_is_bounded(facade_runs, shape)


@pytest.mark.parametrize("shape", ["unasked-mixed", "unasked-structured"])
def test_the_unasked_value_answers_do_not_grow_with_the_stream(facade_runs, shape):
    assert_growth_is_bounded(facade_runs, shape)


@pytest.mark.parametrize("shape", ["late-rows", "late-models"])
def test_a_late_invalid_row_or_model_leaves_out_only_its_session_at_large_size(facade_runs, shape):
    # The late row or model is the last asked session's own: `agents` leaves that session out, and
    # the other asked sessions keep their place, at a size where the stream spills to scratch.
    run = facade_runs[f"{shape}:{LARGE_COUNT}"]
    assert run["status"] == NO_MATCH, run
    assert run["output"].startswith(f"unmatched {len(SESSIONS) - 1}"), run


@pytest.mark.parametrize("shape", LEFT_OUT_SHAPES)
def test_the_bad_forms_keep_the_memory_bar(facade_runs, shape):
    # One asked session is left out and the other three keep their place, at both sizes: an empty
    # tuple fails the output assertion, so a lookup that gave up on the whole call cannot pass as
    # a small one.
    for count in (SMALL_COUNT, LARGE_COUNT):
        run = facade_runs[f"{shape}:{count}"]
        assert run["status"] == NO_MATCH and run["peak"] > 0, run
        assert run["output"].startswith(f"unmatched {len(SESSIONS) - 1}"), run
    small, large = facade_runs[f"{shape}:{SMALL_COUNT}"], facade_runs[f"{shape}:{LARGE_COUNT}"]
    assert growth_is_bounded(small["peak"], large["peak"]), (
        f"peak {large['peak']} bytes at {LARGE_COUNT} {shape} against {small['peak']} at "
        f"{SMALL_COUNT}, {large['peak'] / small['peak']:.2f} times, over the "
        f"{ALLOWED_GROWTH} allowed"
    )


@pytest.fixture(scope="module")
def note_runs() -> dict[str, dict]:
    """The same measurement through `transcript_notes.matched_sessions`, the call `runs` and `steps`
    make."""
    return measure(
        "notes",
        f"rows:{SMALL_COUNT}",
        f"rows:{LARGE_COUNT}",
        f"models:{SMALL_COUNT}",
        f"models:{LARGE_COUNT}",
        f"late-rows:{LARGE_COUNT}",
    )


def test_pointer_read_memory_does_not_grow_with_row_or_model_cardinality_through_matched_sessions(
    note_runs,
):
    assert_growth_is_bounded(note_runs, "rows")
    assert_growth_is_bounded(note_runs, "models")


def test_a_late_invalid_row_takes_only_its_own_pointer_through_matched_sessions(note_runs):
    run = note_runs[f"late-rows:{LARGE_COUNT}"]
    assert run["status"] == NO_MATCH, run
    assert run["output"].startswith(f"unmatched {len(SESSIONS) - 1}"), run


SHARED_SHAPES = ("shared-rows", "shared-late-bad")


@pytest.fixture(scope="module")
def shared_runs() -> dict[str, dict]:
    """Streams whose shared request group grows while the ask stays the four record-named ids."""
    return measure(
        "facade",
        *(f"{shape}:{count}" for shape in SHARED_SHAPES for count in (SMALL_COUNT, LARGE_COUNT)),
    )


def test_resident_memory_is_bounded_as_resource_only_identities_grow(shared_runs):
    # Every asked session names itself on a record and is kept, whatever the shared group holds, so
    # the exact answer is all four and a lookup that gave up on the call cannot pass as a small one.
    assert_growth_is_bounded(shared_runs, "shared-rows")


def test_resident_memory_is_bounded_with_a_late_unasked_bad_row(shared_runs):
    # Clean shared rows, then a late unasked row that makes `agents` leave the whole group out: the
    # four record-named sessions keep their place at both sizes, within the same growth bound.
    assert_growth_is_bounded(shared_runs, "shared-late-bad")


def test_a_lookup_that_keeps_every_record_fails_the_count_bound():
    runs = measure("retaining", f"rows:{SMALL_COUNT}", f"rows:{LARGE_COUNT}")
    small, large = runs[f"rows:{SMALL_COUNT}"], runs[f"rows:{LARGE_COUNT}"]
    for run in (small, large):
        assert run["status"] == 0, run
        assert run["peak"] > 0, run
    assert not growth_is_bounded(small["peak"], large["peak"]), (small, large)
