"""`ka-telemetry agents` finishes when the sessions each add up and a figure across them does not.

The report total, or a `--compare` side's figure, that cannot be added up across sessions is
left out of the report and named in one line (text) or one `totals_not_added_up` entry
(`--json`); every row and every other figure prints as it does for the same records alone, and
the command exits 0.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry agents --dir <scratch> ...` entry point, asserting exit code and stderr.
Every notice is checked against the sentence the change text gives.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
BIG = 1e308
COMPARE = ("--compare", "agent.name", "x", "y")
FIGURES = (
    ("input", "input_tokens"),
    ("output", "output_tokens"),
    ("cache_read", "cache_read_tokens"),
    ("cache_creation", "cache_creation_tokens"),
    ("cost_usd", "cost_usd"),
    ("duration_ms", "duration_ms"),
)
NON_COST = [pair for pair in FIGURES if pair[1] != "cost_usd"]
TOTAL_NOTICE = (
    "The total cost_usd of the rows is left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)
SESSION_LEFT_OUT = (
    "Session {session}'s requests are left out of this report: "
    "ka-telemetry could not add up their cost_usd values."
)


def side_notice(side: str, figures: str, a: str = "x", b: str = "y") -> str:
    """The change text's sentence for a side of `--compare ATTR a b`: with `cost_usd` among its
    figures, the one that also names the two lines under the sides."""
    if "cost_usd" in figures.split(", "):
        return (
            f"The {figures} figures of --compare side {side} are left out of this report, and so "
            f"are the {b} - {a} and {b} / {a} lines: ka-telemetry could not add up "
            f"the side's {figures} values."
        )
    return (
        f"The {figures} figures of --compare side {side} are left out of this report: "
        f"ka-telemetry could not add up the side's {figures} values."
    )


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def number(value: float) -> dict:
    return {"intValue": value} if isinstance(value, int) else {"doubleValue": value}


def line(
    session: str | None,
    *,
    agent: str = "x",
    cost: float = 0.5,
    figures: dict[str, float] | None = None,
    extra: dict[str, object] | None = None,
    invalid_cost: bool = False,
    model: dict | None = None,
) -> str:
    """One `logs.jsonl` line holding one `api_request` record."""
    attributes = [
        attribute("event.name", {"stringValue": "api_request"}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("model", model or {"stringValue": "claude-a"}),
        attribute("cost_usd", {"stringValue": "n/a"} if invalid_cost else number(cost)),
    ]
    attributes += [attribute(name, number(value)) for name, value in (figures or {}).items()]
    attributes += [attribute(name, {"stringValue": text}) for name, text in (extra or {}).items()]
    if session is not None:
        attributes.append(attribute("session.id", {"stringValue": session}))
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def two_of(session: str | None, **kwargs) -> list[str]:
    return [line(session, **kwargs), line(session, **kwargs)]


def run(
    home: Path, *argv: str, command: str = "agents", package: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """The real entry point of `command`, from the code under `package` (this checkout's, unless
    one is given)."""
    empty_path = home / "empty-path"
    empty_path.mkdir(exist_ok=True)
    return base_command_result(subprocess.run(
        [sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", str(home / "logs"), *argv],
        capture_output=True,
        text=True,
        check=False,
        cwd=home,
        env={
            "HOME": str(home),
            "PATH": str(empty_path),
            "PYTHONPATH": str(package or PRODUCT_ROOT),
        },
    ), cwd=home, current=package is None or package == PRODUCT_ROOT)


class Scratch:
    """Fresh directories under one test's directory, so one test can compare several streams."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0

    def agents(self, lines: list[str], *argv: str, as_json: bool = False) -> str:
        """The stdout of `agents` over `lines`, after asserting that it finished cleanly."""
        self.count += 1
        home = self.root / f"home{self.count}"
        (home / "logs").mkdir(parents=True)
        (home / "logs" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
        done = run(home, *argv, *(["--json"] if as_json else []))
        assert done.returncode == 0, done
        assert done.stderr == ""
        assert done.stdout
        return done.stdout.replace(str(home), "<home>")

    def observe(
        self,
        command: str,
        lines: list[str],
        argv: tuple[str, ...],
        as_json: bool,
        package: Path | None = None,
    ) -> tuple[int, str, str]:
        """What `command` did over `lines`: its exit status, its stdout, and the category (the
        text before the first colon) of the last line it wrote to standard error, `""` for none.
        A stop is compared by that category, never by a traceback, whose line numbers move."""
        self.count += 1
        home = self.root / f"home{self.count}"
        (home / "logs").mkdir(parents=True)
        (home / "logs" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
        done = run(home, *argv, *(["--json"] if as_json else []), command=command, package=package)
        written = done.stderr.strip().splitlines()
        error = written[-1].split(":")[0] if written else ""
        return done.returncode, done.stdout.replace(str(home), "<home>"), error


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


A = line("A", cost=BIG)
B = line("B", cost=BIG)
C = line("C", agent="y", cost=0.25)
SCRATCH_1 = [A, B]
SCRATCH_2 = [A, B, C]


def rows_of(text: str) -> list[str]:
    """The row lines of a text report: between the first line and the cost note, less any notice."""
    lines = text.splitlines()[1:]
    end = next(i for i, text_ in enumerate(lines) if text_.startswith("Every cost here"))
    return [
        item
        for item in lines[:end]
        if not item.startswith(("The ", "Session ", "Total cost_usd:"))
    ]


def side_lines(text: str, side: str) -> list[str]:
    """A side's lines in the comparison block: from its own first line to the next side or end."""
    lines = text.splitlines()
    start = next(i for i, item in enumerate(lines) if item.startswith(f"  {side}: "))
    block = [lines[start]]
    for item in lines[start + 1 :]:
        if not item.startswith("    "):
            break
        block.append(item)
    return block


def members(text: str) -> dict:
    return json.loads(text)


def noticed(text: str) -> list[str]:
    return [item for item in text.splitlines() if "left out of this report" in item]


# ── Scratch 1 and scratch 2, in both forms ──────────────────────────────────────────────────


def test_scratch_1_text_names_the_total_and_keeps_both_rows(scratch):
    text = scratch.agents(SCRATCH_1)
    lines = text.splitlines()
    assert lines[0] == "2 agent row(s), 0 unreadable line(s) skipped."
    assert lines[1] == TOTAL_NOTICE
    assert not [item for item in lines if item.startswith("Total cost_usd:")]
    assert rows_of(text) == rows_of(scratch.agents([A])) + rows_of(scratch.agents([B]))


def test_scratch_1_json_nulls_the_total_and_names_it(scratch):
    document = members(scratch.agents(SCRATCH_1, as_json=True))
    keys = list(document)
    assert keys[keys.index("skipped_lines") + 1] == "totals_not_added_up"
    assert document["totals_not_added_up"] == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]}
    ]
    assert document["total_cost_usd"] is None
    alone = [members(scratch.agents([one], as_json=True))["rows"][0] for one in (A, B)]
    assert document["rows"] == alone


