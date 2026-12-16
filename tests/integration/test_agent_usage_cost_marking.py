"""Verify agent usage cost marking."""

from __future__ import annotations

from test_agent_usage import (
    Path,
    _COST_MARKING,
    _CUSTOM_EXPLANATION,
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


class TestCostMarking:
    """CP-287, CP-288, CP-289: the one marking line, and its JSON member, in every output that
    shows a cost — and in none that shows no cost."""

    def _stream(self, tmp_path: Path) -> Path:
        return _write_stream(
            tmp_path,
            [_logs_line([{"event.name": "api_request", "session.id": "s", "cost_usd": 0.5}])],
            [_metrics_line(_cost_metric([_cost_datapoint("s", 0.5)]))],
        )

    def test_agents_text_marks_after_the_total_with_one_or_no_rows(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.main(["--dir", str(tmp_path)])
        text = capsys.readouterr().out
        assert text.splitlines()[3:5] == ["Total cost_usd: 0.500000", _COST_MARKING]

        stream_usage.main(["--dir", str(tmp_path), "--where", "session.id=nothing"])
        assert capsys.readouterr().out.splitlines()[:3] == [
            "0 agent row(s), 0 unreadable line(s) skipped.",
            "Total cost_usd: 0.000000",
            _COST_MARKING,
        ]

    def test_check_text_ends_with_the_marking_only_when_it_shows_a_session(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path)])
        assert base_output(capsys.readouterr().out, tmp_path).splitlines()[-1] == _COST_MARKING

        empty = tmp_path / "empty"
        empty.mkdir()
        _write_stream(empty, [], [])
        stream_usage.check_main(["--dir", str(empty)])
        assert "estimate" not in base_output(capsys.readouterr().out, empty)

        no_metrics = tmp_path / "no-metrics"
        no_metrics.mkdir()
        _write_stream(no_metrics, [_logs_line([{"event.name": "api_request", "session.id": "s"}])])
        stream_usage.check_main(["--dir", str(no_metrics)])
        # CP-358: an absent file no longer skips the check, so a shown session carries the marking.
        assert base_output(capsys.readouterr().out, no_metrics).splitlines()[-1] == _COST_MARKING
        (no_metrics / "logs.jsonl").write_text("")
        stream_usage.check_main(["--dir", str(no_metrics)])
        assert "estimate" not in base_output(capsys.readouterr().out, no_metrics)

    def test_json_member_is_appended_after_every_existing_member(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        plain = json.loads(base_output(capsys.readouterr().out, tmp_path))
        stream_usage.main(["--dir", str(tmp_path), "--json", "--compare", "session.id", "s", "t"])
        compared = json.loads(base_output(capsys.readouterr().out, tmp_path))
        assert list(plain)[-2:] == ["metrics_check", "cost_estimate_note"]
        assert list(compared)[-2:] == ["compare", "cost_estimate_note"]
        assert plain["cost_estimate_note"] == compared["cost_estimate_note"] == _COST_MARKING

    def test_check_json_has_the_member_only_for_a_non_empty_metrics_check(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        assert json.loads(capsys.readouterr().out)["cost_estimate_note"] == _COST_MARKING

        assert stream_usage.render_checks_json(None) == '{\n  "metrics_check": null\n}'
        assert stream_usage.render_checks_json(()) == '{\n  "metrics_check": []\n}'


class TestNoMetricReason:
    """CP-292, CP-293, CP-301: a session with requests and no cost metric keeps its line up to
    `no metric export`, then says why — in the one block `check` and `agents` share."""

    def _logs(self, directory: Path, sessions: dict[str, float]) -> None:
        records = [
            {"event.name": "api_request", "session.id": session, "cost_usd": cost}
            for session, cost in sessions.items()
        ]
        _write_stream(directory, [_logs_line(records)])

    def _blocks(self, directory: Path, capsys) -> tuple[list[str], list[str]]:
        stream_usage.main(["--dir", str(directory)])
        agents = _totals_block(base_output(capsys.readouterr().out, directory)).splitlines()
        stream_usage.check_main(["--dir", str(directory)])
        check = base_output(capsys.readouterr().out, directory).splitlines()
        return agents, check

    def test_no_metric_session_line_keeps_prefix_and_names_three_causes(self):
        check = stream_usage.SessionMetricsCheck("s", 0.5, None, None)
        _, line = stream_usage.render_checks((check,)).splitlines()[:2]
        assert line.startswith("  session=s  log_cost_usd=0.500000  no metric export")
        assert line == f"  session=s  log_cost_usd=0.500000  no metric export — {_NO_METRIC_REASON}"

    def test_reason_is_identical_in_agents_and_check(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 0.5})
        (tmp_path / "metrics.jsonl").write_text("")
        agents, check = self._blocks(tmp_path, capsys)
        expected = f"  session=s1  log_cost_usd=0.500000  no metric export — {_NO_METRIC_REASON}"
        assert expected in agents and expected in check

    def test_no_metric_session_is_not_a_mismatch(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 0.5})
        (tmp_path / "metrics.jsonl").write_text("")
        _, check = self._blocks(tmp_path, capsys)
        assert not any("MISMATCH" in line for line in check)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        (entry,) = json.loads(capsys.readouterr().out)["metrics_check"]
        assert entry == {
            "session_id": "s1",
            "log_cost_usd": 0.5,
            "metric_cost_usd": None,
            "within_tolerance": None,
            "possible_causes": _NO_METRIC_CAUSES,
        }

    @pytest.mark.parametrize(
        "metric",
        [
            _metrics_line(_cost_metric([_cost_datapoint("other", 0.5)])),
            _metrics_line(
                {
                    "resourceMetrics": [
                        {
                            "scopeMetrics": [
                                {
                                    "metrics": [
                                        {
                                            "name": "claude_code.token.usage",
                                            "sum": {"dataPoints": [_cost_datapoint("s1", 9)]},
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ),
        ],
        ids=["only-another-session", "only-another-metric"],
    )
    def test_session_absent_from_metrics_that_hold_only_another_session_or_another_metric(
        self, tmp_path, capsys, metric
    ):
        self._logs(tmp_path, {"s1": 0.5})
        (tmp_path / "metrics.jsonl").write_text(metric + "\n")
        _, check = self._blocks(tmp_path, capsys)
        assert check[1] == (
            f"  session=s1  log_cost_usd=0.500000  no metric export — {_NO_METRIC_REASON}"
        )

    def test_a_zero_valued_metric_is_a_metric_not_an_absence(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 0.0})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("s1", 0.0)])) + "\n"
        )
        _, check = self._blocks(tmp_path, capsys)
        assert check[1] == "  session=s1  log_cost_usd=0.000000  metric_cost_usd=0.000000"

    def test_genuine_mismatch_and_agreement_lines_remain_exact(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 1.0, "s2": 1.0})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("s1", 1.0), _cost_datapoint("s2", 2.0)]))
            + "\n"
        )
        _, check = self._blocks(tmp_path, capsys)
        assert check[1:3] == [
            "  session=s1  log_cost_usd=1.000000  metric_cost_usd=1.000000",
            f"  session=s2  log_cost_usd=1.000000  metric_cost_usd=2.000000  MISMATCH >1% — "
            f"{_MISMATCH_REASON}",
        ]

    @pytest.mark.parametrize(
        "metrics",
        [
            pytest.param(_metrics_line(_cost_metric([_cost_datapoint("s1", 0.5)])), id="clean"),
            pytest.param("not json", id="malformed"),
            pytest.param(None, id="missing"),
            pytest.param("", id="empty"),
            pytest.param(
                _metrics_line(_cost_metric([_cost_datapoint("s2", 0.5)])), id="no-metric-session"
            ),
        ],
    )
    def test_check_text_equals_the_totals_block_of_agents_once_framing_is_removed(
        self, tmp_path, capsys, metrics
    ):
        self._logs(tmp_path, {"s1": 0.5})
        if metrics is not None:
            (tmp_path / "metrics.jsonl").write_text(metrics + "\n")
        agents, check = self._blocks(tmp_path, capsys)
        if check and check[-1] == _COST_MARKING:
            check = check[:-1]
        if check and check[0].startswith("Unreadable lines in metrics.jsonl"):
            check = check[1:]
        assert check == agents


