"""`ka-telemetry check` finishes, and names the session, when one session cannot be put together.

A session whose six figures cannot be added up, or whose models cannot be compared, used to stop
`check` with a traceback. It is now left out of the totals check and named in one line (text) or
one `left_out_sessions` member (`--json`), and the command exits 0. A check the command already
finished prints exactly what it printed before, and a stream it still cannot finish still stops.

The file is self-contained: it writes its own streams and runs the real
`python -B -m ka_telemetry check --dir .ka-telemetry ...` entry point from a fresh home, asserting
exit status and stderr. Every expected line and member is written out here.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from e2e.support import held_baseline
from e2e.test_stream_coverage import base_command_result

PRODUCT_ROOT = Path(__file__).resolve().parent.parent.parent
BIG = 1e308
TEXT = {"stringValue": "claude-a"}
NUMBER = {"intValue": 7}
FIGURES = (
    ("input", "input_tokens"),
    ("output", "output_tokens"),
    ("cache_read", "cache_read_tokens"),
    ("cache_creation", "cache_creation_tokens"),
    ("cost_usd", "cost_usd"),
    ("duration_ms", "duration_ms"),
)
_LEFT_OUT = "Session {session}'s requests are left out of the totals check: "
FIGURES_LINE = _LEFT_OUT + "ka-telemetry could not add up their {figures} values."
MODELS_LINE = (
    _LEFT_OUT + "some of their models are text and some are not, so ka-telemetry could not "
    "compare them."
)
BOTH_LINE = (
    _LEFT_OUT + "ka-telemetry could not add up their {figures} values, and some of their models "
    "are text and some are not, so it could not compare the models."
)
NO_METRICS = (
    "No metrics.jsonl was found in .ka-telemetry, so no session has a cost metric to check "
    "against.\n"
)
HEADING = "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
NO_SESSIONS = "  No sessions to check.\n"
LOGS_COVERAGE = (
    "Unreadable lines in logs.jsonl, skipped and left out of the totals check: {count}.\n"
)
METRICS_COVERAGE = (
    "Unreadable lines in metrics.jsonl, skipped and left out of the totals check: {count}.\n"
)
EMPTY_CHECK = NO_METRICS + HEADING + NO_SESSIONS


def attribute(key: str, value: dict) -> dict:
    return {"key": key, "value": value}


def number(value: float) -> dict:
    return {"intValue": value} if isinstance(value, int) else {"doubleValue": value}


def line(
    session: str | None,
    *,
    agent: str = "worker",
    cost: float = 0.5,
    model: dict | None = TEXT,
    figures: dict[str, float] | None = None,
    on_record: bool = True,
    on_resource: bool = False,
    extra: dict[str, dict] | None = None,
) -> str:
    """One `logs.jsonl` line holding one `api_request`; `figures` adds named numeric attributes."""
    attributes = [
        attribute("event.name", {"stringValue": "api_request"}),
        attribute("agent.name", {"stringValue": agent}),
        attribute("cost_usd", number(cost)),
    ]
    if model is not None:
        attributes.append(attribute("model", model))
    attributes += [attribute(name, number(value)) for name, value in (figures or {}).items()]
    attributes += [attribute(name, value) for name, value in (extra or {}).items()]
    resource = []
    if session is not None:
        placed = attribute("session.id", {"stringValue": session})
        if on_record:
            attributes.append(placed)
        if on_resource:
            resource.append(placed)
    scope = {"logRecords": [{"attributes": attributes}]}
    export = {"resourceLogs": [{"resource": {"attributes": resource}, "scopeLogs": [scope]}]}
    return json.dumps({"body": export})


def overflowing(session: str | None, *, agent: str = "worker", **options) -> list[str]:
    return [
        line(session, agent=agent, cost=BIG, **options),
        line(session, agent=agent, cost=BIG, **options),
    ]


def mixed_models(session: str | None, *, agent: str = "worker") -> list[str]:
    return [line(session, agent=agent, model=TEXT), line(session, agent=agent, model=NUMBER)]


def figures_overflowing(session: str | None, names: tuple[str, ...]) -> list[str]:
    """Two records of one row whose named figures are each `1e308`, so each sum overflows."""
    both = {name: BIG for name in names if name != "cost_usd"}
    cost = BIG if "cost_usd" in names else 0.5
    return [line(session, cost=cost, figures=both), line(session, cost=cost, figures=both)]


def metrics_line(*points: tuple[str, float]) -> str:
    data_points = [
        {
            "attributes": [
                attribute("query_source", {"stringValue": "main"}),
                attribute("session.id", {"stringValue": session}),
            ],
            "startTimeUnixNano": "1788989273064000000",
            "timeUnixNano": "1788989273225000000",
            "asDouble": value,
        }
        for session, value in points
    ]
    metric = {
        "name": "claude_code.cost.usage",
        "unit": "USD",
        "sum": {"aggregationTemporality": 1, "dataPoints": data_points},
    }
    body = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
    return json.dumps({"signal": "metrics", "body": body})


class Scratch:
    """Fresh homes under one test's directory, so one test can compare several streams."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0

    def home(self, logs: list[str] | str | None, metrics: list[str] | str | None = None) -> Path:
        """A home whose `logs.jsonl` and `metrics.jsonl` are the lines given, or a stated state:
        `"empty"`, `"directory"`, or `None` for no file at all."""
        self.count += 1
        home = self.root / f"home{self.count}"
        stream = home / ".ka-telemetry"
        stream.mkdir(parents=True)
        for name, content in (("logs.jsonl", logs), ("metrics.jsonl", metrics)):
            if content is None:
                continue
            if content == "directory":
                (stream / name).mkdir()
            elif content == "empty":
                (stream / name).write_text("")
            else:
                (stream / name).write_text("".join(f"{item}\n" for item in content))
        return home

    def run(
        self,
        command: str,
        logs: list[str] | str | None,
        metrics: list[str] | str | None = None,
        *argv: str,
        json_output: bool,
        package: Path = PRODUCT_ROOT,
        directory: str = ".ka-telemetry",
    ) -> subprocess.CompletedProcess[str]:
        """The real entry point of `command`, from the code under `package`."""
        home = self.home(logs, metrics)
        empty_path = home / "empty-path"
        empty_path.mkdir()
        return base_command_result(subprocess.run(
            [
                sys.executable, "-B", "-m", "ka_telemetry", command, "--dir", directory,
                *argv, *(["--json"] if json_output else []),
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=home,
            env={"HOME": str(home), "PATH": str(empty_path), "PYTHONPATH": str(package)},
        ), cwd=home, current=package is None or package == PRODUCT_ROOT)

    def check(
        self,
        logs: list[str] | str | None,
        metrics: list[str] | str | None = None,
        *argv: str,
        json_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        return self.run("check", logs, metrics, *argv, json_output=json_output)


@pytest.fixture
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


def finished(done: subprocess.CompletedProcess) -> str:
    assert done.returncode == 0, done
    assert done.stderr == ""
    return done.stdout


def entry(session: str | None, figures: list[str], models: bool) -> dict:
    return {
        "session_id": session,
        "figures_not_added_up": figures,
        "models_not_compared": models,
    }


def left_out_member(output: str) -> list[dict]:
    payload = json.loads(output)
    keys = list(payload)
    assert keys[keys.index("skipped_lines") + 1] == "left_out_sessions", keys
    return payload["left_out_sessions"]


def without_member(output: str) -> str:
    """`--json` output with `left_out_sessions` taken out and nothing else changed."""
    payload = json.loads(output)
    payload.pop("left_out_sessions")
    return json.dumps(payload, indent=2) + "\n"


def without_line(output: str, notice: str) -> str:
    lines = output.splitlines(keepends=True)
    assert notice + "\n" in lines, (notice, lines)
    lines.remove(notice + "\n")
    return "".join(lines)


def json_document(*, left_out: list[dict] | None, checks: list | None = None, **members) -> str:
    """What `check --json` prints for a stream with no `metrics.jsonl`, written out."""
    payload: dict = {
        "unreadable_metric_lines": members.get("unreadable_metric_lines", 0),
        "metrics_file": {"state": "nothing_received"},
        "skipped_lines": members.get("skipped_lines", 0),
    }
    if left_out is not None:
        payload["left_out_sessions"] = left_out
    payload["metrics_check"] = checks if checks is not None else []
    return json.dumps(payload, indent=2) + "\n"


# ── CP-785: the two examples, in both forms ──────────────────────────────────────────────────────


def test_check_names_a_session_whose_costs_cannot_be_added_up_text(scratch):
    text = finished(scratch.check(overflowing("B"), json_output=False))
    assert text == FIGURES_LINE.format(session="B", figures="cost_usd") + "\n" + EMPTY_CHECK


def test_check_names_a_session_whose_costs_cannot_be_added_up_json(scratch):
    member = finished(scratch.check(overflowing("B"), json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], False)]
    assert member == json_document(left_out=[entry("B", ["cost_usd"], False)])


def test_check_names_a_session_whose_models_cannot_be_compared_text(scratch):
    text = finished(scratch.check(mixed_models("B"), json_output=False))
    assert text == MODELS_LINE.format(session="B") + "\n" + EMPTY_CHECK


def test_check_names_a_session_whose_models_cannot_be_compared_json(scratch):
    member = finished(scratch.check(mixed_models("B"), json_output=True))
    assert left_out_member(member) == [entry("B", [], True)]
    assert member == json_document(left_out=[entry("B", [], True)])


# ── CP-786: a normal session prints as it does alone ─────────────────────────────────────────────

LEFT_OUT_B = {
    "costs": (
        overflowing("B"),
        FIGURES_LINE.format(session="B", figures="cost_usd"),
        entry("B", ["cost_usd"], False),
    ),
    "models": (mixed_models("B"), MODELS_LINE.format(session="B"), entry("B", [], True)),
}


@pytest.mark.parametrize("kind", sorted(LEFT_OUT_B))
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_prints_a_normal_session_as_it_does_alone_beside_a_left_out_one(
    scratch, kind, json_output
):
    bad, notice, member = LEFT_OUT_B[kind]
    alone = finished(scratch.check([line("A", cost=0.25)], json_output=json_output))
    beside = finished(scratch.check([line("A", cost=0.25), *bad], json_output=json_output))
    assert "session=A  log_cost_usd=0.250000" in alone or json_output
    if json_output:
        assert left_out_member(beside) == [member]
        assert without_member(beside) == alone
    else:
        assert without_line(beside, notice) == alone
        assert "session=B" not in beside


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_keeps_a_left_out_sessions_metric_points_but_prints_no_line_for_it(
    scratch, json_output
):
    metrics = [metrics_line(("A", 0.25), ("B", 0.5))]
    alone = finished(scratch.check([line("A", cost=0.25)], [metrics_line(("A", 0.25))],
                                   json_output=json_output))
    beside = finished(scratch.check([line("A", cost=0.25), *overflowing("B")], metrics,
                                    json_output=json_output))
    if json_output:
        assert left_out_member(beside) == [entry("B", ["cost_usd"], False)]
        assert without_member(beside) == alone
        assert [item["session_id"] for item in json.loads(beside)["metrics_check"]] == ["A"]
    else:
        notice = FIGURES_LINE.format(session="B", figures="cost_usd")
        assert without_line(beside, notice) == alone
        assert "session=B" not in beside
        assert "session=A  log_cost_usd=0.250000  metric_cost_usd=0.250000" in beside


# ── CP-775: each figure, each way of failing ─────────────────────────────────────────────────────


@pytest.mark.parametrize("label, name", FIGURES)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_names_each_figure_that_cannot_be_added_up(scratch, label, name, json_output):
    shown = finished(scratch.check(figures_overflowing("B", (name,)), json_output=json_output))
    if json_output:
        assert left_out_member(shown) == [entry("B", [name], False)]
    else:
        assert shown.startswith(FIGURES_LINE.format(session="B", figures=label) + "\n")


@pytest.mark.parametrize(
    "costs",
    [
        (BIG, BIG, -BIG),
        (float("inf"), float("-inf")),
        # The spec's own example writes the two infinities as OTLP/JSON's text form of a double.
        ("Infinity", "-Infinity"),
        (10**308, 10**308),
    ],
    ids=[
        "arrival order",
        "opposite infinities",
        "opposite infinities written as text",
        "whole numbers beyond a float",
    ],
)
def test_check_names_the_other_ways_a_cost_cannot_be_added_up(scratch, costs):
    stream = [line("B", cost=value) for value in costs]
    text = finished(scratch.check(stream, json_output=False))
    assert text == FIGURES_LINE.format(session="B", figures="cost_usd") + "\n" + EMPTY_CHECK
    member = finished(scratch.check(stream, json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], False)]


