"""Verify agent usage unavailable logs."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    _ENTRIES,
    _NOTHING_VARIANTS,
    _VALID_AGENTS_OPTIONS,
    _coverage_line_of_two_unreadable_files,
    _coverage_line_of_unread_logs_with_absent_metrics,
    _coverage_of_two_unreadable_files,
    _coverage_of_unread_logs_with_absent_metrics,
    _needs_a_non_root_user,
    _nothing_received_directories,
    _nothing_received_document,
    _nothing_received_lines,
    _undetermined_logs_document,
    _undetermined_logs_statement,
    _unopenable_document,
    _unopenable_statement,
    _with_coverage,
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
    re,
    sealed_paths,
    stream_usage,
)


class TestNothingReceivedAndUnopenable:
    """CP-325 to CP-329: what `agents` and `check` print when `logs.jsonl` is not there, or is
    there and cannot be read — the same words in text and JSON, the same document from both."""

    @_ENTRIES
    @_NOTHING_VARIANTS
    def test_check_text_nothing_received_prints_the_four_lines(
        self, entry, variant, tmp_path, capsys
    ):
        """CP-325: both commands print the four lines, nothing else, and exit 0."""
        directory = _nothing_received_directories(tmp_path)[variant]

        assert getattr(stream_usage, entry)(["--dir", str(directory)]) == 0

        captured = capsys.readouterr()
        assert base_output(
            captured.out, directory
        ) == "\n".join(_nothing_received_lines(directory)) + "\n"
        assert captured.err == ""
        for absent in ("Totals check", "No metrics.jsonl found", "estimate", "agent row(s)"):
            assert absent not in base_output(captured.out, directory)

    @pytest.mark.parametrize("options", _VALID_AGENTS_OPTIONS)
    def test_agents_text_nothing_received_keeps_the_four_lines_with_every_option(
        self, options, tmp_path, capsys
    ):
        """CP-325: `agents` prints the same four lines with any valid option combination."""
        assert stream_usage.main(["--dir", str(tmp_path), *options]) == 0
        captured = capsys.readouterr()
        assert base_output(
            captured.out, tmp_path
        ) == "\n".join(_nothing_received_lines(tmp_path)) + "\n"
        assert captured.err == ""

    @pytest.mark.parametrize("entry", ["main", "check_main"])
    def test_default_directory_and_tilde_are_expanded_in_the_nothing_received_lines(
        self, entry, tmp_path, monkeypatch, capsys
    ):
        """CP-325: the lines name the expanded default directory and a leading `~`."""
        monkeypatch.setenv("HOME", str(tmp_path))
        run = getattr(stream_usage, entry)

        assert run([]) == 0
        assert base_output(capsys.readouterr().out, None).splitlines() == _nothing_received_lines(
            tmp_path / ".ka-telemetry"
        )
        assert run(["--dir", "~/elsewhere"]) == 0
        assert base_output(
            capsys.readouterr().out, "~/elsewhere"
        ).splitlines() == _nothing_received_lines(
            tmp_path / "elsewhere"
        )

    @_ENTRIES
    @_NOTHING_VARIANTS
    def test_json_nothing_received_is_one_object_with_the_exact_schema(
        self, entry, variant, tmp_path, capsys
    ):
        """CP-326: one two-space JSON object, members in the design's order, no report member."""
        directory = _nothing_received_directories(tmp_path)[variant]

        assert getattr(stream_usage, entry)(["--dir", str(directory), "--json"]) == 0

        captured = capsys.readouterr()
        document = json.loads(base_output(captured.out, directory))
        assert list(document) == ["state", "directory", "message", "checks"]
        assert document == _nothing_received_document(directory)
        assert len(document["checks"]) == 2
        assert base_output(
            captured.out, directory
        ) == json.dumps(document, indent=2, ensure_ascii=True) + "\n"
        assert captured.err == ""
        text_lines = _nothing_received_lines(directory)
        assert [document["message"], *document["checks"]] == text_lines[1:]
        for excluded in (
            "rows", "total_cost_usd", "skipped_lines", "subagent_rows", "subagent_coverage_note",
            "metrics_check", "compare", "cost_estimate_note", "unreadable_metric_lines", "reason",
        ):
            assert excluded not in document

    @pytest.mark.parametrize("options", _VALID_AGENTS_OPTIONS)
    def test_json_nothing_received_is_identical_for_agents_and_check(
        self, options, tmp_path, capsys
    ):
        """CP-326: the same bytes from both commands for the same directory."""
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        from_check = base_output(capsys.readouterr().out, tmp_path)
        assert stream_usage.main(["--dir", str(tmp_path), "--json", *options]) == 0
        from_agents = base_output(capsys.readouterr().out, tmp_path)

        assert from_agents == from_check
        assert json.loads(from_agents) == _nothing_received_document(tmp_path)

    @_ENTRIES
    def test_json_specials_in_directory_survive_serialization(self, entry, tmp_path, capsys):
        """CP-326, CP-328: a quote, a backslash and a non-ASCII character in the directory name."""
        awkward = tmp_path / 'qu"ote\\back\u00e9'
        run = getattr(stream_usage, entry)

        assert run(["--dir", str(awkward), "--json"]) == 0
        document = json.loads(base_output(capsys.readouterr().out, awkward))
        assert document == _nothing_received_document(awkward)
        assert document["directory"] == str(awkward)

        (awkward / "logs.jsonl").mkdir(parents=True)
        assert run(["--dir", str(awkward), "--json"]) == 0
        assert json.loads(base_output(capsys.readouterr().out, awkward)) == _with_coverage(
            _unopenable_document(awkward, "Is a directory"),
            _coverage_of_unread_logs_with_absent_metrics("unopenable", "Is a directory"),
        )

    @_needs_a_non_root_user
    @pytest.mark.parametrize("options", _VALID_AGENTS_OPTIONS)
    def test_unopenable_mode_000_text_for_agents_and_check(
        self, options, mode_000_logs, capsys
    ):
        """CP-327: the statement names the directory, says logs.jsonl is there and could not be
        read, and gives `Permission denied`; both commands print the same bytes."""
        assert stream_usage.check_main(["--dir", str(mode_000_logs)]) == 0
        from_check = capsys.readouterr()
        assert stream_usage.main(["--dir", str(mode_000_logs), *options]) == 0
        from_agents = capsys.readouterr()

        statement = _unopenable_statement(mode_000_logs, "Permission denied")
        coverage_line = _coverage_line_of_unread_logs_with_absent_metrics("Permission denied")
        assert base_output(
            from_check.out, mode_000_logs
        ) == base_output(from_agents.out, mode_000_logs) == statement + "\n" + coverage_line + "\n"
        assert from_check.err == from_agents.err == ""
        for absent in ("no logs.jsonl there", "Traceback", "holds no requests", "Check that"):
            assert absent not in base_output(from_check.out, mode_000_logs)
        assert "agent row(s)" not in base_output(
            from_agents.out, mode_000_logs
        ) and "Total cost_usd" not in base_output(from_agents.out, mode_000_logs)

    @_ENTRIES
    def test_unopenable_directory_named_logs_jsonl_text(self, entry, directory_named_logs, capsys):
        """CP-327: a directory named `logs.jsonl` — runs as any user, root included."""
        assert getattr(stream_usage, entry)(["--dir", str(directory_named_logs)]) == 0
        captured = capsys.readouterr()
        assert base_output(captured.out, directory_named_logs) == (
            _unopenable_statement(directory_named_logs, "Is a directory")
            + "\n"
            + _coverage_line_of_unread_logs_with_absent_metrics("Is a directory")
            + "\n"
        )
        assert captured.err == ""

    @_needs_a_non_root_user
    @pytest.mark.parametrize("options", _VALID_AGENTS_OPTIONS)
    def test_unopenable_json_for_agents_and_check(
        self, options, mode_000_logs, directory_named_logs, capsys
    ):
        """CP-328: both causes, both commands: exact schema and order, the reason as its own
        string, no report member, no `checks`, identical bytes."""
        for directory, reason in (
            (mode_000_logs, "Permission denied"),
            (directory_named_logs, "Is a directory"),
        ):
            stream_usage.check_main(["--dir", str(directory), "--json"])
            from_check = capsys.readouterr()
            assert stream_usage.main(["--dir", str(directory), "--json", *options]) == 0
            from_agents = capsys.readouterr()

            assert base_output(from_check.out, directory) == base_output(from_agents.out, directory)
            assert from_check.err == from_agents.err == ""
            document = json.loads(base_output(from_check.out, directory))
            assert list(document) == ["state", "directory", "message", "reason", "coverage"]
            assert document == _with_coverage(
                _unopenable_document(directory, reason),
                _coverage_of_unread_logs_with_absent_metrics("unopenable", reason),
            )
            assert base_output(from_check.out, directory) == json.dumps(document, indent=2) + "\n"
            for absent in ("checks", "rows", "metrics_check", "unreadable_metric_lines"):
                assert absent not in document
            assert "no logs.jsonl there" not in base_output(
                from_check.out, directory
            ) and "Traceback" not in base_output(from_check.out, directory)

    def test_json_preserves_the_original_reason_without_reading_again(self, tmp_path, capsys):
        """CP-328 and design T4: JSON preserves the one read's reason, including JSON specials."""
        reason = 'Device "busy" at \\server: caf\u00e9\ntry later'

        class RefusedFiles:
            def __init__(self):
                self.calls = []

            def read_outcome(self, path):
                self.calls.append(path)
                assert len(self.calls) == 1, "the original read must not be repeated"
                return stream_usage.ReadOutcome(
                    state=stream_usage.ReadState.UNOPENABLE, reason=reason
                )

            def read_lines(self, path):
                pytest.fail(f"a failed logs read must not lead to another read: {path}")

        files = RefusedFiles()
        reader = stream_usage.Reader(files=files, directory=tmp_path)
        result = stream_usage.read_report_result(reader)

        stream_usage._print_unread_state(reader, result, as_json=True)

        captured = capsys.readouterr()
        expected = _unopenable_document(tmp_path, reason)
        assert json.loads(captured.out) == expected
        assert captured.out == json.dumps(expected, indent=2) + "\n"
        assert captured.err == ""
        assert files.calls == [tmp_path / "logs.jsonl"]
        assert result.report is None and result.reason == reason

    @_ENTRIES
    def test_json_states_are_told_apart_by_the_state_member(
        self, entry, directory_named_logs, tmp_path, capsys
    ):
        """CP-329: missing and unopenable carry `state`, with two values; a readable report, an
        existing empty `logs.jsonl` included, carries none."""
        run = getattr(stream_usage, entry)
        missing = tmp_path / "missing"
        empty_logs = tmp_path / "empty-logs"
        empty_logs.mkdir()
        (empty_logs / "logs.jsonl").write_text("")
        readable = tmp_path / "readable"
        readable.mkdir()
        _write_stream(readable, [json.dumps(CAPTURED_LOGS_LINE)])

        states = {}
        for name, directory in (
            ("missing", missing), ("unopenable", directory_named_logs),
            ("empty", empty_logs), ("readable", readable),
        ):
            run(["--dir", str(directory), "--json"])
            states[name] = json.loads(capsys.readouterr().out).get("state")

        assert states == {
            "missing": "nothing_received", "unopenable": "unopenable", "empty": None,
            "readable": None,
        }

    @_ENTRIES
    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_unknown_inspection_case_names_the_statement_and_stays_apart(
        self, entry, json_flag, mode_000_directory, capsys
    ):
        """Where looking at the path fails, neither state is claimed: the CP-354 statement, or the
        CP-355 document, alone — and the state is told apart from the other two failed reads."""
        assert getattr(stream_usage, entry)(["--dir", str(mode_000_directory), *json_flag]) == 0
        captured = capsys.readouterr()
        if json_flag:
            document = json.loads(base_output(captured.out, mode_000_directory))
            assert document == _with_coverage(
                _undetermined_logs_document(mode_000_directory, "Permission denied"),
                _coverage_of_two_unreadable_files("uninspectable", "uninspectable"),
            )
            assert document["state"] not in ("nothing_received", "unopenable")
        else:
            assert base_output(captured.out, mode_000_directory) == (
                _undetermined_logs_statement(mode_000_directory, "Permission denied")
                + "\n"
                + _coverage_line_of_two_unreadable_files()
                + "\n"
            )
        assert captured.err == ""

    @pytest.mark.parametrize("variant", ["missing", "unopenable"])
    def test_validation_precedes_the_read(self, variant, directory_named_logs, tmp_path, capsys):
        """The existing validation still fails first, whatever the directory holds."""
        directory = tmp_path / "missing" if variant == "missing" else directory_named_logs
        with pytest.raises(SystemExit) as bad_prefix:
            stream_usage.main(["--dir", str(directory), "--prefix", ""])
        assert bad_prefix.value.code == 2
        with pytest.raises(SystemExit) as bad_where:
            stream_usage.main(["--dir", str(directory), "--where", "nokv"])
        assert bad_where.value.code == "error: --where expects KEY=VALUE, got 'nokv'"
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize(
        "entry, options",
        [
            ("main", {"--help", "--dir", "--prefix", "--where", "--compare", "--json"}),
            ("check_main", {"--help", "--dir", "--json"}),
        ],
    )
    def test_help_and_options_are_unchanged(self, entry, options, capsys):
        """CP-334: no option gained or lost."""
        with pytest.raises(SystemExit) as helped:
            getattr(stream_usage, entry)(["--help"])
        assert helped.value.code == 0
        import re

        listed = set(
            re.findall(r"^  (?:-\w, )?(-{1,2}[\w-]+)", capsys.readouterr().out, flags=re.MULTILINE)
        )
        assert listed == options


