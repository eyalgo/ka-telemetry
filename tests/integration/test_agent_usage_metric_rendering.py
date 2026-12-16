"""Verify agent usage metric rendering."""

from __future__ import annotations

from test_agent_usage import (
    Path,
    _COUNT_MEMBER,
    _NO_COST_EXPORT,
    _OLD_REPORT_MEMBERS,
    _cost_datapoint,
    _cost_metric,
    _logs_line,
    _metrics_line,
    _renderer_args,
    _stream_report,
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


class TestMetricsCoverageRendering:
    """CP-296, CP-297, CP-298: `render` and `render_checks` take the unreadable metrics-line count
    as an optional keyword and state it for 1 or more only; every old call keeps its shape."""

    _CHECKS = (stream_usage.SessionMetricsCheck("s", 1.0, 1.0, True),)

    def test_render_extends_the_first_line_only_for_a_positive_count(self):
        base = "0 agent row(s), 2 unreadable line(s) skipped."
        assert stream_usage.render((), (), None, 2, None).splitlines()[0] == base
        assert (
            stream_usage.render((), (), None, 2, None, skipped_metric_lines=0).splitlines()[0]
            == base
        )
        first = stream_usage.render((), (), None, 2, None, skipped_metric_lines=3).splitlines()[0]
        assert first.startswith(base + " ")
        assert "metrics.jsonl" in first and first.endswith(": 3.")

    def test_render_checks_prepends_the_coverage_line_outside_the_block(self):
        plain = stream_usage.render_checks(self._CHECKS)
        covered = stream_usage.render_checks(self._CHECKS, skipped_metric_lines=2)
        coverage, rest = covered.split("\n", 1)
        assert rest == plain
        assert "metrics.jsonl" in coverage and coverage.endswith(": 2.")

    def test_render_checks_keeps_its_old_call_shape(self):
        assert stream_usage.render_checks(None) == (
            "No metrics.jsonl found — totals check skipped.\n"
        )
        assert stream_usage.render_checks(
            None, skipped_metric_lines=0
        ) == stream_usage.render_checks(
            None
        )

    def test_the_command_passes_the_report_count(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            [_logs_line([{"event.name": "api_request", "session.id": "s", "cost_usd": 0.5}])],
            ["not json", "[1]"],
        )
        stream_usage.main(["--dir", str(tmp_path)])
        assert capsys.readouterr().out.splitlines()[0].endswith(": 2.")
        stream_usage.check_main(["--dir", str(tmp_path)])
        assert capsys.readouterr().out.splitlines()[0].endswith(": 2.")

    def test_json_gets_no_coverage_member(self, tmp_path, capsys):
        _write_stream(
            tmp_path,
            [_logs_line([{"event.name": "api_request", "session.id": "s"}])],
            ["not json"],
        )
        stream_usage.main(["--dir", str(tmp_path), "--json"])
        agents = json.loads(capsys.readouterr().out)
        stream_usage.check_main(["--dir", str(tmp_path), "--json"])
        check = json.loads(capsys.readouterr().out)
        assert "skipped_metric_lines" not in agents and "skipped_metric_lines" not in check
        assert agents["skipped_lines"] == 0


class TestUnreadableMetricLinesMember:
    """CP-330, CP-331: the JSON renderers take the unreadable-metric-lines count as an optional
    keyword; the member stands first, and without it every output is the old one."""

    def test_render_json_default_call_is_unchanged(self, tmp_path):
        """Pins the direct call `TestCostMarking` makes: `render_json((), (), None, 0, None)`."""
        payload = json.loads(stream_usage.render_json((), (), None, 0, None))
        assert list(payload) == _OLD_REPORT_MEMBERS
        assert _COUNT_MEMBER not in payload

        args = _renderer_args(_stream_report(tmp_path))
        with_report = json.loads(stream_usage.render_json(*args))
        assert list(with_report) == [
            *_OLD_REPORT_MEMBERS[:-1],
            "compare",
            "cost_estimate_note",
        ]
        assert _COUNT_MEMBER not in with_report

    def test_render_json_explicit_zero_adds_the_count_first(self, tmp_path):
        shown = _renderer_args(_stream_report(tmp_path))
        old = json.loads(stream_usage.render_json(*shown))
        payload = json.loads(stream_usage.render_json(*shown, skipped_metric_lines=0))
        assert list(payload)[0] == _COUNT_MEMBER
        assert payload[_COUNT_MEMBER] == 0
        assert {key: payload[key] for key in list(payload)[1:]} == old
        assert list(payload)[1:] == list(old)

    def test_render_json_positive_count_is_carried(self):
        payload = json.loads(
            stream_usage.render_json((), (), None, 0, None, skipped_metric_lines=3)
        )
        assert payload[_COUNT_MEMBER] == 3
        assert list(payload) == [_COUNT_MEMBER, *_OLD_REPORT_MEMBERS]

    def test_the_count_is_keyword_only_in_both_renderers(self):
        with pytest.raises(TypeError):
            stream_usage.render_json((), (), None, 0, None, None, 1)
        with pytest.raises(TypeError):
            stream_usage.render_checks_json(None, 1)

    def test_render_checks_json_default_call_is_unchanged(self, tmp_path):
        assert stream_usage.render_checks_json(None) == '{\n  "metrics_check": null\n}'
        assert stream_usage.render_checks_json(()) == '{\n  "metrics_check": []\n}'
        checks = _stream_report(tmp_path).metrics_check
        payload = json.loads(stream_usage.render_checks_json(checks))
        assert list(payload) == ["metrics_check", "cost_estimate_note"]
        assert stream_usage.render_checks_json(checks).startswith('{\n  "metrics_check": [\n')

    @pytest.mark.parametrize("which", ["null", "empty", "non-empty"])
    def test_render_checks_json_explicit_count_adds_the_member_first(self, which, tmp_path):
        checks = {"null": None, "empty": (), "non-empty": _stream_report(tmp_path).metrics_check}[
            which
        ]
        old = json.loads(stream_usage.render_checks_json(checks))
        for count in (0, 2):
            rendered = stream_usage.render_checks_json(checks, skipped_metric_lines=count)
            payload = json.loads(rendered)
            assert list(payload) == [_COUNT_MEMBER, *old]
            assert payload[_COUNT_MEMBER] == count
            assert {key: payload[key] for key in old} == old
            assert rendered.startswith(f'{{\n  "{_COUNT_MEMBER}": {count},\n  "metrics_check": ')

    def test_check_json_shapes_with_the_count(self):
        assert stream_usage.render_checks_json(None, skipped_metric_lines=0) == (
            '{\n  "unreadable_metric_lines": 0,\n  "metrics_check": null\n}'
        )
        assert stream_usage.render_checks_json((), skipped_metric_lines=4) == (
            '{\n  "unreadable_metric_lines": 4,\n  "metrics_check": []\n}'
        )

    def test_cost_marking_member_conditions_are_unchanged_with_the_count(self, tmp_path):
        checks = _stream_report(tmp_path).metrics_check
        for shown_checks, marked in ((None, False), ((), False), (checks, True)):
            payload = json.loads(
                stream_usage.render_checks_json(shown_checks, skipped_metric_lines=1)
            )
            assert ("cost_estimate_note" in payload) is marked
            assert list(payload)[-1] == ("cost_estimate_note" if marked else "metrics_check")

        args = _renderer_args(_stream_report(tmp_path))
        report_payload = json.loads(stream_usage.render_json(*args, skipped_metric_lines=1))
        assert list(report_payload)[-2:] == ["compare", "cost_estimate_note"]
        bare = json.loads(stream_usage.render_json((), (), None, 0, None, skipped_metric_lines=1))
        assert list(bare)[-2:] == ["metrics_check", "cost_estimate_note"]

    def test_report_shapes_list_the_count_first(self, tmp_path):
        """The renderer's own shape; the CLI's carries the count once Task 4 passes it."""
        report = _stream_report(tmp_path)
        payload = json.loads(
            stream_usage.render_json(
                *_renderer_args(report),
                prefix="kensai",
                skipped_metric_lines=report.skipped_metric_lines,
            )
        )
        assert list(payload) == [
            _COUNT_MEMBER,
            "skipped_lines",
            "total_cost_usd",
            "rows",
            "subagent_coverage_note",
            "subagent_rows",
            "metrics_check",
            "compare",
            "cost_estimate_note",
        ]
        assert payload[_COUNT_MEMBER] == 0

    def test_report_text_is_byte_identical(self, tmp_path):
        report = _stream_report(tmp_path)
        shown = _renderer_args(report)
        assert stream_usage.render(*shown) == stream_usage.render(
            *shown, skipped_metric_lines=report.skipped_metric_lines
        )
        assert stream_usage.render_checks(None) == (
            "No metrics.jsonl found \u2014 totals check skipped.\n"
        )
        assert stream_usage.render_checks(report.metrics_check).splitlines()[0] == (
            "Totals check (claude_code.cost.usage vs summed cost_usd):"
        )


class TestUnreadableMetricLinesThroughTheCommands:
    """CP-330, CP-331: both commands pass the report's whole-file count to the JSON renderers, so
    it is always there, first, an integer, and the same number the text form states."""

    _REQUEST = [{"event.name": "api_request", "session.id": "s", "cost_usd": 0.5}]
    _BAD_LINES = {
        "empty file": ([], 0),
        "blank lines only": (["", "   ", "\t"], 0),
        "not json": (["not json"], 1),
        "outer value is not an object": (["[1, 2]"], 1),
        "body missing": (['{"signal": "metrics"}'], 1),
        "body is not an object": (['{"body": 3}'], 1),
        "body is an empty object": (['{"body": {}}'], 1),
        "several together": (["not json", "[1]", '{"body": {}}', ""], 3),
    }

    def _stream(self, tmp_path: Path, metrics: list[str] | None) -> Path:
        return _write_stream(tmp_path, [_logs_line(self._REQUEST)], metrics)

    def _json(self, command, tmp_path: Path, capsys, *arguments: str) -> dict:
        assert command(["--dir", str(tmp_path), "--json", *arguments]) == 0
        printed = capsys.readouterr().out
        document = json.loads(printed)
        assert printed == json.dumps(document, indent=2) + "\n"
        return document

    @pytest.mark.parametrize("category", _BAD_LINES)
    @pytest.mark.parametrize("command", [stream_usage.main, stream_usage.check_main])
    def test_the_count_is_first_and_counts_each_unreadable_line_category(
        self, category, command, tmp_path, capsys
    ):
        """CP-330: the parser's categories, blank lines left out."""
        metrics, expected = self._BAD_LINES[category]
        self._stream(tmp_path, metrics)

        document = self._json(command, tmp_path, capsys)

        assert list(document)[0] == "unreadable_metric_lines"
        assert document["unreadable_metric_lines"] == expected
        assert type(document["unreadable_metric_lines"]) is int

    @pytest.mark.parametrize("command", [stream_usage.main, stream_usage.check_main])
    def test_the_count_is_zero_with_no_metrics_file(self, command, tmp_path, capsys):
        """CP-330: never absent and never null where there is no `metrics.jsonl`."""
        self._stream(tmp_path, None)

        document = self._json(command, tmp_path, capsys)

        assert document["unreadable_metric_lines"] == 0
        # CP-359: an absent file is a state with one entry per session, never `null`.
        assert document["metrics_file"] == {"state": "nothing_received"}
        assert [entry["session_id"] for entry in document["metrics_check"]] == ["s"]

    @pytest.mark.parametrize("command", [stream_usage.main, stream_usage.check_main])
    def test_the_json_count_equals_the_number_the_text_form_states(
        self, command, tmp_path, capsys
    ):
        """CP-330: one count, two forms."""
        self._stream(tmp_path, ["not json", "[1]"])

        document = self._json(command, tmp_path, capsys)
        assert command(["--dir", str(tmp_path)]) == 0

        assert document["unreadable_metric_lines"] == 2
        assert capsys.readouterr().out.splitlines()[0].endswith(": 2.")

    def test_agents_keeps_counting_unreadable_logs_lines_in_skipped_lines(self, tmp_path, capsys):
        """CP-330: the new member is the metrics file's count, and `skipped_lines` is still the
        logs file's."""
        _write_stream(tmp_path, [_logs_line(self._REQUEST), "not json"], ["not json", "[1]"])

        document = self._json(stream_usage.main, tmp_path, capsys)

        assert (document["skipped_lines"], document["unreadable_metric_lines"]) == (1, 2)

    @pytest.mark.parametrize("command", [stream_usage.main, stream_usage.check_main])
    def test_a_readable_export_with_no_cost_metric_is_an_integer_and_keeps_its_marking(
        self, command, tmp_path, capsys
    ):
        """CP-330, CP-331: an export that holds no cost point is readable, so it adds nothing to
        the count, and the cost marking member is there exactly as it was."""
        self._stream(tmp_path, [_NO_COST_EXPORT])

        document = base_document(self._json(command, tmp_path, capsys), tmp_path)

        assert document["unreadable_metric_lines"] == 0
        assert list(document)[-1] == "cost_estimate_note"

    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(["--where", "session.id=s"], id="where-selecting-some"),
            pytest.param(["--where", "session.id=nothing"], id="where-selecting-none"),
            pytest.param(["--prefix", "kensai"], id="prefix"),
            pytest.param(["--compare", "session.id", "s", "other"], id="compare"),
            pytest.param(
                ["--where", "session.id=nothing", "--compare", "session.id", "s", "other"],
                id="compare-and-where",
            ),
        ],
    )
    def test_agents_count_is_the_whole_file_under_where_prefix_and_compare(
        self, arguments, tmp_path, capsys
    ):
        """CP-330, CP-336 group C: selecting rows moves no figure of the metrics file."""
        self._stream(tmp_path, ["not json"])

        document = self._json(stream_usage.main, tmp_path, capsys, *arguments)

        assert document["unreadable_metric_lines"] == 1

    def test_an_empty_readable_logs_file_with_malformed_metrics_reports_the_count(
        self, tmp_path, capsys
    ):
        """CP-330: an existing empty `logs.jsonl` is a report, with an empty check."""
        _write_stream(tmp_path, [], ["not json"])

        agents = base_document(self._json(stream_usage.main, tmp_path, capsys), tmp_path)
        check = base_document(self._json(stream_usage.check_main, tmp_path, capsys), tmp_path)

        assert check == {
            "unreadable_metric_lines": 1,
            "metrics_file": {"state": "read"},
            "skipped_lines": 0,
            "metrics_check": [],
        }
        assert agents["unreadable_metric_lines"] == 1 and agents["metrics_check"] == []
        assert "state" not in agents and "state" not in check

    def test_removing_the_count_gives_the_json_the_renderers_gave_before(self, tmp_path, capsys):
        """CP-331, CP-333: every old member keeps its name, value and relative order."""
        self._stream(tmp_path, [_metrics_line(_cost_metric([_cost_datapoint("s", 0.5)])), "x"])
        report = stream_usage.read_report(
            stream_usage.build_reader(tmp_path), comparison=("session.id", "s", "other")
        )
        old_agents = stream_usage.render_json(*_renderer_args(report))
        old_check = stream_usage.render_checks_json(report.metrics_check)

        agents = base_document(self._json(
            stream_usage.main, tmp_path, capsys, "--compare", "session.id", "s", "other"
        ), tmp_path)
        check = base_document(self._json(stream_usage.check_main, tmp_path, capsys), tmp_path)

        assert agents.pop("unreadable_metric_lines") == 1
        assert check.pop("unreadable_metric_lines") == 1
        # CP-353: both documents carry `metrics_file` next, with the state `read`.
        assert agents.pop("metrics_file") == check.pop("metrics_file") == {"state": "read"}
        # CP-357: `check` also carries the whole-file `logs.jsonl` count, directly after it.
        assert check.pop("skipped_lines") == report.skipped_lines
        assert json.dumps(agents, indent=2) == old_agents
        assert json.dumps(check, indent=2) == old_check

    @pytest.mark.parametrize("arguments", [[], ["--compare", "session.id", "s", "other"]])
    def test_the_text_of_a_read_directory_is_the_text_it_was(self, arguments, tmp_path, capsys):
        """CP-331: text names the count as it did, and no JSON member leaks into it."""
        self._stream(tmp_path, ["not json"])
        report = stream_usage.read_report(
            stream_usage.build_reader(tmp_path),
            comparison=tuple(arguments[1:]) or None,
        )

        assert stream_usage.main(["--dir", str(tmp_path), *arguments]) == 0

        printed = base_output(capsys.readouterr().out, tmp_path)
        assert printed == stream_usage.render(
            *_renderer_args(report), skipped_metric_lines=report.skipped_metric_lines
        )
        assert "unreadable_metric_lines" not in printed
