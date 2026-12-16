"""Verify agent usage report shape."""

from __future__ import annotations

from test_agent_usage import (
    AGENTS_NEXT_STEP,
    CAPTURED_LOGS_LINE,
    INVALID_PREFIXES,
    Path,
    _api_request,
    _logs_line,
    _record,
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
    stream_usage,
)


class TestChosenPrefix:
    def test_chosen_prefix_splits_labels_and_no_prefix_merges(self):
        records = (
            _api_request(**{"kensai.arm": "a"}),
            _api_request(**{"kensai.arm": "b"}),
        )
        split = stream_usage.agent_rows(records, prefix="kensai")
        assert sorted(row.labels["kensai.arm"] for row in split) == ["a", "b"]

        merged = stream_usage.agent_rows(records)
        assert len(merged) == 1
        assert merged[0].labels == {}
        assert merged[0].request_count == 2

    def test_a_label_is_read_off_the_record_first_over_the_union_of_both_sides_keys(self):
        record = _record(
            {"event.name": "api_request", "session.id": "s", "team.a": "from-record"},
            resource_attrs={"team.a": "from-resource", "team.b": "only-resource"},
        )
        row = stream_usage.agent_rows((record,), prefix="team")[0]
        assert row.labels == {"team.a": "from-record", "team.b": "only-resource"}

    def test_the_prefix_boundary_is_exact_in_case_and_dot(self):
        record = _api_request(
            **{"x.run_id": "1", "xmore.run_id": "2", "X.run_id": "3", "x": "4", "xrun_id": "5"}
        )
        assert stream_usage.agent_rows((record,), prefix="x")[0].labels == {"x.run_id": "1"}
        assert stream_usage.agent_rows((record,), prefix="X")[0].labels == {"X.run_id": "3"}
        assert stream_usage.agent_rows((record,), prefix="xmore")[0].labels == {
            "xmore.run_id": "2"
        }

    def test_a_row_with_no_label_carries_an_empty_map_when_a_prefix_is_chosen(self):
        row = stream_usage.agent_rows((_api_request(),), prefix="kensai")[0]
        assert row.labels == {}

    def test_an_unrelated_prefix_is_ignored_as_labels_but_still_selects_by_where(self):
        records = (
            _api_request(**{"other.k": "v", "session.id": "s1"}),
            _api_request(**{"other.k": "w", "session.id": "s2"}),
        )
        rows = stream_usage.agent_rows(records, where=(("other.k", "v"),), prefix="kensai")
        assert [(row.session_id, row.labels) for row in rows] == [("s1", {})]

    def test_label_keys_are_written_in_full_in_sorted_order(self):
        record = _api_request(**{"team.z": "1", "team.a": "2"})
        text = stream_usage.render(
            stream_usage.agent_rows((record,), prefix="team"), (), None, 0, None, prefix="team"
        )
        assert "    team: team.a=2, team.z=1\n" in text


class TestReservedRowKeyPrefixes:
    @pytest.mark.parametrize("prefix", INVALID_PREFIXES)
    def test_reserved_row_key_prefixes_empty_and_trailing_dot_rejected(self, prefix, tmp_path):
        reader = stream_usage.build_reader(tmp_path)
        calls = (
            lambda: stream_usage.agent_rows((), prefix=prefix),
            lambda: stream_usage.compare((), "attr", "A", "B", prefix=prefix),
            lambda: stream_usage.read_report(reader, prefix=prefix),
            lambda: stream_usage.render((), (), None, 0, None, prefix=prefix),
            lambda: stream_usage.render_json((), (), None, 0, None, prefix=prefix),
        )
        for call in calls:
            with pytest.raises(ValueError):
                call()

    @pytest.mark.parametrize("prefix", INVALID_PREFIXES)
    def test_the_command_refuses_each_with_exit_2_and_nothing_on_stdout(
        self, prefix, tmp_path, capsys
    ):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        with pytest.raises(SystemExit) as raised:
            stream_usage.main(["--dir", str(tmp_path), "--prefix", prefix])
        captured = capsys.readouterr()
        assert raised.value.code == 2
        assert captured.out == ""
        assert "--prefix" in captured.err
        assert captured.err.endswith(AGENTS_NEXT_STEP + "\n")

    @pytest.mark.parametrize("prefix", ["team", "kensai", "x", "Session_id", "cost"])
    def test_valid_prefixes_are_accepted(self, prefix, tmp_path):
        assert stream_usage.agent_rows((_api_request(),), prefix=prefix)
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        assert stream_usage.main(["--dir", str(tmp_path), "--prefix", prefix]) == 0

    @pytest.mark.parametrize(
        "prefix, message",
        [
            (
                "",
                "--prefix is empty; give the text your label keys start with, without the dot "
                "after it — for labels such as team.run_id, use --prefix team",
            ),
            (
                "team.",
                "--prefix 'team.' ends with a dot; give it without the dot — for labels such "
                "as team.run_id, use --prefix team",
            ),
            (
                "cost_usd",
                "--prefix 'cost_usd' is also the name of a field in each row of the --json "
                "output, so labels under it cannot be shown; use --where to select requests by "
                "those attributes instead",
            ),
        ],
    )
    def test_each_refusal_says_what_to_do_in_the_published_words(
        self, prefix, message, tmp_path, capsys
    ):
        with pytest.raises(SystemExit):
            stream_usage.main(["--dir", str(tmp_path), "--prefix", prefix])
        err = capsys.readouterr().err
        assert err.endswith(f"ka-telemetry agents: error: {message}\n{AGENTS_NEXT_STEP}\n")


