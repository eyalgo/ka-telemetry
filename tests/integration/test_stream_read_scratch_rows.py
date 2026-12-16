"""Verify stream read scratch rows."""

from __future__ import annotations

from test_stream_read import (
    Path,
    _LinePort,
    _Port,
    _ScratchContext,
    _ScriptedScratchPort,
    _UNHASHABLE,
    _WatchedFiles,
    _assert_same_report,
    _batch_report,
    _default_reader,
    _form_one_oracle,
    _fresh_directory,
    _kind,
    _log_line,
    _lookup_outcome,
    _lookup_over,
    _many_rows,
    _metric_line,
    _oracle_outcome,
    _outcome,
    _random_logs,
    _random_metrics,
    _random_options,
    _read,
    _reader_over,
    _rendered,
    _request,
    _stream_read,
    _write_stream,
    collision_store,
    errno,
    pytest,
    random,
    stream_usage,
)


def test_no_scratch_is_allocated_when_no_ids_are_asked():
    port = _LinePort([_log_line(_request("A"))])
    assert _lookup_over(port, []) == ()
    assert port.scratch_allocations == 0 and port.read_paths == []


def test_scratch_is_gone_after_a_normal_read_and_after_a_failed_one(tmp_path):
    files = _WatchedFiles()
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    count = _stream_read._RESIDENT_ROWS * 3
    _write_stream(tmp_path, _many_rows(count))
    assert stream_usage.agent_session_matches(("A",), reader) == ("A",)
    failing = [*_many_rows(count), *[_log_line(_request("A", agent="x", cost_usd=1e308))] * 2]
    _write_stream(tmp_path, failing)
    # The session is left out for its row, and the lookup answers that, scratch released.
    assert stream_usage.agent_session_matches(("A",), reader) == ()
    assert len(files.directories) == 2
    assert not any(directory.exists() for directory in files.directories)
    # The state past the working set was in the directory while the lookup ran.
    assert all(held for held in files.held_at_close)


def test_a_small_stream_never_needs_the_scratch_directory(tmp_path):
    files = _WatchedFiles()
    _write_stream(tmp_path, _many_rows(3))
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    assert stream_usage.agent_session_matches(("A",), reader) == ("A",)
    assert files.held_at_close == [[]]


def test_scratch_cleanup_is_attempted_on_every_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    lines = _many_rows(10)
    # use fails: the directory cannot hold a database, so the first write out of the working
    # set fails
    missing = _ScratchContext(tmp_path / "does" / "not" / "exist")
    with pytest.raises(Exception):
        _lookup_over(_ScriptedScratchPort(lines, missing), ["A"])
    assert (missing.entered, missing.exited) == (1, 1)
    # the read fails after a clean fold: nothing is published, and the scratch is still released
    read_fails = _ScratchContext(_fresh_directory(tmp_path, "read-fails"))
    with pytest.raises(OSError, match="read failed"):
        _lookup_over(
            _ScriptedScratchPort(lines, read_fails, failure=OSError(errno.EIO, "read failed")),
            ["A"],
        )
    assert (read_fails.entered, read_fails.exited) == (1, 1)
    # a row that cannot be built leaves its session out, and the scratch is released
    bad = _ScratchContext(_fresh_directory(tmp_path, "bad-row"))
    bad_lines = [*lines, *[_log_line(_request("A", cost_usd=1e308))] * 2]
    assert _lookup_over(_ScriptedScratchPort(bad_lines, bad), ["A"]) == ()
    assert (bad.entered, bad.exited) == (1, 1)
    # a scratch that cannot be allocated: the call raises, and nothing was read
    refused = _ScratchContext(tmp_path, enter_failure=OSError(errno.ENOSPC, "no space"))
    port = _ScriptedScratchPort(lines, refused)
    with pytest.raises(OSError, match="no space"):
        _lookup_over(port, ["A"])
    assert port.read_paths == []


def test_a_cleanup_failure_after_a_clean_fold_discards_the_matches(tmp_path):
    cleanup = _ScratchContext(tmp_path, exit_failure=OSError(errno.EIO, "cleanup refused"))
    port = _ScriptedScratchPort([_log_line(_request("A"))], cleanup)
    with pytest.raises(OSError, match="cleanup refused"):
        _lookup_over(port, ["A"])
    assert cleanup.exited == 1


def test_a_non_read_outcome_still_releases_the_scratch(tmp_path):
    context = _ScratchContext(tmp_path)
    port = _ScriptedScratchPort([], context, state=stream_usage.ReadState.NOTHING_RECEIVED)
    assert _lookup_over(port, ["A"]) == ()
    assert (context.entered, context.exited) == (1, 1)