def test_scratch_2_text_names_total_and_side_x(scratch):
    text = scratch.agents(SCRATCH_2, *COMPARE)
    lines = text.splitlines()
    assert lines[1:3] == [TOTAL_NOTICE, side_notice("x", "cost_usd")]
    block = side_lines(text, "x")
    assert block[0] == "  x: runs=2"
    assert not [item for item in block if "cost_usd=" in item]
    assert not [item for item in lines if item.startswith(("  y - x", "  y / x"))]
    assert side_lines(text, "y") == side_lines(scratch.agents([C], *COMPARE), "y")


def test_scratch_2_json_nulls_side_x_cost_figures(scratch):
    document = members(scratch.agents(SCRATCH_2, *COMPARE, as_json=True))
    assert document["totals_not_added_up"] == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]},
        {"compare_side": "x", "figures_not_added_up": ["cost_usd"]},
    ]
    x = document["compare"]["a"]
    assert x["total_cost_usd"] is None and x["mean_cost_per_run"] is None
    assert x["totals"]["cost_usd"] is None and x["mean_per_run"]["cost_usd"] is None
    assert x["run_count"] == 2
    assert document["compare"]["diff"] is None and document["compare"]["ratio"] is None
    alone = members(scratch.agents([C], *COMPARE, as_json=True))
    assert document["compare"]["b"] == alone["compare"]["b"]


# ── Which figures are named ─────────────────────────────────────────────────────────────────


def test_total_only_failure_keeps_both_valid_sides(scratch):
    lines = [line("A", agent="x", cost=BIG), line("B", agent="y", cost=BIG)]
    text = scratch.agents(lines, *COMPARE)
    assert noticed(text) == [TOTAL_NOTICE]
    assert "  y - x = 0.000000" in text and "  y / x = 1.000000" in text
    for side in ("x", "y"):
        assert "mean_cost_per_run=" in side_lines(text, side)[0]
    document = members(scratch.agents(lines, *COMPARE, as_json=True))
    assert document["totals_not_added_up"] == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]}
    ]
    assert document["compare"]["diff"] == 0.0 and document["compare"]["ratio"] == 1.0


def test_cancelling_arm_records_leave_both_sides_out_but_not_the_total(scratch):
    def session(name: str) -> list[str]:
        return [
            line(name, cost=BIG, extra={"arm": "x"}),
            line(name, cost=-BIG, extra={"arm": "y"}),
        ]

    lines = [*session("A"), *session("B")]
    options = ("--compare", "arm", "x", "y")
    text = scratch.agents(lines, *options)
    assert "Total cost_usd: 0.000000" in text
    assert noticed(text) == [side_notice("x", "cost_usd"), side_notice("y", "cost_usd")]
    assert text.splitlines()[1] == side_notice("x", "cost_usd")
    assert not [item for item in text.splitlines() if item.startswith(("  y - x", "  y / x"))]
    entries = members(scratch.agents(lines, *options, as_json=True))["totals_not_added_up"]
    assert [entry["compare_side"] for entry in entries] == ["x", "y"]
    assert noticed(scratch.agents(lines)) == []


@pytest.mark.parametrize("label,name", NON_COST, ids=[pair[0] for pair in NON_COST])
def test_each_non_cost_figure_fails_independently_across_sessions(scratch, label, name):
    lines = [
        *[line(s, agent="x", cost=0.1, figures={name: BIG}) for s in ("A", "B")],
        C,
    ]
    text = scratch.agents(lines, *COMPARE)
    assert noticed(text) == [side_notice("x", label)]
    block = side_lines(text, "x")
    assert "mean_cost_per_run=" in block[0] and "total_cost_usd=" in block[0]
    assert not [item for item in block[1:] if f"{label}=" in item]
    assert "  y - x = " in text and "Total cost_usd: " in text
    document = members(scratch.agents(lines, *COMPARE, as_json=True))
    assert document["totals_not_added_up"] == [
        {"compare_side": "x", "figures_not_added_up": [name]}
    ]
    x = document["compare"]["a"]
    assert x["totals"][name] is None and x["mean_per_run"][name] is None
    assert x["totals"]["cost_usd"] == pytest.approx(0.2) and document["compare"]["diff"] is not None


