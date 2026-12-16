"""Verify agent usage totals check."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    Path,
    _COST_MARKING,
    _MISMATCH_REASON,
    _NO_METRIC_CAUSES,
    _NO_METRIC_REASON,
    _cost_datapoint,
    _cost_metric,
    _logs_line,
    _metrics_line,
    _totals_block,
    _write_stream,
    base_output,
    directory_named_logs,
    json,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


class TestMalformedWhere:
    @pytest.mark.parametrize("with_logs", [True, False])
    def test_malformed_where_exits_1_even_when_logs_absent(self, with_logs, tmp_path, capsys):
        if with_logs:
            _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        with pytest.raises(SystemExit) as raised:
            stream_usage.main(["--dir", str(tmp_path), "--where", "bad"])
        assert raised.value.code == "error: --where expects KEY=VALUE, got 'bad'"
        assert capsys.readouterr().out == ""

    def test_an_empty_right_hand_side_and_an_equals_inside_the_value_are_accepted(
        self, tmp_path, capsys
    ):
        _write_stream(
            tmp_path,
            [_logs_line([{"event.name": "api_request", "session.id": "s", "query_source": "a=b"}])],
        )
        assert stream_usage.main(["--dir", str(tmp_path), "--where", "query_source=a=b"]) == 0
        assert capsys.readouterr().out.startswith("1 agent row(s)")
        assert stream_usage.main(["--dir", str(tmp_path), "--where", "query_source="]) == 0
        assert capsys.readouterr().out.startswith("0 agent row(s)")


class TestTotalsCheck:
    def _row(self, session_id: str, cost_usd: float) -> stream_usage.AgentRow:
        return stream_usage.AgentRow(
            session_id=session_id,
            workflow_run_id=None,
            query_source=None,
            agent_name=None,
            labels={},
            models=(),
            request_count=1,
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_creation_tokens=0,
            cost_usd=cost_usd,
            duration_ms=0,
        )

    def _points(self, session_id: str, value: float):
        return stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_cost_datapoint(session_id, value)]))]
        )

    @pytest.mark.parametrize(
        "log, metric, within",
        [
            (100.0, 101.0, True),  # exactly 1% of the log cost
            (100.0, 100.5, True),  # inside
            (100.0, 101.5, False),  # outside
            (100.0, 98.5, False),  # outside, below
            (0.0, 0.5, False),  # zero log, positive metric: measured against the metric
            (0.0, 0.0, True),  # both zero: no difference
        ],
    )
    def test_totals_check_semantics(self, log, metric, within):
        (check,) = stream_usage.metrics_check((self._row("s", log),), self._points("s", metric))
        assert check.within_tolerance is within

    def test_sessions_are_checked_in_session_id_order(self):
        rows = (self._row("s-b", 1.0), self._row("s-a", 1.0))
        checks = stream_usage.metrics_check(rows, ())
        assert [check.session_id for check in checks] == ["s-a", "s-b"]

    def test_a_session_with_no_data_point_has_no_metric(self):
        (check,) = stream_usage.metrics_check((self._row("s", 1.0),), self._points("other", 1.0))
        assert (check.metric_cost_usd, check.within_tolerance) == (None, None)

    def _logs(self, tmp_path: Path, sessions: dict[str, float]) -> None:
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": session, "cost_usd": cost}
                        for session, cost in sessions.items()
                    ]
                )
            ],
        )

    def test_the_check_prints_one_line_per_session_in_the_published_words(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0, "s2": 1.0, "s3": 1.0})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("s1", 1.0), _cost_datapoint("s2", 2.0)]))
            + "\n"
        )
        assert stream_usage.check_main(["--dir", str(tmp_path)]) == 0  # a mismatch is not an error
        assert base_output(capsys.readouterr().out, tmp_path) == (
            "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
            "  session=s1  log_cost_usd=1.000000  metric_cost_usd=1.000000\n"
            f"  session=s2  log_cost_usd=1.000000  metric_cost_usd=2.000000  MISMATCH >1% — "
            f"{_MISMATCH_REASON}\n"
            f"  session=s3  log_cost_usd=1.000000  no metric export — {_NO_METRIC_REASON}\n"
            f"{_COST_MARKING}\n"
        )

    def test_every_delta_export_is_added_never_only_the_last(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0})
        (tmp_path / "metrics.jsonl").write_text(
            "\n".join(
                _metrics_line(_cost_metric([_cost_datapoint("s1", part)])) for part in (0.25, 0.75)
            )
            + "\n"
        )
        stream_usage.check_main(["--dir", str(tmp_path)])
        assert "metric_cost_usd=1.000000\n" in capsys.readouterr().out

    def test_an_absent_metrics_file_is_not_a_present_empty_or_malformed_one(
        self, tmp_path, capsys
    ):
        self._logs(tmp_path, {"s1": 1.0})
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        absent = json.loads(base_output(capsys.readouterr().out, tmp_path))
        assert list(absent) == [
            "unreadable_metric_lines", "metrics_file", "skipped_lines", "metrics_check",
            "cost_estimate_note",
        ]
        assert absent["metrics_file"] == {"state": "nothing_received"}
        assert [entry["session_id"] for entry in absent["metrics_check"]] == ["s1"]
        assert absent["metrics_check"][0]["metric_cost_usd"] is None
        stream_usage.check_main(["--dir", str(tmp_path)])
        lines = base_output(capsys.readouterr().out, tmp_path).splitlines()
        # CP-358: absent names its absence and still checks the session, apart from empty.
        assert lines[0].startswith("No metrics.jsonl was found in ")
        assert "no metric export" in lines[2] and "skipped" not in lines[0]

        for content, unreadable in (("", 0), ("not json\n", 1)):
            (tmp_path / "metrics.jsonl").write_text(content)
            stream_usage.check_main(["--dir", str(tmp_path), "--json"])
            document = json.loads(base_output(capsys.readouterr().out, tmp_path))
            assert document["unreadable_metric_lines"] == unreadable, "CP-330"
            (entry,) = document["metrics_check"]
            assert entry == {
                "session_id": "s1",
                "log_cost_usd": 1.0,
                "metric_cost_usd": None,
                "within_tolerance": None,
                "possible_causes": _NO_METRIC_CAUSES,
            }

    def test_empty_logs_have_no_session_to_check(self, tmp_path, capsys):
        (tmp_path / "logs.jsonl").write_text("")
        (tmp_path / "metrics.jsonl").write_text("")
        stream_usage.check_main(["--dir", str(tmp_path)])
        assert base_output(capsys.readouterr().out, tmp_path) == (
            "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
            "  No sessions to check.\n"
        )

    def test_a_session_only_the_metrics_know_is_ignored(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("ghost", 5.0)])) + "\n"
        )
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        checks = json.loads(capsys.readouterr().out)["metrics_check"]
        assert [entry["session_id"] for entry in checks] == ["s1"]

    def test_check_json_carries_only_metrics_check_in_the_two_space_form(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0})
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        out = base_output(capsys.readouterr().out, tmp_path)
        # CP-330, CP-353, CP-357: the counts and the state stand first, in the two-space form.
        entry = {
            "session_id": "s1", "log_cost_usd": 1.0, "metric_cost_usd": None,
            "within_tolerance": None, "possible_causes": _NO_METRIC_CAUSES,
        }
        expected = {
            "unreadable_metric_lines": 0,
            "metrics_file": {"state": "nothing_received"},
            "skipped_lines": 0,
            "metrics_check": [entry],
            "cost_estimate_note": _COST_MARKING,
        }
        assert out == json.dumps(expected, indent=2) + "\n"

    def test_check_text_equals_the_totals_block_of_agents(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0, "s2": 0.5})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("s1", 1.0)])) + "\n"
        )
        stream_usage.main(["--dir", str(tmp_path)])
        block = _totals_block(base_output(capsys.readouterr().out, tmp_path))
        stream_usage.check_main(["--dir", str(tmp_path)])
        # CP-301: the check is the block, once its one framing line, the CP-288 marking, is out.
        *lines, marking = base_output(capsys.readouterr().out, tmp_path).splitlines(keepends=True)
        assert marking == _COST_MARKING + "\n"
        assert "".join(lines) == block

    def test_agents_checks_only_the_sessions_its_rows_show_against_their_whole_cost(
        self, tmp_path, capsys
    ):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s1", "query_source": "a",
                         "cost_usd": 0.25},
                        {"event.name": "api_request", "session.id": "s1", "query_source": "b",
                         "cost_usd": 0.75},
                        {"event.name": "api_request", "session.id": "s2", "query_source": "b",
                         "cost_usd": 1.0},
                    ]
                )
            ],
            [_metrics_line(_cost_metric([_cost_datapoint("s1", 1.0)]))],
        )
        stream_usage.main(["--dir", str(tmp_path), "--where", "query_source=a"])
        assert _totals_block(base_output(capsys.readouterr().out, tmp_path)) == (
            "Totals check (claude_code.cost.usage vs summed cost_usd):\n"
            "  session=s1  log_cost_usd=1.000000  metric_cost_usd=1.000000\n"
        )


class TestBuildReaderExpansion:
    def test_build_reader_expands_directory_and_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert stream_usage.build_reader("~/stream").directory == tmp_path / "stream"
        assert stream_usage.build_reader(Path("~/stream")).directory == tmp_path / "stream"
        assert stream_usage.build_reader().directory == tmp_path / ".ka-telemetry"
        assert stream_usage.build_reader(tmp_path / "plain").directory == tmp_path / "plain"
