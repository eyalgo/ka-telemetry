"""Verify stream read model projection."""

from __future__ import annotations

from test_stream_read import (
    _BIG,
    _FakeHandle,
    _FakePath,
    _MISSING,
    _MODEL_POLICIES,
    _STRUCTURED_LIST,
    _STRUCTURED_OBJECT,
    _agents_stream,
    _attempt_over,
    _completed,
    _default_reader,
    _fake_reader,
    _inputs,
    _log_line,
    _models_by_session,
    _original_in,
    _outcome,
    _pair,
    _record_of,
    _request,
    _stream_in,
    _stream_read,
    _watch_scratch,
    collision_store,
    errno,
    pytest,
    stream_usage,
)


def test_the_default_attempt_is_unchanged(tmp_path):
    structured = _stream_in(tmp_path, "structured", [[_request("A", model=_STRUCTURED_LIST)]])
    with _attempt_over(structured) as attempt:
        assert _outcome(attempt.original)[:2] == ("raised", TypeError)
    scalar = _stream_in(tmp_path, "scalar", [[_request("A", model=7)]])
    with _attempt_over(scalar) as attempt:
        assert _models_by_session(attempt.original()) == {"A": (7,)}


def test_an_unknown_policy_is_refused(tmp_path):
    reader = _stream_in(tmp_path, "any", [[_request("A")]])
    for refused in ("agents", "AGENTS-TEXT", "", 7):
        with pytest.raises(ValueError, match="model_policy must be one of"):
            with _attempt_over(reader, model_policy=refused):
                pass
    policies = _stream_read._ModelPolicy
    assert [policy.value for policy in policies] == list(_MODEL_POLICIES)
    for accepted in (*_MODEL_POLICIES, *policies):
        with _attempt_over(reader, model_policy=accepted) as attempt:
            assert attempt.original().report is not None


def test_agents_json_view_drops_structured_models_and_keeps_text_and_scalars(tmp_path):
    entries = [
        [_request("A", model=_STRUCTURED_LIST), _request("B", model=_STRUCTURED_OBJECT)],
        [
            _request("C", model="m", cost_usd=0.1),
            _request("C", model=_STRUCTURED_LIST, cost_usd=0.1),
        ],
        [
            _request("D", model=7, cost_usd=0.2),
            _request("D", model=_STRUCTURED_OBJECT, cost_usd=0.2),
        ],
    ]
    edited = [
        [_request("A", model=_MISSING), _request("B", model=_MISSING)],
        [_request("C", model="m", cost_usd=0.1), _request("C", model=_MISSING, cost_usd=0.1)],
        [_request("D", model=7, cost_usd=0.2), _request("D", model=_MISSING, cost_usd=0.2)],
    ]
    projected = _original_in(tmp_path, "projected", entries, "agents-json")
    assert _models_by_session(projected) == {"A": (), "B": (), "C": ("m",), "D": (7,)}
    assert [row.request_count for row in projected.report.rows if row.session_id == "C"] == [2]
    assert repr(projected) == repr(_original_in(tmp_path, "edited", edited))


def test_agents_text_view_also_drops_scalar_models_on_selected_records(tmp_path):
    entries = [
        [_request("A", model=7), _request("B", model=True, cost_usd=0.25)],
        [_request("C", model=2.5, cost_usd=0.2), _request("E", model="m", cost_usd=0.1)],
        [_request("F", model=_STRUCTURED_LIST, cost_usd=0.05)],
    ]
    edited = [
        [_request("A", model=_MISSING), _request("B", model=_MISSING, cost_usd=0.25)],
        [_request("C", model=_MISSING, cost_usd=0.2), _request("E", model="m", cost_usd=0.1)],
        [_request("F", model=_MISSING, cost_usd=0.05)],
    ]
    projected = _original_in(tmp_path, "projected", entries, "agents-text")
    assert _models_by_session(projected) == {
        "A": (), "B": (), "C": (), "E": ("m",), "F": ()
    }
    assert repr(projected) == repr(_original_in(tmp_path, "edited", edited))
    kept = _original_in(tmp_path, "json", entries[:2], "agents-json")
    assert _models_by_session(kept) == {"A": (7,), "B": (True,), "C": (2.5,), "E": ("m",)}


