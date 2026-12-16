"""Verify stream read structured options."""

from __future__ import annotations

from test_stream_read import (
    _GROUP_POLICIES,
    _OFF_STREAMS,
    _attempt_over,
    _group_options,
    _group_reader,
    _outcome,
    collision_store,
    pytest,
    stream_usage,
)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("stream", _OFF_STREAMS)
def test_the_option_off_reads_a_structured_subagent_key_and_metric_session_as_it_always_did(
    tmp_path, policy, stream
):
    logs, metrics = _OFF_STREAMS[stream]
    for off in ({}, {"omit_structured_group_keys": False}):
        reader = _group_reader(tmp_path, logs, metrics)
        today = _outcome(lambda: stream_usage.read_report_result(reader))
        assert today[:2] == ("raised", TypeError)  # the library path the option leaves alone
        options = _group_options(policy, group=False, **off)
        with _attempt_over(reader, **options) as attempt:
            assert _outcome(attempt.original) == today
            assert attempt.subagent_keys_not_used == ()
            assert attempt.metric_keys_not_used == ()