def test_rows_pushed_out_of_the_working_set_still_merge_with_equal_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 4)
    filler = [_log_line(_request("A", run=f"other-{n}")) for n in range(40)]
    lines = [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        *filler,
        _log_line(_request("A", run=1.0, cost_usd=1e308)),  # the same row as the first, by ==
    ]
    assert _lookup_over(_LinePort(lines), ["A"]) == ()  # one row by ==, so its costs overflow
    split = [
        _log_line(_request("A", run=1, cost_usd=1e308)),
        *filler,
        _log_line(_request("A", run=2, cost_usd=-1e308)),
    ]
    assert _lookup_over(_LinePort(split), ["A"]) == ("A",)


def test_a_late_record_reaches_the_row_a_float_made_overflow_hold(tmp_path, monkeypatch):
    """A row's held overflow only matters once a float arrives, and the state that remembers it has
    been through the scratch directory by then."""
    monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 2)
    spread = [_log_line(_request("A", run=f"other-{n}")) for n in range(12)]
    ints = [_log_line(_request("A", cost_usd=10**400)), _log_line(_request("A", cost_usd=10**400))]
    assert _lookup_over(_LinePort([*ints, *spread]), ["A"]) == ("A",)  # integers only: no failure
    assert _lookup_outcome([*ints, *spread, _log_line(_request("A", cost_usd=0.5))], ["A"]) == (
        _oracle_outcome([*ints, *spread, _log_line(_request("A", cost_usd=0.5))], ["A"])
    )


def test_a_row_whose_key_holds_nan_is_still_one_row_once_it_has_been_through_scratch():
    """JSON gives every `NaN` it reads as one shared float, and a dict finds a key by identity
    before equality, so `agents` folds two records whose key holds that `NaN` into one row and
    stops on their two costs. The lookup must keep them one row after the working set has written
    the row to scratch and read it back, or it points at a session `agents` cannot show."""
    nan_run = {"doubleValue": float("nan")}
    lines = [
        _log_line(_request("A", run=nan_run, cost_usd=1e308)),
        *_many_rows(_stream_read._RESIDENT_ROWS * 2),
        _log_line(_request("A", run=nan_run, cost_usd=1e308)),
    ]
    assert _oracle_outcome(lines, ["A"]) == ("raised", OverflowError)  # the standalone builder
    assert _lookup_outcome(lines, ["A"]) == ("value", ())  # `agents` leaves the session out


def test_the_working_set_changes_no_answer(monkeypatch):
    import random

    keys = [dict(run=1), dict(run=1.0), dict(run=True), dict(run="r"), dict(agent="b"), {}]
    costs = [1e308, -1e308, 0.5, 1, "inf", "-inf", "x", 10**400]
    # A structured model is not here: `agents` reads it past, so the raw-row oracle below no longer
    # describes it, and the tests of the structured values hold the lookup to the projected rows.
    models = ["a", "b", 1, 2.5, True, None]
    generator = random.Random(1)
    for resident in (1, 2, 3, 64):
        monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
        for _ in range(150):
            lines = []
            for _ in range(generator.randint(1, 14)):
                session = generator.choice(["A", "A", "U"])
                # The unasked session's models are the one thing the lookup holds beyond
                # `agent_rows` of the asked ids (form two), so they stay buildable here.
                varied = session == "A" and generator.random() < 0.3
                # The unasked session's costs are ones `agents` cannot leave it out for, bar the
                # one too large for a float: a session left out beside is the recovery's, held by
                # `test_the_working_set_changes_no_answer_beside_a_session_agents_leaves_out`.
                cost = generator.choice(costs if session == "A" else [0.5, 1, "x", 10**400])
                lines.append(
                    _log_line(
                        _request(
                            session,
                            model=generator.choice(models) if varied else "m",
                            cost_usd=cost,
                            **generator.choice(keys),
                        )
                    )
                )
            for asked in (["A"], ["A", "U"]):
                # Which exception comes first depends on the order rows are checked in, and the
                # fixtures here fail in several ways at once: the answer is held to its kind.
                assert _kind(_lookup_outcome(lines, asked)) == _kind(
                    _form_one_oracle(lines, asked)
                ), (resident, lines, asked)


