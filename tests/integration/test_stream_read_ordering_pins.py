"""Verify stream read ordering pins."""

from __future__ import annotations

from test_stream_read import (
    _assert_same_report,
    _completed,
    _log_line,
    _request,
    collision_store,
    pytest,
)


@pytest.mark.parametrize("session", ["A", 7])
def test_a_cost_too_large_for_a_float_still_stops_the_fold_and_the_batch(session):
    logs = [_log_line(_request("A"), _request(session), _request("C", cost_usd=10**400))]
    outcome = _assert_same_report(logs)
    assert outcome[:2] == ("raised", OverflowError)


def test_a_number_and_text_agent_type_in_one_session_gives_the_fold_and_the_batch_one_report():
    outcome = _assert_same_report([_log_line(_completed("s", 7), _completed("s", "general"))])
    assert outcome[0] == "value", outcome
    assert [(row.session_id, row.agent_type) for row in outcome[1].subagent_rows] == [
        ("s", "general"), ("s", 7),
    ]
