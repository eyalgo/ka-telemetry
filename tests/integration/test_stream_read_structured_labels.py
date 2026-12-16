"""Verify stream read structured labels."""

from __future__ import annotations

from test_stream_read import (
    _FakeHandle,
    _FakePath,
    _GROUP_POLICIES,
    _LABEL_LIST,
    _LABEL_OBJECT,
    _NOT_STRUCTURED_LABELS,
    _OVERFLOWING_B,
    _VALUE_ENVELOPES,
    _attempt_over,
    _attributes,
    _fake_reader,
    _group_lines,
    _group_options,
    _group_reader,
    _inputs,
    _log_line,
    _outcome,
    _read_labels,
    _record_of,
    _request,
    _single_row,
    _stream_read,
    _without_structured_labels,
    collision_store,
    errno,
    json,
    pytest,
    stream_usage,
)


def test_the_option_off_reads_a_structured_label_as_it_always_did(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST}))]
    for off in ({}, {"omit_structured_group_keys": False}):
        reader = _group_reader(tmp_path, lines)
        with _attempt_over(reader, prefix="team", omit_structured_row_keys=True, **off) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            assert attempt.labels_not_used() == ()


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_label_on_the_record_is_read_as_absent(tmp_path, policy, held):
    lines = _group_lines(
        [[_request("A", cost_usd=0.5, **{"team.a": held}), _request("A", cost_usd=0.25)]]
    )
    report, labels = _read_labels(tmp_path, lines, policy=policy, prefix="team")
    row = _single_row(report)
    assert (row.request_count, row.cost_usd, row.labels) == (2, 0.75, {})
    assert labels == ("team.a",)


@pytest.mark.parametrize("policy", _GROUP_POLICIES)
@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_label_on_the_resource_only_is_read_as_absent(tmp_path, policy, held):
    lines = [
        _log_line(_request("A", cost_usd=0.5), _request("A", cost_usd=0.25), resource={"team.a": held})
    ]
    report, labels = _read_labels(tmp_path, lines, policy=policy, prefix="team")
    row = _single_row(report)
    assert (row.request_count, row.cost_usd, row.labels) == (2, 0.75, {})
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_structured_record_label_over_a_good_resource_label_does_not_fall_back_to_the_resource(
    tmp_path, held
):
    lines = [_log_line(_request("A", **{"team.a": held}), resource={"team.a": "from-resource"})]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {}
    assert "from-resource" not in repr(report)
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", [_LABEL_LIST, _LABEL_OBJECT])
def test_a_good_record_label_over_a_structured_resource_label_is_kept(tmp_path, held):
    lines = [_log_line(_request("A", **{"team.a": "rec"}), resource={"team.a": held})]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {"team.a": "rec"}
    assert labels == ()


@pytest.mark.parametrize(
    ("prefix", "key", "attribute"),
    [("session", "session.id", "session_id"), ("agent", "agent.name", "agent_name")],
)
def test_a_prefix_that_makes_a_row_key_also_a_label_never_lets_the_resource_value_resurface(
    tmp_path, prefix, key, attribute
):
    request = _request("A", cost_usd=0.5)
    request[key] = _LABEL_LIST
    lines = [_log_line(request, resource={key: "from-resource"})]
    report, _ = _read_labels(tmp_path, lines, prefix=prefix)
    row = _single_row(report)
    assert getattr(row, attribute) is None  # the row-key edit's own removal, as it is today
    assert "from-resource" not in repr(report)


def test_only_the_structured_labels_are_removed_from_a_record_with_good_ones(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST, "team.b": "t", "org.x": _LABEL_LIST}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {"team.b": "t"}
    assert labels == ("team.a",)
    kept, _ = _read_labels(tmp_path, lines, prefix="team", where=(("org.x", "['s']"),))
    assert _single_row(kept).request_count == 1  # a label under another prefix is read as received