def test_several_figures_failing_together_are_named_in_field_order(scratch):
    both = {"duration_ms": BIG, "input_tokens": BIG}
    lines = [line(s, agent="x", cost=0.1, figures=both) for s in ("A", "B")]
    text = scratch.agents([*lines, C], *COMPARE)
    assert noticed(text) == [side_notice("x", "input, duration_ms")]
    entry = members(scratch.agents([*lines, C], *COMPARE, as_json=True))["totals_not_added_up"][0]
    assert entry["figures_not_added_up"] == ["input_tokens", "duration_ms"]


def test_opposite_infinities_leave_the_total_out(scratch):
    lines = [line("A", cost=math.inf), line("B", cost=-math.inf)]
    text = scratch.agents(lines)
    assert noticed(text) == [TOTAL_NOTICE]
    assert "cost_usd=inf" in text and "cost_usd=-inf" in text
    document = members(scratch.agents(lines, as_json=True))
    assert document["total_cost_usd"] is None and document["totals_not_added_up"]
    both = scratch.agents(lines, *COMPARE)
    assert noticed(both) == [TOTAL_NOTICE, side_notice("x", "cost_usd")]
    sides = members(scratch.agents(lines, *COMPARE, as_json=True))["totals_not_added_up"]
    assert [entry["compare_side"] for entry in sides] == [None, "x"]


def test_integer_costs_of_ten_to_the_308_leave_the_text_total_out_only(scratch):
    tall = 10**308
    lines = [line("A", cost=tall), line("B", cost=tall)]
    assert noticed(scratch.agents(lines)) == [TOTAL_NOTICE]
    document = members(scratch.agents(lines, as_json=True))
    assert document["total_cost_usd"] == 2 * tall
    assert "totals_not_added_up" not in document


def test_integer_costs_of_ten_to_the_308_under_compare_leave_the_text_side_out_only(scratch):
    # CP-789(c) on a side: the text cannot print side x's whole-number cost, so it is left out
    # and named with the total; --json prints both whole numbers and what it printed at the base.
    tall = 10**308
    lines = [line("A", cost=tall), line("B", cost=tall), line("C", agent="y", cost=1)]
    text = scratch.agents(lines, *COMPARE)
    assert noticed(text) == [TOTAL_NOTICE, side_notice("x", "cost_usd")]
    assert side_lines(text, "x")[0] == "  x: runs=2"
    assert not [item for item in text.splitlines() if item.startswith(("  y - x", "  y / x"))]
    name = "integer costs of 10^308, compared"
    seen = scratch.observe("agents", lines, COMPARE, True)
    assert fingerprint(seen) == BASELINE[key_of("agents", name, True)], seen[1]
    document = members(seen[1])
    assert "totals_not_added_up" not in document
    assert document["total_cost_usd"] == 2 * tall + 1
    assert document["compare"]["a"]["total_cost_usd"] == 2 * tall
    assert document["compare"]["a"]["mean_cost_per_run"] == 1e308


def test_metrics_and_session_statements_stay_ahead_of_the_new_notices(scratch):
    # CP-794 and CP-795: the first line keeps what it carries (here the unreadable metrics.jsonl
    # line), the session left out comes next, then the total; in --json the leading members, then
    # `skipped_lines`, `left_out_sessions` and `totals_not_added_up` in that order.
    lines = [*two_of("B", cost=BIG), line("P", cost=BIG), line("Q", cost=BIG)]
    outputs = []
    for as_json in (False, True):
        home = scratch.root / f"metrics-{as_json}"
        (home / "logs").mkdir(parents=True)
        (home / "logs" / "logs.jsonl").write_text("".join(f"{item}\n" for item in lines))
        (home / "logs" / "metrics.jsonl").write_text("garbage {\n")
        done = run(home, *(["--json"] if as_json else []))
        assert (done.returncode, done.stderr) == (0, "")
        outputs.append(done.stdout)
    text, document = outputs[0].splitlines(), members(outputs[1])
    assert text[0].startswith("2 agent row(s), 0 unreadable line(s) skipped. ")
    assert "metrics.jsonl" in text[0]
    assert text[1:3] == [SESSION_LEFT_OUT.format(session="B"), TOTAL_NOTICE]
    keys = list(document)
    at = keys.index("skipped_lines")
    assert keys[:at] == ["unreadable_metric_lines", "metrics_file"]
    assert keys[at : at + 4] == [
        "skipped_lines",
        "left_out_sessions",
        "totals_not_added_up",
        "total_cost_usd",
    ]
    assert document["unreadable_metric_lines"] == 1


def test_a_session_in_the_left_out_class_beside_cross_session_overflow(scratch):
    lines = [*two_of("B", cost=BIG), line("P", cost=BIG), line("Q", cost=BIG)]
    text = scratch.agents(lines)
    assert text.splitlines()[1:3] == [SESSION_LEFT_OUT.format(session="B"), TOTAL_NOTICE]
    keys = list(members(scratch.agents(lines, as_json=True)))
    assert keys.index("totals_not_added_up") == keys.index("left_out_sessions") + 1
    assert keys.index("left_out_sessions") == keys.index("skipped_lines") + 1


