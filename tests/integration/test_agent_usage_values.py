"""Verify agent usage values."""

from __future__ import annotations

from test_agent_usage import (
    directory_named_logs,
    logs_link_into_mode_000_directory,
    metrics_is_a_directory,
    metrics_link_into_mode_000_directory,
    metrics_mode_000,
    mode_000_directory,
    mode_000_logs,
    stream_usage,
)


class TestDecodeValue:
    def test_reads_a_string_value(self):
        assert stream_usage.decode_value({"stringValue": "agent:custom"}) == "agent:custom"

    def test_reads_an_int_value_arriving_as_a_json_number(self):
        assert stream_usage.decode_value({"intValue": 43}) == 43

    def test_reads_an_int_value_arriving_as_a_json_string_the_same_as_a_number(self):
        assert stream_usage.decode_value({"intValue": "43"}) == stream_usage.decode_value(
            {"intValue": 43}
        )

    def test_reads_a_double_value(self):
        assert stream_usage.decode_value({"doubleValue": 0.0503237}) == 0.0503237

    def test_reads_a_bool_value(self):
        assert stream_usage.decode_value({"boolValue": True}) is True

    def test_an_envelope_with_none_of_the_four_keys_decodes_to_none(self):
        assert stream_usage.decode_value({}) is None

    def test_a_non_dict_value_decodes_to_none_rather_than_raising(self):
        assert stream_usage.decode_value(None) is None


class TestAsNumber:
    def test_an_int_passes_through(self):
        assert stream_usage.as_number(43) == 43

    def test_a_float_passes_through(self):
        assert stream_usage.as_number(0.5) == 0.5

    def test_a_numeric_string_value_reads_as_that_number_when_summed(self):
        assert stream_usage.as_number("1") == 1
        assert stream_usage.as_number("2.5") == 2.5

    def test_a_non_numeric_string_reads_as_zero_rather_than_raising(self):
        assert stream_usage.as_number("normal") == 0

    def test_none_reads_as_zero(self):
        assert stream_usage.as_number(None) == 0
