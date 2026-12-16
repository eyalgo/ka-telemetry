"""Verify agent usage metric state."""

from __future__ import annotations

from test_agent_usage import (
    Path,
    _CHECK_HEADING,
    _CHECK_LOGS_COUNT,
    _CHECK_METRICS_COUNT,
    _COST_MARKING,
    _ENTRIES,
    _METRICS_STATES,
    _NO_METRIC_CAUSES,
    _NO_METRIC_REASON,
    _OLD_REPORT_MEMBERS,
    _SESSION_WITH_NO_METRIC,
    _SKIPPED_TEXT,
    _STORED_SET,
    _coverage_line_of_unreadable_metrics,
    _json_of,
    _logs_line,
    _metrics_absent_line,
    _metrics_undetermined_statement,
    _metrics_unopenable_statement,
    _session_lines,
    _stored_set_copy,
    _stored_set_with_metrics_as,
    _stored_set_without_metrics,
    _text_of,
    _unread_entry,
    _write_stream,
    base_document,
    base_output,
    dataclasses,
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


class TestMetricsFileUnreadable:
    """CP-351 to CP-353: a `metrics.jsonl` that is there and cannot be read, or that cannot be
    told from absent, is named — one statement in the totals block, one `metrics_file` member."""

    @_ENTRIES
    def test_cp351_metrics_mode_000_check_and_agents_name_the_unreadable_file(
        self, entry, metrics_mode_000, capsys
    ):
        text = base_output(
            _text_of(getattr(stream_usage, entry), metrics_mode_000, capsys), metrics_mode_000
        )

        statement = _metrics_unopenable_statement(metrics_mode_000, "Permission denied")
        assert text.splitlines().count(statement) == 1
        for absent in (
            _SKIPPED_TEXT, "No metrics.jsonl found", "Totals check (",
            "No sessions to check.", "no metric export",
        ):
            assert absent not in text
        if entry == "check_main":
            assert text == (
                _CHECK_LOGS_COUNT.format(count=1) + "\n" + statement + "\n"
                + _coverage_line_of_unreadable_metrics("Permission denied") + "\n"
            )
            assert _COST_MARKING not in text
        else:
            assert "agent row(s)" in text and _COST_MARKING in text

    def test_cp351_metrics_that_is_a_directory_gives_is_a_directory(
        self, metrics_is_a_directory, capsys
    ):
        """This one runs as root as well: a directory cannot be read as a file whoever asks."""
        for run in (stream_usage.check_main, stream_usage.main):
            text = _text_of(run, metrics_is_a_directory, capsys)
            statement = _metrics_unopenable_statement(metrics_is_a_directory, "Is a directory")
            assert statement in text.splitlines()
        assert stream_usage.read_report_result(
            stream_usage.build_reader(metrics_is_a_directory)
        ).report.metrics_state is stream_usage.ReadState.UNOPENABLE

    @_ENTRIES
    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_cp352_metrics_link_into_mode_000_directory_claims_neither_presence_nor_absence(
        self, entry, json_flag, metrics_link_into_mode_000_directory, capsys
    ):
        directory = metrics_link_into_mode_000_directory
        run = getattr(stream_usage, entry)

        text = _text_of(run, directory, capsys, *json_flag)

        statement = _metrics_undetermined_statement(directory, "Permission denied")
        if json_flag:
            member = json.loads(text)["metrics_file"]
            assert member == {
                "state": "uninspectable", "reason": "Permission denied", "message": statement,
            }
        else:
            assert statement in text.splitlines()
        for claim in ("There is a metrics.jsonl", "No metrics.jsonl was found", "no metrics.jsonl"):
            assert claim not in text

    @_ENTRIES
    def test_cp352_undetermined_metrics_totals_block_is_the_one_statement(
        self, entry, metrics_link_into_mode_000_directory, capsys
    ):
        """CP-352 takes CP-351's block: the one statement, with no heading, no session line, no
        `No sessions to check.` line, and in `check` no cost marking, since no session is shown."""
        directory = metrics_link_into_mode_000_directory
        text = base_output(_text_of(getattr(stream_usage, entry), directory, capsys), directory)

        statement = _metrics_undetermined_statement(directory, "Permission denied")
        assert text.splitlines().count(statement) == 1
        for absent in (
            _SKIPPED_TEXT, "No metrics.jsonl found", "Totals check (",
            "No sessions to check.", "no metric export",
        ):
            assert absent not in text
        if entry == "check_main":
            assert text == (
                _CHECK_LOGS_COUNT.format(count=1) + "\n" + statement + "\n"
                + _coverage_line_of_unreadable_metrics("Permission denied") + "\n"
            )
            assert _COST_MARKING not in text
        else:
            assert "agent row(s)" in text and _COST_MARKING in text

    @_ENTRIES
    def test_cp353_json_metrics_file_member_for_the_failed_states(
        self, entry, metrics_is_a_directory, metrics_link_into_mode_000_directory, capsys
    ):
        run = getattr(stream_usage, entry)
        cases = (
            (metrics_is_a_directory, "unopenable", "Is a directory", _metrics_unopenable_statement),
            (
                metrics_link_into_mode_000_directory, "uninspectable", "Permission denied",
                _metrics_undetermined_statement,
            ),
        )
        for directory, state, reason, statement in cases:
            text = base_output(_text_of(run, directory, capsys), directory)
            document = base_document(_json_of(run, directory, capsys), directory)

            member = document["metrics_file"]
            assert list(member) == ["state", "reason", "message"]
            assert member["state"] == state and member["reason"] == reason
            assert member["message"] in text.splitlines()
            assert member["message"] == statement(directory, reason)
            assert "metrics_check" not in document and "cost_estimate_note" not in document or (
                entry == "main" and "metrics_check" not in document
            )
            assert list(document)[:2] == ["unreadable_metric_lines", "metrics_file"]
            assert document["unreadable_metric_lines"] == 0
            report = stream_usage.read_report(stream_usage.build_reader(directory))
            old = json.loads(
                stream_usage.render_json(
                    report.rows, report.subagent_rows, None, report.skipped_lines, report.compare,
                    skipped_metric_lines=0,
                )
                if entry == "main"
                else stream_usage.render_checks_json(
                    None, skipped_metric_lines=0, skipped_lines=report.skipped_lines
                )
            )
            old.pop("metrics_check")
            # Every other member keeps its name and its value; `metrics_file` is new, and the
            # coverage statement follows every other member.
            assert document.pop("coverage") == {
                "files_read": 1,
                "files_not_read": [_unread_entry("metrics.jsonl", state, reason)],
                "unreadable_records": report.skipped_lines,
            }
            assert {k: v for k, v in document.items() if k != "metrics_file"} == old
            if entry == "check_main":
                assert list(document) == [
                    "unreadable_metric_lines", "metrics_file", "skipped_lines",
                ]
            else:
                assert list(document) == [
                    "unreadable_metric_lines", "metrics_file",
                    *(m for m in _OLD_REPORT_MEMBERS if m != "metrics_check"),
                ]

    def test_cp353_the_four_states_have_four_distinct_spellings(
        self, tmp_path, seal, capsys
    ):
        spellings = {}
        for state in _METRICS_STATES:
            directory = _stored_set_with_metrics_as(tmp_path / state, state, seal)
            spellings[state] = _json_of(stream_usage.check_main, directory, capsys)[
                "metrics_file"
            ]["state"]

        assert spellings == {
            "read": stream_usage.ReadState.READ.value,
            "absent": stream_usage.ReadState.NOTHING_RECEIVED.value,
            "unopenable": stream_usage.ReadState.UNOPENABLE.value,
            "uninspectable": stream_usage.ReadState.UNINSPECTABLE.value,
        }
        assert len(set(spellings.values())) == 4

    def test_empty_or_malformed_readable_metrics_stay_read_and_keep_their_counts(self, tmp_path):
        reader_of = stream_usage.build_reader
        empty = _stored_set_copy(tmp_path / "empty")
        (empty / "metrics.jsonl").write_text("")
        malformed = _stored_set_copy(tmp_path / "malformed", extra_metrics=["not json {"])

        empty_report = stream_usage.read_report(reader_of(empty))
        malformed_report = stream_usage.read_report(reader_of(malformed))

        assert empty_report.metrics_state is stream_usage.ReadState.READ
        assert empty_report.skipped_metric_lines == 0 and empty_report.metrics_reason is None
        assert malformed_report.metrics_state is stream_usage.ReadState.READ
        assert malformed_report.skipped_metric_lines == 1 and malformed_report.metrics_check

    def test_the_failed_reads_hold_no_check_and_a_zero_count(
        self, metrics_is_a_directory, metrics_link_into_mode_000_directory
    ):
        for directory, state in (
            (metrics_is_a_directory, stream_usage.ReadState.UNOPENABLE),
            (metrics_link_into_mode_000_directory, stream_usage.ReadState.UNINSPECTABLE),
        ):
            report = stream_usage.read_report(stream_usage.build_reader(directory))

            assert report.metrics_state is state and report.metrics_reason
            assert report.metrics_check is None and report.skipped_metric_lines == 0
            assert report.rows and report.skipped_lines == 1


class TestAbsentMetricsNamesEverySession:
    """CP-358, CP-359: with no `metrics.jsonl`, the report says so, and then still names every
    session it shows, each as the session line without a metric always read."""

    @_ENTRIES
    def test_cp358_absent_metrics_names_the_absence_then_every_session(
        self, entry, tmp_path, capsys
    ):
        directory = _stored_set_without_metrics(tmp_path / "absent")
        text = base_output(_text_of(getattr(stream_usage, entry), directory, capsys), directory)

        lines = text.splitlines()
        absence = _metrics_absent_line(directory)
        assert lines.count(absence) == 1 and "skipped" not in absence
        at = lines.index(absence)
        assert lines[at + 1] == _CHECK_HEADING
        sessions = lines[at + 2 : at + 10]
        assert len(sessions) == 8 and _session_lines(text) == sessions
        assert [line.split()[0] + " " + line.split()[1] for line in sessions] == sorted(
            line.split()[0] + " " + line.split()[1] for line in sessions
        )
        for line in sessions:
            assert line.endswith(f"  no metric export — {_NO_METRIC_REASON}")
            assert "MISMATCH" not in line
        target = [line for line in sessions if _SESSION_WITH_NO_METRIC in line]
        assert len(target) == 1 and "log_cost_usd=0.050333" in target[0]
        assert "MISMATCH >1%" not in text and _SKIPPED_TEXT not in text
        assert "metrics-off" not in text and "disabled" not in text
        if entry == "check_main":
            assert lines[-1] == _COST_MARKING and lines.count(_COST_MARKING) == 1
            assert lines[0] == _CHECK_LOGS_COUNT.format(count=1)

    def test_cp358_absent_metrics_with_where_names_only_the_sessions_shown(
        self, tmp_path, capsys
    ):
        directory = _stored_set_without_metrics(tmp_path / "absent")
        full = _session_lines(_text_of(stream_usage.main, directory, capsys))

        one = _text_of(
            stream_usage.main, directory, capsys, "--where", f"session.id={_SESSION_WITH_NO_METRIC}"
        )
        none = _text_of(stream_usage.main, directory, capsys, "--where", "session.id=nothing")

        assert _session_lines(one) == [line for line in full if _SESSION_WITH_NO_METRIC in line]
        assert _metrics_absent_line(directory) in one.splitlines()
        assert _session_lines(none) == []
        tail = none.splitlines()
        assert tail[tail.index(_metrics_absent_line(directory)) + 1 :][:2] == [
            _CHECK_HEADING, "  No sessions to check.",
        ]

    def test_cp358_a_where_narrower_than_a_session_keeps_the_whole_session_cost(
        self, tmp_path, capsys
    ):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s1", "cost_usd": 0.25,
                         "query_source": "sdk"},
                        {"event.name": "api_request", "session.id": "s1", "cost_usd": 0.5,
                         "query_source": "other"},
                    ]
                )
            ],
        )

        narrowed = _session_lines(
            _text_of(stream_usage.main, tmp_path, capsys, "--where", "query_source=sdk")
        )

        assert len(narrowed) == 1 and "log_cost_usd=0.750000" in narrowed[0]

    @_ENTRIES
    @pytest.mark.parametrize(
        "logs_lines",
        [
            [],
            ["not json"],
            [_logs_line([{"event.name": "subagent_completed", "session.id": "s1"}])],
        ],
        ids=["empty", "malformed-only", "completed-only"],
    )
    def test_cp358_absent_metrics_with_no_session_has_no_marking(
        self, entry, logs_lines, tmp_path, capsys
    ):
        (tmp_path / "logs.jsonl").write_text("".join(f"{line}\n" for line in logs_lines))

        lines = _text_of(getattr(stream_usage, entry), tmp_path, capsys).splitlines()

        at = lines.index(_metrics_absent_line(tmp_path))
        assert lines[at + 1 : at + 3] == [_CHECK_HEADING, "  No sessions to check."]
        assert _COST_MARKING not in lines[at:]

    def test_cp358_a_request_without_session_id_or_with_zero_cost_follows_the_existing_selection(
        self, tmp_path, capsys
    ):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s1", "cost_usd": 0.25},
                        {"event.name": "api_request", "session.id": "s2", "cost_usd": 0.0},
                        {"event.name": "api_request", "cost_usd": 0.5},
                    ]
                )
            ],
        )
        absent = base_output(
            _text_of(stream_usage.check_main, tmp_path, capsys), tmp_path
        ).splitlines()
        (tmp_path / "metrics.jsonl").write_text("")
        read = base_output(
            _text_of(stream_usage.check_main, tmp_path, capsys), tmp_path
        ).splitlines()

        assert absent[0] == _metrics_absent_line(tmp_path)
        assert absent[1:] == read
        assert [line.split()[0] for line in read[1:3]] == ["session=s1", "session=s2"]

    @_ENTRIES
    def test_cp359_absent_metrics_json_lists_one_entry_per_session_line(
        self, entry, tmp_path, capsys
    ):
        run = getattr(stream_usage, entry)
        directory = _stored_set_without_metrics(tmp_path / "absent")
        sessions = [
            line.split()[0].removeprefix("session=")
            for line in _session_lines(base_output(_text_of(run, directory, capsys), directory))
        ]

        document = base_document(_json_of(run, directory, capsys), directory)

        entries = document["metrics_check"]
        assert [e["session_id"] for e in entries] == sessions and len(entries) == 8
        for item in entries:
            assert list(item) == [
                "session_id", "log_cost_usd", "metric_cost_usd", "within_tolerance",
                "possible_causes",
            ]
            assert item["metric_cost_usd"] is None and item["within_tolerance"] is None
            assert item["possible_causes"] == _NO_METRIC_CAUSES
        assert document["metrics_file"] == {"state": "nothing_received"}
        assert document["cost_estimate_note"] == _COST_MARKING
        assert list(document)[-1] == "cost_estimate_note"
        (directory / "logs.jsonl").write_text("")
        assert base_document(_json_of(run, directory, capsys), directory)["metrics_check"] == []

    @_ENTRIES
    def test_cp359_absent_and_empty_metrics_documents_differ_only_by_state(
        self, entry, tmp_path, capsys
    ):
        run = getattr(stream_usage, entry)
        absent = _stored_set_without_metrics(tmp_path / "absent")
        empty = _stored_set_without_metrics(tmp_path / "empty")
        (empty / "metrics.jsonl").write_text("")

        before = base_document(_json_of(run, absent, capsys), absent)
        after = base_document(_json_of(run, empty, capsys), empty)

        assert before["metrics_check"] == after["metrics_check"]
        assert before["metrics_file"] == {"state": "nothing_received"}
        assert after["metrics_file"] == {"state": "read"}
        assert {**before, "metrics_file": None} == {**after, "metrics_file": None}