@pytest.mark.parametrize("base", [SCRATCH_1, SCRATCH_2], ids=["scratch 1", "scratch 2"])
def test_a_normal_session_beside_a_left_out_figure_keeps_its_row(scratch, base):
    d = line("D", agent="z", cost=0.5)
    options = COMPARE if base is SCRATCH_2 else ()
    text = scratch.agents([*base, d], *options)
    alone, shown = rows_of(scratch.agents([d])), rows_of(text)
    at = shown.index(alone[0])
    assert shown[at : at + len(alone)] == alone
    assert TOTAL_NOTICE in noticed(text)
    document = members(scratch.agents([*base, d], *options, as_json=True))
    own = members(scratch.agents([d], as_json=True))["rows"][0]
    assert own in document["rows"]
    assert document["totals_not_added_up"][0]["compare_side"] is None


def test_overflow_under_where_and_prefix_is_named_with_the_right_labels(scratch):
    lines = [*SCRATCH_2, line("D", agent="z", cost=0.5)]
    where = scratch.agents(lines, "--where", "agent.name=x", *COMPARE)
    assert noticed(where) == [TOTAL_NOTICE, side_notice("x", "cost_usd")]
    assert "  y: no runs" in where
    team = [
        line(session, cost=BIG, extra={"team.run_id": run_id, "team.arm": arm})
        for session, run_id, arm in (("A", "r1", "x"), ("B", "r2", "x"), ("C", "r3", "y"))
    ]
    done = scratch.agents(team, "--prefix", "team", "--compare", "team.arm", "x", "y")
    assert "  x: runs=2" in done and TOTAL_NOTICE in done
    assert side_notice("x", "cost_usd") in done


def test_empty_side_keeps_no_runs_and_equal_values_each_get_a_line(scratch):
    text = scratch.agents(SCRATCH_1, "--compare", "agent.name", "x", "z")
    assert "  z: no runs" in text
    assert noticed(text) == [TOTAL_NOTICE, side_notice("x", "cost_usd", "x", "z")]
    same = scratch.agents(SCRATCH_1, "--compare", "agent.name", "x", "x")
    assert noticed(same).count(side_notice("x", "cost_usd", "x", "x")) == 2
    only_b = [
        line("A", agent="x", cost=0.25),
        line("B", agent="y", cost=BIG),
        line("C", agent="y", cost=BIG),
    ]
    text = scratch.agents(only_b, *COMPARE)
    assert noticed(text) == [TOTAL_NOTICE, side_notice("y", "cost_usd")]
    assert "mean_cost_per_run=" in side_lines(text, "x")[0]
    big_input = {"input_tokens": BIG}
    mixed = [
        line("A", cost=BIG),
        line("B", cost=BIG),
        line("C", agent="y", figures=big_input),
        line("D", agent="y", figures=big_input),
    ]
    entries = members(scratch.agents(mixed, *COMPARE, as_json=True))["totals_not_added_up"]
    assert entries == [
        {"compare_side": None, "figures_not_added_up": ["cost_usd"]},
        {"compare_side": "x", "figures_not_added_up": ["cost_usd"]},
        {"compare_side": "y", "figures_not_added_up": ["input_tokens"]},
    ]


def test_invalid_values_beside_an_unavailable_figure(scratch):
    lines = [*SCRATCH_2, line("A", cost=BIG, invalid_cost=True), "garbage {"]
    text = scratch.agents(lines, *COMPARE)
    first = text.splitlines()[0]
    assert "1 unreadable line(s) skipped" in first
    assert text.splitlines()[1:3] == [TOTAL_NOTICE, side_notice("x", "cost_usd")]
    assert not [item for item in text.splitlines() if item.startswith("Total cost_usd:")]
    assert "cost_usd=" in text and "(invalid: 1)" in rows_of(text)[0] + rows_of(text)[1]
    assert "(invalid: 1)" not in side_lines(text, "x")[0]
    document = members(scratch.agents(lines, *COMPARE, as_json=True))
    assert document["invalid_values"] == {"total_cost_usd": 1}
    assert document["compare"]["a"]["invalid_values"] == {"cost_usd": 1}
    assert document["rows"][0]["invalid_values"] == {"cost_usd": 1}


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_stdout_is_whole_and_stderr_is_empty(tmp_path, as_json):
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True)
    (home / "logs" / "logs.jsonl").write_text("".join(f"{item}\n" for item in SCRATCH_2))
    done = run(home, *COMPARE, *(["--json"] if as_json else []))
    assert (done.returncode, done.stderr) == (0, "")
    if as_json:
        assert json.loads(done.stdout)
    else:
        assert done.stdout.endswith("\n")
        assert done.stdout.splitlines()[:2] == [
            "3 agent row(s), 0 unreadable line(s) skipped.",
            TOTAL_NOTICE,
        ]


# ── Pins: what this change must leave as it was ─────────────────────────────────────────────
#
# Each pin is the exit status, the SHA-256 of stdout and the error category that the product at
# commit 17e5a1a (the change's base) produced for the stream, taken from a disposable clone of
# that commit. A mismatch prints the actual stdout.