def test_check_names_figures_in_the_fixed_order_whatever_order_they_failed_in(scratch):
    names = tuple(name for _, name in reversed(FIGURES))
    stream = [item for name in names for item in figures_overflowing("B", (name,))]
    text = finished(scratch.check(stream, json_output=False))
    labels = ", ".join(label for label, _ in FIGURES)
    assert text.startswith(FIGURES_LINE.format(session="B", figures=labels) + "\n")
    member = finished(scratch.check(stream, json_output=True))
    assert left_out_member(member) == [entry("B", [name for _, name in FIGURES], False)]
    assert text.count("left out of the totals check") == 1


# ── CP-776/779: figures and models together, several groups ─────────────────────────────────────


def test_check_names_figures_and_models_together_in_one_line(scratch):
    both = [line("B", cost=BIG, model=TEXT), line("B", cost=BIG, model=NUMBER)]
    text = finished(scratch.check(both, json_output=False))
    assert text == BOTH_LINE.format(session="B", figures="cost_usd") + "\n" + EMPTY_CHECK
    member = finished(scratch.check(both, json_output=True))
    assert left_out_member(member) == [entry("B", ["cost_usd"], True)]


def test_check_names_failures_in_different_groups_of_one_session_once(scratch):
    stream = [
        *figures_overflowing("B", ("input_tokens",)),
        *[line("B", agent="other", figures={"duration_ms": BIG}) for _ in range(2)],
    ]
    member = finished(scratch.check(stream, json_output=True))
    assert left_out_member(member) == [entry("B", ["input_tokens", "duration_ms"], False)]


