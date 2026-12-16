"""Verify agent usage command."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    Path,
    _api_request,
    _attr,
    _cost_datapoint,
    _cost_metric,
    _logs_line,
    _metrics_line,
    _needs_a_non_root_user,
    _write_stream,
    dataclasses,
    directory_named_logs,
    errno,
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


class TestFiles:
    def test_reads_a_real_files_lines(self, tmp_path):
        path = tmp_path / "logs.jsonl"
        path.write_text("a\nb\n")
        files = stream_usage.Files()
        assert files.read_lines(path) == ["a", "b"]

    def test_returns_none_for_a_missing_file(self, tmp_path):
        files = stream_usage.Files()
        assert files.read_lines(tmp_path / "does-not-exist") is None


class TestFilesIsMissing:
    """CP-291: absence is told from every other reason a path cannot be read — only established
    absence is `True`."""

    def test_true_for_an_absent_path_and_for_a_path_beneath_a_file(self, tmp_path):
        files = stream_usage.Files()
        (tmp_path / "plain").write_text("")
        assert files.is_missing(tmp_path / "absent") is True
        assert files.is_missing(tmp_path / "plain" / "child") is True

    def test_false_for_an_existing_file_or_directory(self, tmp_path):
        files = stream_usage.Files()
        (tmp_path / "plain").write_text("")
        assert files.is_missing(tmp_path / "plain") is False
        assert files.is_missing(tmp_path) is False

    def test_false_when_inspection_fails_for_another_reason(self):
        class Unreadable:
            def stat(self):
                raise PermissionError("denied")

        assert stream_usage.Files().is_missing(Unreadable()) is False

    def test_read_lines_still_answers_none_for_any_unreadable_path(self, tmp_path):
        (tmp_path / "logs.jsonl").mkdir()
        files = stream_usage.Files()
        assert files.read_lines(tmp_path / "logs.jsonl") is None
        assert files.read_lines(tmp_path / "absent") is None


class TestReadOutcome:
    """The filesystem port's one answer for a read: the lines it read, or the reason the read failed
    and what looking at the path established (CP-325, CP-327, CP-329 sit on it)."""

    def test_read_outcome_of_readable_logs_carries_the_lines(self, tmp_path):
        path = tmp_path / "logs.jsonl"
        path.write_text("a\nb\n")
        outcome = stream_usage.Files().read_outcome(path)
        assert outcome.state is stream_usage.ReadState.READ
        assert outcome.lines == ("a", "b")
        assert outcome.reason is None

    def test_read_outcome_of_empty_logs_is_read_not_nothing_received(self, tmp_path):
        path = tmp_path / "logs.jsonl"
        path.write_text("")
        outcome = stream_usage.Files().read_outcome(path)
        assert outcome.state is stream_usage.ReadState.READ
        assert outcome.lines == ()

    def test_read_outcome_absent_logs_is_nothing_received(self, tmp_path):
        files = stream_usage.Files()
        (tmp_path / "plain").write_text("")
        (tmp_path / "dangling").symlink_to(tmp_path / "no-such-target")
        (tmp_path / "empty-dir").mkdir()
        absent = [
            tmp_path / "absent-dir" / "logs.jsonl",
            tmp_path / "empty-dir" / "logs.jsonl",
            tmp_path / "plain" / "logs.jsonl",
            tmp_path / "dangling",
        ]
        for path in absent:
            outcome = files.read_outcome(path)
            assert outcome.state is stream_usage.ReadState.NOTHING_RECEIVED, path
            assert outcome.lines == ()
            assert outcome.reason is not None, path

    @_needs_a_non_root_user
    def test_read_outcome_mode_000_logs_is_unopenable_with_permission_denied_reason(
        self, tmp_path
    ):
        path = tmp_path / "logs.jsonl"
        path.write_text("a\n")
        path.chmod(0)
        try:
            outcome = stream_usage.Files().read_outcome(path)
        finally:
            path.chmod(0o600)
        assert outcome.state is stream_usage.ReadState.UNOPENABLE
        assert outcome.reason == "Permission denied"
        assert outcome.lines == ()

    def test_read_outcome_directory_named_logs_is_unopenable_with_is_a_directory_reason(
        self, tmp_path
    ):
        (tmp_path / "logs.jsonl").mkdir()
        outcome = stream_usage.Files().read_outcome(tmp_path / "logs.jsonl")
        assert outcome.state is stream_usage.ReadState.UNOPENABLE
        assert outcome.reason == "Is a directory"

    def test_read_outcome_reason_comes_from_the_one_read_attempt(self):
        class RefusedOnce:
            """A path whose read fails with a chosen error and whose inspection finds it there."""

            def __init__(self) -> None:
                self.reads = 0

            def read_text(self, **kwargs):
                self.reads += 1
                raise OSError(errno.EIO, "Input/output error")

            def stat(self):
                return None

        path = RefusedOnce()
        outcome = stream_usage.Files().read_outcome(path)
        assert outcome.state is stream_usage.ReadState.UNOPENABLE
        assert outcome.reason == "Input/output error"
        assert path.reads == 1

    @_needs_a_non_root_user
    def test_read_outcome_uninspectable_directory_is_neither_state(self, tmp_path):
        directory = tmp_path / "sealed"
        directory.mkdir()
        (directory / "logs.jsonl").write_text("a\n")
        directory.chmod(0)
        try:
            outcome = stream_usage.Files().read_outcome(directory / "logs.jsonl")
        finally:
            directory.chmod(0o700)
        assert outcome.state is stream_usage.ReadState.UNINSPECTABLE
        assert outcome.state not in (
            stream_usage.ReadState.NOTHING_RECEIVED,
            stream_usage.ReadState.UNOPENABLE,
        )

    def test_read_outcome_is_immutable(self, tmp_path):
        outcome = stream_usage.Files().read_outcome(tmp_path / "absent")
        with pytest.raises(dataclasses.FrozenInstanceError):
            outcome.state = stream_usage.ReadState.READ

    def test_read_lines_still_projects_the_outcome_to_a_list_or_none(self, tmp_path):
        files = stream_usage.Files()
        (tmp_path / "logs.jsonl").write_text("a\nb\n")
        assert files.read_lines(tmp_path / "logs.jsonl") == ["a", "b"]
        assert files.read_lines(tmp_path / "absent") is None

    def test_read_report_still_returns_none_for_failed_logs(self, tmp_path):
        nothing, unopenable = tmp_path / "nothing", tmp_path / "unopenable"
        nothing.mkdir()
        (unopenable / "logs.jsonl").mkdir(parents=True)
        for directory in (nothing, unopenable):
            assert stream_usage.read_report(stream_usage.build_reader(directory)) is None

    @_needs_a_non_root_user
    def test_read_report_returns_none_for_an_uninspectable_directory(self, tmp_path):
        sealed = tmp_path / "sealed"
        sealed.mkdir()
        (sealed / "logs.jsonl").write_text("")
        sealed.chmod(0)
        try:
            assert stream_usage.read_report(stream_usage.build_reader(sealed)) is None
        finally:
            sealed.chmod(0o700)

    def test_report_result_carries_the_state_and_reason_of_the_one_logs_read(self, tmp_path):
        reader = stream_usage.build_reader(tmp_path)
        assert (
            stream_usage.read_report_result(reader).state is stream_usage.ReadState.NOTHING_RECEIVED
        )

        (tmp_path / "logs.jsonl").mkdir()
        refused = stream_usage.read_report_result(reader)
        assert refused.state is stream_usage.ReadState.UNOPENABLE
        assert (refused.report, refused.reason) == (None, "Is a directory")

    def test_report_result_of_an_empty_logs_file_is_a_report(self, tmp_path):
        (tmp_path / "logs.jsonl").write_text("")
        result = stream_usage.read_report_result(stream_usage.build_reader(tmp_path))
        assert result.state is stream_usage.ReadState.READ
        assert result.report is not None and result.report.rows == ()
        assert result.reason is None

    def test_read_report_figures_for_readable_logs_are_unchanged(self, tmp_path):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [{"event.name": "api_request", "session.id": "s1", "cost_usd": 0.25}]
                    + [{"event.name": "subagent_completed", "session.id": "s1"}]
                ),
                "not json",
            ],
            [_metrics_line(_cost_metric([_cost_datapoint("s1", 0.25)])), "bad"],
        )
        reader = stream_usage.build_reader(tmp_path)
        report = stream_usage.read_report(reader)
        assert [row.cost_usd for row in report.rows] == [0.25]
        assert report.skipped_lines == 1
        assert report.skipped_metric_lines == 1
        assert [check.session_id for check in report.metrics_check] == ["s1"]
        assert len(report.subagent_rows) == 1
        assert stream_usage.read_report_result(reader).report == report


class TestCompositionRoot:
    def test_no_module_level_name_holds_the_expanded_default_directory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        default_dir = Path.home() / ".ka-telemetry"  # test-isolation: allowed — HOME is a temporary folder here
        holders = [
            name
            for name, value in vars(stream_usage).items()
            if value == default_dir or value == str(default_dir)
        ]
        assert holders == []

    def test_build_reader_resolves_the_default_directory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        reader = stream_usage.build_reader()
        assert reader.directory == Path.home() / ".ka-telemetry"  # test-isolation: allowed — HOME is a temporary folder here
        assert isinstance(reader.files, stream_usage.Files)

    def test_build_reader_honors_an_explicit_directory(self, tmp_path):
        reader = stream_usage.build_reader(tmp_path)
        assert reader.directory == tmp_path

    def test_only_build_reader_constructs_a_files(self):
        import ast as _ast

        source = Path(stream_usage.__file__).read_text()
        tree = _ast.parse(source)
        constructing_functions = set()
        for node in _ast.walk(tree):
            if isinstance(node, _ast.FunctionDef):
                for call in _ast.walk(node):
                    if isinstance(call, _ast.Call) and isinstance(call.func, _ast.Name):
                        if call.func.id == "Files":
                            constructing_functions.add(node.name)
        assert constructing_functions == {"build_reader"}

    def test_main_obtains_ports_from_build_reader_and_constructs_none_itself(self):
        import inspect as _inspect

        source = _inspect.getsource(stream_usage.main)
        assert "build_reader(" in source
        assert "Files(" not in source


class TestMain:
    def test_a_directory_holding_no_logs_jsonl_exits_0_and_names_the_path(self, tmp_path, capsys):
        exit_code = stream_usage.main(["--dir", str(tmp_path)])
        assert exit_code == 0
        out = capsys.readouterr().out
        assert str(tmp_path) in out

    def test_a_missing_metrics_jsonl_skips_the_check_and_says_so(self, tmp_path, capsys):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        exit_code = stream_usage.main(["--dir", str(tmp_path)])
        assert exit_code == 0
        out = capsys.readouterr().out
        assert "metrics.jsonl" in out
        assert "skipped" in out.lower()

    def test_rows_are_led_by_cost_usd_highest_first_and_the_total_is_stated(self, tmp_path, capsys):
        cheap = _api_request(**{"session.id": "sid-cheap"}, cost_usd=0.01)
        expensive = _api_request(**{"session.id": "sid-expensive"}, cost_usd=9.0)
        lines = [
            json.dumps(
                {
                    "signal": "logs",
                    "received_at": "2026-09-11T00:00:00+00:00",
                    "body": {
                        "resourceLogs": [
                            {
                                "resource": {"attributes": []},
                                "scopeLogs": [
                                    {
                                        "scope": {},
                                        "logRecords": [
                                            {
                                                "attributes": [
                                                    _attr(k, v) for k, v in r.record_attrs.items()
                                                ]
                                            }
                                            for r in (cheap, expensive)
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                }
            )
        ]
        _write_stream(tmp_path, lines)
        stream_usage.main(["--dir", str(tmp_path)])
        out = capsys.readouterr().out
        assert out.index("sid-expensive") < out.index("sid-cheap")
        assert "Total cost_usd: 9.010000" in out

    def test_json_reports_the_same_total_as_the_table(self, tmp_path, capsys):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        stream_usage.main(["--dir", str(tmp_path)])
        table_out = capsys.readouterr().out
        assert "0.216465" in table_out or "0.2164645" in table_out

        stream_usage.main(["--dir", str(tmp_path), "--json"])
        json_out = capsys.readouterr().out
        payload = json.loads(json_out)
        assert payload["rows"][0]["cost_usd"] == pytest.approx(0.2164645)

    def test_where_flag_filters_the_agent_rows(self, tmp_path, capsys):
        # --where is Task 2's own rule (and Task 5's --compare shares it) — it is never claimed
        # of Task 4's subagent count, so this checks the "0 agent row(s)" line, not the whole
        # output.
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        stream_usage.main(["--dir", str(tmp_path), "--where", "session.id=no-such-session"])
        out = capsys.readouterr().out
        assert "0 agent row(s)" in out

    def test_a_where_value_carrying_no_equals_sign_is_a_clear_error_not_a_crash(self, tmp_path):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        with pytest.raises(SystemExit, match="KEY=VALUE"):
            stream_usage.main(["--dir", str(tmp_path), "--where", "no-equals-sign-here"])

    def test_compare_flag_is_threaded_through_main(self, tmp_path, capsys):
        a = _api_request(**{"kensai.arm": "A", "session.id": "sid-1"}, cost_usd=0.10)
        b = _api_request(**{"kensai.arm": "B", "session.id": "sid-2"}, cost_usd=0.30)
        lines = [
            json.dumps(
                {
                    "signal": "logs",
                    "received_at": "2026-09-11T00:00:00+00:00",
                    "body": {
                        "resourceLogs": [
                            {
                                "resource": {"attributes": []},
                                "scopeLogs": [
                                    {
                                        "scope": {},
                                        "logRecords": [
                                            {
                                                "attributes": [
                                                    _attr(k, v) for k, v in r.record_attrs.items()
                                                ]
                                            }
                                            for r in (a, b)
                                        ],
                                    }
                                ],
                            }
                        ]
                    },
                }
            )
        ]
        _write_stream(tmp_path, lines)
        exit_code = stream_usage.main(["--dir", str(tmp_path), "--compare", "kensai.arm", "A", "B"])
        assert exit_code == 0
        out = capsys.readouterr().out
        assert "A" in out and "B" in out
        assert "0.200000" in out  # B - A