NORMAL = [
    line("A", cost=0.25, figures={"input_tokens": 3}),
    line("B", cost=0.5, agent="y", figures={"input_tokens": 5, "duration_ms": 7}),
    line("C", cost=0.125),
    line("C", cost=0.125),
]
LIST_MODEL = {"stringValue": ["m"]}
OBJECT_MODEL = {"stringValue": {"name": "m"}}
HUGE_INPUT = {"input_tokens": 10**400}
NEW_MARKERS = ("The total cost_usd of the rows", "--compare side", "totals_not_added_up")
EXCLUDED_BESIDE_FINITE = [*two_of("B", cost=BIG), line("A", cost=0.25)]
TWO_INFS = [line("A", cost=math.inf), line("B", cost=math.inf)]

# name -> (stream, options)
PINS: dict[str, tuple[list[str], tuple[str, ...]]] = {
    "scratch 1 filtered to A": (SCRATCH_1, ("--where", "session.id=A")),
    "scratch 2 filtered to A": (SCRATCH_2, ("--where", "session.id=A", *COMPARE)),
    "an excluded session beside a finite one": (EXCLUDED_BESIDE_FINITE, ()),
    "an excluded session beside a finite one, compared": (EXCLUDED_BESIDE_FINITE, COMPARE),
    "every session excluded": (two_of("B", cost=BIG), ()),
    "no row selected": (SCRATCH_1, ("--where", "agent.name=nobody")),
    "no row selected, compared": (SCRATCH_1, ("--where", "agent.name=nobody", *COMPARE)),
    "sums that add up": (NORMAL, ()),
    "sums that add up, compared": (NORMAL, COMPARE),
    "one inf": ([line("A", cost=math.inf)], ()),
    "one -inf": ([line("A", cost=-math.inf)], ()),
    "one nan": ([line("A", cost=math.nan)], ()),
    "inf and a finite cost across sessions": ([line("A", cost=math.inf), line("B")], ()),
    "inf twice across sessions": (TWO_INFS, ()),
    "nan and a finite cost across sessions": ([line("A", cost=math.nan), line("B")], ()),
    "inf twice across sessions, compared": (TWO_INFS, COMPARE),
    "a single session adding to inf": ([line("A", cost=math.inf), line("A", cost=1.0)], ()),
}
# `check` takes no filter and no comparison: its streams are the ones above, unfiltered.
CHECK_STREAMS = {
    "scratch 1": SCRATCH_1,
    "scratch 2": SCRATCH_2,
    "an excluded session beside a finite one": EXCLUDED_BESIDE_FINITE,
    "every session excluded": two_of("B", cost=BIG),
    "an excluded session beside sessions that overflow together": [
        *two_of("B", cost=BIG),
        line("P", cost=BIG),
        line("Q", cost=BIG),
    ],
    "sums that add up": NORMAL,
    "one inf": [line("A", cost=math.inf)],
    "one nan": [line("A", cost=math.nan)],
    "inf twice across sessions": TWO_INFS,
    "two integer costs of 10^308 across sessions": [
        line("A", cost=10**308),
        line("B", cost=10**308),
    ],
}
STOPS: dict[str, tuple[list[str], tuple[str, ...]]] = {
    "an integer cost of 10^400 alone": ([line("A", cost=10**400)], ()),
    "a mean that cannot be computed though every total adds up": (
        [line("A", figures=HUGE_INPUT), line("B", figures=HUGE_INPUT)],
        COMPARE,
    ),
}
BASELINE: dict[str, dict] = {
    "agents | scratch 1 filtered to A | text": {
        "exit": 0,
        "stdout": "40b638c856d68ce1be985d1ca2ff8875115ecddeda118ac87b909531ad8a9483",
        "error": "",
    },
    "agents | scratch 1 filtered to A | json": {
        "exit": 0,
        "stdout": "873e0011c510cfbbc5fab8eb64936c4a6ce6703215405d7d70caa413da1cccf7",
        "error": "",
    },
    "agents | scratch 2 filtered to A | text": {
        "exit": 0,
        "stdout": "184fac970e2d317a4a40a93f6c1f74b22ad52923605e4f4571ce58eb1aa570e5",
        "error": "",
    },
    "agents | scratch 2 filtered to A | json": {
        "exit": 0,
        "stdout": "ad554aad284fec453d8a8b6db3aeb72e5a9b9a49a8de0aad5b0ffe52db4d959e",
        "error": "",
    },
    "agents | an excluded session beside a finite one | text": {
        "exit": 0,
        "stdout": "46c05f74f0ee57ac8fd23c7dcd04cb038b14996a78928e10d4cbdae5c40c19ca",
        "error": "",
    },
    "agents | an excluded session beside a finite one | json": {
        "exit": 0,
        "stdout": "26cf6e6da1a6347bf868adeecc99d7e2a17a8582fae5448b20d432188ef4e8a4",
        "error": "",
    },
    "agents | an excluded session beside a finite one, compared | text": {
        "exit": 0,
        "stdout": "91b8bc35238cd8d1dac725bfd90d3ef2ec605ec6384ba402c2c79ac2b9d27391",
        "error": "",
    },
    "agents | an excluded session beside a finite one, compared | json": {
        "exit": 0,
        "stdout": "4961b96d8b9396dbc70f93c36c3557b36925bb8ad15e22f476848e8b648175a5",
        "error": "",
    },
    "agents | every session excluded | text": {
        "exit": 0,
        "stdout": "0e5eaaedc5999c5514dd9e0cf65772a4f0c6d8a11457d98e0d0dd2157c7448db",
        "error": "",
    },
    "agents | every session excluded | json": {
        "exit": 0,
        "stdout": "199b70f706f50645f2b3f778559cea6315889a9d9297a342f2ec65c39376079e",
        "error": "",
    },
    "agents | no row selected | text": {
        "exit": 0,
        "stdout": "cf4f3ee6498a40ee858a72cd1f54158c11963179361268fda629dc38fe516339",
        "error": "",
    },
    "agents | no row selected | json": {
        "exit": 0,
        "stdout": "c3ab89422e1812c00e667de87e56fedb708bdc8247636f55dea6b8c0ac4e3e83",
        "error": "",
    },
    "agents | no row selected, compared | text": {
        "exit": 0,
        "stdout": "d4e71b568794edc4024a1107d99505016045a5b3dee60facd1c69ca351fce222",
        "error": "",
    },
    "agents | no row selected, compared | json": {
        "exit": 0,
        "stdout": "5c44e6c749c3bdd0d5a2558155e27328e5fa9568923ac959eaac2e20fccebe28",
        "error": "",
    },
    "agents | sums that add up | text": {
        "exit": 0,
        "stdout": "2668934e4eda90c21753fccafc1e41c60eb9b1ddcc328fe4a80a7f8d529bc7e4",
        "error": "",
    },
    "agents | sums that add up | json": {
        "exit": 0,
        "stdout": "513a8c3172a286f1bd4d22d2715e276797c4accdef52bbc2ee690f6d7a690ad4",
        "error": "",
    },
    "agents | sums that add up, compared | text": {
        "exit": 0,
        "stdout": "1b4632c503c0542355a739e71de6427df9acd0724bc8234af478ba272d9ef61d",
        "error": "",
    },
    "agents | sums that add up, compared | json": {
        "exit": 0,
        "stdout": "1a8b8943317341e9b38b7ea25b467965438894a6493ebf44c0ad0507f9463280",
        "error": "",
    },
    "agents | one inf | text": {
        "exit": 0,
        "stdout": "b4b5da2314860db59bbf1e4f7b82566c76ad7f65a8dc70772de0f5986d5a13e6",
        "error": "",
    },
    "agents | one inf | json": {
        "exit": 0,
        "stdout": "5a7d8fea29899323727e44a399949ef5f3425245b132771b603e81fa3e0625fd",
        "error": "",
    },
    "agents | one -inf | text": {
        "exit": 0,
        "stdout": "afc05095372bba82e5e8362bc5f9ea5466643642d7f92b69c0af8be86c6b2485",
        "error": "",
    },
    "agents | one -inf | json": {
        "exit": 0,
        "stdout": "b08a9170f24fba731c8ea4a479e260796b5fdb1ee8f441c84a24d0505276e1a5",
        "error": "",
    },
    "agents | one nan | text": {
        "exit": 0,
        "stdout": "1952343a148561b7b5d180241e335f8771efa9a16e4d810b0b7997990e642280",
        "error": "",
    },
    "agents | one nan | json": {
        "exit": 0,
        "stdout": "2edcc97963e286e55ba1c6d2cd46c8670fb39e1fdafa58bba3c48c239ec025fe",
        "error": "",
    },
    "agents | inf and a finite cost across sessions | text": {
        "exit": 0,
        "stdout": "380ca9f7c8f4674f97a0c60a0846b952ba4be3992df649342076a4a9dc6ec700",
        "error": "",
    },
    "agents | inf and a finite cost across sessions | json": {
        "exit": 0,
        "stdout": "0250c02458d492d79b4d01d3a05387300c1eb43de44ab320ddc1ac74230cf10d",
        "error": "",
    },
    "agents | inf twice across sessions | text": {
        "exit": 0,
        "stdout": "a72fbdcf8b80eedb18d24dc66b83795f6cda5ae64b9da5e653aafac0bb3f1db7",
        "error": "",
    },
    "agents | inf twice across sessions | json": {
        "exit": 0,
        "stdout": "6f0069dcc6e517dee12b0c604ef2fb66d6603e669d096c8c239571e99a8f17c3",
        "error": "",
    },
    "agents | nan and a finite cost across sessions | text": {
        "exit": 0,
        "stdout": "06749856ced0c4b18b58a9602e66ea833ec3ac50f663dacc35fb46a4f7ebfaeb",
        "error": "",
    },
    "agents | nan and a finite cost across sessions | json": {
        "exit": 0,
        "stdout": "5e5608cdabd0d836424bd64eaabd0c7f1c89a53a7dd5c252101e0eb99d27b7ee",
        "error": "",
    },
    "agents | inf twice across sessions, compared | text": {
        "exit": 0,
        "stdout": "0b895b54f2adff27386bda9ee73c773fbdfb3f7e975e02bc3f197ce2ab31bccb",
        "error": "",
    },
    "agents | inf twice across sessions, compared | json": {
        "exit": 0,
        "stdout": "e0fc1cd002cf0b492d6ddb7c4be5565d0b6bda659af7239562d180a945890c36",
        "error": "",
    },
    "agents | a single session adding to inf | text": {
        "exit": 0,
        "stdout": "167a4ea572563ce72b707c1fbbdb69039dee88b45ea5815eb93a6f3ffffa57e3",
        "error": "",
    },
    "agents | a single session adding to inf | json": {
        "exit": 0,
        "stdout": "d0f378b26655b19a26468f958232602a1eeb657f1f83b1155e8f7ba031a33f98",
        "error": "",
    },
    "check | scratch 1 | text": {
        "exit": 0,
        "stdout": "3cda658842cdff31628c8faeadbc9e9ed43f421da3aed4c034a8cddcae19874e",
        "error": "",
    },
    "check | scratch 1 | json": {
        "exit": 0,
        "stdout": "0ad47e6a336dbad98809a65c5c6b2419a40f8970f890164db4d9d58c69b608ac",
        "error": "",
    },
    "check | scratch 2 | text": {
        "exit": 0,
        "stdout": "12d59aa5621d54e72d9250e032bebf4e815d43fbc44da4cc597ff737d258ab9c",
        "error": "",
    },
    "check | scratch 2 | json": {
        "exit": 0,
        "stdout": "be2258ba6f315650c022e842007c8127973c9ed2eff98617f4658fe34748ca50",
        "error": "",
    },
    "check | an excluded session beside a finite one | text": {
        "exit": 0,
        "stdout": "756866469c65f3bfc84fd1f78f239ff4909d8b4e48799b18e6f054895f9a79af",
        "error": "",
    },
    "check | an excluded session beside a finite one | json": {
        "exit": 0,
        "stdout": "e33d6f273f79e199021bc8ec47cbcf62276a4378c4cc4133d9a0fa29a5ab9795",
        "error": "",
    },
    "check | every session excluded | text": {
        "exit": 0,
        "stdout": "85cb69ab282a75c7e6a07845285d3905a0e5e0cb0e463815b626c7302d1e241f",
        "error": "",
    },
    "check | every session excluded | json": {
        "exit": 0,
        "stdout": "82d86e71e53becc3e6a30648ed9374f8b776ff67d1dbe7713ee4d0969b9d9f70",
        "error": "",
    },
    "check | an excluded session beside sessions that overflow together | text": {
        "exit": 0,
        "stdout": "a432ae8b3ef896e308d337a937b904b8becafc2571e89238df527d0b64359415",
        "error": "",
    },
    "check | an excluded session beside sessions that overflow together | json": {
        "exit": 0,
        "stdout": "69446b6199408beb129f9c2645f54b2ed62be358cebec7b42e0d2132dd35e4e3",
        "error": "",
    },
    "agents | integer costs of 10^308, compared | json": {
        "exit": 0,
        "stdout": "cd5643aadc7cfabbe3d155ecf92864e911aad1825665ef787f49cffcd66644a9",
        "error": "",
    },
    "check | sums that add up | text": {
        "exit": 0,
        "stdout": "9c87133cd34d52efbd2452e1a326489cfa7e68530807bef9c0619ee6e1e25f09",
        "error": "",
    },
    "check | sums that add up | json": {
        "exit": 0,
        "stdout": "580bf86dcc0cfeeeb7d97bfca243876519e380dedcd005b077d426558c367edc",
        "error": "",
    },
    "check | one inf | text": {
        "exit": 0,
        "stdout": "dcc9287e026fc7e1a1e31ebb8a4aad58be5ee85c0335c8e3ff98a3de96efdf12",
        "error": "",
    },
    "check | one inf | json": {
        "exit": 0,
        "stdout": "e2f1ca1fbe18e6a8a82cb0b048dbe75dfe718928842d9d8b6a44aca9476219a1",
        "error": "",
    },
    "check | one nan | text": {
        "exit": 0,
        "stdout": "62868fa5ca036456635f6714b4277aa68e8916eb4bf24b44c36045dc4f738883",
        "error": "",
    },
    "check | one nan | json": {
        "exit": 0,
        "stdout": "5a82940ab923a847b4503670103e8bffcbea69afcd24ee93219ebb3f1a1d96fe",
        "error": "",
    },
    "check | inf twice across sessions | text": {
        "exit": 0,
        "stdout": "fcf56df3822d0204537833082f2d616ff8741c0962cddb50f3c21165e148cadb",
        "error": "",
    },
    "check | inf twice across sessions | json": {
        "exit": 0,
        "stdout": "020a2edabe613bb329d445edbc9f79e298e536738b020ffab4a1765d1a29ad3a",
        "error": "",
    },
    "check | two integer costs of 10^308 across sessions | text": {
        "exit": 0,
        "stdout": "3cda658842cdff31628c8faeadbc9e9ed43f421da3aed4c034a8cddcae19874e",
        "error": "",
    },
    "check | two integer costs of 10^308 across sessions | json": {
        "exit": 0,
        "stdout": "0ad47e6a336dbad98809a65c5c6b2419a40f8970f890164db4d9d58c69b608ac",
        "error": "",
    },
    "agents | an integer cost of 10^400 alone | text": {
        "exit": 1,
        "stdout": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "error": "OverflowError",
    },
    "agents | an integer cost of 10^400 alone | json": {
        "exit": 1,
        "stdout": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "error": "OverflowError",
    },
    "agents | a mean that cannot be computed though every total adds up | text": {
        "exit": 1,
        "stdout": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "error": "OverflowError",
    },
    "agents | a mean that cannot be computed though every total adds up | json": {
        "exit": 1,
        "stdout": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "error": "OverflowError",
    },
}