@pytest.mark.parametrize("other", [NUMBER, {"doubleValue": 7.5}, {"boolValue": True}])
def test_check_names_text_models_beside_each_numeric_and_boolean_kind(scratch, other):
    stream = [line("B", model=TEXT), line("B", model=other)]
    assert finished(scratch.check(stream, json_output=False)).startswith(
        MODELS_LINE.format(session="B") + "\n"
    )
    assert left_out_member(finished(scratch.check(stream, json_output=True))) == [
        entry("B", [], True)
    ]


# ── CP-777: a cross-group overflow stays in ─────────────────────────────────────────────────────


@pytest.mark.parametrize("order", ["failing first", "cross-group first"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_names_only_the_session_it_cannot_put_together_beside_a_cross_group_overflow(
    scratch, order, json_output
):
    cross = [line("C", agent="main", cost=BIG), line("C", agent="x", cost=BIG)]
    failing = overflowing("B")
    first, second = (failing, cross) if order == "failing first" else (cross, failing)
    stream = [line("A", cost=0.25), *first, *second]
    shown = finished(scratch.check(stream, json_output=json_output))
    if json_output:
        assert left_out_member(shown) == [entry("B", ["cost_usd"], False)]
    else:
        assert shown.count("left out of the totals check") == 1
        assert FIGURES_LINE.format(session="B", figures="cost_usd") in shown
    if json_output:
        checks = json.loads(shown)["metrics_check"]
        costs = {item["session_id"]: item["log_cost_usd"] for item in checks}
        assert costs == {"A": 0.25, "C": float("inf")}
    else:
        assert "session=C  log_cost_usd=inf" in shown
        assert "session=A  log_cost_usd=0.250000" in shown
    # CP-777: the rest is the check of the stream without B's requests, C's `inf` line included.
    removed = finished(scratch.check([line("A", cost=0.25), *cross], json_output=json_output))
    if json_output:
        assert without_member(shown) == removed
    else:
        assert without_line(shown, FIGURES_LINE.format(session="B", figures="cost_usd")) == removed


# ── CP-774/781: the missing session ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("on_resource", [False, True], ids=["no id", "id on the resource only"])
def test_check_names_the_none_session_and_never_the_resource_session(scratch, on_resource):
    options = {"on_record": False, "on_resource": on_resource}
    stream = [line("A", cost=0.25), *overflowing("B", **options)]
    text = finished(scratch.check(stream, json_output=False))
    assert FIGURES_LINE.format(session="None", figures="cost_usd") in text
    assert "Session B" not in text
    member = finished(scratch.check(stream, json_output=True))
    assert left_out_member(member) == [entry(None, ["cost_usd"], False)]
    alone = finished(scratch.check([line("A", cost=0.25)], json_output=True))
    assert without_member(member) == alone


def test_check_names_the_none_session_for_mixed_models(scratch):
    options = {"on_record": False}
    stream = [line("B", model=TEXT, **options), line("B", model=NUMBER, **options)]
    assert finished(scratch.check(stream, json_output=False)).startswith(
        MODELS_LINE.format(session="None") + "\n"
    )
    assert left_out_member(finished(scratch.check(stream, json_output=True))) == [
        entry(None, [], True)
    ]


# ── CP-779/780: order ────────────────────────────────────────────────────────────────────────────


def test_check_orders_several_left_out_sessions_by_printed_text(scratch):
    options = {"on_record": False}
    stream = [
        *figures_overflowing("b2", ("duration_ms", "cost_usd")),
        *mixed_models("a10"),
        *overflowing("a2"),
        *overflowing("B", **options),
        *overflowing("Z"),
    ]
    text = finished(scratch.check(stream, json_output=False))
    notices = text.splitlines()[:5]
    names = [part.split("'s requests")[0].removeprefix("Session ") for part in notices]
    assert names == sorted(["b2", "a10", "a2", "None", "Z"], key=str)
    assert names == ["None", "Z", "a10", "a2", "b2"]
    member = left_out_member(finished(scratch.check(stream, json_output=True)))
    assert [item["session_id"] for item in member] == [None, "Z", "a10", "a2", "b2"]
    assert member[-1] == entry("b2", ["cost_usd", "duration_ms"], False)


# ── CP-779: placement after the unreadable-line statements ──────────────────────────────────────


@pytest.mark.parametrize("logs_bad", [False, True], ids=["logs ok", "logs unreadable"])
@pytest.mark.parametrize("metrics_bad", [False, True], ids=["metrics ok", "metrics unreadable"])
def test_check_places_notices_after_the_unreadable_line_statements(scratch, logs_bad, metrics_bad):
    stream = [line("A", cost=0.25), *overflowing("B")]
    if logs_bad:
        stream.insert(1, "not json {")
    metrics = [metrics_line(("A", 0.25))] + (["not json {"] if metrics_bad else [])
    shown = finished(scratch.check(stream, metrics, json_output=False))
    expected = ""
    if metrics_bad:
        expected += METRICS_COVERAGE.format(count=1)
    if logs_bad:
        expected += LOGS_COVERAGE.format(count=1)
    notice = FIGURES_LINE.format(session="B", figures="cost_usd") + "\n"
    assert shown.startswith(expected + notice), shown
    # CP-777: and every line after it is the check of the stream without B's requests.
    removed = [item for item in stream if item not in overflowing("B")]
    assert without_line(shown, notice.rstrip("\n")) == finished(
        scratch.check(removed, metrics, json_output=False)
    )
    payload = json.loads(finished(scratch.check(stream, metrics, json_output=True)))
    assert payload["skipped_lines"] == (1 if logs_bad else 0)
    assert payload["unreadable_metric_lines"] == (1 if metrics_bad else 0)


def test_check_leaves_the_skipped_counts_where_they_were_with_a_session_left_out(scratch):
    blank_after_the_request = [line("A", cost=0.25), "", *overflowing("B"), "not json {"]
    shown = finished(scratch.check(blank_after_the_request, json_output=False))
    assert shown.startswith(
        LOGS_COVERAGE.format(count=1) + FIGURES_LINE.format(session="B", figures="cost_usd") + "\n"
    )
    records = [
        {
            "attributes": [
                attribute("event.name", {"stringValue": "api_request"}),
                attribute("session.id", {"stringValue": "B"}),
                attribute("cost_usd", number(BIG)),
            ]
        },
        {
            "attributes": [
                attribute("event.name", {"stringValue": "tool_result"}),
                attribute("session.id", {"stringValue": "B"}),
            ]
        },
    ]
    scope = {"logRecords": records}
    export = {"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": [scope]}]}
    two_in_one = json.dumps({"body": export})
    stream = [line("A", cost=0.25), two_in_one, two_in_one]
    payload = json.loads(finished(scratch.check(stream, json_output=True)))
    assert payload["left_out_sessions"] == [entry("B", ["cost_usd"], False)]
    assert payload["skipped_lines"] == 0


