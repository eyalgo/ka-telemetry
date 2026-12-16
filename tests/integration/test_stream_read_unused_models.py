"""Verify stream read unused models."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _MISSING,
    _MODEL_POLICIES,
    _SIDES,
    _STRUCTURED_LIST,
    _STRUCTURED_OBJECT,
    _attempt_over,
    _default_reader,
    _log_line,
    _not_used,
    _original_in,
    _outcome,
    _pair,
    _request,
    _stream_in,
    _write_stream,
    collision_store,
    pytest,
)


@pytest.mark.parametrize("policy", ["agents-json", "check"])
def test_agents_json_names_a_session_for_a_structured_model_only(tmp_path, policy):
    entries = [
        [
            _request("A", model=7, cost_usd=0.1),
            _request("N", model=True, cost_usd=0.1),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.1),
            _request("C", model=_STRUCTURED_OBJECT, cost_usd=0.1),
            _request("T", model="m", cost_usd=0.1),
        ]
    ]
    assert _not_used(tmp_path, "any", entries, policy) == ("B", "C")


def test_agents_text_names_a_session_for_a_scalar_or_a_structured_model_on_a_selected_record(
    tmp_path,
):
    entries = [
        [
            _request("A", model=7, cost_usd=0.5),
            _request("A", model=_MISSING, cost_usd=0.25),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.5),
            _request("C", model=True, cost_usd=0.5),
            _request("T", model="m", cost_usd=0.5),
        ]
    ]
    assert _not_used(tmp_path, "all", entries, "agents-text") == ("A", "B", "C")
    cases = {
        (("cost_usd", "0.5"),): ("A", "B", "C"),
        (("cost_usd", "0.25"),): (),  # the 7 sits on a record the --where does not select
        (("session.id", "T"),): (),  # nor does the structured model, nor the boolean
        (("session.id", "A"),): ("A",),
    }
    for index, (where, expected) in enumerate(cases.items()):
        assert _not_used(tmp_path, f"where{index}", entries, "agents-text", where=where) == expected
    json_view = _not_used(tmp_path, "json", entries, "agents-json", where=(("session.id", "A"),))
    assert json_view == ()  # a scalar is used in the other forms


def test_a_where_on_the_removed_model_selects_nothing_and_names_nobody(tmp_path):
    """CP-805 and CP-809: the report is the one for the file with the unused models removed, so a
    `--where` on the model value selects no record whose model was removed. Such a session has no
    request the report counts, and it is not named."""
    entries = [
        [
            _request("A", model=7, cost_usd=0.5),
            _request("B", model=_STRUCTURED_LIST, cost_usd=0.5),
            _request("G", model="m", cost_usd=0.25),
        ]
    ]
    cases = [
        ("agents-text", "7", ()),
        ("agents-text", "['m']", ()),
        ("agents-json", "['m']", ()),
        ("agents-json", "7", ("A",)),  # a scalar is used in JSON, so the record stays selected
    ]
    for index, (policy, model, shown) in enumerate(cases):
        where = (("model", model),)
        assert _not_used(tmp_path, f"names{index}", entries, policy, where=where) == ()
        result = _original_in(tmp_path, f"rows{index}", entries, policy, where=where)
        assert tuple(row.session_id for row in result.report.rows) == shown


def test_check_names_a_session_for_a_structured_model_whatever_the_where(tmp_path):
    entries = [
        [_request("A", model=_STRUCTURED_LIST), _request("G", model="m", cost_usd=0.25)],
        [_request("N", model=7, cost_usd=0.25)],
    ]
    assert _not_used(tmp_path, "check", entries, "check") == ("A",)
    # `check` has no `--where`: the attempt is given none, and a stray one is not a scope for it.
    assert _not_used(tmp_path, "json", entries, "agents-json", where=(("session.id", "G"),)) == ()


def test_repeated_models_rows_and_records_give_one_identity(tmp_path):
    entries = [
        [
            _request("A", agent="a1", model=_STRUCTURED_LIST),
            _request("A", agent="a1", model=_STRUCTURED_LIST),
            _request("A", agent="a2", model=_STRUCTURED_OBJECT),
            _request("A", agent="a3", model={"stringValue": [1, 2]}),
            _request("A", agent="a3", model=7),
        ],
        [_request("A", agent="a1", model=_STRUCTURED_OBJECT)],
    ]
    for policy in _MODEL_POLICIES:
        assert _not_used(tmp_path, policy, entries, policy) == ("A",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_an_excluded_session_is_not_named(tmp_path, policy):
    entries = [
        _pair("B", model=_STRUCTURED_LIST, cost_usd=_BIG),
        [
            _request("E", model="m"),
            _request("E", model=7),
            _request("E", model=_STRUCTURED_LIST),
        ],
        [_request("C", model=_STRUCTURED_LIST, cost_usd=0.25)],
    ]
    assert _not_used(tmp_path, "mixed", entries, policy, recovering=True) == ("C",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_session_with_no_session_id_is_named_as_none(tmp_path, policy):
    entries = [[_request(_MISSING, model=_STRUCTURED_LIST)]]
    named = _not_used(tmp_path, "none", entries, policy)
    assert named == (None,) and named[0] is None and named != ("None",)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_identities_are_ordered_by_printed_text_and_stay_native(tmp_path, policy):
    def named(name, *sessions):
        entries = [[_request(session, model=_STRUCTURED_LIST) for session in sessions]]
        return _not_used(tmp_path, name, entries, policy)

    # A report cannot hold a number and a text session together (the metrics check sorts them), so
    # the native identities are tried in streams of one kind each.
    numbers = named("numbers", 2, 10, 3)
    assert numbers == (10, 2, 3) and {type(identity) for identity in numbers} == {int}
    texts = named("texts", "B", None, "A", "10", "2")
    assert texts == ("10", "2", "A", "B", None) and texts[-1] is None
    assert named("none-first", None, "None") == (None, "None")  # equal text: arrival order
    assert named("text-first", "None", None) == ("None", None)


def test_the_tuple_follows_the_report_last_produced(tmp_path):
    listed = _STRUCTURED_LIST
    requests = [[_request("A", model=listed), _request("C", model=listed)]]
    reader = _stream_in(tmp_path, "succeeds", requests)
    with _attempt_over(reader, model_policy="agents-json") as attempt:
        assert attempt.models_not_used == ()  # nothing has been read
        attempt.original()
        assert attempt.models_not_used == ("A", "C")
    assert attempt.models_not_used == ()  # closed

    excluded = [_pair("B", model=listed, cost_usd=_BIG), [_request("A", model=listed)]]
    reader = _stream_in(tmp_path, "excludes", excluded)
    with _attempt_over(reader, model_policy="agents-json") as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
        assert attempt.models_not_used == ()  # no report was produced
        assert attempt.recover() is not None
        assert attempt.models_not_used == ("A",)
    assert attempt.models_not_used == ()

    together = [
        [_request("A", agent="x", cost_usd=_BIG, model=listed)],
        [_request("B", agent="x", cost_usd=_BIG, model=listed)],
        [_request("C", agent="y", cost_usd=0.25, model=listed)],
    ]
    reader = _stream_in(tmp_path, "nothing-to-exclude", together)
    with _attempt_over(reader, model_policy="agents-json", comparison=_SIDES) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
        assert attempt.recover(totals_mode="json") is None
        assert attempt.models_not_used == ()
        assert attempt.original(totals_mode="json").report is not None
        assert attempt.models_not_used == ("A", "B", "C")

    with _attempt_over(_default_reader(tmp_path / "nowhere"), model_policy="check") as attempt:
        assert attempt.original().report is None
        assert attempt.models_not_used == ()


def test_nothing_is_named_without_a_policy(tmp_path):
    reader = _stream_in(tmp_path, "legacy", [[_request("A", model=7)]])
    with _attempt_over(reader) as attempt:
        attempt.original()
        assert attempt.models_not_used == ()


def test_no_raw_model_value_is_in_the_identities(tmp_path):
    secret = "claude-secret-model"
    entries = [
        [
            _request("A", model={"stringValue": [secret]}),
            _request("B", model={"stringValue": {"n": secret}}),
            _request("C", model=7),
        ]
    ]
    for policy in _MODEL_POLICIES:
        named = _not_used(tmp_path, policy, entries, policy)
        assert named in {("A", "B"), ("A", "B", "C")}
        assert secret not in repr(named) and all(isinstance(item, str) for item in named)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_evidence_does_not_grow_with_the_record_count(tmp_path, policy):
    import tracemalloc

    line = _log_line(
        _request("s1", model=_STRUCTURED_LIST, cost_usd=0.5),
        _request("s1", agent="a2", model=7),
        _request("s2", agent="a3", model="m"),
    )

    def peak(count):
        _write_stream(tmp_path, [line] * count)
        tracemalloc.start()
        try:
            with _attempt_over(_default_reader(tmp_path), model_policy=policy) as attempt:
                attempt.original()
                assert attempt.models_not_used == ("s1",)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = peak(2_000), peak(20_000)
    assert large <= 1.5 * small, (small, large)
