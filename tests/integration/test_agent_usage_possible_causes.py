"""Verify agent usage possible causes."""

from __future__ import annotations

from test_agent_usage import (
    NOTHING_READ_LINE,
    Path,
    _MISMATCH_CAUSES,
    _MISMATCH_REASON,
    _NO_METRIC_CAUSES,
    _NO_METRIC_REASON,
    _agents_out,
    _completed,
    _completed_section,
    _completed_sessions,
    _cost_datapoint,
    _cost_metric,
    _g_stream,
    _logs_line,
    _metrics_line,
    _totals_block,
    _write_stream,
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
from integration import test_agent_usage_metrics as _metrics_checks


class TestCompletedAgentsFollowWhere:
    @pytest.mark.parametrize("where", ["team.note=plain", "session.id=s-plain"])
    def test_where_narrows_completed_agents_to_the_shown_sessions(self, tmp_path, capsys, where):
        _g_stream(tmp_path, metrics=True)

        arguments = ["--where", where, "--prefix", "team"]
        text = _agents_out(tmp_path, capsys, *arguments)
        payload = json.loads(_agents_out(tmp_path, capsys, *arguments, "--json"))

        assert _completed_sessions(text) == ["s-plain"]
        assert [r["session_id"] for r in payload["subagent_rows"]] == ["s-plain"]
        assert [c["session_id"] for c in payload["metrics_check"]] == ["s-plain"]
        assert "session=s-plain agent_type=Explore" in text
        assert "s-encoded" not in text

    def test_where_on_a_label_reaches_the_completed_section_by_shown_value(self, tmp_path, capsys):
        _g_stream(tmp_path)

        text = _agents_out(tmp_path, capsys, "--prefix", "team", "--where", "team.note=two words")

        assert _completed_sessions(text) == ["s-encoded"]

    def test_the_selected_sessions_agree_with_the_totals_check(self, tmp_path):
        _g_stream(tmp_path, metrics=True)

        report = stream_usage.read_report(
            stream_usage.build_reader(tmp_path), where=(("session.id", "s-plain"),)
        )

        assert [r.session_id for r in report.subagent_rows] == ["s-plain"]
        assert [c.session_id for c in report.metrics_check] == ["s-plain"]

    def test_a_filter_narrower_than_a_session_keeps_the_whole_session(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s1", "query_source": "a",
                         "cost_usd": 0.25},
                        {"event.name": "api_request", "session.id": "s1", "query_source": "b",
                         "cost_usd": 0.75},
                        _completed("s1", "general-purpose"),
                        _completed("s1", "Explore"),
                        _completed("s2", "Plan"),
                    ]
                )
            ],
            [_metrics_line(_cost_metric([_cost_datapoint("s1", 1.0)]))],
        )

        text = _agents_out(tmp_path, capsys, "--where", "query_source=a")

        assert [line.split()[1] for line in _completed_section(text) if "session=" in line] == [
            "agent_type=Explore",
            "agent_type=general-purpose",
        ]
        assert _completed_sessions(text) == ["s1", "s1"]
        assert "session=s1  log_cost_usd=1.000000  metric_cost_usd=1.000000" in text

    def test_a_missing_session_identity_is_kept_or_dropped_by_the_same_membership_test(
        self, tmp_path
    ):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "query_source": "a", "cost_usd": 0.25},
                        {"event.name": "api_request", "session.id": "s1", "query_source": "b",
                         "cost_usd": 0.25},
                        _completed(None, "general-purpose"),
                        _completed("s1", "Explore"),
                    ]
                )
            ],
        )
        reader = stream_usage.build_reader(tmp_path)

        no_identity = stream_usage.read_report(reader, where=(("query_source", "a"),))
        with_identity = stream_usage.read_report(reader, where=(("query_source", "b"),))

        assert [r.session_id for r in no_identity.subagent_rows] == [None]
        assert [r.session_id for r in with_identity.subagent_rows] == ["s1"]

    def test_no_filter_keeps_every_completed_session(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s-encoded", "cost_usd": 0.25},
                        _completed("s-encoded", "general-purpose"),
                        _completed("s-plain", "Explore"),
                        _completed("s-only-completed", "Plan"),
                    ]
                )
            ],
        )

        text = _agents_out(tmp_path, capsys)
        payload = json.loads(_agents_out(tmp_path, capsys, "--json"))

        assert _completed_sessions(text) == ["s-encoded", "s-only-completed", "s-plain"]
        assert len(payload["subagent_rows"]) == 3

    def test_no_match_filter_says_nothing_was_selected_rather_than_nothing_read(
        self, tmp_path, capsys
    ):
        _g_stream(tmp_path)
        unfiltered_json = json.loads(_agents_out(tmp_path, capsys, "--json"))

        filtered = ("--where", "session.id=nothing")
        text = _agents_out(tmp_path, capsys, *filtered)
        payload = json.loads(_agents_out(tmp_path, capsys, *filtered, "--json"))

        assert text.startswith("0 agent row(s)")
        section = _completed_section(text)
        assert NOTHING_READ_LINE not in text
        assert len(section) == 1 and section[0].strip()
        assert stream_usage.SUBAGENT_COVERAGE_NOTE in text
        assert payload["subagent_rows"] == []
        assert set(payload) == set(unfiltered_json)

    def test_a_session_with_no_completed_row_is_filtered_empty_when_others_have_them(
        self, tmp_path, capsys
    ):
        _g_stream(tmp_path)

        text = _agents_out(tmp_path, capsys, "--prefix", "team", "--where", "session.id=s-punct")

        assert text.startswith("1 agent row(s)")
        section = _completed_section(text)
        assert NOTHING_READ_LINE not in text
        assert len(section) == 1 and section[0].strip() and "session=" not in section[0]

    @pytest.mark.parametrize("where", [[], ["--where", "session.id=s1"], ["--where", "speed=zz"]])
    def test_stream_without_completed_records_keeps_the_original_absence_line(
        self, tmp_path, capsys, where
    ):
        _write_stream(
            tmp_path, [_logs_line([{"event.name": "api_request", "session.id": "s1"}])]
        )

        text = _agents_out(tmp_path, capsys, *where)

        assert _completed_section(text) == [NOTHING_READ_LINE]

    def test_the_filtered_out_flag_is_true_exactly_when_filtering_emptied_a_non_empty_section(
        self, tmp_path
    ):
        _g_stream(tmp_path)
        reader = stream_usage.build_reader(tmp_path)

        emptied = stream_usage.read_report(reader, where=(("session.id", "nothing"),))
        narrowed = stream_usage.read_report(reader, where=(("session.id", "s-plain"),))
        unfiltered = stream_usage.read_report(reader)

        assert emptied.subagents_filtered_out is True
        assert narrowed.subagents_filtered_out is False
        assert unfiltered.subagents_filtered_out is False
        assert stream_usage.subagent_rows(
            stream_usage.read_log_lines(
                (tmp_path / "logs.jsonl").read_text().splitlines()
            ).records
        ), "subagent_rows stays the whole-stream aggregator"

    def test_stream_report_and_render_defaults_keep_old_calls_working(self):
        report = stream_usage.StreamReport((), (), None, 0, None)
        explicit = stream_usage.StreamReport((), (), None, 0, None, 0, False)
        sub_row = stream_usage.SubagentRow("s", "Explore", 1, 0, 0)
        selected = stream_usage.StreamReport((), (sub_row,), None, 0, None, 0, False)

        assert report.subagents_filtered_out is False
        assert explicit.subagents_filtered_out is False
        assert selected.subagents_filtered_out is False
        old_call = stream_usage.render((), (), None, 0, None)
        assert NOTHING_READ_LINE in old_call
        assert stream_usage.render((), (), None, 0, None, subagents_filtered_out=False) == old_call

    def test_render_with_the_flag_replaces_the_absence_line_and_keeps_the_note(self):
        text = stream_usage.render((), (), None, 0, None, subagents_filtered_out=True)

        assert NOTHING_READ_LINE not in text
        section = _completed_section(text)
        assert len(section) == 1 and section[0].strip()
        assert stream_usage.SUBAGENT_COVERAGE_NOTE in text