def test_agents_text_view_keeps_scalar_models_on_records_the_where_does_not_select():
    projection = _stream_read._ModelProjection(
        "agents-text", where=(("session.id", "G"),), prefix=None
    , bindings=_inputs())
    unselected = _record_of(_request("A", model=7))
    selected = _record_of(_request("G", model=7))
    assert projection(unselected) is unselected
    assert "model" not in projection(selected).record_attrs
    structured = _record_of(_request("A", model=_STRUCTURED_LIST))
    assert "model" not in projection(structured).record_attrs  # a structured model goes everywhere


def test_check_view_matches_the_json_view(tmp_path):
    entries = [
        [
            _request("A", model=_STRUCTURED_LIST),
            _request("G", model="m", cost_usd=0.25),
            _request("N", model=7, cost_usd=0.1),
        ]
    ]
    for name, options in (("whole", {}), ("filtered", {"where": (("session.id", "G"),)})):
        checked = _original_in(tmp_path, f"check-{name}", entries, "check", **options)
        as_json = _original_in(tmp_path, f"json-{name}", entries, "agents-json", **options)
        assert repr(checked) == repr(as_json)
        assert all(
            not isinstance(model, (list, dict))
            for row in checked.report.rows
            for model in row.models
        )
    whole = _original_in(tmp_path, "check-models", entries, "check")
    assert _models_by_session(whole) == {"A": (), "G": ("m",), "N": (7,)}


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_session_with_text_and_scalar_models_in_one_row_keeps_its_scalars_in_every_policy(
    tmp_path, policy
):
    with_structured = [
        [_request("A", model="m"), _request("A", model=7), _request("A", model=_STRUCTURED_LIST)]
    ]
    edited = [
        [_request("A", model="m"), _request("A", model=7), _request("A", model=_MISSING)]
    ]

    def recovered(name, entries, model_policy):
        reader = _stream_in(tmp_path, name, entries)
        options = {} if model_policy is None else {"model_policy": model_policy}
        with _attempt_over(reader, **options) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            return attempt.recover(for_check=policy == "check")

    got = recovered("projected", with_structured, policy)
    expected = recovered("edited", edited, None)
    assert got is not None and expected is not None
    assert [(item.session_id, item.models_not_compared) for item in got.left_out] == [("A", True)]
    assert got.left_out == expected.left_out
    assert repr(got.result) == repr(expected.result)


def test_text_and_scalar_models_in_different_rows_are_not_the_exception(tmp_path):
    entries = [
        [
            _request("A", agent="a1", model="m", cost_usd=0.5),
            _request("A", agent="a2", model=7, cost_usd=0.25),
            _request("A", agent="a2", model=_STRUCTURED_LIST, cost_usd=0.25),
        ]
    ]
    reader = _stream_in(tmp_path, "text", entries)
    with _attempt_over(reader, model_policy="agents-text") as attempt:
        result = attempt.original()
        assert attempt.recover() is None  # nothing is left out
    assert {row.agent_name: row.models for row in result.report.rows} == {"a1": ("m",), "a2": ()}
    kept = _stream_in(tmp_path, "json", entries)
    with _attempt_over(kept, model_policy="agents-json") as attempt:
        rows = {row.agent_name: row.models for row in attempt.original().report.rows}
    assert rows == {"a1": ("m",), "a2": (7,)}


