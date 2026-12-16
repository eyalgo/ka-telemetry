"""Verify agent usage intent."""

from __future__ import annotations

from test_agent_usage import (
    CAPTURED_LOGS_LINE,
    Path,
    _api_request,
    _cost_datapoint,
    _cost_metric,
    _logs_line,
    _metrics_line,
    _record,
    _write_stream,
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


class TestIntegrityTask1:
    def test_numeric_fields_arriving_as_strings_are_summed_as_numbers_from_file_to_row(self):
        def envelope(key: str, value: dict) -> dict:
            return {"key": key, "value": value}

        base = [
            envelope("event.name", {"stringValue": "api_request"}),
            envelope("session.id", {"stringValue": "sid-1"}),
        ]
        records = [
            {
                "attributes": base
                + [
                    envelope("cost_usd", {"stringValue": "0.5"}),
                    envelope("duration_ms", {"stringValue": "1200"}),
                    envelope("input_tokens", {"intValue": "7"}),
                ]
            },
            {
                "attributes": base
                + [
                    envelope("cost_usd", {"doubleValue": 0.25}),
                    envelope("duration_ms", {"intValue": 300}),
                    envelope("input_tokens", {"intValue": 3}),
                ]
            },
        ]
        line = json.dumps(
            {"signal": "logs", "body": {"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}}
        )
        rows = stream_usage.agent_rows(stream_usage.read_log_lines([line]).records)
        assert len(rows) == 1
        assert rows[0].cost_usd == pytest.approx(0.75)
        assert rows[0].duration_ms == 1500
        assert rows[0].input_tokens == 10

    def test_the_skipped_line_count_is_reported_by_the_command(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            ["not json {", json.dumps({"signal": "logs"}), json.dumps(CAPTURED_LOGS_LINE)],
        )
        stream_usage.main(["--dir", str(tmp_path)])
        text = capsys.readouterr().out
        assert any("skipped" in line and "2" in line for line in text.splitlines())

        stream_usage.main(["--dir", str(tmp_path), "--json"])
        assert json.loads(capsys.readouterr().out)["skipped_lines"] == 2


class TestIntegrityTask2:
    def test_the_fold_sums_every_token_class_not_only_input(self):
        records = (
            _api_request(output_tokens=20, cache_read_tokens=300, cache_creation_tokens=40),
            _api_request(output_tokens=5, cache_read_tokens=100, cache_creation_tokens=2),
        )
        row = stream_usage.agent_rows(records)[0]
        assert (row.output_tokens, row.cache_read_tokens, row.cache_creation_tokens) == (
            25, 400, 42
        )

    @pytest.mark.parametrize(
        "key, first, second",
        [
            ("session.id", "sid-1", "sid-2"),
            ("workflow.run_id", "wf-1", "wf-2"),
            ("query_source", "agent:custom", "repl_main_thread"),
            ("agent.name", "custom", "general-purpose"),
        ],
    )
    def test_records_differing_on_any_one_part_of_the_key_land_on_separate_rows(
        self, key, first, second
    ):
        rows = stream_usage.agent_rows(
            (_api_request(**{key: first}), _api_request(**{key: second}))
        )
        assert len(rows) == 2

    def test_repeated_where_keeps_only_rows_matching_every_pair(self):
        records = (
            _api_request(**{"session.id": "sid-1", "kensai.arm": "x"}),
            _api_request(**{"session.id": "sid-1", "kensai.arm": "y"}),
            _api_request(**{"session.id": "sid-2", "kensai.arm": "x"}),
        )
        rows = stream_usage.agent_rows(
            records, where=(("session.id", "sid-1"), ("kensai.arm", "x")), prefix="kensai"
        )
        assert [(r.session_id, r.labels["kensai.arm"]) for r in rows] == [("sid-1", "x")]

    def test_where_reads_a_kensai_attribute_carried_only_on_the_resource(self):
        keep = _record(
            {"event.name": "api_request", "session.id": "sid-1"},
            resource_attrs={"kensai.arm": "keep"},
        )
        drop = _record(
            {"event.name": "api_request", "session.id": "sid-2"},
            resource_attrs={"kensai.arm": "drop"},
        )
        rows = stream_usage.agent_rows((keep, drop), where=(("kensai.arm", "keep"),))
        assert [r.session_id for r in rows] == ["sid-1"]

    def test_where_is_repeatable_on_the_command_line(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            [
                _logs_line(
                    [
                        {"event.name": "api_request", "session.id": "sid-1", "kensai.arm": "x",
                            "cost_usd": 0.1},
                        {"event.name": "api_request", "session.id": "sid-1", "kensai.arm": "y",
                            "cost_usd": 0.2},
                        {"event.name": "api_request", "session.id": "sid-2", "kensai.arm": "x",
                            "cost_usd": 0.4},
                    ]
                )
            ],
        )
        stream_usage.main(
            [
                "--dir", str(tmp_path), "--json", "--where", "session.id=sid-1",
                "--where", "kensai.arm=x",
            ]
        )
        rows = json.loads(capsys.readouterr().out)["rows"]
        assert len(rows) == 1
        assert rows[0]["cost_usd"] == pytest.approx(0.1)


class TestIntegrityTask3:
    def test_the_command_reports_both_figures_names_a_silent_session_and_flags_a_gap(
        self, tmp_path, capsys
    ):
        logs = [
            _logs_line(
                [
                    {"event.name": "api_request", "session.id": "sid-silent", "cost_usd": 0.05},
                    {"event.name": "api_request", "session.id": "sid-off", "cost_usd": 1.0},
                    {"event.name": "api_request", "session.id": "sid-ok", "cost_usd": 1.0},
                ]
            )
        ]
        metrics = [
            _metrics_line(
                _cost_metric([_cost_datapoint("sid-off", 1.5), _cost_datapoint("sid-ok", 0.6)])
            ),
            _metrics_line(_cost_metric([_cost_datapoint("sid-ok", 0.4)])),
        ]
        _write_stream(tmp_path, logs, metrics)

        stream_usage.main(["--dir", str(tmp_path)])
        text = capsys.readouterr().out
        silent_lines = [
            line for line in text.splitlines() if "sid-silent" in line and "log_cost" in line
        ]
        assert silent_lines and "no metric" in silent_lines[0]

        stream_usage.main(["--dir", str(tmp_path), "--json"])
        checks = {c["session_id"]: c for c in json.loads(capsys.readouterr().out)["metrics_check"]}
        assert checks["sid-silent"]["metric_cost_usd"] is None
        assert checks["sid-off"]["log_cost_usd"] == pytest.approx(1.0)
        assert checks["sid-off"]["metric_cost_usd"] == pytest.approx(1.5)
        assert checks["sid-off"]["within_tolerance"] is False
        assert checks["sid-ok"]["metric_cost_usd"] == pytest.approx(1.0)
        assert checks["sid-ok"]["within_tolerance"] is True


class TestIntegrityTask4:
    def test_the_coverage_note_is_output_and_the_lumped_total_tokens_never_is(
        self, tmp_path, capsys
    ):
        _write_stream(tmp_path, [json.dumps(CAPTURED_LOGS_LINE)])
        stream_usage.main(["--dir", str(tmp_path)])
        text = capsys.readouterr().out
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        json_text = capsys.readouterr().out

        assert stream_usage.SUBAGENT_COVERAGE_NOTE in text
        assert stream_usage.SUBAGENT_COVERAGE_NOTE in json.loads(json_text).values()
        for out in (text, json_text):
            assert "total_tokens" not in out
            assert "299840" not in out  # the real capture's lumped total_tokens value


class TestIntegrityTask5:
    FIGURES = (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "cost_usd",
        "duration_ms",
    )

    def _stream(self, tmp_path: Path) -> Path:
        records = [
            {"event.name": "api_request", "session.id": "sid-1", "kensai.arm": "A",
                "kensai.run_id": "r1",
             "input_tokens": 1001, "output_tokens": 1100, "cache_read_tokens": 50000,
             "cache_creation_tokens": 4100, "cost_usd": 0.10, "duration_ms": 60000},
            {"event.name": "api_request", "session.id": "sid-2", "kensai.arm": "A",
                "kensai.run_id": "r2",
             "input_tokens": 2002, "output_tokens": 2200, "cache_read_tokens": 70000,
             "cache_creation_tokens": 4200, "cost_usd": 0.30, "duration_ms": 80000},
            {"event.name": "api_request", "session.id": "sid-3", "kensai.arm": "B",
                "kensai.run_id": "r3",
             "input_tokens": 7, "output_tokens": 8, "cache_read_tokens": 9,
             "cache_creation_tokens": 11, "cost_usd": 0.50, "duration_ms": 13},
        ]
        return _write_stream(tmp_path, [_logs_line(records)])

    def test_json_emits_each_groups_totals_and_mean_per_run_over_every_figure(
        self, tmp_path, capsys
    ):
        self._stream(tmp_path)
        stream_usage.main(
            [
                "--dir", str(tmp_path), "--json", "--prefix", "kensai",
                "--compare", "kensai.arm", "A", "B",
            ]
        )
        compared = json.loads(capsys.readouterr().out)["compare"]
        a = compared["a"]
        assert a["run_count"] == 2
        expected_totals = dict(zip(self.FIGURES, (3003, 3300, 120000, 8300, 0.40, 140000)))
        for figure, total in expected_totals.items():
            assert a["totals"][figure] == pytest.approx(total), figure
            assert a["mean_per_run"][figure] == pytest.approx(total / 2), figure
        assert compared["diff"] == pytest.approx(0.50 - 0.20)
        assert compared["ratio"] == pytest.approx(0.50 / 0.20)

    def test_the_table_prints_each_groups_token_and_duration_totals(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.main(["--dir", str(tmp_path), "--compare", "kensai.arm", "A", "B"])
        out = capsys.readouterr().out
        block = out[out.index("--compare"):]
        for total in ("3003", "3300", "120000", "8300", "140000"):
            assert total in block, total

    def test_an_empty_group_is_named_and_no_ratio_is_printed(self, tmp_path, capsys):
        self._stream(tmp_path)
        stream_usage.main(["--dir", str(tmp_path), "--compare", "kensai.arm", "A", "no-such-value"])
        out = capsys.readouterr().out
        block = out[out.index("--compare"):]
        assert any(
            "no-such-value" in line and "--compare" not in line for line in block.splitlines()
        )
        assert " / " not in block

        stream_usage.main(
            ["--dir", str(tmp_path), "--json", "--compare", "kensai.arm", "A", "no-such-value"]
        )
        compared = json.loads(capsys.readouterr().out)["compare"]
        assert compared["b"] is None
        assert compared["ratio"] is None


class TestIntegrityTask6:
    def test_a_path_nothing_occupies_exits_0_with_one_line_naming_it_and_no_row(
        self, tmp_path, capsys
    ):
        missing = tmp_path / "nothing" / "here"
        assert stream_usage.main(["--dir", str(missing)]) == 0
        out = capsys.readouterr().out
        # CP-291: the no-stream line stays the one line that names the path, first; the lines after
        # it say what to check. The test keeps its identity: this suite refuses a deleted id.
        assert out.splitlines()[0] == f"No stream at {missing} — no logs.jsonl there."
        assert "agent row(s)" not in out and "Total cost_usd" not in out

    def test_a_directory_with_no_logs_jsonl_prints_exactly_one_line(
        self, tmp_path, capsys
    ):
        assert stream_usage.main(["--dir", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert out.splitlines()[0] == f"No stream at {tmp_path} — no logs.jsonl there."
        assert "agent row(s)" not in out and "Total cost_usd" not in out


class TestSurfacedByIntegrity:
    """The three items `code-integrity-report.md` § Surfaced, not fixed raised, fixed by hand:
    a non-numeric `intValue` must not stop the read,
    a missing key must not match `--where KEY=None`,
    and a `--where` narrower than a session must not report a false metrics gap."""

    def test_a_non_numeric_int_value_string_decodes_to_none_rather_than_stopping_the_read(self):
        assert stream_usage.decode_value({"intValue": "abc"}) is None
        payload = json.loads(
            _logs_line([{"event.name": "api_request", "session.id": "sid-1", "cost_usd": 0.2}])
        )
        record = payload["body"]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
        record["attributes"].append({"key": "event.sequence", "value": {"intValue": "abc"}})
        rows = stream_usage.agent_rows(stream_usage.read_log_lines([json.dumps(payload)]).records)
        assert sum(r.cost_usd for r in rows) == pytest.approx(0.2)

    def test_where_key_equals_none_does_not_match_a_record_lacking_the_key(self):
        rows = stream_usage.agent_rows((_api_request(),), (("workflow.run_id", "None"),))
        assert rows == ()

    def test_a_where_narrower_than_a_session_is_held_against_the_whole_session(
        self, tmp_path, capsys
    ):
        logs = [
            _logs_line(
                [
                    {"event.name": "api_request", "session.id": "sid-1",
                        "query_source": "agent:custom", "cost_usd": 0.3},
                    {"event.name": "api_request", "session.id": "sid-1",
                        "query_source": "repl_main_thread", "cost_usd": 0.7},
                ]
            )
        ]
        metrics = [_metrics_line(_cost_metric([_cost_datapoint("sid-1", 1.0)]))]
        _write_stream(tmp_path, logs, metrics)

        stream_usage.main(
            ["--dir", str(tmp_path), "--where", "query_source=agent:custom", "--json"]
        )
        checks = {c["session_id"]: c for c in json.loads(capsys.readouterr().out)["metrics_check"]}
        assert checks["sid-1"]["log_cost_usd"] == pytest.approx(1.0)
        assert checks["sid-1"]["within_tolerance"] is True
