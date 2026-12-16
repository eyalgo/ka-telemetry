"""Verify agent usage comparison counts."""

from __future__ import annotations

from test_agent_usage import (
    COMPARE_ARM,
    SUMMED_FIELDS,
    _api_request,
    _arm_attributes,
    _arm_request,
    _built_side,
    _raw_logs_line,
    _record,
    _write_stream,
    dataclasses,
    directory_named_logs,
    json,
    logs_link_into_mode_000_directory,
    math,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    pytest,
    stream_usage,
)


class TestCompareInvalidCounts:
    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    def test_compare_side_counts_each_figure_separately(self, field):
        records = (
            _arm_request("A", "s1"),
            _arm_request("A", "s2", **{field: "abc"}),
            _arm_request("B", "s3"),
        )

        result = stream_usage.compare(records, COMPARE_ARM, "A", "B")

        assert result.a.invalid_values == {field: 1}
        assert result.b.invalid_values == {}

    @pytest.mark.parametrize(
        "envelope",
        [
            pytest.param(None, id="present-null"),
            pytest.param({"boolValue": True}, id="true"),
            pytest.param({"boolValue": False}, id="false"),
            pytest.param({"stringValue": ""}, id="empty-string"),
            pytest.param({"stringValue": "abc"}, id="non-numeric-string"),
            pytest.param({"intValue": "abc"}, id="int-value-holding-no-number"),
            pytest.param({"unknownValue": 3}, id="object-with-none-of-the-four-keys"),
            pytest.param([1, 2], id="list"),
            pytest.param({"nested": {"a": 1}}, id="object"),
        ],
    )
    @pytest.mark.parametrize("field", SUMMED_FIELDS)
    def test_compare_counts_every_unreadable_shape_through_the_real_decoder(
        self, field, envelope
    ):
        line = _raw_logs_line(
            [
                _arm_attributes("A", **{field: envelope}),
                _arm_attributes("A", **{field: {"intValue": 4}}),
            ]
        )

        read = stream_usage.read_log_lines([line])
        result = stream_usage.compare(read.records, COMPARE_ARM, "A", "B")

        assert read.skipped == 0
        assert getattr(result.a.totals, field) == 4
        assert result.a.invalid_values == {field: 1}

    def test_invalid_value_adds_nothing_and_still_counts_toward_runs(self):
        records = (
            _arm_request("A", "s1", cost_usd=0.4),
            _arm_request("A", "s2", cost_usd="abc"),
        )

        side = stream_usage.compare(records, COMPARE_ARM, "A", "B").a

        assert side.run_count == 2
        assert side.totals.cost_usd == pytest.approx(0.4)
        assert side.mean_per_run.cost_usd == pytest.approx(0.2)
        assert side.mean_cost_per_run == pytest.approx(0.2)
        assert side.invalid_values == {"cost_usd": 1}

    def test_all_invalid_or_all_absent_figure_has_zero_total_and_mean(self):
        records = (
            _arm_request("A", "s1", input_tokens="abc"),
            _arm_request("A", "s2", input_tokens=True),
        )
        for record in records:
            del record.record_attrs["output_tokens"]

        side = stream_usage.compare(records, COMPARE_ARM, "A", "B").a

        assert side.run_count == 2
        assert (side.totals.input_tokens, side.mean_per_run.input_tokens) == (0, 0)
        assert (side.totals.output_tokens, side.mean_per_run.output_tokens) == (0, 0)
        assert side.invalid_values == {"input_tokens": 2}

    def test_counts_above_one(self):
        records = tuple(
            _arm_request("A", f"s{n}", duration_ms="slow", cost_usd=True) for n in range(3)
        ) + (_arm_request("A", "s9"),)

        side = stream_usage.compare(records, COMPARE_ARM, "A", "B").a

        assert side.invalid_values == {"cost_usd": 3, "duration_ms": 3}

    def test_counts_cover_only_the_sides_own_retained_records(self):
        other_event = _record(
            {"event.name": "user_prompt", COMPARE_ARM: "A", "cost_usd": "abc"}
        )
        records = (
            _arm_request("A", "s1", speed="normal"),
            _arm_request("A", "s2", speed="fast", cost_usd="abc"),
            _arm_request("C", "s3", speed="normal", cost_usd="abc"),
            other_event,
        )

        result = stream_usage.compare(
            records, COMPARE_ARM, "A", "B", where=(("speed", "normal"),)
        )

        assert result.a.run_count == 1
        assert result.a.invalid_values == {}
        assert result.b is None

    def test_equal_a_and_b_values_give_equal_counts_and_figures(self):
        records = (_arm_request("A", "s1"), _arm_request("A", "s2", cost_usd="abc"))

        result = stream_usage.compare(records, COMPARE_ARM, "A", "A")

        assert result.a == result.b
        assert result.a.invalid_values == result.b.invalid_values == {"cost_usd": 1}

    def test_counts_follow_prefix_run_identity(self):
        records = (
            _api_request(**{"team.arm": "A", "team.run_id": "r1", "session.id": "s1"}),
            _api_request(
                **{"team.arm": "A", "team.run_id": "r1", "session.id": "s2"}, cost_usd="abc"
            ),
        )

        side = stream_usage.compare(records, "team.arm", "A", "B", prefix="team").a

        assert side.run_count == 1
        assert side.mean_per_run.cost_usd == side.totals.cost_usd == pytest.approx(0.1)
        assert side.invalid_values == {"cost_usd": 1}

    @pytest.mark.parametrize("text", ["nan", "inf"])
    def test_non_finite_numeric_strings_keep_today_acceptance_with_no_count(self, text):
        records = (_arm_request("A", "s1", cost_usd=text),)

        side = stream_usage.compare(records, COMPARE_ARM, "A", "B").a

        assert side.invalid_values == {}
        assert math.isnan(side.totals.cost_usd) is (text == "nan")
        assert (side.totals.cost_usd == math.inf) is (text == "inf")

    def test_compare_group_built_with_five_arguments_reads_zero_counts(self):
        totals = stream_usage.CompareTotals(input_tokens=3)
        means = stream_usage.CompareTotals(input_tokens=1.5)
        positional = stream_usage.CompareGroup("A", 2, totals, means, 0.25)
        keyword = stream_usage.CompareGroup(
            value="A", run_count=2, totals=totals, mean_per_run=means, mean_cost_per_run=0.25
        )

        assert positional == keyword
        assert [f.name for f in dataclasses.fields(positional)][:5] == [
            "value", "run_count", "totals", "mean_per_run", "mean_cost_per_run",
        ]
        assert (positional.value, positional.run_count) == ("A", 2)
        assert positional.mean_cost_per_run == 0.25
        assert [positional.invalid_values.get(field, 0) for field in SUMMED_FIELDS] == [0] * 6

    def test_default_count_dictionaries_are_independent(self):
        totals = stream_usage.CompareTotals()
        first = stream_usage.CompareGroup("A", 1, totals, totals, 0.0)
        second = stream_usage.CompareGroup("B", 1, totals, totals, 0.0)

        first.invalid_values["cost_usd"] = 1

        assert second.invalid_values == {}

    def test_compare_totals_keeps_exactly_six_fields(self):
        assert [f.name for f in dataclasses.fields(stream_usage.CompareTotals)] == list(
            SUMMED_FIELDS
        )

    def test_a_side_and_its_comparison_stay_hashable_as_before(self):
        """CP-674 and the spec's Gap 8: the counts are added, so a side and the comparison holding
        it can still be hashed — a set member or a dict key — as they could before the counts."""
        records = (_arm_request("A", "s1"), _arm_request("A", "s2", cost_usd="abc"))
        result = stream_usage.compare(records, COMPARE_ARM, "A", "A")
        totals = stream_usage.CompareTotals()
        five_arguments = stream_usage.CompareGroup("A", 1, totals, totals, 0.0)

        assert result.a.invalid_values == {"cost_usd": 1}
        assert hash(result.a) == hash(result.b)
        assert len({result.a, result.b}) == 1
        assert {result: "seen"}[result] == "seen"
        assert {five_arguments: "side"}[
            stream_usage.CompareGroup("A", 1, totals, totals, 0.0)
        ] == "side"

    def test_read_report_comparison_carries_the_same_counts_as_compare(self, tmp_path):
        lines = [
            _raw_logs_line(
                [
                    _arm_attributes("A", cost_usd={"stringValue": "abc"}),
                    _arm_attributes("A", input_tokens={"boolValue": True}),
                    _arm_attributes("B", cost_usd={"doubleValue": 0.5}),
                ]
            )
        ]
        _write_stream(tmp_path, lines)

        report = stream_usage.read_report(
            stream_usage.build_reader(tmp_path), comparison=(COMPARE_ARM, "A", "B")
        )

        direct = stream_usage.compare(
            stream_usage.read_log_lines(lines).records, COMPARE_ARM, "A", "B"
        )
        assert report.compare == direct
        assert report.compare.a.invalid_values == {"cost_usd": 1, "input_tokens": 1}
        assert report.compare.b.invalid_values == {}