class TestLibraryCarriesMetricsState:
    """CP-360: the library report holds the metrics state and reason, the commands' words."""

    def test_cp360_library_state_and_reason_equal_the_json_metrics_file_member(
        self, tmp_path, seal, capsys
    ):
        for state in _METRICS_STATES:
            directory = _stored_set_with_metrics_as(tmp_path / state, state, seal)
            report = stream_usage.read_report(stream_usage.build_reader(directory))

            member = _json_of(stream_usage.check_main, directory, capsys)["metrics_file"]

            assert report.metrics_state.value == member["state"]
            assert report.metrics_reason == member.get("reason")

    def test_cp360_library_absent_checks_equal_the_json_entries_through_asdict(
        self, tmp_path, metrics_is_a_directory, capsys
    ):
        absent = _stored_set_without_metrics(tmp_path / "absent")
        report = stream_usage.read_report(stream_usage.build_reader(absent))
        document = _json_of(stream_usage.check_main, absent, capsys)

        as_data = json.loads(json.dumps([dataclasses.asdict(c) for c in report.metrics_check]))
        assert as_data == document["metrics_check"]
        assert stream_usage.read_report(
            stream_usage.build_reader(metrics_is_a_directory)
        ).metrics_check is None

    def test_stream_report_constructs_from_five_positional_arguments(self):
        report = stream_usage.StreamReport((), (), None, 0, None)

        names = [f.name for f in dataclasses.fields(stream_usage.StreamReport)]
        assert names == [
            "rows", "subagent_rows", "metrics_check", "skipped_lines", "compare",
            "skipped_metric_lines", "subagents_filtered_out", "metrics_state", "metrics_reason",
        ]
        assert report.skipped_metric_lines == 0 and report.subagents_filtered_out is False
        assert report.metrics_state is None and report.metrics_reason is None

    def test_metrics_read_once_through_read_outcome(self, tmp_path):
        reason = 'Device "busy" at \\server: café\ntry later'
        line = _logs_line([{"event.name": "api_request", "session.id": "s1", "cost_usd": 0.25}])
        calls: list[Path] = []

        class RecordingFiles:
            def __init__(self, metrics: stream_usage.ReadOutcome) -> None:
                self.metrics = metrics

            def read_outcome(self, path):
                calls.append(path)
                if path.name == "logs.jsonl":
                    return stream_usage.ReadOutcome(
                        state=stream_usage.ReadState.READ, lines=(line,)
                    )
                return self.metrics

        failed = (
            stream_usage.ReadState.NOTHING_RECEIVED,
            stream_usage.ReadState.UNOPENABLE,
            stream_usage.ReadState.UNINSPECTABLE,
        )
        for state in failed:
            calls.clear()
            files = RecordingFiles(stream_usage.ReadOutcome(state=state, reason=reason))

            report = stream_usage.read_report(stream_usage.Reader(files=files, directory=tmp_path))

            assert calls == [tmp_path / "logs.jsonl", tmp_path / "metrics.jsonl"]
            assert report.metrics_state is state
            if state is stream_usage.ReadState.NOTHING_RECEIVED:
                assert report.metrics_reason is None and len(report.metrics_check) == 1
                continue
            assert report.metrics_reason == reason and report.metrics_check is None
            document = json.loads(
                stream_usage.render_checks_json(
                    report.metrics_check, skipped_metric_lines=0, skipped_lines=0,
                    metrics_state=state, metrics_reason=reason, directory=tmp_path,
                )
            )
            text = stream_usage.render_checks(
                report.metrics_check, skipped_metric_lines=0, skipped_lines=0,
                metrics_state=state, metrics_reason=reason, directory=tmp_path,
            )
            assert document["metrics_file"]["reason"] == reason
            assert document["metrics_file"]["message"] + "\n" == text

        calls.clear()

        class FailedLogs:
            def read_outcome(self, path):
                calls.append(path)
                return stream_usage.ReadOutcome(
                    state=stream_usage.ReadState.UNOPENABLE, reason="Permission denied"
                )

        assert stream_usage.read_report(
            stream_usage.Reader(files=FailedLogs(), directory=tmp_path)
        ) is None
        assert calls == [tmp_path / "logs.jsonl"]