class TestPossibleCauses:
    """CP-338 to CP-344: a session the check cannot settle carries the causes it cannot tell
    apart — on the typed result, in the text line and in the JSON entry, one list for all."""

    def _row(self, session_id: str, cost_usd: float) -> stream_usage.AgentRow:
        return _metrics_checks.TestMetricsCheck._row(self, session_id, cost_usd)

    def _points(self, session_id: str, value: float):
        return stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_cost_datapoint(session_id, value)]))]
        )

    def _logs(self, directory: Path, sessions: dict[str, float]) -> None:
        _write_stream(
            directory,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": session, "cost_usd": cost}
                        for session, cost in sessions.items()
                    ]
                )
            ],
        )

    def _three_states(self, directory: Path) -> None:
        self._logs(directory, {"s-none": 0.5, "s-off": 1.0, "s-ok": 1.0})
        (directory / "metrics.jsonl").write_text(
            _metrics_line(
                _cost_metric([_cost_datapoint("s-off", 2.0), _cost_datapoint("s-ok", 1.0)])
            )
            + "\n"
        )

    def test_no_metric_session_line_names_three_causes_in_order_in_check_and_agents(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path)])
        check = capsys.readouterr().out.splitlines()
        stream_usage.main(["--dir", str(tmp_path)])
        agents = _totals_block(capsys.readouterr().out).splitlines()
        line = f"  session=s-none  log_cost_usd=0.500000  no metric export — {_NO_METRIC_REASON}"
        assert check.count(line) == 1 and agents.count(line) == 1
        assert "MISMATCH" not in line
        assert [row for row in check if row.startswith("  session=s-none")] == [line]
        assert "or may still be running" not in "\n".join(check + agents)

    def test_no_metric_entry_carries_three_causes_with_null_figures_in_both_json_forms(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        from_check = json.loads(capsys.readouterr().out)["metrics_check"]
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        from_agents = json.loads(capsys.readouterr().out)["metrics_check"]
        for entries in (from_check, from_agents):
            (entry,) = [e for e in entries if e["session_id"] == "s-none"]
            assert entry["possible_causes"] == _NO_METRIC_CAUSES
            assert entry["metric_cost_usd"] is None and entry["within_tolerance"] is None

    def test_outside_one_percent_line_names_three_causes_in_order_after_mismatch(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path)])
        check = capsys.readouterr().out.splitlines()
        stream_usage.main(["--dir", str(tmp_path)])
        agents = _totals_block(capsys.readouterr().out).splitlines()
        line = (
            "  session=s-off  log_cost_usd=1.000000  metric_cost_usd=2.000000  MISMATCH >1% — "
            f"{_MISMATCH_REASON}"
        )
        assert check.count(line) == 1 and agents.count(line) == 1

    def test_outside_one_percent_entry_carries_three_causes_in_both_json_forms(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        from_check = json.loads(capsys.readouterr().out)["metrics_check"]
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        from_agents = json.loads(capsys.readouterr().out)["metrics_check"]
        for entries in (from_check, from_agents):
            (entry,) = [e for e in entries if e["session_id"] == "s-off"]
            assert entry["possible_causes"] == _MISMATCH_CAUSES
            assert entry["within_tolerance"] is False

    def test_within_one_percent_line_is_byte_identical_and_entry_has_empty_list(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path)])
        assert "  session=s-ok  log_cost_usd=1.000000  metric_cost_usd=1.000000\n" in (
            capsys.readouterr().out
        )
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        (entry,) = [
            e for e in json.loads(capsys.readouterr().out)["metrics_check"]
            if e["session_id"] == "s-ok"
        ]
        assert entry["possible_causes"] == []

    def test_possible_causes_never_absent_and_never_null(self, tmp_path, capsys):
        self._three_states(tmp_path)
        for command, argv in (
            (stream_usage.check_main, ["--dir", str(tmp_path), "--json"]),
            (stream_usage.main, ["--dir", str(tmp_path), "--json"]),
        ):
            command(argv)
            for entry in json.loads(capsys.readouterr().out)["metrics_check"]:
                assert isinstance(entry["possible_causes"], list)

    def test_every_json_cause_string_appears_word_for_word_in_the_sessions_text_line(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path)])
        lines = {
            line.split()[0]: line
            for line in capsys.readouterr().out.splitlines()
            if line.startswith("  session=")
        }
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        for entry in json.loads(capsys.readouterr().out)["metrics_check"]:
            line = lines[f"session={entry['session_id']}"]
            for cause in entry["possible_causes"]:
                assert cause in line

    def test_json_without_possible_causes_keeps_the_other_members_in_name_value_and_order(
        self, tmp_path, capsys
    ):
        self._three_states(tmp_path)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        document = json.loads(base_output(capsys.readouterr().out, tmp_path))
        assert list(document) == [
            "unreadable_metric_lines", "metrics_file", "skipped_lines", "metrics_check",
            "cost_estimate_note",
        ]
        assert [list(entry) for entry in document["metrics_check"]] == [
            ["session_id", "log_cost_usd", "metric_cost_usd", "within_tolerance", "possible_causes"]
        ] * 3
        stripped = [
            {k: v for k, v in entry.items() if k != "possible_causes"}
            for entry in document["metrics_check"]
        ]
        assert stripped == [
            {"session_id": "s-none", "log_cost_usd": 0.5, "metric_cost_usd": None,
             "within_tolerance": None},
            {"session_id": "s-off", "log_cost_usd": 1.0, "metric_cost_usd": 2.0,
             "within_tolerance": False},
            {"session_id": "s-ok", "log_cost_usd": 1.0, "metric_cost_usd": 1.0,
             "within_tolerance": True},
        ]

    def test_direct_four_argument_check_carries_possible_causes_in_all_three_states(self):
        none = stream_usage.SessionMetricsCheck("s", 0.5, None, None)
        off = stream_usage.SessionMetricsCheck("s", 1.0, 2.0, False)
        ok = stream_usage.SessionMetricsCheck(
            session_id="s", log_cost_usd=1.0, metric_cost_usd=1.0, within_tolerance=True
        )
        assert none.possible_causes == tuple(_NO_METRIC_CAUSES)
        assert off.possible_causes == tuple(_MISMATCH_CAUSES)
        assert ok.possible_causes == ()
        assert list(dataclasses.asdict(none)) == [
            "session_id", "log_cost_usd", "metric_cost_usd", "within_tolerance", "possible_causes",
        ]
        assert dataclasses.asdict(ok)["possible_causes"] == ()

    def test_possible_causes_follow_within_tolerance_for_a_custom_tolerance(self):
        rows = (self._row("s", 100.0),)
        points = self._points("s", 103.0)
        (loose,) = stream_usage.metrics_check(rows, points, tolerance=0.05)
        (tight,) = stream_usage.metrics_check(rows, points)
        assert loose.within_tolerance is True and loose.possible_causes == ()
        assert tight.within_tolerance is False and tight.possible_causes == tuple(_MISMATCH_CAUSES)

    def test_a_request_total_of_zero_against_a_nonzero_metric_is_outside_one_percent_with_causes(
        self,
    ):
        (check,) = stream_usage.metrics_check((self._row("s", 0.0),), self._points("s", 0.5))
        assert check.within_tolerance is False
        assert check.possible_causes == tuple(_MISMATCH_CAUSES)
        line = stream_usage.render_checks((check,)).splitlines()[1]
        assert line == (
            f"  session=s  log_cost_usd=0.000000  metric_cost_usd=0.500000  MISMATCH >1% — "
            f"{_MISMATCH_REASON}"
        )

    @pytest.mark.parametrize(
        "metrics",
        [
            _metrics_line(_cost_metric([_cost_datapoint("other", 0.5)])),
            _metrics_line(
                {
                    "resourceMetrics": [
                        {
                            "scopeMetrics": [
                                {
                                    "metrics": [
                                        {
                                            "name": "claude_code.token.usage",
                                            "sum": {"dataPoints": [_cost_datapoint("s1", 9)]},
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ),
            "",
            "not json",
        ],
        ids=["only-another-session", "only-another-metric", "empty", "malformed"],
    )
    def test_a_session_absent_from_a_metrics_file_gets_the_no_metric_causes(
        self, tmp_path, capsys, metrics
    ):
        self._logs(tmp_path, {"s1": 0.5})
        (tmp_path / "metrics.jsonl").write_text(metrics + "\n")
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        (entry,) = json.loads(capsys.readouterr().out)["metrics_check"]
        assert entry["possible_causes"] == _NO_METRIC_CAUSES

    def test_a_present_zero_valued_metric_is_a_metric_not_an_absence(self, tmp_path, capsys):
        self._logs(tmp_path, {"s1": 0.0, "s2": 1.0})
        (tmp_path / "metrics.jsonl").write_text(
            _metrics_line(_cost_metric([_cost_datapoint("s1", 0.0), _cost_datapoint("s2", 0.0)]))
            + "\n"
        )
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        zero_zero, zero_metric = json.loads(capsys.readouterr().out)["metrics_check"]
        assert zero_zero["possible_causes"] == []
        assert zero_metric["possible_causes"] == _MISMATCH_CAUSES


class TestPossibleCausesHardening:
    """CP-338 to CP-342 at their edges: the bound of the tolerance, zero totals, and the totals
    check's order, summation and exclusions — now with the causes asserted beside them."""

    def _row(self, session_id: str, cost_usd: float) -> stream_usage.AgentRow:
        return _metrics_checks.TestMetricsCheck._row(self, session_id, cost_usd)

    def _points(self, session_id: str, value: float):
        return stream_usage.read_metric_lines(
            [_metrics_line(_cost_metric([_cost_datapoint(session_id, value)]))]
        )

    @pytest.mark.parametrize(
        "log, metric, causes",
        [
            (100.0, 101.0, ()),  # exactly 1% above
            (100.0, 99.0, ()),  # exactly 1% below
            (100.0, 100.99, ()),  # just inside, above
            (100.0, 99.01, ()),  # just inside, below
            (100.0, 101.01, tuple(_MISMATCH_CAUSES)),  # just above the bound
            (100.0, 98.99, tuple(_MISMATCH_CAUSES)),  # just beyond the bound, below
        ],
    )
    def test_causes_at_exactly_one_percent_just_inside_and_just_above_the_bound(
        self, log, metric, causes
    ):
        (check,) = stream_usage.metrics_check((self._row("s", log),), self._points("s", metric))
        assert check.possible_causes == causes

    def test_both_totals_zero_is_within_one_percent_with_no_causes(self):
        (check,) = stream_usage.metrics_check((self._row("s", 0.0),), self._points("s", 0.0))
        assert check.within_tolerance is True and check.possible_causes == ()
        assert "—" not in stream_usage.render_checks((check,)).splitlines()[1]

    def test_totals_check_keeps_session_id_order_all_export_summation_and_metric_only_exclusion(
        self,
    ):
        rows = (
            self._row("s-b", 0.25),
            self._row("s-a", 1.0),
            self._row("s-b", 0.75),
            self._row("s-c", 1.0),
        )
        points = stream_usage.read_metric_lines(
            [
                _metrics_line(
                    _cost_metric([_cost_datapoint("s-b", 0.5), _cost_datapoint("s-a", 3)])
                ),
                _metrics_line(
                    _cost_metric([_cost_datapoint("s-b", 0.5), _cost_datapoint("ghost", 9)])
                ),
            ]
        )
        checks = stream_usage.metrics_check(rows, points)
        assert [c.session_id for c in checks] == ["s-a", "s-b", "s-c"]
        assert checks[1].metric_cost_usd == pytest.approx(1.0) and checks[1].possible_causes == ()
        assert checks[0].possible_causes == tuple(_MISMATCH_CAUSES)
        assert checks[2].possible_causes == tuple(_NO_METRIC_CAUSES)