class TestCompareRunIdentity:
    def test_compare_run_identity_uses_chosen_prefix(self):
        records = (
            _api_request(**{"team.arm": "A", "team.run_id": "r1", "session.id": "s1"}),
            _api_request(**{"team.arm": "A", "team.run_id": "r1", "session.id": "s2"}),
            _api_request(**{"team.arm": "A", "kensai.run_id": "zz", "session.id": "s3"}),
        )
        chosen = stream_usage.compare(records, "team.arm", "A", "B", prefix="team")
        assert chosen.a.run_count == 2  # r1, then s3 by the session fallback
        assert stream_usage.compare(records, "team.arm", "A", "B").a.run_count == 3

    def test_a_run_id_carried_only_on_the_resource_identifies_the_run(self):
        records = tuple(
            _record(
                {"event.name": "api_request", "session.id": session, "team.arm": "A"},
                resource_attrs={"team.run_id": "R"},
            )
            for session in ("s1", "s2")
        )
        result = stream_usage.compare(records, "team.arm", "A", "B", prefix="team")
        assert result.a.run_count == 1

    def test_the_filter_is_applied_before_the_comparison_and_repeated_filters_all_hold(self):
        records = (
            _api_request(**{"team.arm": "A", "session.id": "s1", "speed": "normal"}, cost_usd=0.1),
            _api_request(**{"team.arm": "A", "session.id": "s2", "speed": "fast"}, cost_usd=0.9),
            _api_request(**{"team.arm": "A", "session.id": "s1", "speed": "fast"}, cost_usd=0.8),
        )
        result = stream_usage.compare(
            records, "team.arm", "A", "B", where=(("speed", "normal"), ("session.id", "s1"))
        )
        assert result.a.run_count == 1
        assert result.a.totals.cost_usd == pytest.approx(0.1)

    def test_a_record_without_the_attribute_is_in_the_none_group_but_never_matches_where_none(
        self,
    ):
        records = (
            _api_request(**{"team.arm": "A", "session.id": "s1"}, cost_usd=0.1),
            _api_request(**{"session.id": "s2"}, cost_usd=0.3),
        )
        result = stream_usage.compare(records, "team.arm", "None", "A")
        assert result.a.run_count == 1
        assert result.a.totals.cost_usd == pytest.approx(0.3)
        assert stream_usage.agent_rows(records, where=(("team.arm", "None"),)) == ()

    def test_either_side_with_no_runs_leaves_the_difference_and_ratio_undefined(self):
        records = (_api_request(**{"team.arm": "A", "session.id": "s1"}, cost_usd=0.1),)
        neither = stream_usage.compare(records, "team.arm", "x", "y")
        assert (neither.a, neither.b, neither.diff, neither.ratio) == (None, None, None, None)
        only_a = stream_usage.compare(records, "team.arm", "A", "y")
        assert (only_a.b, only_a.diff, only_a.ratio) == (None, None, None)
        only_b = stream_usage.compare(records, "team.arm", "x", "A")
        assert (only_b.a, only_b.diff, only_b.ratio) == (None, None, None)

    def test_a_zero_mean_on_the_a_side_leaves_the_ratio_undefined_but_not_the_difference(self):
        records = (
            _api_request(**{"team.arm": "A", "session.id": "s1"}, cost_usd=0.0),
            _api_request(**{"team.arm": "B", "session.id": "s2"}, cost_usd=0.5),
        )
        result = stream_usage.compare(records, "team.arm", "A", "B")
        assert result.diff == pytest.approx(0.5)
        assert result.ratio is None
        text = stream_usage.render((), (), None, 0, result)
        assert "  B / A: ratio undefined (zero mean)\n" in text

    def test_the_same_value_on_both_sides_compares_a_group_with_itself(self):
        records = (_api_request(**{"team.arm": "A", "session.id": "s1"}, cost_usd=0.25),)
        result = stream_usage.compare(records, "team.arm", "A", "A")
        assert result.a == result.b
        assert (result.diff, result.ratio) == (0.0, 1.0)

    def test_counts_print_as_integers_and_every_other_figure_with_two_decimals(self):
        records = (
            _api_request(
                **{"team.arm": "A", "session.id": "s1"},
                input_tokens=1,
                output_tokens=2,
                cost_usd=0.5,
                duration_ms=10,
            ),
            _api_request(
                **{"team.arm": "A", "session.id": "s2"},
                input_tokens=2,
                output_tokens=2,
                cost_usd=0.25,
                duration_ms=11,
            ),
            _api_request(**{"team.arm": "B", "session.id": "s3"}, cost_usd=0.75),
        )
        result = stream_usage.compare(records, "team.arm", "A", "B")
        text = stream_usage.render((), (), None, 0, result)
        assert text[text.index("--compare") :] == (
            "--compare team.arm A B:\n"
            "  A: runs=2  mean_cost_per_run=0.375000  total_cost_usd=0.750000\n"
            "    totals:  input=3 output=4 cache_read=0 cache_creation=0 cost_usd=0.750000 "
            "duration_ms=21\n"
            "    per run: input=1.50 output=2.00 cache_read=0.00 cache_creation=0.00 "
            "cost_usd=0.375000 duration_ms=10.50\n"
            "  B: runs=1  mean_cost_per_run=0.750000  total_cost_usd=0.750000\n"
            "    totals:  input=10 output=20 cache_read=0 cache_creation=0 cost_usd=0.750000 "
            "duration_ms=100\n"
            "    per run: input=10.00 output=20.00 cache_read=0.00 cache_creation=0.00 "
            "cost_usd=0.750000 duration_ms=100.00\n"
            "  B - A = 0.375000\n"
            "  B / A = 2.000000\n"
        )