def test_the_working_set_changes_no_answer_beside_a_session_agents_leaves_out(monkeypatch):
    import random

    keys = [dict(run=1), dict(run=1.0), dict(run="r"), dict(agent="b"), dict(run=_UNHASHABLE), {}]
    costs = [1e308, -1e308, 0.5, 1, "inf", "-inf", 10**400]
    models = ["a", 1, "b", _UNHASHABLE]
    generator = random.Random(3)
    for _ in range(150):
        lines = []
        for _ in range(generator.randint(1, 14)):
            session = generator.choice(["A", "A", "U", "U"])
            lines.append(
                _log_line(
                    _request(
                        session,
                        model=generator.choice(models) if generator.random() < 0.3 else "m",
                        cost_usd=generator.choice(costs),
                        **generator.choice(keys),
                    )
                )
            )
        for asked in (["A"], ["A", "U"]):
            monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", 1024)
            reference = _kind(_lookup_outcome(lines, asked))
            for resident in (1, 2, 3):
                monkeypatch.setattr(_stream_read, "_RESIDENT_ROWS", resident)
                assert _kind(_lookup_outcome(lines, asked)) == reference, (resident, lines, asked)


def test_read_log_lines_still_takes_a_list_and_returns_records_and_skipped():
    lines = [_log_line(_request("s1")), "not json", ""]
    parsed = stream_usage.read_log_lines(lines)
    assert isinstance(parsed, stream_usage.LogLines)
    assert len(parsed.records) == 1 and parsed.skipped == 1  # a blank line is not counted


def test_default_files_report_equals_the_legacy_path_on_the_parity_fixture():
    data = Path(__file__).resolve().parents[1] / "stream_parity"
    logs = (data / "logs.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    metrics = (data / "metrics.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    for options in ({}, {"comparison": ("session.id", "83a3a897-661c-46fa-a2be-a94d37f013e1",
                                         "56258bcf-fe22-4a20-aace-46d5dd412ec7")}):
        result = stream_usage.read_report_result(_default_reader(data), **options)
        expected = _batch_report(logs, metrics, **options)
        assert result.state is stream_usage.ReadState.READ
        assert repr(result.report) == repr(expected)
        assert _rendered(result.report) == _rendered(expected)
        assert _rendered(result.report)[0]


def test_stand_in_port_is_called_once_per_file_in_order():
    logs = [_log_line(_request("s1", cost_usd=0.5))]
    metrics = [_metric_line(("s1", 0.5))]
    port = _Port(**{"logs.jsonl": _read(logs), "metrics.jsonl": _read(metrics)})
    result = stream_usage.read_report_result(_reader_over(port))
    assert port.calls == ["logs.jsonl", "metrics.jsonl"]
    assert repr(result.report) == repr(_batch_report(logs, metrics))
    failed = _Port(**{"logs.jsonl": stream_usage.ReadOutcome(
        state=stream_usage.ReadState.UNOPENABLE, reason="Permission denied")})
    answer = stream_usage.read_report_result(_reader_over(failed))
    assert failed.calls == ["logs.jsonl"]
    assert (answer.state, answer.report, answer.reason) == (
        stream_usage.ReadState.UNOPENABLE, None, "Permission denied")


def test_overridden_read_outcome_is_honoured(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("on-disk"))])
    seen = []

    class Override(stream_usage.Files):
        def read_outcome(self, path):
            seen.append(path.name)
            if path.name == "logs.jsonl":
                return _read([_log_line(_request("overridden"))])
            return stream_usage.ReadOutcome(state=stream_usage.ReadState.NOTHING_RECEIVED)

    report = stream_usage.read_report_result(
        stream_usage.Reader(files=Override(), directory=tmp_path)
    ).report
    assert [row.session_id for row in report.rows] == ["overridden"]
    assert seen == ["logs.jsonl", "metrics.jsonl"]


def test_a_read_outcome_wrapped_on_the_class_is_honoured(tmp_path, monkeypatch):
    # A spy that wraps the method with `functools.wraps` takes on its name and module, so a port
    # judged by those alone still looks unmodified. It is modified: the reports must call it, once
    # per file, as the whole-file path did. The class is patched because a patched class is the
    # case; there is no seam that stands for it.
    import functools

    _write_stream(tmp_path, [_log_line(_request("s1"))], [_metric_line(("s1", 0.5))])
    original = stream_usage.Files.read_outcome
    seen = []

    @functools.wraps(original)
    def spy(self, path):
        seen.append(path.name)
        return original(self, path)

    monkeypatch.setattr(stream_usage.Files, "read_outcome", spy)
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert seen == ["logs.jsonl", "metrics.jsonl"]
    assert [row.session_id for row in report.rows] == ["s1"]


