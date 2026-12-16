"""Verify agent usage reserved prefix."""

from __future__ import annotations

from test_agent_usage import (
    _api_request,
    _logs_line,
    _write_stream,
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


class TestInvalidValuesPrefixIsAgentsOnly:
    def test_prefix_cost_usd_keeps_todays_refusal(self, capsys):
        with pytest.raises(SystemExit) as stop:
            stream_usage.main(["--prefix", "cost_usd"])

        assert stop.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.splitlines()[-2] == (
            "ka-telemetry agents: error: --prefix 'cost_usd' is also the name of a field in "
            "each row of the --json output, so labels under it cannot be shown; use --where to "
            "select requests by those attributes instead"
        )

    def test_invalid_values_is_refused_by_the_command_with_its_own_words(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as stop:
            stream_usage.main(["--dir", str(tmp_path / "never-read"), "--prefix", "invalid_values"])

        assert stop.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert (
            "a field the --json output adds to a row that left out an invalid value"
            in captured.err
        )

    @pytest.mark.parametrize("prefix", ["team", "invalid", "invalid_values2", "Invalid_Values"])
    def test_other_prefixes_stay_accepted(self, prefix, tmp_path, capsys):
        _write_stream(tmp_path, [_logs_line([{"event.name": "api_request", "session.id": "s"}])])

        assert stream_usage.main(["--dir", str(tmp_path), "--prefix", prefix]) == 0

    @pytest.mark.parametrize("name", stream_usage.ROW_KEYS)
    def test_every_row_key_still_gets_its_existing_refusal(self, name, capsys):
        with pytest.raises(SystemExit) as stop:
            stream_usage.main(["--prefix", name])

        assert stop.value.code == 2
        assert (
            f"--prefix {name!r} is also the name of a field in each row"
            in capsys.readouterr().err
        )

    def test_shared_validation_and_the_library_still_accept_invalid_values(self):
        assert stream_usage.check_prefix("invalid_values") is None
        assert "invalid_values" not in stream_usage.ROW_KEYS
        stream_usage.validate_prefix("invalid_values")
        assert stream_usage.agent_rows((_api_request(),), prefix="invalid_values")
