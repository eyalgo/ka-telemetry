"""Verify stream read attempt coverage."""

from __future__ import annotations

from test_stream_read import (
    _ABSENT_FILE,
    _DECISION_TABLE,
    _GOOD_LOGS,
    _METRICS_WITH_TWO_BAD_LINES,
    _ONE_BAD_LOG,
    _Port,
    _STATE,
    _ScratchPort,
    _UNREADABLE_LOGS,
    _attempt_over,
    _coverage_of,
    _failed,
    _fake_reader,
    _group_lines,
    _group_reader,
    _log_line,
    _logs_path,
    _metric_line,
    _metrics_path_failing,
    _not_read,
    _read,
    _reader_over,
    _request,
    collision_store,
    json,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize(("outcomes", "expected", "calls"), _DECISION_TABLE)
def test_coverage_follows_the_decision_table_for_every_read_unopenable_uninspectable_and_absent_outcome(  # noqa: E501
    outcomes, expected, calls
):
    coverage, made = _coverage_of(**outcomes)

    assert coverage == expected
    assert made == calls


def test_a_repeated_coverage_query_makes_no_extra_read():
    port = _ScratchPort(
        **{
            "logs.jsonl": _failed(_STATE.UNOPENABLE),
            "metrics.jsonl": _read(_METRICS_WITH_TWO_BAD_LINES),
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        first = attempt.coverage()
        second = attempt.coverage()
        first["files_not_read"].clear()
        third = attempt.coverage()

    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert second == third and second is not third
    assert len(third["files_not_read"]) == 1


def test_an_empty_readable_metrics_file_beside_failed_logs_counts_as_one_file_read():
    coverage, _ = _coverage_of(
        **{"logs.jsonl": _failed(_STATE.UNOPENABLE), "metrics.jsonl": _read([])}
    )

    assert coverage["records_read"] == 0
    assert coverage["files_read"] == 1
    assert coverage["unreadable_records"] == 0
    assert [entry["file"] for entry in coverage["files_not_read"]] == ["logs.jsonl"]


def test_coverage_with_failed_logs_and_absent_metrics_names_both_and_reads_zero_files():
    coverage, _ = _coverage_of(
        **{"logs.jsonl": _failed(_STATE.UNINSPECTABLE, "Permission denied"),
           "metrics.jsonl": _ABSENT_FILE}
    )

    assert coverage["records_read"] == 0
    assert coverage["files_read"] == 0
    assert coverage["files_not_read"][1] == {
        "file": "metrics.jsonl",
        "state": "nothing_received",
        "reason": None,
    }


@pytest.mark.parametrize("where", ["read", "close"])
def test_a_file_failing_at_eof_or_close_discards_its_earlier_counts_and_data(where):
    error = OSError(5, "Input/output error")
    failing = _metrics_path_failing(
        read_error=error if where == "read" else None,
        close_error=error if where == "close" else None,
    )
    # Metrics failing beside read logs: the logs count stands, nothing of the metrics file does.
    with _attempt_over(_fake_reader(_logs_path(_GOOD_LOGS), failing)) as attempt:
        attempt.original()
        beside_logs = attempt.coverage()
    # Logs failing beside the failing metrics file: its earlier lines add nothing to the count.
    with _attempt_over(_fake_reader(_UNREADABLE_LOGS, failing_copy := _metrics_path_failing(
        read_error=error if where == "read" else None,
        close_error=error if where == "close" else None,
    ))) as attempt:
        attempt.original()
        beside_failed_logs = attempt.coverage()

    assert beside_logs["files_read"] == 1
    assert beside_logs["files_not_read"] == [_not_read("metrics.jsonl", "unopenable", "Input/output error")]
    assert beside_logs["records_read"] == 2
    assert beside_logs["unreadable_records"] == _ONE_BAD_LOG
    assert beside_failed_logs["files_read"] == 0
    assert beside_failed_logs["records_read"] == 0
    assert beside_failed_logs["unreadable_records"] == 0
    assert failing_copy.opened == 1


def test_read_report_result_and_read_report_still_read_only_logs_when_logs_are_unread_or_absent():
    for outcome in (_failed(_STATE.UNOPENABLE), _ABSENT_FILE):
        for read in (stream_usage.read_report_result, stream_usage.read_report):
            port = _Port(**{"logs.jsonl": outcome})

            read(_reader_over(port))

            assert port.calls == ["logs.jsonl"]


def test_coverage_is_taken_from_the_successful_original_or_recovered_evidence_and_survives_context_exit_as_a_caller_owned_snapshot():  # noqa: E501
    port = _ScratchPort(
        **{
            "logs.jsonl": _read([_log_line(_request("A")), "not json"]),
            "metrics.jsonl": _failed(_STATE.UNOPENABLE),
        }
    )
    with _attempt_over(_reader_over(port)) as attempt:
        assert attempt.coverage() is None  # before any result has settled
        attempt.original()
        snapshot = attempt.coverage()
    assert snapshot["records_read"] == 1
    assert snapshot["unreadable_records"] == 1
    assert attempt.coverage() is None  # the closed attempt holds nothing
    snapshot["files_read"] = 99  # the caller owns what it was given
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]


def test_a_failed_source_gives_no_coverage():
    class Raising(_ScratchPort):
        def read_outcome(self, path):
            raise OSError(5, "Input/output error")

    with _attempt_over(_reader_over(Raising())) as attempt:
        with pytest.raises(OSError):
            attempt.original()
        assert attempt.coverage() is None


def test_whole_source_counts_survive_exclusions_prefix_comparison_and_recovery(tmp_path):
    entries = [[_request("B", cost_usd=1e308), _request("B", cost_usd=1e308)], [_request("A")]]
    lines = [*_group_lines(entries), "not json", '{"body": {"resourceLogs": [5]}}']
    reader = _group_reader(tmp_path, lines)
    (reader.directory / "metrics.jsonl").mkdir()
    option_sets = [
        {},
        {"where": (("session.id", "A"),)},
        {"prefix": "kensai"},
        {"comparison": ("session.id", "A", "B")},
    ]
    for options in option_sets:
        with _attempt_over(reader, **options) as attempt:
            try:
                attempt.original()
            except (OverflowError, ValueError, TypeError):
                assert attempt.recover() is not None
            assert attempt.coverage() == {
                "files_read": 1,
                "records_read": 2,
                "files_not_read": [_not_read("metrics.jsonl", "unopenable", "Is a directory")],
                "unreadable_records": 2,
            }


def test_the_count_only_metrics_fold_counts_shape_defects_as_the_normal_parser_does_without_projecting_costs():  # noqa: E501
    many_sessions = [_metric_line((f"session-{n}", 1.0)) for n in range(50)]
    very_large = [_metric_line(("s", 10**400, "asInt")), _metric_line(("s2", 1e308))]
    defective = [
        json.dumps({"body": {"resourceMetrics": ""}}),
        json.dumps({"body": {"resourceMetrics": [{"scopeMetrics": [5]}]}}),
        "not json",
        '{"body": {}}',
        "[1]",
        "",
    ]
    lines = [*many_sessions, *very_large, *defective]
    # The normal parser cannot take the very large values (it projects each cost to a float), so
    # its count is taken over the lines that hold none of them.
    normal = stream_usage._parse_metric_lines([*many_sessions, *defective])
    port = _ScratchPort(**{"logs.jsonl": _failed(_STATE.UNOPENABLE),
                           "metrics.jsonl": _read(lines)})
    with _attempt_over(_reader_over(port)) as attempt:
        attempt.original()
        coverage = attempt.coverage()

    assert coverage["unreadable_records"] == normal.lines.skipped == 5
    assert coverage["records_read"] == len(many_sessions) + len(very_large)
    assert coverage["files_read"] == 1