def test_random_streams_report_as_the_whole_file_path_reports_them(tmp_path):
    # The hand-picked cases above each hold one rule. These hold all of them at once, on streams
    # no case chose: the fold and the default port must give the whole-file path's report, its
    # rendered text and JSON, or the same error.
    generator = random.Random(2027)
    for attempt in range(400):
        logs, metrics, options = (
            _random_logs(generator), _random_metrics(generator), _random_options(generator)
        )
        expected = _assert_same_report(logs, metrics, **options)
        directory = tmp_path / str(attempt)
        directory.mkdir()
        _write_stream(directory, logs, metrics)
        read = _outcome(
            lambda: stream_usage.read_report_result(_default_reader(directory), **options)
        )
        assert read[0] == expected[0], (logs, metrics, options, read, expected)
        if expected[0] == "raised":
            assert read[1:] == expected[1:], (logs, metrics, options)
            continue
        assert repr(read[1].report) == repr(expected[1]), (logs, metrics, options)
        prefix = options.get("prefix")
        assert _rendered(read[1].report, prefix) == _rendered(expected[1], prefix)


def test_failed_logs_read_returns_no_report_and_never_reads_metrics(tmp_path):
    (tmp_path / "logs.jsonl").mkdir()
    (tmp_path / "metrics.jsonl").write_text(_metric_line(("s1", 1.0)) + "\n")
    files = stream_usage.Files()
    opened = []
    real = files._fold_outcome
    files._fold_outcome = lambda path, new_fold: (opened.append(path.name), real(path, new_fold))[1]
    result = stream_usage.read_report_result(stream_usage.Reader(files=files, directory=tmp_path))
    assert result.report is None
    assert result.state is stream_usage.ReadState.UNOPENABLE
    assert result.reason == stream_usage.Files().read_outcome(tmp_path / "logs.jsonl").reason
    assert opened == ["logs.jsonl"]


def test_failed_metrics_read_keeps_the_logs_report_without_partial_checks(tmp_path):
    _write_stream(tmp_path, [_log_line(_request("s1", cost_usd=0.5))])
    (tmp_path / "metrics.jsonl").mkdir()
    expected = stream_usage.Files().read_outcome(tmp_path / "metrics.jsonl")
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert [row.session_id for row in report.rows] == ["s1"]
    assert report.metrics_state is expected.state is stream_usage.ReadState.UNOPENABLE
    assert report.metrics_reason == expected.reason
    assert report.metrics_check is None
    assert report.skipped_metric_lines == 0


def test_late_contributions_after_long_runs_of_irrelevant_lines_are_counted(tmp_path):
    noise = ["garbage", "", "{"] * 400
    logs = [*noise, _log_line(_request("s1", cost_usd=1.0)), *noise,
            _log_line(_request("s2", agent="late", cost_usd=2.0)), *noise]
    metrics = [*noise, _metric_line(("s1", 1.0)), *noise, _metric_line(("s2", 2.5)), *noise]
    _write_stream(tmp_path, logs, metrics)
    for options in ({}, {"where": (("agent.name", "late"),)}, {"prefix": "team"}):
        result = stream_usage.read_report_result(_default_reader(tmp_path), **options)
        expected = _batch_report(logs, metrics, **options)
        assert repr(result.report) == repr(expected)
    full = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert sorted(row.session_id for row in full.rows) == ["s1", "s2"]
    assert full.skipped_lines > 0 and full.skipped_metric_lines > 0
    assert {c.session_id: c.metric_cost_usd for c in full.metrics_check} == {"s1": 1.0, "s2": 2.5}


def test_raw_u2028_and_vertical_tab_keep_the_base_counts(tmp_path):
    plain = _log_line(_request("s1"))
    line_separator = _log_line(_request("s2", agent="a\u2028b")).replace("\\u2028", "\u2028")
    vertical_tab = _log_line(_request("s3", agent="a\x0bb")).replace("\\u000b", "\x0b")
    assert "\u2028" in line_separator and "\x0b" in vertical_tab
    _write_stream(tmp_path, [plain, line_separator, vertical_tab])
    report = stream_usage.read_report_result(_default_reader(tmp_path)).report
    assert [row.session_id for row in report.rows] == ["s1"]
    assert report.skipped_lines == 4
    assert "1 agent row(s), 4 unreadable line(s) skipped." in stream_usage.render(
        report.rows, report.subagent_rows, report.metrics_check, report.skipped_lines,
        report.compare, prefix=None, skipped_metric_lines=report.skipped_metric_lines,
        subagents_filtered_out=report.subagents_filtered_out,
        metrics_state=report.metrics_state, metrics_reason=report.metrics_reason,
        directory=tmp_path,
    )


def test_transcript_notes_still_reads_materialised_lines(tmp_path):
    from ka_telemetry import transcript_notes

    _write_stream(tmp_path, [_log_line(_request("s1")), _log_line(_request("s2", agent="x"))])
    files = stream_usage.Files()
    outcome = files.read_outcome(tmp_path / "logs.jsonl")
    assert isinstance(outcome.lines, tuple) and len(outcome.lines) == 2
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    assert transcript_notes.matched_sessions(["s2", "s9", "s1"], reader) == ("s2", "s1")