def key_of(command: str, name: str, as_json: bool) -> str:
    return f"{command} | {name} | {'json' if as_json else 'text'}"


def fingerprint(seen: tuple[int, str, str]) -> dict:
    status, stdout, error = seen
    return {"exit": status, "stdout": hashlib.sha256(stdout.encode()).hexdigest(), "error": error}


def pinned(scratch, command: str, name: str, lines, options) -> list[str]:
    """Both forms of `command` over `lines` equal what the base printed; their stdout, text then
    JSON, for any further check."""
    outputs = []
    for as_json in (False, True):
        seen = scratch.observe(command, lines, options, as_json)
        assert fingerprint(seen) == BASELINE[key_of(command, name, as_json)], seen[1]
        outputs.append(seen[1])
    return outputs


def assert_no_aggregate_notice(output: str) -> None:
    for marker in NEW_MARKERS:
        assert marker not in output


@pytest.mark.parametrize("name", ["scratch 1 filtered to A", "scratch 2 filtered to A"])
def test_filtering_scratch_1_to_a_prints_what_it_printed(scratch, name):
    for output in pinned(scratch, "agents", name, *PINS[name]):
        assert_no_aggregate_notice(output)


@pytest.mark.parametrize(
    "name",
    [
        "an excluded session beside a finite one",
        "an excluded session beside a finite one, compared",
        "every session excluded",
        "no row selected",
        "no row selected, compared",
    ],
)
def test_excluded_session_beside_a_finite_one_is_unchanged(scratch, name):
    for output in pinned(scratch, "agents", name, *PINS[name]):
        assert_no_aggregate_notice(output)


