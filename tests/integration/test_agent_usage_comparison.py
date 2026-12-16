"""Verify agent usage comparison."""

from __future__ import annotations

from test_agent_usage import (
    _api_request,
    directory_named_logs,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


class TestCompare:
    def test_rows_are_grouped_by_the_attribute_and_only_a_and_b_are_kept(self):
        records = (
            _api_request(**{"kensai.arm": "launch-skill-evals"}, cost_usd=0.10),
            _api_request(**{"kensai.arm": "product-sdd"}, cost_usd=0.20),
            _api_request(**{"kensai.arm": "unrelated-arm"}, cost_usd=99.0),
        )
        result = stream_usage.compare(records, "kensai.arm", "launch-skill-evals", "product-sdd")
        assert result.a.value == "launch-skill-evals"
        assert result.b.value == "product-sdd"
        assert result.a.totals.cost_usd == pytest.approx(0.10)
        assert result.b.totals.cost_usd == pytest.approx(0.20)

    def test_a_run_is_one_kensai_run_id_when_a_record_carries_one(self):
        records = (
            _api_request(**{"kensai.arm": "A", "kensai.run_id": "run-1"}, cost_usd=0.10),
            _api_request(**{"kensai.arm": "A", "kensai.run_id": "run-1"}, cost_usd=0.05),
            _api_request(**{"kensai.arm": "A", "kensai.run_id": "run-2"}, cost_usd=0.10),
        )
        result = stream_usage.compare(records, "kensai.arm", "A", "B", prefix="kensai")
        assert result.a.run_count == 2
        assert result.a.totals.cost_usd == pytest.approx(0.25)
        assert result.a.mean_cost_per_run == pytest.approx(0.125)

    def test_a_run_falls_back_to_session_id_when_a_record_carries_no_run_id(self):
        records = (
            _api_request(**{"kensai.arm": "A", "session.id": "sid-1"}, cost_usd=0.10),
            _api_request(**{"kensai.arm": "A", "session.id": "sid-2"}, cost_usd=0.10),
        )
        result = stream_usage.compare(records, "kensai.arm", "A", "B")
        assert result.a.run_count == 2

    def test_it_reports_b_minus_a_and_b_over_a_for_the_per_run_mean_cost(self):
        records = (
            _api_request(**{"kensai.arm": "A", "session.id": "sid-1"}, cost_usd=0.10),
            _api_request(**{"kensai.arm": "B", "session.id": "sid-2"}, cost_usd=0.30),
        )
        result = stream_usage.compare(records, "kensai.arm", "A", "B")
        assert result.diff == pytest.approx(0.20)
        assert result.ratio == pytest.approx(3.0)

    def test_a_group_with_no_runs_is_named_empty_and_prints_no_ratio(self):
        records = (_api_request(**{"kensai.arm": "A", "session.id": "sid-1"}, cost_usd=0.10),)
        result = stream_usage.compare(records, "kensai.arm", "A", "no-such-value")
        assert result.a is not None
        assert result.b is None
        assert result.diff is None
        assert result.ratio is None

    def test_where_applies_before_the_grouping(self):
        records = (
            _api_request(
                **{"kensai.arm": "A", "session.id": "sid-1", "speed": "normal"}, cost_usd=0.10
            ),
            _api_request(
                **{"kensai.arm": "A", "session.id": "sid-2", "speed": "fast"}, cost_usd=0.90
            ),
        )
        result = stream_usage.compare(
            records, "kensai.arm", "A", "B", where=(("speed", "normal"),)
        )
        assert result.a.totals.cost_usd == pytest.approx(0.10)
