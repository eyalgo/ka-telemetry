"""Verify agent usage typed labels."""

from __future__ import annotations

from test_agent_usage import (
    NUL,
    PUNCTUATION,
    WHITESPACE,
    _delivered,
    _g_records,
    _noted,
    _record,
    _report,
    _sessions,
    _shown,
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


class TestLabelsReadAsTyped:
    def test_the_whitespace_list_is_the_whole_of_what_python_calls_whitespace(self):
        assert set(WHITESPACE) == {chr(i) for i in range(0x3001) if chr(i).isspace()}

    def test_g_text_label_lines_show_typed_values(self):
        lines = [
            line for line in _report(_g_records()).splitlines() if line.startswith("    team:")
        ]
        assert sorted(lines) == [
            '    team: team.note=a,b;c"d=e',
            "    team: team.note=plain",
            "    team: team.note=two words",
        ]

    def test_text_label_line_keeps_sorted_key_order(self):
        record = _noted("two" + NUL + "0020words", **{"team.zeta": "z", "team.alpha": "a"})
        assert "    team: team.alpha=a, team.note=two words, team.zeta=z\n" in _report((record,))

    def test_g_json_labels_parse_to_typed_values(self):
        payload = json.loads(_report(_g_records(), as_json=True))
        rows = {r["session_id"]: r["team"] for r in payload["rows"]}
        assert rows == {
            "s-encoded": {"team.note": "two words"},
            "s-plain": {"team.note": "plain"},
            "s-punct": {"team.note": 'a,b;c"d=e'},
        }

    @pytest.mark.parametrize("character", list(WHITESPACE) + list(PUNCTUATION))
    def test_every_encoded_character_round_trips(self, character):
        typed = f"a{character}b"
        assert _shown(_delivered(typed)) == typed
        assert _shown(NUL + f"{ord(character):04X}") == character

    @pytest.mark.parametrize(
        ("received", "typed"),
        [
            ("a" + NUL + "0020b", "a b"),
            ("a" + NUL + "0009b" + NUL + "000Ac" + NUL + "000Dd", "a\tb\nc\rd"),
            ("a" + NUL + "000Bb" + NUL + "000Cc", "a\x0bb\x0cc"),
            ("a" + NUL + "00A0b", "a\xa0b"),
            ("a" + NUL + "2003b", "a b"),
            ("a" + NUL + "3000b", "a　b"),
            (NUL + "0020" + NUL + "0020" + NUL + "002C", "  ,"),
            ("naïve", "naïve"),
            ("a\U0001f600b", "a\U0001f600b"),
        ],
    )
    def test_explicit_delivered_values_show_as_typed(self, received, typed):
        assert _shown(received) == typed

    def test_delivered_percent_and_percent_shaped_text_read_once(self):
        assert _shown("50" + NUL + "0025") == "50%"
        assert _shown(NUL + "0025000020") == "%000020"
        # The replacement of the first escape yields a NUL beside hex text; it is never rescanned.
        assert _shown(NUL + "0000" + "0020") == NUL + "0020"
        assert _shown(NUL + "0000" + NUL + "0000" + "0041") == NUL + NUL + "0041"

    @pytest.mark.parametrize(
        ("received", "shown"),
        [
            ("50" + NUL + "0025", "50%"),
            (NUL + "0025000020", "%000020"),
            (NUL + "00000020", NUL + "0020"),
            (NUL + "0000" + NUL + "00000041", NUL + NUL + "0041"),
        ],
    )
    def test_renderers_preserve_the_once_decoded_label(self, received, shown):
        records = (_noted(received),)

        text = _report(records)
        payload = json.loads(_report(records, as_json=True))

        assert f"    team: team.note={shown}\n" in text
        assert payload["rows"][0]["team"] == {"team.note": shown}

    @pytest.mark.parametrize(
        "received", ["plain", "100%", "two%000020words", "%00002c", "a%b%c", "%000025000020", ""]
    )
    def test_value_without_an_escape_is_shown_as_received(self, received):
        assert _shown(received) == received
        assert json.loads(_report((_noted(received),), as_json=True))["rows"][0]["team"] == {
            "team.note": received
        }
        assert f"    team: team.note={received}\n" in _report((_noted(received),))

    @pytest.mark.parametrize(
        ("received", "shown"),
        [
            (NUL, NUL),
            ("a" + NUL, "a" + NUL),
            (NUL + "002", NUL + "002"),
            (NUL + "002c", NUL + "002c"),
            (NUL + "D800x", NUL + "D800x"),
            (NUL + "D800", NUL + "D800"),
            (NUL + "DFFF", NUL + "DFFF"),
            (NUL + "zzzz", NUL + "zzzz"),
            (NUL + "D7FF", "퟿"),
            (NUL + "E000", ""),
            (NUL + "0000", NUL),
            (NUL + "FFFF", "￿"),
            (NUL + "D800" + NUL + "0020", NUL + "D800 "),
            (NUL + "002" + NUL + "0020", NUL + "002 "),
            (NUL + "0020" + NUL + "D800", " " + NUL + "D800"),
            (NUL + "0020" + NUL, " " + NUL),
        ],
    )
    def test_invalid_fragments_are_kept_and_the_scan_continues(self, received, shown):
        assert _shown(received) == shown
        row = json.loads(_report((_noted(received),), as_json=True))["rows"][0]
        assert row["team"] == {"team.note": shown}
        assert f"    team: team.note={shown}\n" in _report((_noted(received),))

    def test_number_and_boolean_labels_keep_their_type(self):
        for value in (7, True, 1.5):
            shown = _shown(value)
            assert shown == value and type(shown) is type(value)
            row = json.loads(_report((_noted(value),), as_json=True))["rows"][0]
            assert row["team"] == {"team.note": value}
            assert type(row["team"]["team.note"]) is type(value)
        assert "    team: team.note=7\n" in _report((_noted(7),))
        assert "    team: team.note=True\n" in _report((_noted(True),))

    def test_record_label_overrides_resource_label_before_decoding(self):
        record = _record(
            {
                "event.name": "api_request",
                "session.id": "s-1",
                "team.note": "two words",
                "team.only_record": "r" + NUL + "0020s",
            },
            {
                "team.note": "other" + NUL + "0020words",
                "team.only_resource": "x" + NUL + "0020y",
            },
        )
        labels = stream_usage.agent_rows((record,), prefix="team")[0].labels
        assert labels == {
            "team.note": "two words",
            "team.only_record": "r s",
            "team.only_resource": "x y",
        }

    def test_run_id_and_instance_labels_decode_like_any_other(self):
        record = _record(
            {"event.name": "api_request", "session.id": "s-1"},
            {"team.run_id": "run" + NUL + "0020one", "team.instance": "i" + NUL + "002Dx"},
        )
        labels = stream_usage.agent_rows((record,), prefix="team")[0].labels
        assert labels == {"team.run_id": "run one", "team.instance": "i-x"}

    def test_reading_does_not_mutate_the_received_maps(self):
        record = _record(
            {"event.name": "api_request", "session.id": "s-1", "team.k": "a" + NUL + "002Cb"},
            {"team.note": "x" + NUL + "0020y"},
        )
        before = (dict(record.record_attrs), dict(record.resource_attrs))
        for prefix in ("team", None, "other"):
            stream_usage.agent_rows((record,), prefix=prefix)
            stream_usage.agent_rows((record,), (("team.note", "x y"),), prefix=prefix)
            _report((record,))
        assert (record.record_attrs, record.resource_attrs) == before


class TestRowsGroupedByShownValue:
    def test_equivalent_shown_values_share_one_row(self):
        delivered = _noted(
            "two" + NUL + "0020words", model="m-a", input_tokens=3, output_tokens=1,
            cache_read_tokens=5, cache_creation_tokens=7, duration_ms=5,
        )
        typed = _noted(
            "two words", on="record", model="m-b", input_tokens=4, output_tokens=2,
            cache_read_tokens=6, cache_creation_tokens=8, duration_ms=6,
        )
        rows = stream_usage.agent_rows((delivered, typed), prefix="team")
        assert len(rows) == 1
        row = rows[0]
        assert row.request_count == 2
        assert row.labels == {"team.note": "two words"}
        assert (row.input_tokens, row.output_tokens) == (7, 3)
        assert (row.cache_read_tokens, row.cache_creation_tokens) == (11, 15)
        assert row.cost_usd == pytest.approx(0.5)
        assert row.duration_ms == 11
        assert row.models == ("m-a", "m-b")

    def test_rows_with_different_shown_values_or_keys_stay_apart(self):
        values = (_noted("a"), _noted("b"), _noted("a" + NUL + "0020b"), _noted("a b", on="record"))
        assert len(stream_usage.agent_rows(values, prefix="team")) == 3
        other_key = _record(
            {"event.name": "api_request", "session.id": "s-1", "team.other": "x"}
        )
        assert len(stream_usage.agent_rows((_noted("x"), other_key), prefix="team")) == 2
        unlabelled = _record({"event.name": "api_request", "session.id": "s-1"})
        assert len(stream_usage.agent_rows((_noted("x"), unlabelled), prefix="team")) == 2

    @pytest.mark.parametrize(
        "field", ["session.id", "workflow.run_id", "query_source", "agent.name"]
    )
    def test_rows_that_differ_in_an_identity_field_stay_apart(self, field):
        first = _noted("two words", **{field: "one"})
        second = _noted("two" + NUL + "0020words", **{field: "two"})
        assert len(stream_usage.agent_rows((first, second), prefix="team")) == 2


class TestWhereSelectsByShownValue:
    @pytest.mark.parametrize(
        ("operand", "session"),
        [
            ("two words", "s-encoded"),
            ('a,b;c"d=e', "s-punct"),
            ("plain", "s-plain"),
        ],
    )
    def test_where_selects_a_label_by_its_typed_value(self, operand, session):
        where = (("team.note", operand),)
        rows = stream_usage.agent_rows(_g_records(), where, prefix="team")
        assert _sessions(rows) == [session]
        selected = stream_usage.api_request_records(_g_records(), where, prefix="team")
        assert [r.record_attrs["session.id"] for r in selected] == [session]

    def test_where_does_not_match_the_received_form(self):
        received = "two" + NUL + "0020words"
        for operand in (received, "two%000020words"):
            rows = stream_usage.agent_rows(_g_records(), (("team.note", operand),), prefix="team")
            assert rows == ()

    def test_a_missing_key_never_matches_none(self):
        unlabelled = _record({"event.name": "api_request", "session.id": "s-1"})
        rows = stream_usage.agent_rows((unlabelled,), (("team.note", "None"),), prefix="team")
        assert rows == ()

    def test_repeated_where_predicates_all_apply(self):
        records = (
            _noted("two" + NUL + "0020words", session="s-1", speed="fast"),
            _noted("two" + NUL + "0020words", session="s-2", speed="slow"),
        )
        where = (("team.note", "two words"), ("speed", "fast"))
        assert _sessions(stream_usage.agent_rows(records, where, prefix="team")) == ["s-1"]

    def test_where_outside_the_prefix_compares_as_received(self):
        delivered = "two" + NUL + "0020words"
        records = _g_records()
        # No prefix: no attribute is a label.
        assert stream_usage.agent_rows(records, (("team.note", "two words"),)) == ()
        assert _sessions(stream_usage.agent_rows(records, (("team.note", delivered),))) == [
            "s-encoded"
        ]
        # A different prefix: `team.note` is not a label under it.
        assert _sessions(
            stream_usage.agent_rows(records, (("team.note", "plain"),), prefix="other")
        ) == ["s-plain"]
        assert stream_usage.agent_rows(
            records, (("team.note", "two words"),), prefix="other"
        ) == ()

    def test_the_prefix_boundary_is_the_prefix_and_a_dot_exactly(self):
        delivered = "a" + NUL + "0020b"
        near = {"teamx.note": delivered, "Team.note": delivered, "team_note": delivered}
        record = _record({"event.name": "api_request", "session.id": "s-1", **near})
        for key in near:
            assert stream_usage.agent_rows((record,), ((key, "a b"),), prefix="team") == ()
            assert len(stream_usage.agent_rows((record,), ((key, delivered),), prefix="team")) == 1

    def test_a_non_label_value_holding_a_delivered_escape_stays_raw(self):
        delivered = "a" + NUL + "0020b"
        record = _noted("x", query_source=delivered)
        assert stream_usage.agent_rows((record,), (("query_source", "a b"),), prefix="team") == ()
        assert len(
            stream_usage.agent_rows((record,), (("query_source", delivered),), prefix="team")
        ) == 1

    def test_numeric_and_boolean_filter_coercion_is_as_before(self):
        records = (_noted(7, session="s-int"), _noted(True, session="s-bool"))
        assert _sessions(
            stream_usage.agent_rows(records, (("team.note", "7"),), prefix="team")
        ) == ["s-int"]
        assert _sessions(
            stream_usage.agent_rows(records, (("team.note", "True"),), prefix="team")
        ) == ["s-bool"]


class TestCompareReadsShownValues:
    def test_compare_counts_a_label_by_its_typed_value(self):
        result = stream_usage.compare(
            _g_records(), "team.note", "two words", "plain", prefix="team"
        )
        assert result.a.value == "two words"
        assert result.a.run_count == 1
        assert result.a.totals.cost_usd == pytest.approx(0.25)
        assert result.b.run_count == 1

        punct = stream_usage.compare(
            _g_records(), "team.note", 'a,b;c"d=e', "plain", prefix="team"
        )
        assert punct.a.run_count == 1
        assert punct.a.value == 'a,b;c"d=e'

    def test_compare_does_not_match_the_received_form_of_a_label(self):
        result = stream_usage.compare(
            _g_records(), "team.note", "two" + NUL + "0020words", "plain", prefix="team"
        )
        assert result.a is None
        assert result.b is not None

    def test_compare_counts_a_run_by_the_shown_run_id(self):
        records = (
            _noted("x", session="s-1", on="resource", **{"team.run_id": "run one"}),
            _record(
                {"event.name": "api_request", "session.id": "s-2", "cost_usd": 0.25,
                 "team.arm": "A"},
                {"team.run_id": "run" + NUL + "0020one"},
            ),
            _record(
                {"event.name": "api_request", "session.id": "s-3", "cost_usd": 0.25,
                 "team.arm": "A", "team.run_id": "run one"},
                {},
            ),
        )
        result = stream_usage.compare(records, "team.arm", "A", "B", prefix="team")
        assert result.a.run_count == 1
        assert result.a.totals.cost_usd == pytest.approx(0.5)

    def test_record_run_id_outranks_the_resource_and_session_is_the_fallback(self):
        records = (
            _record(
                {"event.name": "api_request", "session.id": "s-1", "team.arm": "A",
                 "team.run_id": "run one"},
                {"team.run_id": "ignored" + NUL + "0020x"},
            ),
            _record(
                {"event.name": "api_request", "session.id": "s-2", "team.arm": "A"},
                {},
            ),
            _record(
                {"event.name": "api_request", "session.id": "s-2", "team.arm": "A"},
                {},
            ),
        )
        result = stream_usage.compare(records, "team.arm", "A", "B", prefix="team")
        assert result.a.run_count == 2

    def test_repeated_where_constrains_both_sides(self):
        records = (
            _noted("two" + NUL + "0020words", session="s-1", speed="fast"),
            _noted("two" + NUL + "0020words", session="s-2", speed="slow", cost_usd=9.0),
            _noted("plain", session="s-3", speed="fast", cost_usd=7.0),
        )
        where = (("speed", "fast"), ("team.note", "two words"))
        result = stream_usage.compare(
            records, "team.note", "two words", "plain", where, prefix="team"
        )
        assert result.a.run_count == 1
        assert result.a.totals.cost_usd == pytest.approx(0.25)
        assert result.b is None

    def test_compare_outside_the_prefix_stays_raw(self):
        delivered = "two" + NUL + "0020words"
        records = _g_records()
        for prefix in (None, "other"):
            raw = stream_usage.compare(records, "team.note", delivered, "plain", prefix=prefix)
            assert raw.a.run_count == 1
            typed = stream_usage.compare(records, "team.note", "two words", "plain", prefix=prefix)
            assert typed.a is None
        # A non-label attribute holding a delivered-shaped value is matched as received.
        record = _noted("x", query_source="a" + NUL + "0020b")
        assert stream_usage.compare(
            (record,), "query_source", "a" + NUL + "0020b", "z", prefix="team"
        ).a.run_count == 1
        assert stream_usage.compare((record,), "query_source", "a b", "z", prefix="team").a is None

    def test_a_request_without_the_attribute_still_belongs_to_none(self):
        unlabelled = _record({"event.name": "api_request", "session.id": "s-1", "cost_usd": 1.0})
        result = stream_usage.compare((unlabelled,), "team.note", "None", "x", prefix="team")
        assert result.a.run_count == 1

    def test_zero_mean_difference_and_ratio_keep_their_arithmetic(self):
        records = (
            _noted("one", session="s-1", cost_usd=0.0),
            _noted("two" + NUL + "0020words", session="s-2", cost_usd=0.5),
        )
        result = stream_usage.compare(records, "team.note", "one", "two words", prefix="team")
        assert result.diff == pytest.approx(0.5)
        assert result.ratio is None
        same = stream_usage.compare(records, "team.note", "one", "one", prefix="team")
        assert same.diff == 0 and same.a.run_count == same.b.run_count == 1


class TestLibraryContractForShownValues:
    def test_raw_attr_and_existing_two_argument_selection_are_unchanged(self):
        record = _noted("two" + NUL + "0020words")
        assert stream_usage._attr(record, "team.note") == "two" + NUL + "0020words"
        with pytest.raises(dataclasses.FrozenInstanceError):
            record.record_attrs = {}  # type: ignore[misc]
        records = _g_records()
        received = (("team.note", "two" + NUL + "0020words"),)
        assert [r.record_attrs["session.id"] for r in stream_usage.api_request_records(
            records, received
        )] == ["s-encoded"]
        assert stream_usage.api_request_records(records, (("team.note", "two words"),)) == ()

    def test_prefix_keyword_selects_by_shown_value(self):
        records = _g_records()
        where = (("team.note", "two words"),)
        selected = stream_usage.api_request_records(records, where, prefix="team")
        assert [r.record_attrs["session.id"] for r in selected] == ["s-encoded"]
        assert _sessions(stream_usage.agent_rows(records, where, prefix="team")) == ["s-encoded"]
        result = stream_usage.compare(
            records, "team.note", "two words", "plain", where, prefix="team"
        )
        assert result.a.run_count == 1 and result.b is None

    def test_prefix_keyword_is_keyword_only_and_defaults_to_no_prefix(self):
        with pytest.raises(TypeError):
            stream_usage.api_request_records(_g_records(), (), "team")  # type: ignore[misc]
        records = _g_records()
        assert stream_usage.api_request_records(records) == stream_usage.api_request_records(
            records, (), prefix=None
        )