def test_check_with_every_session_left_out_says_there_are_no_sessions_and_no_cost_note(scratch):
    metrics = [metrics_line(("B", 0.5))]
    text = finished(scratch.check(overflowing("B"), metrics, json_output=False))
    assert text == (
        FIGURES_LINE.format(session="B", figures="cost_usd") + "\n" + HEADING + NO_SESSIONS
    )
    with_a = finished(scratch.check([line("A"), *overflowing("B")], metrics, json_output=False))
    assert "Every cost here is an estimate" in with_a
    assert "Every cost here is an estimate" not in text


# ── CP-777/782: the metric read state stays ─────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["costs", "models"])
@pytest.mark.parametrize("metrics", [None, "empty", "directory"])
def test_check_keeps_the_metric_read_state_beside_a_left_out_session(scratch, kind, metrics):
    bad, notice, member = LEFT_OUT_B[kind]
    stream = [line("A", cost=0.25), *bad]
    removed = [line("A", cost=0.25)]
    shown = finished(scratch.check(stream, metrics, json_output=False))
    alone = finished(scratch.check(removed, metrics, json_output=False))
    assert without_line(shown, notice) == alone
    payload = json.loads(finished(scratch.check(stream, metrics, json_output=True)))
    base = json.loads(finished(scratch.check(removed, metrics, json_output=True)))
    assert payload.pop("left_out_sessions") == [member]
    assert payload == base
    if metrics == "directory":
        assert "metrics_check" not in payload