def test_the_exception_is_decided_on_the_unprefixed_row(tmp_path):
    entries = [
        [
            _request("A", model="m", **{"team.name": "alpha"}),
            _request("A", model=7, **{"team.name": "beta"}),
        ]
    ]

    def recovered(name, **options):
        reader = _stream_in(tmp_path, name, entries)
        with _attempt_over(reader, prefix="team", **options) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", TypeError)
            return attempt.recover()

    got = recovered("projected", model_policy="agents-text")
    expected = recovered("legacy")
    assert [item.session_id for item in got.left_out] == ["A"]
    assert repr(got) == repr(expected)


def test_the_projection_precedes_selection_and_comparison(tmp_path):
    entries = [[_request("A", model=7, cost_usd=0.5), _request("G", model="m", cost_usd=0.25)]]
    cases = {
        "agents-text": {"7": (), "m": ("G",)},
        "agents-json": {"7": ("A",), "m": ("G",)},
    }
    for policy, selected in cases.items():
        for model, sessions in selected.items():
            result = _original_in(
                tmp_path, f"{policy}-{model}", entries, policy, where=(("model", model),)
            )
            assert tuple(row.session_id for row in result.report.rows) == sessions
    compared = {}
    for policy in cases:
        result = _original_in(
            tmp_path, f"compare-{policy}", entries, policy, comparison=("model", "7", "m")
        )
        compare = result.report.compare
        compared[policy] = (compare.a is not None, compare.b.run_count)
    assert compared == {"agents-text": (False, 1), "agents-json": (True, 1)}


@pytest.mark.parametrize("options", [{}, {"where": (("session.id", "C"),)}], ids=str)
@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_projection_reaches_recovery_and_the_whole_session_rows(tmp_path, policy, options):
    entries = [_pair("B", cost_usd=_BIG), [_request("C", model=_STRUCTURED_LIST, cost_usd=0.25)]]
    edited = [_pair("B", cost_usd=_BIG), [_request("C", model=_MISSING, cost_usd=0.25)]]
    for_check = policy == "check"

    def recovered(name, stream, model_policy):
        reader = _stream_in(tmp_path, name, stream)
        extra = {} if model_policy is None else {"model_policy": model_policy}
        with _attempt_over(reader, **options, **extra) as attempt:
            assert _outcome(attempt.original)[:2] == ("raised", OverflowError)
            return attempt.recover(for_check=for_check)

    got = recovered("projected", entries, policy)
    expected = recovered("edited", edited, None)
    assert {item.session_id for item in got.left_out} == {
        item.session_id for item in expected.left_out
    }
    assert repr(got.result) == repr(expected.result)
    assert _models_by_session(got.result) == {"C": ()}