class TestReportShapes:
    def _records(self) -> list[dict]:
        return [
            {"event.name": "api_request", "session.id": "s-a", "model": "m2", "cost_usd": 0.25},
            {
                "event.name": "api_request",
                "session.id": "s-b",
                "model": "m1",
                "cost_usd": 0.25,
                "team.run_id": "t1",
            },
            {"event.name": "api_request", "session.id": "s-c", "cost_usd": 0.5,
             "input_tokens": 1.5, "duration_ms": 100.5},
            {"event.name": "api_request", "session.id": "s-c", "cost_usd": 0.0,
             "input_tokens": 1, "duration_ms": 20},
        ]

    def _written(self, tmp_path: Path) -> Path:
        return _write_stream(tmp_path, [_logs_line(self._records()), "not json at all"])

    def test_report_text_and_json_shapes_and_ordering(self, tmp_path, capsys):
        self._written(tmp_path)
        stream_usage.main(["--dir", str(tmp_path), "--prefix", "team"])
        text = base_output(capsys.readouterr().out, tmp_path)
        assert text.splitlines()[:9] == [
            "3 agent row(s), 1 unreadable line(s) skipped.",
            "  session=s-c workflow_run_id=None query_source=None agent=None  requests=2  "
            "models=(none)  cost_usd=0.500000",
            "    input=2.5 output=0 cache_read=0 cache_creation=0 duration_ms=120.5",
            "  session=s-a workflow_run_id=None query_source=None agent=None  requests=1  "
            "models=m2  cost_usd=0.250000",
            "    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0",
            "  session=s-b workflow_run_id=None query_source=None agent=None  requests=1  "
            "models=m1  cost_usd=0.250000",
            "    input=0 output=0 cache_read=0 cache_creation=0 duration_ms=0",
            "    team: team.run_id=t1",
            "Total cost_usd: 1.000000",
        ]

        stream_usage.main(["--dir", str(tmp_path), "--prefix", "team", "--json"])
        payload = json.loads(base_output(capsys.readouterr().out, tmp_path))
        assert list(payload) == [
            "unreadable_metric_lines",
            "metrics_file",
            "skipped_lines",
            "total_cost_usd",
            "rows",
            "subagent_coverage_note",
            "subagent_rows",
            "metrics_check",
            "cost_estimate_note",
        ]
        assert payload["unreadable_metric_lines"] == 0, "CP-330: counted, and none is unreadable"
        assert [row["session_id"] for row in payload["rows"]] == ["s-c", "s-a", "s-b"]
        assert list(payload["rows"][2]) == [
            "session_id",
            "workflow_run_id",
            "query_source",
            "agent_name",
            "team",
            "models",
            "request_count",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_creation_tokens",
            "cost_usd",
            "duration_ms",
        ]
        assert payload["rows"][2]["team"] == {"team.run_id": "t1"}
        assert payload["rows"][0]["team"] == {}
        assert payload["rows"][0]["workflow_run_id"] is None
        assert payload["rows"][2]["models"] == ["m1"]

    def test_without_a_prefix_no_label_line_or_label_key_appears(self, tmp_path, capsys):
        self._written(tmp_path)
        stream_usage.main(["--dir", str(tmp_path)])
        assert "team.run_id" not in capsys.readouterr().out
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        rows = json.loads(capsys.readouterr().out)["rows"]
        assert all("team" not in row and "labels" not in row for row in rows)

    def test_a_dynamic_label_key_never_appears_as_a_literal_labels_key(self, tmp_path, capsys):
        self._written(tmp_path)
        stream_usage.main(["--dir", str(tmp_path), "--prefix", "team", "--json"])
        assert all("labels" not in row for row in json.loads(capsys.readouterr().out)["rows"])

    def test_models_are_sorted_and_the_row_with_none_reads_none(self):
        records = (
            _api_request(model="b"),
            _api_request(model="a"),
            _record({"event.name": "api_request", "session.id": "other"}),
        )
        rows = {row.session_id: row for row in stream_usage.agent_rows(records)}
        assert rows["sid-1"].models == ("a", "b")
        assert rows["other"].models == ()

    def test_no_agent_tool_agent_prints_the_coverage_sentence_and_the_none_line(
        self, tmp_path, capsys
    ):
        _write_stream(tmp_path, [_logs_line([{"event.name": "api_request", "cost_usd": 0.1}])])
        stream_usage.main(["--dir", str(tmp_path)])
        out = capsys.readouterr().out
        assert (
            f"{stream_usage.SUBAGENT_COVERAGE_NOTE}\nNo subagent_completed records read.\n\n"
        ) in out
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["subagent_rows"] == []
        assert payload["subagent_coverage_note"] == stream_usage.SUBAGENT_COVERAGE_NOTE

    def test_agent_tool_lines_are_sorted_by_session_and_then_type(self, tmp_path, capsys):
        def completed(session: str, kind: str) -> dict:
            return {
                "event.name": "subagent_completed",
                "session.id": session,
                "agent_type": kind,
                "duration_ms": 5,
                "total_tool_uses": 2,
            }

        _write_stream(
            tmp_path,
            [_logs_line([completed("s2", "b"), completed("s1", "z"), completed("s1", "a")])],
        )
        stream_usage.main(["--dir", str(tmp_path)])
        out = capsys.readouterr().out
        lines = [line for line in out.splitlines() if line.startswith("  session=")]
        assert lines == [
            "  session=s1 agent_type=a count=1 duration_ms=5 total_tool_uses=2",
            "  session=s1 agent_type=z count=1 duration_ms=5 total_tool_uses=2",
            "  session=s2 agent_type=b count=1 duration_ms=5 total_tool_uses=2",
        ]

    def test_zero_api_rows_still_prints_the_total(self, tmp_path, capsys):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        stream_usage.main(["--dir", str(tmp_path), "--where", "session.id=nothing"])
        assert capsys.readouterr().out.startswith(
            "0 agent row(s), 0 unreadable line(s) skipped.\nTotal cost_usd: 0.000000\n"
        )

    def test_unreadable_and_blank_lines_are_counted_apart(self, tmp_path):
        _write_stream(
            tmp_path,
            ["", "garbage", "[1, 2]", json.dumps({"body": {}}), json.dumps(CAPTURED_LOGS_LINE)],
        )
        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
        assert report.skipped_lines == 3
        assert len(report.rows) == 1

    def test_malformed_numeric_fields_read_as_their_number_or_zero(self, tmp_path):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "s", "cost_usd": "0.5"},
                        {"event.name": "api_request", "session.id": "s", "cost_usd": "n/a"},
                    ]
                )
            ],
        )
        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
        assert report.rows[0].cost_usd == 0.5

    def test_tied_cost_rows_keep_the_order_their_first_record_appears(self, tmp_path):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": f"s-{name}", "cost_usd": 0.5}
                        for name in ("z", "m", "a")
                    ]
                )
            ],
        )
        report = stream_usage.read_report(stream_usage.build_reader(tmp_path))
        assert [row.session_id for row in report.rows] == ["s-z", "s-m", "s-a"]
