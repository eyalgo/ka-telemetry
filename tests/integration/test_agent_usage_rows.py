"""Verify agent usage rows."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    _api_request,
    _record,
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


class TestAgentRows:
    def test_only_api_request_records_become_rows(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        rows = stream_usage.agent_rows(result.records)
        assert len(rows) == 1
        assert rows[0].session_id == "41a62ae0-6d62-47b0-a0b5-3614fe3411d6"

    def test_the_fixtures_hook_registered_record_changes_no_figure(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        rows = stream_usage.agent_rows(result.records)
        assert rows[0].cost_usd == pytest.approx(0.2164645)
        assert rows[0].request_count == 1

    def test_records_sharing_the_key_fold_into_one_row_summing_and_listing_models(self):
        records = (
            _api_request(model="claude-opus-5", input_tokens=10, cost_usd=0.1, duration_ms=100),
            _api_request(model="claude-haiku-4-5", input_tokens=5, cost_usd=0.05, duration_ms=50),
        )
        rows = stream_usage.agent_rows(records)
        assert len(rows) == 1
        row = rows[0]
        assert row.request_count == 2
        assert row.input_tokens == 15
        assert row.cost_usd == pytest.approx(0.15)
        assert row.duration_ms == 150
        assert row.models == ("claude-haiku-4-5", "claude-opus-5")

    def test_kensai_attrs_are_read_off_the_record_first_and_the_resource_second(self):
        record = _record(
            {
                "event.name": "api_request",
                "session.id": "sid-1",
                "query_source": "sdk",
                "kensai.arm": "record-arm",
                "cost_usd": 0.1,
            },
            resource_attrs={"kensai.arm": "resource-arm", "kensai.run_id": "rid-1"},
        )
        rows = stream_usage.agent_rows((record,), prefix="kensai")
        assert rows[0].labels == {"kensai.arm": "record-arm", "kensai.run_id": "rid-1"}

    def test_a_row_whose_records_disagree_on_a_kensai_value_is_split_never_merged(self):
        records = (
            _api_request(**{"kensai.arm": "arm-a"}),
            _api_request(**{"kensai.arm": "arm-b"}),
        )
        # both share session.id/query_source/agent.name via _api_request's defaults
        rows = stream_usage.agent_rows(records, prefix="kensai")
        assert len(rows) == 2
        arms = {row.labels.get("kensai.arm") for row in rows}
        assert arms == {"arm-a", "arm-b"}
        for row in rows:
            assert row.request_count == 1

    def test_where_filters_on_any_attribute_including_session_id(self):
        records = (
            _api_request(**{"session.id": "sid-1"}),
            _api_request(**{"session.id": "sid-2"}),
        )
        rows = stream_usage.agent_rows(records, where=(("session.id", "sid-1"),))
        assert len(rows) == 1
        assert rows[0].session_id == "sid-1"

    def test_where_filters_on_a_kensai_attribute(self):
        records = (
            _record(
                {"event.name": "api_request", "session.id": "sid-1", "kensai.arm": "keep"},
            ),
            _record(
                {"event.name": "api_request", "session.id": "sid-2", "kensai.arm": "drop"},
            ),
        )
        rows = stream_usage.agent_rows(records, where=(("kensai.arm", "keep"),))
        assert len(rows) == 1
        assert rows[0].session_id == "sid-1"

    def test_an_unseen_query_source_value_gets_a_row_like_any_other(self):
        records = (_api_request(query_source="a-brand-new-source"),)
        rows = stream_usage.agent_rows(records)
        assert len(rows) == 1
        assert rows[0].query_source == "a-brand-new-source"