class TestMetricsStateInEveryCount:
    """CP-356, CP-357 across the four states, and CP-362: a read `metrics.jsonl` adds only the
    `metrics_file` member to the stored documents."""

    @pytest.mark.parametrize("state", _METRICS_STATES)
    def test_cp356_357_count_crosses_all_four_metrics_states(self, state, tmp_path, seal, capsys):
        directory = _stored_set_with_metrics_as(tmp_path / state, state, seal)

        lines = _text_of(stream_usage.check_main, directory, capsys).splitlines()
        document = _json_of(stream_usage.check_main, directory, capsys)
        agents = _json_of(stream_usage.main, directory, capsys)

        logs_count = _CHECK_LOGS_COUNT.format(count=1)
        assert lines.count(logs_count) == 1
        if state == "read":
            assert lines[:2] == [_CHECK_METRICS_COUNT.format(count=1), logs_count]
        else:
            assert lines[0] == logs_count
        assert document["skipped_lines"] == agents["skipped_lines"] == 1
        assert list(document)[:3] == ["unreadable_metric_lines", "metrics_file", "skipped_lines"]

    def test_cp362_stored_oracle_runs_gain_only_metrics_file_with_state_read(self, capsys):
        stored = json.loads((_STORED_SET / "expected" / "agents.json").read_text())

        agents = base_document(
            _json_of(stream_usage.main, _STORED_SET, capsys, "--prefix", "kensai"), _STORED_SET
        )
        check = base_document(_json_of(stream_usage.check_main, _STORED_SET, capsys), _STORED_SET)

        assert list(agents) == [
            "unreadable_metric_lines", "metrics_file", *stored, "cost_estimate_note",
        ]
        assert agents["metrics_file"] == {"state": "read"}
        assert list(check)[:3] == ["unreadable_metric_lines", "metrics_file", "skipped_lines"]
        assert check["metrics_file"] == {"state": "read"} and check["skipped_lines"] == 1
        del agents["metrics_file"]
        assert agents["unreadable_metric_lines"] == 0

    def test_direct_renderer_calls_without_context_are_unchanged(self):
        assert stream_usage.render_checks(None) == _SKIPPED_TEXT + "\n"
        assert stream_usage.render_checks_json(None) == json.dumps(
            {"metrics_check": None}, indent=2
        )
        assert _SKIPPED_TEXT in stream_usage.render((), (), None, 0, None)
        assert json.loads(stream_usage.render_json((), (), None, 0, None))["metrics_check"] is None
        assert "metrics_file" not in json.loads(stream_usage.render_json((), (), (), 0, None))

    def test_the_renderers_state_the_context_they_are_given(self, tmp_path):
        absent = stream_usage.ReadState.NOTHING_RECEIVED

        text = stream_usage.render_checks((), metrics_state=absent, directory=tmp_path)
        as_json = json.loads(
            stream_usage.render_checks_json((), metrics_state=absent, directory=tmp_path)
        )

        assert text == "\n".join(
            [_metrics_absent_line(tmp_path), _CHECK_HEADING, "  No sessions to check."]
        ) + "\n"
        assert as_json == {"metrics_file": {"state": "nothing_received"}, "metrics_check": []}