def test_the_excluded_session_beside_a_finite_one_still_prints_the_finite_total(scratch):
    name = "an excluded session beside a finite one"
    text, _ = pinned(scratch, "agents", name, *PINS[name])
    assert "Total cost_usd: 0.250000" in text
    assert SESSION_LEFT_OUT.format(session="B") in text


@pytest.mark.parametrize("name", ["sums that add up", "sums that add up, compared"])
def test_normally_summing_totals_and_comparisons_are_unchanged(scratch, name):
    for output in pinned(scratch, "agents", name, *PINS[name]):
        assert_no_aggregate_notice(output)


@pytest.mark.parametrize(
    "name",
    [
        "one inf",
        "one -inf",
        "one nan",
        "inf and a finite cost across sessions",
        "inf twice across sessions",
        "nan and a finite cost across sessions",
        "inf twice across sessions, compared",
        "a single session adding to inf",
    ],
)
def test_a_single_nonfinite_total_prints_as_it_did(scratch, name):
    text, as_json = pinned(scratch, "agents", name, *PINS[name])
    assert_no_aggregate_notice(text)
    assert "Total cost_usd: " in text
    assert '"total_cost_usd": null' not in as_json


@pytest.mark.parametrize("name", sorted(CHECK_STREAMS))
def test_check_is_unchanged_on_these_streams(scratch, name):
    pinned(scratch, "check", name, CHECK_STREAMS[name], ())


