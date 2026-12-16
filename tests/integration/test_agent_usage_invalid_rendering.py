"""Verify agent usage invalid rendering."""

from __future__ import annotations

from test_agent_usage import (
    _NO_COUNT_JSON_AT_6DE1734,
    _NO_COUNT_TEXT_AT_6DE1734,
    _counted_row,
    _rendered,
    _rendered_json,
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
    stream_usage,
)


class TestInvalidValueCountsPrinted:
    def test_no_invalid_value_prints_byte_for_byte_as_today(self):
        rows = (
            _counted_row(),
            _counted_row(
                session_id="s2",
                agent_name="b",
                labels={"team.x": "1"},
                request_count=1,
                input_tokens=1,
                output_tokens=2,
                cache_read_tokens=3,
                cache_creation_tokens=4,
                cost_usd=0.25,
                duration_ms=6,
            ),
        )

        # CP-633: with no count anywhere, both forms are today's, byte for byte — the literals were
        # printed by the product at 6de1734 for these same rows.
        assert _rendered(rows, prefix="team") == _NO_COUNT_TEXT_AT_6DE1734
        assert (
            stream_usage.render_json(rows, (), (), 0, None, prefix="team")
            == _NO_COUNT_JSON_AT_6DE1734
        )

    def test_old_style_row_prints_as_before(self):
        row = stream_usage.AgentRow("s1", None, "sdk", "a", {}, ("m",), 2, 10, 20, 30, 40, 0.5, 60)

        assert "(invalid:" not in _rendered((row,))
        assert "invalid_values" not in json.dumps(_rendered_json((row,)))

    @pytest.mark.parametrize(
        "zeros", [{"cost_usd": 0}, {f: 0 for f in stream_usage.SUMMED_FIELDS}]
    )
    def test_a_row_whose_counts_are_all_zero_carries_no_member(self, zeros):
        # CP-630: "A row whose counts are all 0 carries no `invalid_values` member" — a row a
        # library caller builds with a zero count reads in JSON as the text report reads it.
        row = _counted_row(zeros)

        assert "(invalid:" not in _rendered((row,))
        document = _rendered_json((row,))
        assert "invalid_values" not in document["rows"][0]
        assert "invalid_values" not in document

    def test_a_zero_count_beside_a_positive_one_is_left_out_of_the_member(self):
        (shown,) = _rendered_json((_counted_row({"cost_usd": 0, "duration_ms": 2}),))["rows"]

        assert shown["invalid_values"] == {"duration_ms": 2}

    def test_all_six_fields_invalid_orders_the_counts_in_the_six_field_order(self):
        scrambled = {
            "duration_ms": 6,
            "cost_usd": 5,
            "cache_creation_tokens": 4,
            "cache_read_tokens": 3,
            "output_tokens": 2,
            "input_tokens": 1,
        }

        document = _rendered_json((_counted_row(scrambled),))
        (row,) = document["rows"]

        assert list(row)[-2:] == ["duration_ms", "invalid_values"]
        assert list(row["invalid_values"]) == list(stream_usage.SUMMED_FIELDS)
        assert list(row["invalid_values"].values()) == [1, 2, 3, 4, 5, 6]
        assert all(type(n) is int for n in row["invalid_values"].values())
        assert document["invalid_values"] == {"total_cost_usd": 5}

    def test_a_chosen_label_prefix_keeps_its_member_position(self):
        row = _counted_row({"cost_usd": 1}, labels={"team.x": "1"})

        (shown,) = _rendered_json((row,), prefix="team")["rows"]

        keys = list(shown)
        assert keys.index("agent_name") + 1 == keys.index("team") == keys.index("models") - 1
        assert keys[-1] == "invalid_values"

    def test_text_report_adds_no_line_for_a_count(self):
        plain = _rendered((_counted_row(),))
        counted = _rendered((_counted_row({"input_tokens": 1, "cost_usd": 2}),))

        assert len(counted.splitlines()) == len(plain.splitlines())
        assert counted.count("(invalid:") == 3

    def test_each_figure_carries_its_own_mark_and_the_total_sums_the_cost_counts(self):
        rows = (
            _counted_row({"cost_usd": 1}),
            _counted_row({"cost_usd": 3, "duration_ms": 2}, session_id="s2", agent_name="b"),
        )

        lines = _rendered(rows).splitlines()

        assert lines[1].endswith("cost_usd=0.500000 (invalid: 1)")
        assert lines[2] == (
            "    input=10 output=20 cache_read=30 cache_creation=40 duration_ms=60"
        )
        assert lines[4] == (
            "    input=10 output=20 cache_read=30 cache_creation=40 duration_ms=60 (invalid: 2)"
        )
        assert "Total cost_usd: 1.000000 (invalid: 4)" in lines
        assert _rendered_json(rows)["invalid_values"] == {"total_cost_usd": 4}
        order = list(_rendered_json(rows))
        assert order.index("invalid_values") == order.index("total_cost_usd") + 1

    def test_only_the_invalid_field_is_annotated(self):
        row = _counted_row({"duration_ms": 1})

        text = _rendered((row,))
        document = _rendered_json((row,))

        assert "duration_ms=60 (invalid: 1)" in text
        assert "cost_usd=0.500000\n" in text
        assert "Total cost_usd: 0.500000\n" in text
        assert document["rows"][0]["invalid_values"] == {"duration_ms": 1}
        assert "invalid_values" not in document

    @pytest.mark.parametrize("figure", ["input", "output", "cache_read", "cache_creation"])
    def test_every_token_figure_is_marked_on_the_second_line(self, figure):
        keys = {
            "input": "input_tokens",
            "output": "output_tokens",
            "cache_read": "cache_read_tokens",
            "cache_creation": "cache_creation_tokens",
        }
        row = _counted_row({keys[figure]: 7})

        second = _rendered((row,)).splitlines()[2]

        assert second.count("(invalid:") == 1
        assert re.search(rf"\b{figure}=\S+ \(invalid: 7\)", second)

    def test_empty_stream_and_zero_selected_rows_have_zero_total_and_no_count(self):
        text = _rendered(())
        document = _rendered_json(())

        assert "Total cost_usd: 0.000000\n" in text
        assert "(invalid:" not in text
        assert document["total_cost_usd"] == 0
        assert "invalid_values" not in document