class TestUndeterminedLogs:
    """CP-354, CP-355: what `agents` and `check` print when `logs.jsonl` could not be read and
    looking at its path failed too — one statement, or one JSON document, from one source."""

    @_ENTRIES
    def test_cp354_mode_000_directory_text_names_directory_and_reason(
        self, entry, mode_000_directory, capsys
    ):
        assert getattr(stream_usage, entry)(["--dir", str(mode_000_directory)]) == 0

        captured = capsys.readouterr()
        statement = _undetermined_logs_statement(mode_000_directory, "Permission denied")
        assert base_output(
            captured.out, mode_000_directory
        ) == statement + "\n" + _coverage_line_of_two_unreadable_files() + "\n"
        assert captured.err == ""
        for absent in ("No stream at", "no logs.jsonl there", "Traceback", "agent row(s)"):
            assert absent not in base_output(captured.out, mode_000_directory)

    @_ENTRIES
    def test_cp355_mode_000_directory_json_is_one_document_with_four_members_and_coverage(
        self, entry, mode_000_directory, capsys
    ):
        run = getattr(stream_usage, entry)
        assert run(["--dir", str(mode_000_directory)]) == 0
        text = base_output(capsys.readouterr().out, mode_000_directory)
        assert run(["--dir", str(mode_000_directory), "--json"]) == 0

        captured = capsys.readouterr()
        document = json.loads(base_output(captured.out, mode_000_directory))
        result = stream_usage.read_report_result(stream_usage.build_reader(mode_000_directory))
        assert list(document) == ["state", "directory", "message", "reason", "coverage"]
        assert document["state"] == result.state.value
        assert document["state"] not in ("nothing_received", "unopenable")
        assert document["directory"] == str(mode_000_directory)
        assert document["message"] + "\n" + _coverage_line_of_two_unreadable_files() + "\n" == text
        assert document["coverage"] == _coverage_of_two_unreadable_files(
            "uninspectable", "uninspectable"
        )
        assert document["reason"] == "Permission denied"
        assert base_output(
            captured.out, mode_000_directory
        ) == json.dumps(document, indent=2) + "\n"
        assert captured.err == ""

    @_ENTRIES
    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_cp354_logs_link_into_mode_000_directory_makes_no_claim_about_the_directory(
        self, entry, json_flag, logs_link_into_mode_000_directory, capsys
    ):
        stream = logs_link_into_mode_000_directory
        assert getattr(stream_usage, entry)(["--dir", str(stream), *json_flag]) == 0

        captured = capsys.readouterr()
        statement = _undetermined_logs_statement(stream, "Permission denied")
        if json_flag:
            assert json.loads(base_output(captured.out, stream)) == _with_coverage(
                _undetermined_logs_document(stream, "Permission denied"),
                _coverage_of_unread_logs_with_absent_metrics("uninspectable", "Permission denied"),
            )
        else:
            assert base_output(captured.out, stream) == (
                statement
                + "\n"
                + _coverage_line_of_unread_logs_with_absent_metrics("Permission denied")
                + "\n"
            )
        for claim in (
            "No stream at", "no logs.jsonl there", "There is a logs.jsonl",
            "could not be opened", "directory could not",
        ):
            assert claim not in base_output(captured.out, stream)
        assert captured.err == ""

    @_ENTRIES
    def test_missing_and_unopenable_logs_keep_their_documents(
        self, entry, tmp_path, directory_named_logs, capsys
    ):
        run = getattr(stream_usage, entry)
        missing = tmp_path / "missing"

        assert run(["--dir", str(missing)]) == 0
        assert base_output(
            capsys.readouterr().out, missing
        ) == "\n".join(_nothing_received_lines(missing)) + "\n"
        assert run(["--dir", str(missing), "--json"]) == 0
        assert json.loads(base_output(
            capsys.readouterr().out, missing
        )) == _nothing_received_document(missing)
        assert run(["--dir", str(directory_named_logs)]) == 0
        assert base_output(capsys.readouterr().out, directory_named_logs) == (
            _unopenable_statement(directory_named_logs, "Is a directory")
            + "\n"
            + _coverage_line_of_unread_logs_with_absent_metrics("Is a directory")
            + "\n"
        )
        assert run(["--dir", str(directory_named_logs), "--json"]) == 0
        assert json.loads(base_output(
            capsys.readouterr().out, directory_named_logs
        )) == _with_coverage(
            _unopenable_document(directory_named_logs, "Is a directory"),
            _coverage_of_unread_logs_with_absent_metrics("unopenable", "Is a directory"),
        )

    def test_library_reports_none_and_the_state_and_reason_for_an_undetermined_logs(
        self, mode_000_directory
    ):
        reader = stream_usage.build_reader(mode_000_directory)

        assert stream_usage.read_report(reader) is None
        result = stream_usage.read_report_result(reader)
        assert result.state is stream_usage.ReadState.UNINSPECTABLE
        assert result.reason == "Permission denied"
        assert result.report is None

    @_ENTRIES
    @pytest.mark.parametrize(
        "state",
        [
            stream_usage.ReadState.NOTHING_RECEIVED,
            stream_usage.ReadState.UNOPENABLE,
            stream_usage.ReadState.UNINSPECTABLE,
        ],
    )
    def test_the_unreadable_directory_cases_run_in_the_hand_written_files_fake(
        self, entry, state, tmp_path, capsys
    ):
        """Each failed outcome a fake hands back prints one statement, and the JSON `message` is
        that statement, with a reason holding quotes, a backslash, Unicode and a newline."""
        reason = 'Device "busy" at \\server: caf\u00e9\ntry later'

        class FailingFiles:
            def read_outcome(self, path):
                return stream_usage.ReadOutcome(state=state, reason=reason)

        reader = stream_usage.Reader(files=FailingFiles(), directory=tmp_path)
        result = stream_usage.read_report_result(reader)

        stream_usage._print_unread_state(reader, result, as_json=False)
        text = capsys.readouterr().out
        stream_usage._print_unread_state(reader, result, as_json=True)
        document = json.loads(capsys.readouterr().out)

        assert document["state"] == state.value
        assert document["message"] in text
        if state is stream_usage.ReadState.UNINSPECTABLE:
            assert text == document["message"] + "\n"
            assert document == _undetermined_logs_document(tmp_path, reason)

    def test_mode_000_fixture_restores_the_mode_and_skips_as_root(self, tmp_path):
        directory = tmp_path / "guarded"
        directory.mkdir()
        original = directory.stat().st_mode & 0o777

        with pytest.raises(AssertionError):
            with sealed_paths(1000) as seal:
                seal(directory)
                assert directory.stat().st_mode & 0o777 == 0
                raise AssertionError("the test body failed")
        assert directory.stat().st_mode & 0o777 == original

        with pytest.raises(pytest.skip.Exception):
            with sealed_paths(0):
                pytest.fail("a block run as root must be skipped before it starts")