class TestCustomAgentExplanation:
    """CP-294: one explanation after the marking line when a printed row shows `custom` — an agent
    row after `--where`, or an Agent-tool row as printed — and none otherwise."""

    def _agents(
        self, tmp_path: Path, capsys, *records: dict, where: list[str] | None = None
    ) -> str:
        _write_stream(tmp_path, [_logs_line(list(records))])
        arguments = ["--dir", str(tmp_path)]
        for pair in where or []:
            arguments += ["--where", pair]
        stream_usage.main(arguments)
        return capsys.readouterr().out

    def _request(self, session: str, agent: str) -> dict:
        return {"event.name": "api_request", "session.id": session, "agent.name": agent}

    def _agent_tool(self, session: str, agent_type: str) -> dict:
        return {"event.name": "subagent_completed", "session.id": session, "agent_type": agent_type}

    def test_an_agent_row_named_custom_prints_it_once_after_the_marking(self, tmp_path, capsys):
        out = self._agents(tmp_path, capsys, self._request("s", "custom"))
        lines = out.splitlines()
        marking = lines.index(_COST_MARKING)
        assert lines[marking + 1 : marking + 3] == [_CUSTOM_EXPLANATION, ""]
        assert out.count(_CUSTOM_EXPLANATION) == 1

    def test_an_agent_tool_row_of_type_custom_prints_it_once(self, tmp_path, capsys):
        out = self._agents(
            tmp_path, capsys, self._request("s", "named"), self._agent_tool("s", "custom")
        )
        assert out.count(_CUSTOM_EXPLANATION) == 1

    def test_custom_in_both_prints_it_once(self, tmp_path, capsys):
        out = self._agents(
            tmp_path, capsys, self._request("s", "custom"), self._agent_tool("s", "custom")
        )
        assert out.count(_CUSTOM_EXPLANATION) == 1

    def test_the_rows_as_printed_decide_not_the_raw_input(self, tmp_path, capsys):
        out = self._agents(
            tmp_path,
            capsys,
            self._request("s1", "custom"),
            self._request("s2", "named"),
            where=["session.id=s2"],
        )
        assert _CUSTOM_EXPLANATION not in out

    def test_excluded_custom_row_brings_no_explanation(self, tmp_path, capsys):
        out = self._agents(
            tmp_path,
            capsys,
            self._request("s2", "named"),
            self._agent_tool("s1", "custom"),
            where=["session.id=s2"],
        )
        assert _CUSTOM_EXPLANATION not in out

    def test_a_custom_row_in_a_shown_session_brings_exactly_one_explanation(
        self, tmp_path, capsys
    ):
        out = self._agents(
            tmp_path,
            capsys,
            self._request("s2", "named"),
            self._agent_tool("s2", "custom"),
            where=["session.id=s2"],
        )
        assert out.count(_CUSTOM_EXPLANATION) == 1

    @pytest.mark.parametrize("name", ["Custom", "customer", "CUSTOM", ""])
    def test_only_the_exact_lowercase_name_counts(self, tmp_path, capsys, name):
        out = self._agents(tmp_path, capsys, self._request("s", name))
        assert _CUSTOM_EXPLANATION not in out

    def test_json_carries_no_explanation(self, tmp_path, capsys):
        _write_stream(tmp_path, [_logs_line([self._request("s", "custom")])])
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        assert _CUSTOM_EXPLANATION not in capsys.readouterr().out