class TestCompareCountsRendering:
    def test_clean_side_built_with_zero_counts_prints_as_today(self):
        no_counts = stream_usage.CompareResult(
            "arm", "A", "B", _built_side("A"), _built_side("B"), 0.0, 1.0
        )
        zero_counts = stream_usage.CompareResult(
            "arm",
            "A",
            "B",
            _built_side("A", **dict.fromkeys(SUMMED_FIELDS, 0)),
            _built_side("B", **dict.fromkeys(SUMMED_FIELDS, 0)),
            0.0,
            1.0,
        )

        assert stream_usage.render((), (), None, 0, zero_counts) == stream_usage.render(
            (), (), None, 0, no_counts
        )
        assert stream_usage.render_json((), (), None, 0, zero_counts) == stream_usage.render_json(
            (), (), None, 0, no_counts
        )
        assert "(invalid:" not in stream_usage.render((), (), None, 0, zero_counts)
        assert "invalid_values" not in stream_usage.render_json((), (), None, 0, zero_counts)

    def test_json_count_order_ignores_dictionary_insertion_order(self):
        counts = {name: (n % 2) * 2 for n, name in enumerate(reversed(SUMMED_FIELDS))}
        side = _built_side("A", **counts)
        result = stream_usage.CompareResult("arm", "A", "B", side, _built_side("B"), 0.0, 1.0)

        compared = json.loads(stream_usage.render_json((), (), None, 0, result))["compare"]["a"]

        positive = [name for name in SUMMED_FIELDS if counts[name] > 0]
        assert positive and len(positive) < len(SUMMED_FIELDS)
        assert list(compared)[-2:] == ["mean_per_run", "invalid_values"]
        assert list(compared["invalid_values"]) == positive
        assert compared["invalid_values"] == {name: counts[name] for name in positive}
        assert list(compared["totals"]) == list(SUMMED_FIELDS)
        assert list(compared["mean_per_run"]) == list(SUMMED_FIELDS)
        assert "invalid_values" not in json.loads(
            stream_usage.render_json((), (), None, 0, result)
        )["compare"]["b"]
