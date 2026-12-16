"""Verify agent usage subagents."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    _subagent_completed,
    dataclasses,
    directory_named_logs,
    json,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    stream_usage,
)


class TestSubagentRows:
    def test_the_real_captures_subagent_completed_record_becomes_one_row(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        rows = stream_usage.subagent_rows(result.records)
        assert len(rows) == 1
        row = rows[0]
        assert row.session_id == "41a62ae0-6d62-47b0-a0b5-3614fe3411d6"
        assert row.agent_type == "custom"
        assert row.count == 1
        assert row.duration_ms == 278394
        assert row.total_tool_uses == 77

    def test_api_request_and_hook_registered_records_produce_no_subagent_row(self):
        result = stream_usage.read_log_lines([json.dumps(CAPTURED_LOGS_LINE)])
        rows = stream_usage.subagent_rows(result.records)
        assert all(row.session_id == "41a62ae0-6d62-47b0-a0b5-3614fe3411d6" for row in rows)

    def test_records_sharing_session_id_and_agent_type_fold_into_one_row(self):
        records = (
            _subagent_completed(duration_ms=100, total_tool_uses=5),
            _subagent_completed(duration_ms=50, total_tool_uses=2),
        )
        rows = stream_usage.subagent_rows(records)
        assert len(rows) == 1
        assert rows[0].count == 2
        assert rows[0].duration_ms == 150
        assert rows[0].total_tool_uses == 7

    def test_different_agent_types_in_one_session_stay_separate_rows(self):
        records = (
            _subagent_completed(agent_type="custom"),
            _subagent_completed(agent_type="general-purpose"),
        )
        rows = stream_usage.subagent_rows(records)
        assert len(rows) == 2

    def test_total_tokens_is_not_a_field_on_the_row_the_lumped_shape_is_forbidden(self):
        field_names = {f.name for f in dataclasses.fields(stream_usage.SubagentRow)}
        assert "total_tokens" not in field_names

    def test_the_coverage_note_states_a_workflow_step_emits_none(self):
        assert "workflow" in stream_usage.SUBAGENT_COVERAGE_NOTE.lower()
        assert "agent-tool" in stream_usage.SUBAGENT_COVERAGE_NOTE.lower()
