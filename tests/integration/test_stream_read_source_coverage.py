"""Verify stream read source coverage."""

from __future__ import annotations

from test_stream_read import (
    _ABSENT_FILE,
    _FakeHandle,
    _FakePath,
    _GOOD_LOGS,
    _METRICS_WITH_TWO_BAD_LINES,
    _MISSING,
    _PUBLISHED_KEYS,
    _PresencePort,
    _STATE,
    _ScratchPort,
    _attempt_over,
    _coverage_over_directory,
    _default_reader,
    _failed,
    _fake_reader,
    _group_lines,
    _group_reader,
    _log_line,
    _logs_path,
    _metric_line,
    _read,
    _reader_over,
    _request,
    _two_requests_in_one_line,
    collision_store,
    pytest,
    stream_usage,
)


def test_records_read_counts_non_blank_lines_not_otlp_records(tmp_path):
    # Two requests in one admitted line, a line selecting nothing, blank and whitespace-only
    # lines, a logical separator inside the file, one unreadable line and no final newline.
    admitted = [
        _two_requests_in_one_line(),
        _log_line(_request("s2", **{"event.name": _MISSING})),
        "   \t ",
        "",
        "not json",
        _log_line(_request("s3")),
    ]
    (tmp_path / "logs.jsonl").write_bytes("\r\n".join(admitted).encode())
    (tmp_path / "metrics.jsonl").write_bytes(
        (_metric_line(("s1", 0.5)) + "  \n\n" + "garbage").encode()
    )

    coverage = _coverage_over_directory(tmp_path)

    # Logs: 4 non-blank lines ("not json" among them), 1 unreadable.
    # Metrics: 2 non-blank (the whitespace-only line after the separator is not one), 1 unreadable.
    assert coverage["files_read"] == 2
    assert coverage["unreadable_records"] == 2
    assert coverage["records_read"] == (4 - 1) + (2 - 1)


def test_an_empty_file_counts_as_read_with_zero_records(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(b"")
    (tmp_path / "metrics.jsonl").write_bytes(b"\n  \n")

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (2, 0)
    assert coverage["unreadable_records"] == 0 and coverage["files_not_read"] == []


def test_source_counts_equal_for_concrete_and_supplied_port_reads(tmp_path):
    logs = [_two_requests_in_one_line(), "", "  ", "not json", _log_line(_request("s2"))]
    metrics = [_metric_line(("s1", 0.5)), "garbage", ""]
    directory = tmp_path / "concrete"
    directory.mkdir()
    (directory / "logs.jsonl").write_bytes("\n".join(logs).encode())
    (directory / "metrics.jsonl").write_bytes("\n".join(metrics).encode())
    port = _ScratchPort(**{"logs.jsonl": _read(logs), "metrics.jsonl": _read(metrics)})

    concrete = _coverage_over_directory(directory)
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        supplied = attempt.coverage()

    assert concrete == supplied
    assert concrete["records_read"] == 2 + 1 and concrete["unreadable_records"] == 2


def test_every_line_unreadable_counts_zero_records(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(b"not json\n[1]\n{}\n")
    (tmp_path / "metrics.jsonl").write_bytes(b"x\ny\n")

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (2, 0)
    assert coverage["unreadable_records"] == 5


def test_coverage_decision_table_gives_complete_observations():
    good = ["\n".join(_GOOD_LOGS).encode() + b"\n"]
    metrics = [("\n".join(_METRICS_WITH_TWO_BAD_LINES)).encode() + b"\n"]
    absent = FileNotFoundError(2, "No such file")
    denied = OSError(13, "Permission denied")
    arrangements = {
        "both read": (
            _FakePath(_FakeHandle(good)),
            _FakePath(_FakeHandle(metrics)),
            (2, 3 - 1 + 3 - 2, [], 1 + 2),
        ),
        "logs read, metrics absent": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=absent, stat_error=absent),
            (1, 2, [("metrics.jsonl", "nothing_received", None)], 1),
        ),
        "logs read, metrics unopenable": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=OSError(21, "Is a directory")),
            (1, 2, [("metrics.jsonl", "unopenable", "Is a directory")], 1),
        ),
        "logs read, metrics uninspectable": (
            _FakePath(_FakeHandle(good)),
            _FakePath(open_error=denied, stat_error=denied),
            (1, 2, [("metrics.jsonl", "uninspectable", "Permission denied")], 1),
        ),
        "logs unopenable, metrics read": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(_FakeHandle(metrics)),
            (1, 1, [("logs.jsonl", "unopenable", "Is a directory")], 2),
        ),
        "logs absent-looking failure, metrics absent": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(open_error=absent, stat_error=absent),
            (
                0,
                0,
                [
                    ("logs.jsonl", "unopenable", "Is a directory"),
                    ("metrics.jsonl", "nothing_received", None),
                ],
                0,
            ),
        ),
        "both unopenable": (
            _FakePath(open_error=OSError(21, "Is a directory")),
            _FakePath(open_error=denied),
            (
                0,
                0,
                [
                    ("logs.jsonl", "unopenable", "Is a directory"),
                    ("metrics.jsonl", "unopenable", "Permission denied"),
                ],
                0,
            ),
        ),
    }
    for name, (logs, metrics_path, (read, records, not_read, unreadable)) in arrangements.items():
        with _attempt_over(_fake_reader(logs, metrics_path)) as attempt:
            attempt.original()
            coverage = attempt.coverage()
        assert list(coverage) == _PUBLISHED_KEYS, name
        assert coverage["files_read"] == read, name
        assert coverage["records_read"] == records, name
        assert [
            (e["file"], e["state"], e["reason"]) for e in coverage["files_not_read"]
        ] == not_read, name
        assert coverage["unreadable_records"] == unreadable, name