def test_nothing_is_mutated_and_other_records_are_untouched(tmp_path):
    projection = _stream_read._ModelProjection("agents-text", where=(), prefix=None, bindings=_inputs())
    request = _record_of(
        _request("A", model=_STRUCTURED_LIST), resource={"model": ["resource"], "host": "h"}
    )
    before = (dict(request.record_attrs), request.resource_attrs, dict(request.resource_attrs))
    projected = projection(request)
    assert projected is not request and "model" not in projected.record_attrs
    assert projected.resource_attrs is request.resource_attrs
    after = (dict(request.record_attrs), request.resource_attrs, dict(request.resource_attrs))
    assert after == before
    assert {key: value for key, value in request.record_attrs.items() if key != "model"} == dict(
        projected.record_attrs
    )

    other = _record_of(_completed("A", model=_STRUCTURED_LIST), {"event.name": "other", "model": 7})
    assert projection(other) is other
    resource_only = _record_of(_request("A", model=_MISSING), resource={"model": 7})
    assert projection(resource_only) is resource_only

    lines = [
        _log_line(_request("A", model=_STRUCTURED_LIST)),
        "garbage {",
        _log_line(_completed("A")),
    ]
    reader = _agents_stream(tmp_path, lines)
    with _attempt_over(reader, model_policy="agents-text") as attempt:
        attempt.original()
        assert list(attempt.replay()) == lines


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_a_record_with_an_unhashable_row_key_fails_where_it_failed_before(tmp_path, policy):
    unhashable = {"stringValue": ["s"]}
    entries = [
        [_request("A", model=_STRUCTURED_LIST)],
        [_request(unhashable, model=_STRUCTURED_LIST)],
    ]
    lines = [_log_line(*entry) for entry in entries]  # `_stream_lines` would hash the key
    (tmp_path / "legacy").mkdir()
    (tmp_path / "projected").mkdir()
    with _attempt_over(_agents_stream(tmp_path / "legacy", lines)) as attempt:
        expected = _outcome(attempt.original)
    reader = _agents_stream(tmp_path / "projected", lines)
    with _attempt_over(reader, model_policy=policy) as attempt:
        assert _outcome(attempt.original) == expected
        assert attempt.recover(for_check=policy == "check") is None
    assert expected[:2] == ("raised", TypeError)
    projection = _stream_read._ModelProjection(policy, where=(), prefix=None, bindings=_inputs())
    projected = projection(_record_of(_request(unhashable, model=_STRUCTURED_LIST)))
    assert "model" not in projected.record_attrs


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_an_unread_source_gives_its_state_and_no_report(tmp_path, policy):
    cases = {
        "open": (
            _FakePath(open_error=PermissionError(13, "Permission denied")),
            stream_usage.ReadState.UNOPENABLE,
            "Permission denied",
        ),
        "mid-read": (
            _FakePath(_FakeHandle([b"{}\n"], read_error=OSError(errno.EIO, "io"))),
            stream_usage.ReadState.UNOPENABLE,
            "io",
        ),
    }
    for name, (path, state, reason) in cases.items():
        with _attempt_over(_fake_reader(path), model_policy=policy) as attempt:
            result = attempt.original()
            assert attempt.recover(for_check=policy == "check") is None
        assert (result.state, result.report, result.reason) == (state, None, reason), name
    with _attempt_over(_default_reader(tmp_path / "nowhere"), model_policy=policy) as attempt:
        result = attempt.original()
    assert (result.state, result.report) == (stream_usage.ReadState.NOTHING_RECEIVED, None)


@pytest.mark.parametrize("policy", _MODEL_POLICIES)
def test_the_source_is_read_once_and_the_scratch_is_removed_on_every_exit(
    tmp_path, monkeypatch, policy
):
    made = _watch_scratch(monkeypatch)
    seen = []
    original = stream_usage.Files._fold_outcome

    def spy(self, path, new_fold):
        seen.append(getattr(path, "name", None))
        return original(self, path, new_fold)

    monkeypatch.setattr(stream_usage.Files, "_fold_outcome", spy)
    entries = [_pair("B", cost_usd=_BIG), [_request("C", model=_STRUCTURED_LIST)]]
    reader = _stream_in(tmp_path, "stream", entries)
    with _attempt_over(reader, model_policy=policy) as attempt:
        _outcome(attempt.original)
        _outcome(lambda: attempt.original(totals_mode="text"))
        _outcome(lambda: attempt.original(totals_mode="json"))
        assert attempt.recover(totals_mode="text") is not None
        assert attempt.recover(for_check=True, totals_mode="json") is not None
        assert made[-1].is_dir()
    assert seen == ["logs.jsonl", "metrics.jsonl"]
    assert not made[-1].exists()

    unread = _default_reader(tmp_path / "nowhere")
    with _attempt_over(unread, model_policy=policy) as attempt:
        assert attempt.original().report is None
    assert not made[-1].exists()

    with pytest.raises(RuntimeError, match="body"):
        with _attempt_over(reader, model_policy=policy):
            raise RuntimeError("body")
    assert not made[-1].exists()

    late = _FakePath(_FakeHandle([_log_line(_request("A")).encode() + b"\n"],
                                 read_error=OSError(errno.EIO, "io")))
    with _attempt_over(_fake_reader(late), model_policy=policy) as attempt:
        result = attempt.original()
    assert result.report is None and result.reason == "io"
    assert not made[-1].exists()