@pytest.mark.parametrize("name", sorted(STOPS))
def test_streams_outside_the_class_still_stop(scratch, name):
    lines, options = STOPS[name]
    for as_json in (False, True):
        seen = scratch.observe("agents", lines, options, as_json)
        assert seen[0] != 0 and seen[1] == ""
        assert fingerprint(seen) == BASELINE[key_of("agents", name, as_json)]


ROW_KEY_NOTICE = (
    "ka-telemetry could not use some requests' workflow.run_id, because those values are lists "
    "or objects rather than text; it counts those requests as if those values were absent."
)


def test_scratch_1_beside_an_unhashable_row_key_finishes_and_adds_no_totals_across_sessions(
    scratch,
):
    lines = [*SCRATCH_1, line("D", extra={"workflow.run_id": ["x"]})]
    status, text, error = scratch.observe("agents", lines, (), False)
    assert (status, error) == (0, "")
    assert ROW_KEY_NOTICE in text.splitlines()
    assert TOTAL_NOTICE in text.splitlines()
    status, as_json, error = scratch.observe("agents", lines, (), True)
    assert (status, error) == (0, "")
    document = json.loads(as_json)
    assert document["row_keys_not_used"] == [{"key": "workflow.run_id"}]
    assert document["totals_not_added_up"]


MODEL_NOTICE = (
    "Session D's requests are counted in this report, but some of their models are not text, "
    "so ka-telemetry could not use those models and does not list them."
)
READ_PAST_MODELS = {
    "scratch 1 beside a list model": LIST_MODEL,
    "scratch 1 beside an object model": OBJECT_MODEL,
}


@pytest.mark.parametrize("name", sorted(READ_PAST_MODELS))
def test_a_structured_model_beside_scratch_1_finishes_and_names_the_session(scratch, name):
    lines = [*SCRATCH_1, line("D", model=READ_PAST_MODELS[name])]
    status, text, error = scratch.observe("agents", lines, (), False)
    assert (status, error) == (0, "")
    assert MODEL_NOTICE + "\n" in text.splitlines(keepends=True)
    status, as_json, error = scratch.observe("agents", lines, (), True)
    assert (status, error) == (0, "")
    assert json.loads(as_json)["models_not_used"] == [{"session_id": "D"}]


def test_a_derived_figure_that_fails_with_every_total_available_still_stops(scratch):
    lines, options = STOPS["a mean that cannot be computed though every total adds up"]
    assert scratch.observe("agents", lines, options, False)[2] == "OverflowError"
    assert scratch.observe("agents", lines, options, True)[2] == "OverflowError"
    # The same records without --compare finish: only the mean, with its totals available, stops.
    assert "2 agent row(s)" in scratch.agents(lines)