@pytest.mark.parametrize(
    ("is_missing", "state"), [(True, "nothing_received"), (False, "not_read_without_requests")]
)
def test_absent_logs_never_open_or_parse_metrics(is_missing, state):
    port = _PresencePort([is_missing], **{"logs.jsonl": _ABSENT_FILE})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()

    assert port.calls == ["logs.jsonl"]  # metrics.jsonl is never opened or parsed
    assert port.presence_queries == ["metrics.jsonl"]  # one query, however often it is asked
    assert first == second and first is not second
    assert [(e["file"], e["state"]) for e in first["files_not_read"]] == [
        ("logs.jsonl", "nothing_received"),
        ("metrics.jsonl", state),
    ]
    assert first["files_not_read"][0]["reason"] is None
    assert first["files_not_read"][1]["reason"] is None
    assert (first["files_read"], first["records_read"], first["unreadable_records"]) == (0, 0, 0)
    assert "not_read_without_requests" not in {member.value for member in stream_usage.ReadState}


def test_absent_logs_with_an_uninspectable_metrics_path_makes_no_claim():
    uninspectable = _PresencePort([False], **{"logs.jsonl": _ABSENT_FILE})
    with _attempt_over(_reader_over(uninspectable)) as attempt:
        attempt.original()
        coverage = attempt.coverage()
    assert coverage["files_not_read"][1]["state"] == "not_read_without_requests"


@pytest.mark.parametrize("failing", ["logs", "metrics", "both"])
@pytest.mark.parametrize("where", ["open", "read", "close"])
def test_failed_file_adds_no_records_or_unreadable_count(failing, where):
    error = OSError(5, "Input/output error")

    def failing_path(lines):
        if where == "open":
            return _FakePath(open_error=error)
        handle = _FakeHandle(
            ["\n".join(lines).encode() + b"\n"],
            read_error=error if where == "read" else None,
            close_error=error if where == "close" else None,
        )
        return _FakePath(handle)

    logs = failing_path(_GOOD_LOGS) if failing in ("logs", "both") else _logs_path(_GOOD_LOGS)
    metrics = (
        failing_path(_METRICS_WITH_TWO_BAD_LINES)
        if failing in ("metrics", "both")
        else _FakePath(_FakeHandle(["\n".join(_METRICS_WITH_TWO_BAD_LINES).encode() + b"\n"]))
    )
    with _attempt_over(_fake_reader(logs, metrics)) as attempt:
        attempt.original()
        coverage = attempt.coverage()

    read_logs = failing == "metrics"
    read_metrics = failing == "logs"
    assert coverage["files_read"] == int(read_logs) + int(read_metrics)
    expected_records = (2 if read_logs else 0) + (1 if read_metrics else 0)
    expected_unreadable = (1 if read_logs else 0) + (2 if read_metrics else 0)
    assert coverage["records_read"] == expected_records
    assert coverage["unreadable_records"] == expected_unreadable
    for entry in coverage["files_not_read"]:
        assert entry["reason"] == "Input/output error"


def test_a_read_error_then_a_close_error_keeps_the_first_reason():
    first, second = OSError(5, "Input/output error"), OSError(9, "Bad file descriptor")
    handle = _FakeHandle([b"x\n"], read_error=first, close_error=second)
    with _attempt_over(_fake_reader(_logs_path(_GOOD_LOGS), _FakePath(handle))) as attempt:
        attempt.original()
        coverage = attempt.coverage()
    assert coverage["files_not_read"][0]["reason"] == "Input/output error"
    assert (coverage["files_read"], coverage["records_read"]) == (1, 2)


