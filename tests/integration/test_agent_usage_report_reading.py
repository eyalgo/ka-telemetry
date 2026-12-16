"""Verify agent usage report reading."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    Path,
    _CHECK_HEADING,
    _CHECK_LOGS_COUNT,
    _CHECK_METRICS_COUNT,
    _COST_MARKING,
    _NO_METRIC_CAUSES,
    _NO_METRIC_REASON,
    _STORED_SET,
    _cost_datapoint,
    _cost_metric,
    _coverage_line_of_unread_logs_with_absent_metrics,
    _coverage_of_unread_logs_with_absent_metrics,
    _logs_line,
    _metrics_line,
    _nothing_received_document,
    _nothing_received_lines,
    _stored_set_copy,
    _unopenable_document,
    _unopenable_statement,
    _with_coverage,
    _write_stream,
    base_document,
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


class TestCheckCountsUnreadableLogsLines:
    """CP-356, CP-357: `check` states how many `logs.jsonl` lines it could not read — in text when
    the count is not 0, in `--json` always — and `agents`, which already did, does not change."""

    def _check_text(self, directory: Path, capsys) -> list[str]:
        assert stream_usage.check_main(["--dir", str(directory)]) == 0
        return capsys.readouterr().out.splitlines()

    def _json(self, run, directory: Path, capsys, *options: str) -> dict:
        assert run(["--dir", str(directory), "--json", *options]) == 0
        return json.loads(capsys.readouterr().out)

    def test_cp356_check_text_states_the_logs_count_first_of_the_block(self, capsys):
        lines = self._check_text(_STORED_SET, capsys)

        assert lines[0] == _CHECK_LOGS_COUNT.format(count=1)
        assert lines[1] == _CHECK_HEADING

    def test_cp356_count_line_comes_after_the_metrics_coverage_line(self, tmp_path, capsys):
        copy = _stored_set_copy(tmp_path / "copy", extra_metrics=["not json {"])

        lines = self._check_text(copy, capsys)

        assert lines[:3] == [
            _CHECK_METRICS_COUNT.format(count=1), _CHECK_LOGS_COUNT.format(count=1), _CHECK_HEADING,
        ]

    def test_cp356_zero_count_prints_no_logs_line(self, tmp_path, capsys):
        copy = _stored_set_copy(tmp_path / "copy", drop_logs_line=2)

        lines = self._check_text(copy, capsys)

        assert lines[0] == _CHECK_HEADING
        assert not any(line.startswith("Unreadable lines in logs.jsonl") for line in lines)

    def test_cp357_check_json_carries_skipped_lines_equal_to_agents(self, tmp_path, capsys):
        zero = _stored_set_copy(tmp_path / "zero", drop_logs_line=2)

        check = self._json(stream_usage.check_main, _STORED_SET, capsys)
        agents = self._json(stream_usage.main, _STORED_SET, capsys)
        check_zero = self._json(stream_usage.check_main, zero, capsys)
        agents_zero = self._json(stream_usage.main, zero, capsys)

        assert check["skipped_lines"] == agents["skipped_lines"] == 1
        assert "skipped_lines" in check_zero
        assert check_zero["skipped_lines"] == agents_zero["skipped_lines"] == 0
        assert type(check_zero["skipped_lines"]) is int

    def test_cp357_check_json_old_members_keep_name_value_and_relative_order(self, capsys):
        report = stream_usage.read_report(stream_usage.build_reader(_STORED_SET))
        before = stream_usage.render_checks_json(
            report.metrics_check, skipped_metric_lines=report.skipped_metric_lines
        )

        check = base_document(self._json(stream_usage.check_main, _STORED_SET, capsys), _STORED_SET)

        assert list(check)[:3] == ["unreadable_metric_lines", "metrics_file", "skipped_lines"]
        assert check.pop("metrics_file") == {"state": "read"}
        del check["skipped_lines"]
        assert json.dumps(check, indent=2) == before

    def test_agents_text_and_json_are_unchanged_by_the_count(self, capsys):
        assert stream_usage.main(["--dir", str(_STORED_SET), "--prefix", "kensai"]) == 0
        text = base_output(capsys.readouterr().out, _STORED_SET)
        as_json = base_document(
            self._json(stream_usage.main, _STORED_SET, capsys, "--prefix", "kensai"), _STORED_SET
        )
        stored = json.loads((_STORED_SET / "expected" / "agents.json").read_text())

        assert text.splitlines()[0] == "16 agent row(s), 1 unreadable line(s) skipped."
        assert "Unreadable lines in logs.jsonl" not in text
        assert list(as_json) == [
            "unreadable_metric_lines", "metrics_file", *stored, "cost_estimate_note",
        ]
        assert as_json["metrics_file"] == {"state": "read"}
        assert as_json["skipped_lines"] == stored["skipped_lines"]

    def test_direct_renderer_calls_without_skipped_lines_are_unchanged(self):
        check = stream_usage.SessionMetricsCheck("s1", 0.5, None, None)
        marker = "  session=s1  log_cost_usd=0.500000  no metric export"
        session_line = f"{marker} — {_NO_METRIC_REASON}"
        as_text = "\n".join([_CHECK_HEADING, session_line, _COST_MARKING]) + "\n"
        entry = {
            "session_id": "s1", "log_cost_usd": 0.5, "metric_cost_usd": None,
            "within_tolerance": None, "possible_causes": _NO_METRIC_CAUSES,
        }
        document = {"metrics_check": [entry], "cost_estimate_note": _COST_MARKING}

        assert stream_usage.render_checks((check,)) == as_text
        assert stream_usage.render_checks((check,), skipped_lines=None) == as_text
        assert stream_usage.render_checks_json((check,)) == json.dumps(document, indent=2)
        assert stream_usage.render_checks_json((check,), skipped_metric_lines=0) == json.dumps(
            {"unreadable_metric_lines": 0, **document}, indent=2
        )
        assert stream_usage.render_checks((check,), skipped_lines=2) == (
            _CHECK_LOGS_COUNT.format(count=2) + "\n" + as_text
        )

    def test_the_count_is_whole_file_even_when_no_session_is_shown(self, tmp_path, capsys):
        (tmp_path / "logs.jsonl").write_text("not json\n")

        assert base_output(
            "\n".join(self._check_text(tmp_path, capsys)) + "\n", tmp_path
        ).splitlines() == [
            _CHECK_LOGS_COUNT.format(count=1),
            f"No metrics.jsonl was found in {tmp_path}, "
            "so no session has a cost metric to check against.",
            _CHECK_HEADING,
            "  No sessions to check.",
        ]
        (tmp_path / "metrics.jsonl").write_text("")
        assert base_output(
            "\n".join(self._check_text(tmp_path, capsys)) + "\n", tmp_path
        ).splitlines() == [
            _CHECK_LOGS_COUNT.format(count=1), _CHECK_HEADING, "  No sessions to check.",
        ]
        document = base_document(self._json(stream_usage.check_main, tmp_path, capsys), tmp_path)
        assert document["skipped_lines"] == 1 and document["metrics_check"] == []


class TestReadReport:
    @pytest.mark.parametrize("entry", ["main", "check_main"])
    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_unreadable_logs_return_no_stream(self, entry, json_flag, tmp_path, capsys):
        """CP-327, CP-328: the library still answers `None`, and the command now says the file is
        there and why it could not be read, where it said nothing was there."""
        # A directory is an unreadable log file even when tests run with elevated permissions.
        (tmp_path / "logs.jsonl").mkdir()
        reader = stream_usage.build_reader(tmp_path)

        assert stream_usage.read_report(reader) is None
        assert getattr(stream_usage, entry)(["--dir", str(tmp_path), *json_flag]) == 0
        captured = capsys.readouterr()
        statement = _unopenable_statement(tmp_path, "Is a directory")
        if json_flag:
            assert json.loads(base_output(captured.out, tmp_path)) == _with_coverage(
                _unopenable_document(tmp_path, "Is a directory"),
                _coverage_of_unread_logs_with_absent_metrics("unopenable", "Is a directory"),
            )
        else:
            assert base_output(captured.out, tmp_path) == (
                statement
                + "\n"
                + _coverage_line_of_unread_logs_with_absent_metrics("Is a directory")
                + "\n"
            )
        assert "no logs.jsonl there" not in base_output(captured.out, tmp_path)
        assert captured.err == ""

    def test_missing_logs_is_none_and_missing_metrics_is_a_state_apart_from_empty(self, tmp_path):
        reader = stream_usage.build_reader(tmp_path)
        assert stream_usage.read_report(reader) is None

        _write_stream(tmp_path, [_logs_line([{"event.name": "subagent_completed"}])])
        without_metrics = stream_usage.read_report(reader)
        # CP-360: absent is a state of its own, with no session to check here, not `None`.
        assert without_metrics.metrics_state is stream_usage.ReadState.NOTHING_RECEIVED
        assert without_metrics.metrics_check == ()
        assert without_metrics.rows == ()

        _write_stream(tmp_path, None, [""])
        with_empty_metrics = stream_usage.read_report(reader)
        assert with_empty_metrics.metrics_check == ()
        assert with_empty_metrics.metrics_state is stream_usage.ReadState.READ

    def test_the_report_carries_rows_checks_and_the_comparison_it_was_asked_for(self, tmp_path):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s1", "kensai.arm": "A",
                         "cost_usd": 0.2},
                        {"event.name": "api_request", "session.id": "s2", "kensai.arm": "B",
                         "cost_usd": 0.4},
                    ]
                )
            ],
            [_metrics_line(_cost_metric([_cost_datapoint("s1", 0.2)]))],
        )
        report = stream_usage.read_report(
            stream_usage.build_reader(tmp_path),
            prefix="kensai",
            where=(("session.id", "s1"),),
            comparison=("kensai.arm", "A", "B"),
        )
        assert [row.session_id for row in report.rows] == ["s1"]
        assert [check.session_id for check in report.metrics_check] == ["s1"]
        assert report.compare.a.run_count == 1
        assert report.compare.b is None  # the filter ran before the comparison

    def test_without_a_comparison_the_report_has_none(self, tmp_path):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        assert stream_usage.read_report(stream_usage.build_reader(tmp_path)).compare is None


class TestMissingLogs:
    @pytest.mark.parametrize("entry", ["main", "check_main"])
    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_missing_logs_message_and_empty_logs_differ(self, entry, json_flag, tmp_path, capsys):
        """CP-325, CP-326: a directory with no `logs.jsonl` says nothing was received, in the text
        or the JSON; a present empty `logs.jsonl` is a read and says no such thing."""
        run = getattr(stream_usage, entry)
        missing = tmp_path / "nothing"
        assert run(["--dir", str(missing), *json_flag]) == 0
        printed = base_output(capsys.readouterr().out, missing)
        if json_flag:
            assert json.loads(printed) == _nothing_received_document(missing)
        else:
            assert printed.splitlines() == _nothing_received_lines(missing)

        empty = tmp_path / "empty"
        empty.mkdir()
        (empty / "logs.jsonl").write_text("")
        assert run(["--dir", str(empty), *json_flag]) == 0
        read = base_output(capsys.readouterr().out, empty)
        assert "No stream at" not in read and "holds no requests" not in read

    def test_the_path_named_is_the_directory_with_its_leading_tilde_expanded(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setenv("HOME", str(tmp_path))
        stream_usage.main(["--dir", "~/elsewhere"])
        printed = base_output(capsys.readouterr().out, "~/elsewhere").splitlines()
        assert printed[0] == f"No stream at {tmp_path / 'elsewhere'} — no logs.jsonl there."
        assert f"writing to {tmp_path / 'elsewhere'}:" in printed[-1]

    def test_the_default_directory_is_the_one_named_when_no_directory_is_given(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setenv("HOME", str(tmp_path))
        stream_usage.check_main([])
        assert base_output(capsys.readouterr().out, None).splitlines() == _nothing_received_lines(
            tmp_path / ".ka-telemetry"
        )