@pytest.mark.parametrize("logs", [None, "empty", "directory"])
def test_check_prints_todays_output_when_logs_cannot_be_read_and_no_session_is_eligible(
    scratch, logs
):
    for json_output in (False, True):
        shown = finished(scratch.check(logs, None, json_output=json_output))
        assert "left out" not in shown and "left_out_sessions" not in shown


# ── CP-784: memory ───────────────────────────────────────────────────────────────────────────────

# Runs `check` as a child of a small fresh driver and prints its exit status and the child's peak
# resident set: a child forked from a large process starts from that process's size on Linux, so
# measuring under pytest would set a floor that can hide growth.
MEASURE = """
import resource, subprocess, sys
home, checkout = sys.argv[1:]
done = subprocess.run(
    [sys.executable, "-B", "-m", "ka_telemetry", "check", "--dir", ".ka-telemetry"],
    capture_output=True, text=True, cwd=home, check=False,
    env={"HOME": home, "PYTHONPATH": checkout},
)
print(done.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
"""


def _peak_of_check(scratch: Scratch, requests: int) -> int:
    stream = [line("A", cost=0.25), *(line("B", cost=BIG) for _ in range(requests))]
    # A `metrics.jsonl` with points for both sessions, so the measured run reads metrics too.
    home = scratch.home(stream, [metrics_line(("A", 0.25), ("B", 0.5))])
    done = subprocess.run(
        [sys.executable, "-I", "-c", MEASURE, str(home), str(PRODUCT_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    status, peak = done.stdout.split()
    assert status == "0", done
    return int(peak)


def test_check_peak_memory_does_not_grow_with_repeated_failing_session_requests(scratch):
    small = _peak_of_check(scratch, 2_000)
    large = _peak_of_check(scratch, 60_000)
    assert large <= 1.5 * small, (small, large)


# ── Task 4: what must not move ───────────────────────────────────────────────────────────────────

# The base package's `check`, as the `check_base` baseline holds it, is what "today" means below.


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory holding the `ka_telemetry` package the `check_base` baseline holds, to put on
    `PYTHONPATH`. A baseline that cannot be read fails, naming it: a comparison that cannot run
    proves nothing."""
    return held_baseline("check_base", tmp_path_factory.mktemp("baseline"))


def todays(scratch: Scratch, baseline: Path, command: str, logs, metrics=None, *argv, **options):
    """The same stream through the base package and through this one: (base, this)."""
    options.setdefault("json_output", False)
    return (
        scratch.run(command, logs, metrics, *argv, package=baseline, **options),
        scratch.run(command, logs, metrics, *argv, **options),
    )


def same_as_today(
    done_base: subprocess.CompletedProcess, done: subprocess.CompletedProcess
) -> None:
    assert (done.returncode, done.stdout, done.stderr) == (
        done_base.returncode,
        done_base.stdout,
        done_base.stderr,
    )


def same_as_today_with_coverage(
    done_base: subprocess.CompletedProcess,
    done: subprocess.CompletedProcess,
    *,
    json_output: bool,
    line: str,
    member: dict,
) -> None:
    """Today's output, status and standard error with only the coverage statement added: the last
    line in text, the last member in `--json`."""
    assert (done.returncode, done.stderr) == (done_base.returncode, done_base.stderr)
    if json_output:
        expected = json.dumps({**json.loads(done_base.stdout), "coverage": member}, indent=2)
        assert done.stdout == expected + "\n"
    else:
        assert done.stdout == done_base.stdout + line + "\n"


def no_naming(done: subprocess.CompletedProcess) -> None:
    assert "requests are left out of the totals check" not in done.stdout
    assert "left_out_sessions" not in done.stdout


OUTSIDE_THE_CLASS = {
    "integer-only costs of no session": [
        line("B", cost=10**308, on_record=False),
        line("B", cost=10**308, on_record=False),
    ],
    "cross-group overflow": [line("B", agent="main", cost=BIG), line("B", agent="x", cost=BIG)],
    "two sessions at 1e308": [line("A", cost=BIG), line("B", cost=BIG)],
    "a single infinity": [line("B", cost=float("inf"))],
    "a single infinity written as text": [line("B", cost="Infinity")],
    "a single negative infinity": [line("B", cost=float("-inf"))],
    "a single nan": [line("B", cost=float("nan"))],
    "finite values": [line("A", cost=0.25), line("B", cost=1.5), line("B", cost=0.5)],
    "numeric models only": [line("B", model=NUMBER), line("B", model={"doubleValue": 7.5})],
    "boolean models only": [
        line("B", model={"boolValue": True}),
        line("B", model={"boolValue": False}),
    ],
    "numbers with booleans": [line("B", model=NUMBER), line("B", model={"boolValue": True})],
    "text models only": [line("B", model=TEXT), line("B", model={"stringValue": "claude-b"})],
    "models split across agents": [
        line("B", agent="a", model=TEXT),
        line("B", agent="b", model=NUMBER),
    ],
    "models split across runs": [
        line("B", model=TEXT, extra={"workflow.run_id": {"stringValue": "r1"}}),
        line("B", model=NUMBER, extra={"workflow.run_id": {"stringValue": "r2"}}),
    ],
    "models split across query sources": [
        line("B", model=TEXT, extra={"query_source": {"stringValue": "main"}}),
        line("B", model=NUMBER, extra={"query_source": {"stringValue": "sdk"}}),
    ],
    "models split across sessions": [line("B", model=TEXT), line("C", model=NUMBER)],
}


@pytest.mark.parametrize("name", sorted(OUTSIDE_THE_CLASS))
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_prints_todays_bytes_for_streams_outside_the_class(
    scratch, baseline, name, json_output
):
    stream = OUTSIDE_THE_CLASS[name]
    metrics = [metrics_line(("A", 0.25), ("B", 1.0), ("C", 0.5))]
    for points in (None, metrics):
        done_base, done = todays(
            scratch, baseline, "check", stream, points, json_output=json_output
        )
        assert done_base.returncode == 0, done_base
        same_as_today(done_base, done)
        no_naming(done)
        assert done.stderr == ""


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_keeps_an_unreadable_metrics_file_with_named_integer_costs_unchanged(
    scratch, baseline, json_output
):
    # Review note R1: the original check succeeds because no total is costed once `metrics.jsonl`
    # cannot be read, so nothing is recovered and nothing is named.
    stream = [line("B", cost=10**308), line("B", cost=10**308)]
    done_base, done = todays(
        scratch, baseline, "check", stream, "directory", json_output=json_output
    )
    assert done_base.returncode == 0, done_base
    # The statement of what was read is the one thing added to today's output.
    same_as_today_with_coverage(
        done_base,
        done,
        json_output=json_output,
        line=(
            "Coverage: 1 of 2 files read. Not read: metrics.jsonl (Is a directory). "
            "Unreadable lines in logs.jsonl: 0."
        ),
        member={
            "files_read": 1,
            "files_not_read": [
                {"file": "metrics.jsonl", "state": "unopenable", "reason": "Is a directory"}
            ],
            "unreadable_records": 0,
        },
    )
    no_naming(done)


def _unhashable_key() -> list[str]:
    return [line("B", extra={"workflow.run_id": {"stringValue": ["x"]}})]


STILL_STOPS = {
    "a lone value beyond a float": [line("B", cost=10**400)],
}
ROW_KEY_NOTICE = (
    "ka-telemetry could not use some requests' workflow.run_id, because those values are lists "
    "or objects rather than text; it counts those requests as if those values were absent."
)


def error_category(done: subprocess.CompletedProcess) -> str:
    last = done.stderr.strip().splitlines()[-1] if done.stderr.strip() else ""
    return last.split(":")[0]


@pytest.mark.parametrize("name", sorted(STILL_STOPS))
@pytest.mark.parametrize("beside", ["alone", "beside a left-out session"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_still_stops_on_a_value_beyond_a_float(
    scratch, baseline, name, beside, json_output
):
    stream = list(STILL_STOPS[name])
    if beside != "alone":
        stream += overflowing("E")  # another session: the bad value's own session stays in
    done_base, done = todays(scratch, baseline, "check", stream, json_output=json_output)
    assert done_base.returncode != 0, done_base
    assert done.returncode != 0, done
    assert done.stdout == ""
    # The category raised today stays, beside a left-out session as alone: the value outside the
    # class sits ahead of `E` in the stream, so it is what stops the base, and it still stops this.
    assert error_category(done) in {"OverflowError", "TypeError", "ValueError"}
    assert error_category(done) == error_category(done_base)
    no_naming(done)


@pytest.mark.parametrize("beside", ["alone", "beside a left-out session"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_finishes_on_an_unhashable_row_key_and_names_it(scratch, beside, json_output):
    stream = _unhashable_key()
    if beside != "alone":
        stream += overflowing("E")
    done = scratch.run("check", stream, None, json_output=json_output)
    assert (done.returncode, done.stderr) == (0, "")
    if json_output:
        members = json.loads(done.stdout)
        assert members["row_keys_not_used"] == [{"key": "workflow.run_id"}]
        keys = list(members)
        anchor = "skipped_lines" if beside == "alone" else "left_out_sessions"
        assert keys[keys.index(anchor) + 1] == "row_keys_not_used"
        assert ("left_out_sessions" in members) == (beside != "alone")
    else:
        lines = done.stdout.splitlines()
        assert lines[1 if beside != "alone" else 0] == ROW_KEY_NOTICE
        assert done.stdout.count("could not use some requests'") == 1


MODEL_NOTICE_B = (
    "Session B's requests are counted in the totals check, but some of their models are not "
    "text, so ka-telemetry could not use those models."
)
READ_PAST_MODELS = {
    "a list model": {"stringValue": ["m"]},
    "an object model": {"stringValue": {"name": "m"}},
}


@pytest.mark.parametrize("name", sorted(READ_PAST_MODELS))
@pytest.mark.parametrize("beside", ["alone", "beside a left-out session"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_finishes_on_a_list_or_object_model_and_names_the_session(
    scratch, name, beside, json_output
):
    stream = [line("B", model=READ_PAST_MODELS[name])]
    if beside != "alone":
        stream += overflowing("E")
    done = scratch.run("check", stream, None, json_output=json_output)
    assert (done.returncode, done.stderr) == (0, "")
    if json_output:
        members = json.loads(done.stdout)
        assert members["models_not_used"] == [{"session_id": "B"}]
        assert ("left_out_sessions" in members) == (beside != "alone")
    else:
        lines = done.stdout.splitlines()
        assert lines[1 if beside != "alone" else 0] == MODEL_NOTICE_B


@pytest.mark.parametrize("logs", [None, "empty", "directory"])
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_prints_todays_bytes_when_logs_cannot_be_read(scratch, baseline, logs, json_output):
    # T14: a missing, empty or unreadable `logs.jsonl` has no session to leave out, so the whole
    # output, its status and its standard error are today's.
    done_base, done = todays(scratch, baseline, "check", logs, None, json_output=json_output)
    if logs == "directory":
        # An unreadable `logs.jsonl` beside an absent `metrics.jsonl` now states what was read.
        same_as_today_with_coverage(
            done_base,
            done,
            json_output=json_output,
            line=(
                "Coverage: 0 of 2 files read. Not read: logs.jsonl (Is a directory). "
                "No metrics.jsonl was found. Unreadable lines: 0."
            ),
            member={
                "files_read": 0,
                "files_not_read": [
                    {"file": "logs.jsonl", "state": "unopenable", "reason": "Is a directory"},
                    {"file": "metrics.jsonl", "state": "nothing_received", "reason": None},
                ],
                "unreadable_records": 0,
            },
        )
    else:
        same_as_today(done_base, done)
    no_naming(done)


@pytest.mark.skipif(
    not (PRODUCT_ROOT / "tests" / "stream_parity").is_dir(), reason="no reference data set here"
)
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_check_prints_the_reference_set_as_it_did(scratch, baseline, json_output):
    reference = str(PRODUCT_ROOT / "tests" / "stream_parity")
    done_base = scratch.run(
        "check", [], None, package=baseline, directory=reference, json_output=json_output
    )
    done = scratch.run("check", [], None, directory=reference, json_output=json_output)
    assert done_base.returncode == 0, done_base
    same_as_today(done_base, done)
    no_naming(done)


AGENTS_STREAMS = {
    **OUTSIDE_THE_CLASS,
    "costs that cannot be added": overflowing("B"),
    "models that cannot be compared": mixed_models("B"),
    "a left-out session beside a normal one": [line("A", cost=0.25), *overflowing("B")],
    "no session id": overflowing("B", on_record=False),
}
AGENTS_OPTIONS = [
    (),
    ("--prefix", "team"),
    ("--where", "session.id=B"),
    ("--where", "session.id=A"),
    ("--compare", "session.id", "A", "B"),
]


# Streams `agents` stopped on at the baseline and now finishes on, leaving out the total it cannot
# add up across sessions (test_agents_cross_session_totals): they no longer print what they printed.
AGENTS_NOW_FINISHES = {"two sessions at 1e308"}
# Streams whose text report stopped at the baseline on a model that is not text and now finishes,
# reading past that model and naming the session (test_models_not_used). Their JSON report, and
# every option that selects none of the requests, still print what they printed.
AGENTS_NOW_FINISHES_IN_TEXT = {
    "numeric models only",
    "boolean models only",
    "numbers with booleans",
    "models split across agents",
    "models split across query sources",
    "models split across runs",
    "models split across sessions",
}


@pytest.mark.parametrize("name", sorted(AGENTS_STREAMS))
@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_agents_prints_the_same_on_the_new_scratch_matrix(scratch, baseline, name, json_output):
    for options in AGENTS_OPTIONS:
        done_base, done = todays(
            scratch, baseline, "agents", AGENTS_STREAMS[name], None, *options,
            json_output=json_output,
        )
        if name in AGENTS_NOW_FINISHES and done_base.returncode != 0:
            assert (done.returncode, done.stderr) == (0, "")
            continue
        if name in AGENTS_NOW_FINISHES_IN_TEXT and not json_output and done_base.returncode != 0:
            assert (done.returncode, done.stderr) == (0, "")
            assert "could not use those models and does not list them" in done.stdout
            continue
        assert (done.returncode, done.stdout) == (done_base.returncode, done_base.stdout)
        assert error_category(done) == error_category(done_base)


@pytest.mark.parametrize("kind", ["costs", "models"])
def test_strict_public_readers_still_raise_on_the_two_forms(tmp_path, kind):
    from ka_telemetry import stream_usage

    stream, _, _ = LEFT_OUT_B[kind]
    (tmp_path / "logs.jsonl").write_text("".join(f"{item}\n" for item in stream))
    reader = stream_usage.build_reader(tmp_path)
    raised = OverflowError if kind == "costs" else TypeError
    with pytest.raises(raised):
        stream_usage.read_report(reader)
    with pytest.raises(raised):
        stream_usage.read_report_result(reader)
    records = stream_usage.read_log_lines(list(stream)).records
    with pytest.raises(raised):
        stream_usage.metrics_check(stream_usage.agent_rows(records), ())
