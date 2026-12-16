"""Verify agent usage help."""

from __future__ import annotations

from test_agent_usage import (
    _AGENTS_HELP_AT_EAF839C,
    _CHECK_OPTIONS_AT_EAF839C,
    _CHECK_USAGE_AT_EAF839C,
    _help_text,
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


def test_agents_help_is_byte_identical(monkeypatch, capsys):
    shown = _help_text("main", monkeypatch, capsys)

    assert shown == _AGENTS_HELP_AT_EAF839C
    assert "totals check that ka-telemetry check prints" in " ".join(shown.split())
    assert "cross" not in shown.lower()


def test_check_help_description_names_totals_check_across_a_wrapped_line(monkeypatch, capsys):
    """CP-386, CP-388: the help is wrapped to the terminal's width, which can break the phrase, so
    it is read with every run of whitespace collapsed; usage line and options stay as they were."""
    shown = _help_text("check_main", monkeypatch, capsys)

    assert "totals check" in " ".join(shown.split())
    assert "cross" not in shown.lower()
    assert shown.startswith(_CHECK_USAGE_AT_EAF839C)
    assert shown.endswith(_CHECK_OPTIONS_AT_EAF839C)


def test_check_help_names_totals_check_at_a_narrow_width(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "40")
    with pytest.raises(SystemExit):
        stream_usage.check_main(["--help"])

    shown = capsys.readouterr().out

    assert "totals check" in " ".join(shown.split())


def test_render_checks_with_no_checks_uses_the_new_heading_and_failure_strings():
    assert stream_usage.render_checks(()).splitlines() == [
        "Totals check (claude_code.cost.usage vs summed cost_usd):",
        "  No sessions to check.",
    ]
    assert "cross" not in stream_usage.render_checks(()).lower()