def test_coverage_snapshot_is_caller_owned(tmp_path):
    (tmp_path / "logs.jsonl").write_bytes(("\n".join(_GOOD_LOGS) + "\n").encode())
    (tmp_path / "metrics.jsonl").mkdir()
    with _attempt_over(_default_reader(tmp_path)) as attempt:
        assert attempt.coverage() is None
        attempt.original()
        first = attempt.coverage()
        first["files_not_read"].clear()
        first["files_not_read"].append("changed")
        second = attempt.coverage()
        assert second["files_not_read"][0]["file"] == "metrics.jsonl"
        second["files_not_read"][0]["file"] = "changed"
        third = attempt.coverage()
        assert third["files_not_read"][0]["file"] == "metrics.jsonl"
    assert third["records_read"] == 2 and attempt.coverage() is None


def test_coverage_is_none_after_a_raising_source_call():
    class Raising(_ScratchPort):
        def read_outcome(self, path):
            raise OSError(5, "Input/output error")

    with _attempt_over(_reader_over(Raising())) as attempt:
        with pytest.raises(OSError):
            attempt.original()
        assert attempt.coverage() is None


def test_counts_ignore_filters_prefix_comparison_and_recovery(tmp_path):
    entries = [[_request("B", cost_usd=1e308), _request("B", cost_usd=1e308)], [_request("A")]]
    lines = [*_group_lines(entries), "not json", "", '{"body": {"resourceLogs": [5]}}']
    reader = _group_reader(tmp_path, lines)
    (reader.directory / "metrics.jsonl").mkdir()
    base = None
    for options in (
        {},
        {"where": (("session.id", "nothing"),)},
        {"prefix": "kensai"},
        {"comparison": ("session.id", "A", "B")},
        {
            "where": (("session.id", "A"),), "prefix": "kensai",
            "comparison": ("session.id", "A", "B"),
        },
    ):
        with _attempt_over(reader, **options) as attempt:
            try:
                attempt.original()
            except (OverflowError, ValueError, TypeError):
                assert attempt.recover() is not None
            coverage = attempt.coverage()
        base = base or coverage
        assert coverage == base
    assert base["records_read"] == len(_group_lines(entries))
    assert base["unreadable_records"] == 2


def test_count_only_metrics_read_still_projects_no_costs(tmp_path):
    (tmp_path / "logs.jsonl").mkdir()
    huge = [_metric_line(("s", 10**400, "asInt")), _metric_line(("s2", 1e308)), "not json"]
    (tmp_path / "metrics.jsonl").write_bytes(("\n".join(huge) + "\n").encode())

    coverage = _coverage_over_directory(tmp_path)

    assert (coverage["files_read"], coverage["records_read"]) == (1, 2)
    assert coverage["unreadable_records"] == 1


@pytest.mark.parametrize("logs_state", [_STATE.READ, _STATE.UNOPENABLE, _STATE.UNINSPECTABLE])
def test_coverage_is_none_after_metrics_source_raises_without_reopening_it(logs_state):
    class RaisingMetrics(_ScratchPort):
        def read_outcome(self, path):
            if path.name == "metrics.jsonl":
                self.calls.append(path.name)
                raise OSError(5, "Input/output error")
            return super().read_outcome(path)

    logs = _read(_GOOD_LOGS) if logs_state is _STATE.READ else _failed(logs_state)
    port = RaisingMetrics(**{"logs.jsonl": logs})
    with _attempt_over(_reader_over(port)) as attempt:
        with pytest.raises(OSError):
            attempt.original()
            attempt.coverage()
        assert attempt.coverage() is None
        assert attempt.coverage() is None
        assert port.calls == ["logs.jsonl", "metrics.jsonl"]


@pytest.mark.parametrize(
    ("metrics", "expected_state", "expected_reason"),
    [
        (_ABSENT_FILE, "nothing_received", None),
        (_failed(_STATE.UNOPENABLE, "Is a directory"), "unopenable", "Is a directory"),
        (_failed(_STATE.UNINSPECTABLE, "Input/output error"), "uninspectable", "Input/output error"),
    ],
    ids=["absent-metrics", "unopenable-metrics", "uninspectable-metrics"],
)
def test_uninspectable_logs_and_unread_metrics_keep_separate_reasons_and_zero_counts(
    metrics, expected_state, expected_reason
):
    port = _ScratchPort(
        **{
            "logs.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
            "metrics.jsonl": metrics,
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()

    assert first == second == {
        "files_read": 0,
        "records_read": 0,
        "files_not_read": [
            {"file": "logs.jsonl", "state": "uninspectable", "reason": "Permission denied"},
            {"file": "metrics.jsonl", "state": expected_state, "reason": expected_reason},
        ],
        "unreadable_records": 0,
    }
    assert first is not second
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