@pytest.mark.parametrize("envelope", _VALUE_ENVELOPES)
@pytest.mark.parametrize("empty", [[], {}])
def test_an_empty_list_and_an_empty_object_are_structured(tmp_path, envelope, empty):
    lines = [_log_line(_request("A", **{"team.a": {envelope: empty}}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert _single_row(report).labels == {}
    assert labels == ("team.a",)


@pytest.mark.parametrize("held", _NOT_STRUCTURED_LABELS)
def test_numbers_booleans_text_and_absent_values_are_never_removed(tmp_path, held):
    lines = [_log_line(_request("A", **{"team.a": held}))]
    reader = _group_reader(tmp_path, lines)
    with _attempt_over(reader, prefix="team", omit_structured_row_keys=True) as attempt:
        expected = repr(_outcome(attempt.original))
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert repr(("value", report and stream_usage.ReportResult(
        state=stream_usage.ReadState.READ, report=report
    ))) == expected
    assert labels == ()


def test_run_id_label_removed_falls_back_to_the_requests_session_for_runs(tmp_path):
    lines = _group_lines(
        [
            [_request("A", **{"team.run_id": _LABEL_LIST}), _request("A", **{"team.run_id": "r"})],
            [_request("B", **{"team.run_id": _LABEL_OBJECT})],
        ]
    )
    report, labels = _read_labels(
        tmp_path, lines, prefix="team", comparison=("session.id", "A", "B")
    )
    assert (report.compare.a.run_count, report.compare.b.run_count) == (2, 1)  # "A" and "r"; "B"
    assert labels == ("team.run_id",)


def test_where_on_a_removed_label_selects_the_record_for_no_value_and_compare_none_side_does(
    tmp_path,
):
    lines = _group_lines(
        [
            [_request("A", cost_usd=0.5, **{"team.a": _LABEL_LIST})],
            [_request("B", cost_usd=0.25, **{"team.a": "t"})],
        ]
    )
    selected, _ = _read_labels(tmp_path, lines, prefix="team", where=(("team.a", "None"),))
    assert selected.rows == ()
    compared, _ = _read_labels(tmp_path, lines, prefix="team", comparison=("team.a", "None", "t"))
    assert (compared.compare.a.totals.cost_usd, compared.compare.b.totals.cost_usd) == (0.5, 0.25)


def test_a_label_is_not_named_for_a_record_the_where_leaves_out(tmp_path):
    entries = [[_request("A", **{"team.a": _LABEL_LIST})], [_request("B", **{"team.b": "x"})]]
    where = (("session.id", "B"),)
    report, labels = _read_labels(
        tmp_path, _group_lines(entries), prefix="team", where=where
    )
    assert labels == ()
    edited = _group_reader(tmp_path, _group_lines(_without_structured_labels(entries, "team")))
    with _attempt_over(edited, **_group_options(group=False, prefix="team", where=where)) as attempt:
        assert repr(attempt.original().report) == repr(report)


def test_a_label_is_not_named_for_a_left_out_session(tmp_path):
    entries = [
        [_request("A", **{"team.a": _LABEL_LIST, "team.z": _LABEL_LIST})],
        [_request("B", **{"team.a": _LABEL_OBJECT})],
    ]
    lines = _group_lines(entries)
    named = lambda left_out: _read_labels(tmp_path, lines, prefix="team", left_out=left_out)[1]
    assert named(frozenset()) == ("team.a", "team.z")
    assert named(frozenset({"A"})) == ("team.a",)  # also removed from the kept session B
    assert named(frozenset({"A", "B"})) == ()


def test_the_model_view_selection_decides_the_naming(tmp_path):
    lines = [_log_line(_request("A", model=7, **{"team.a": _LABEL_LIST}))]
    where = (("model", "7"),)  # selects the request as received, not once its model is read past
    _, text = _read_labels(tmp_path, lines, policy="agents-text", prefix="team", where=where)
    assert text == ()
    _, kept = _read_labels(tmp_path, lines, policy="agents-json", prefix="team", where=where)
    assert kept == ("team.a",)


def test_labels_come_back_sorted_by_code_point_and_once_each(tmp_path):
    entries = [
        [_request("A", **{"team.é": _LABEL_LIST, "team.a": _LABEL_LIST})],
        [_request("B", **{"team.B": _LABEL_LIST, "team.a": _LABEL_OBJECT})] * 3,
    ]
    _, labels = _read_labels(tmp_path, _group_lines(entries), prefix="team")
    assert labels == ("team.B", "team.a", "team.é")


def test_no_prefix_names_nothing(tmp_path):
    lines = [_log_line(_request("A", **{"team.a": _LABEL_LIST}))]
    report, labels = _read_labels(tmp_path, lines)
    assert _single_row(report).request_count == 1
    assert labels == ()


def test_the_received_record_is_never_altered():
    projection = _stream_read._LabelProjection("team", bindings=_inputs())
    request = _record_of(
        _request("A", **{"team.a": _LABEL_LIST, "team.b": "t"}),
        resource={"team.a": _LABEL_OBJECT, "team.c": "r"},
    )
    before = (dict(request.record_attrs), dict(request.resource_attrs))
    projected = projection(request)
    assert (dict(request.record_attrs), dict(request.resource_attrs)) == before
    assert projected is not request
    assert "team.a" not in projected.record_attrs and "team.a" not in projected.resource_attrs
    assert projected.record_attrs["team.b"] == "t" and projected.resource_attrs["team.c"] == "r"
    untouched = _record_of(_request("A", **{"team.b": "t"}))
    assert projection(untouched) is untouched


def test_snapshots_are_empty_before_a_report_after_close_and_with_the_option_off(tmp_path):
    entries = [[_request("A", **{"team.a": _LABEL_LIST})], _OVERFLOWING_B]
    reader = _group_reader(tmp_path, _group_lines(entries))
    with _attempt_over(reader, **_group_options("agents-text", prefix="team")) as attempt:
        assert attempt.labels_not_used() == ()  # no report yet
        assert _outcome(attempt.original)[0] == "raised"
        assert attempt.labels_not_used() == ()  # the report failed: nothing was produced
        assert attempt.recover() is not None
        first = attempt.labels_not_used()
        assert first == ("team.a",)
        assert attempt.recover() is not None
        assert attempt.labels_not_used() == first  # a repeated recovery names the same
    assert first == ("team.a",)  # the caller's tuple outlives the attempt
    assert attempt.labels_not_used() == ()
    off = _group_reader(tmp_path, _group_lines([[_request("A", **{"team.a": "t"})]]))
    with _attempt_over(off, prefix="team", omit_structured_row_keys=True) as plain:
        plain.original()
        assert plain.labels_not_used() == ()


def test_evidence_from_a_source_read_that_fails_is_discarded(tmp_path):
    good = _log_line(_request("A", **{"team.a": _LABEL_LIST})).encode() + b"\n"
    failing = _FakePath(
        _FakeHandle([good, good], read_error=OSError(errno.EIO, "Input/output error"))
    )
    for policy in _GROUP_POLICIES:
        with _attempt_over(_fake_reader(failing), **_group_options(policy, prefix="team")) as a:
            assert a.original().report is None
            assert a.labels_not_used() == ()
    skipped = json.dumps(
        {
            "body": {
                "resourceLogs": [
                    {
                        "resource": {"attributes": []},
                        "scopeLogs": [
                            {
                                "logRecords": [
                                    {
                                        "attributes": _attributes(
                                            _request("A", **{"team.a": _LABEL_LIST})
                                        )
                                        + [{"key": ["k"], "value": {}}]
                                    }
                                ]
                            }
                        ],
                    }
                ]
            }
        }
    )
    lines = [skipped, _log_line(_request("A", **{"team.b": "t"}))]
    report, labels = _read_labels(tmp_path, lines, prefix="team")
    assert report.skipped_lines == 1
    assert labels == ()  # nothing is named from the line that was skipped


def test_the_new_option_is_refused_by_nobody_else(tmp_path):
    reader = _group_reader(tmp_path, [_log_line(_request("A", **{"team.a": _LABEL_LIST}))])
    for call in (stream_usage.read_report_result, stream_usage.read_report):
        assert _outcome(lambda: call(reader, prefix="team"))[:2] == ("raised", TypeError)
