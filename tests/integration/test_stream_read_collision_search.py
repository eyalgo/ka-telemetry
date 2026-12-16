"""Verify stream read collision search."""

from __future__ import annotations

from test_stream_read import (
    _COST_TOTAL_INDEX,
    _ComparedTuple,
    _ObservedCollisionFiles,
    _ObservedSearchRows,
    _accepted_collision_record,
    _check_totals,
    _collision_search_peak,
    _inputs,
    _log_line,
    _request,
    _stream_read,
    _write_stream,
    collision_store,
    partial,
    pytest,
    stream_usage,
)


def test_absent_colliding_key_search_uses_bounded_memory(collision_store):
    small = _collision_search_peak(collision_store, 4096, present=False)
    large = _collision_search_peak(collision_store, 40960, present=False)
    print(f"absent collision peaks: {small}, {large}")
    assert large <= small * 1.5, (small, large)


def test_late_colliding_key_search_uses_bounded_memory(collision_store):
    small = _collision_search_peak(collision_store, 4096, present=True)
    large = _collision_search_peak(collision_store, 40960, present=True)
    print(f"late collision peaks: {small}, {large}")
    assert large <= small * 1.5, (small, large)


@pytest.mark.parametrize("representation", [1.0, True])
def test_equal_keys_share_state_before_and_after_spill(tmp_path, representation):
    store = _stream_read._ScratchRowChecks(tmp_path, new_check=partial(_stream_read._RowCheck, bindings=_inputs()), bindings=_inputs())
    try:
        records = tuple(stream_usage.read_log_lines([
            _log_line(_request("A", run=run, cost_usd=cost))
        ]).records[0] for run, cost in [(1, 2), (representation, 3), (representation, 7)])
        key = _stream_read._row_key(records[0], None, label_attrs=_inputs().records._label_attrs)
        equal_key = _stream_read._row_key(records[1], None, label_attrs=_inputs().records._label_attrs)
        assert key == equal_key and type(key[1]) is not type(equal_key[1])
        for record in records[:2]:
            store.add(_stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs), record)
        assert len(store._resident) == 1
        assert _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] == 5
        store._push_out(keep=0)
        row_id = store._stored(equal_key)[0]
        assert _check_totals(store._stored(equal_key)[1])[_COST_TOTAL_INDEX] == 5
        store.add(equal_key, records[2])
        assert len(store._resident) == 1 and store._resident[key][0] == row_id
        assert _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] == 12
        store._push_out(keep=0)
        restored_id, check = store._stored(key)
        assert restored_id == row_id and _check_totals(check)[_COST_TOTAL_INDEX] == 12
        assert store._database.execute("SELECT count(*) FROM rows").fetchone() == (1,)
    finally:
        store.close()


def test_distinct_colliding_rows_keep_independent_state_through_repeated_spill(tmp_path):
    store = _stream_read._ScratchRowChecks(tmp_path, new_check=partial(_stream_read._RowCheck, bindings=_inputs()), bindings=_inputs())
    records = [_accepted_collision_record(n, cost=n) for n in range(1, 4)]
    keys = [_stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs) for record in records]
    try:
        assert keys[0] != keys[1] and len({hash(key) for key in keys}) == 1
        for key, record in zip(keys, records):
            store.add(key, record)
        assert len(store._resident) == 3
        resident_costs = [
            _check_totals(store._resident[key][1])[_COST_TOTAL_INDEX] for key in keys
        ]
        assert resident_costs == [1, 2, 3]
        store._push_out(keep=0)
        traversal = list(store._database.execute(
            "SELECT id, key FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        early_id, early_encoded = traversal[0]
        late_id, late_encoded = traversal[-1]
        early, late = store._loaded_key(early_encoded), store._loaded_key(late_encoded)
        assert early_id != late_id
        assert store._stored(early)[0] == early_id and store._stored(late)[0] == late_id
        assert store._stored(_stream_read._row_key(_accepted_collision_record(4), None, label_attrs=_inputs().records._label_attrs)) is None
        before = {key: _check_totals(store._stored(key)[1]) for key in keys}
        late_record = records[keys.index(late)]
        store.add(late, late_record)
        store._push_out(keep=0)
        for key in keys:
            row_id, check = store._stored(key)
            assert row_id == dict((store._loaded_key(blob), rid) for rid, blob in traversal)[key]
            factor = 2 if key == late else 1
            assert _check_totals(check) == tuple(value * factor for value in before[key])
        store.add(late, late_record)
        store._push_out(keep=0)
        assert store._stored(late)[0] == late_id
        assert _check_totals(store._stored(late)[1]) == tuple(value * 3 for value in before[late])
    finally:
        store.close()


def test_stored_misses_cover_unopened_empty_and_nonmatching_buckets(tmp_path):
    store = _stream_read._ScratchRowChecks(
        tmp_path, new_check=partial(_stream_read._RowCheck, bindings=_inputs()), bindings=_inputs()
    )
    key = _stream_read._row_key(_accepted_collision_record(1), None, label_attrs=_inputs().records._label_attrs)
    try:
        assert store._stored(key) is None
        assert store._database is None and list(tmp_path.iterdir()) == []
        store._opened()
        assert store._stored(key) is None
        record, = stream_usage.read_log_lines([_log_line(_request("other-session"))]).records
        other = _stream_read._row_key(record, None, label_attrs=_inputs().records._label_attrs)
        assert hash(other) != hash(key)
        store.add(other, record)
        store._push_out(keep=0)
        assert store._stored(key) is None
    finally:
        store.close()


def test_colliding_miss_checks_the_complete_bucket(collision_store):
    with collision_store(5) as (store, keys, _):
        key = _ComparedTuple(_stream_read._row_key(_accepted_collision_record(6), None, label_attrs=_inputs().records._label_attrs))
        assert store._stored(key) is None
        assert len(key.compared) == 5
        assert sorted(key.compared) == sorted(keys)


@pytest.mark.parametrize("failure", ["consumption", "restoration"])
def test_stored_scan_failures_propagate_without_partial_results(collision_store, failure):
    import pickle

    with collision_store(3) as (store, keys, _):
        traversal = list(store._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        row_id, encoded, _ = traversal[-1]
        key = store._loaded_key(encoded)
        watched = _ObservedSearchRows(fail_after=1 if failure == "consumption" else None)
        store._database.row_factory = watched
        if failure == "restoration":
            store._database.execute(
                "UPDATE rows SET state = ? WHERE id = ?", (b"not a pickle", row_id)
            )
        error = OSError if failure == "consumption" else pickle.UnpicklingError
        with pytest.raises(error):
            store._stored(key)
        if failure == "consumption":
            assert list(watched.searches.values()) == [1]
        watched.assert_released()
        assert store._database.execute("SELECT count(*) FROM rows").fetchone() == (3,)


@pytest.mark.parametrize("exit_kind", ["miss", "early", "late", "consumption", "restoration"])
def test_stored_search_releases_cursor_on_every_exit(collision_store, exit_kind):
    import pickle

    with collision_store(3) as (store, keys, expected):
        traversal = list(store._database.execute(
            "SELECT id, key, state FROM rows WHERE bucket = ?", (hash(keys[0]),)
        ))
        row = traversal[0] if exit_kind == "early" else traversal[-1]
        key = store._loaded_key(row[1])
        if exit_kind == "miss":
            key = _stream_read._row_key(_accepted_collision_record(4), None, label_attrs=_inputs().records._label_attrs)
        if exit_kind == "restoration":
            store._database.execute("UPDATE rows SET state = ? WHERE id = ?", (b"bad", row[0]))
        watched = _ObservedSearchRows(fail_after=1 if exit_kind == "consumption" else None)
        store._database.row_factory = watched
        if exit_kind in ("consumption", "restoration"):
            error = OSError if exit_kind == "consumption" else pickle.UnpicklingError
            with pytest.raises(error):
                store._stored(key)
        else:
            result = store._stored(key)
            if exit_kind == "miss":
                assert result is None
            else:
                assert result[0] == row[0]
                assert _check_totals(result[1]) == expected[keys.index(key)]
        watched.assert_released()
        watched.fail_after = None
        store._database.execute(
            "UPDATE rows SET state = ? WHERE id = ?", (traversal[0][2], row[0])
        )
        assert store._stored(key if exit_kind != "miss" else keys[0]) is not None
        watched.assert_released()


def test_collision_scan_failure_releases_real_lookup_scratch(tmp_path):
    import sqlite3
    import sys

    watched = _ObservedSearchRows(fail_after=1)
    files = _ObservedCollisionFiles(watched)
    records = [
        _log_line(_request("A", run=n * sys.hash_info.modulus))
        for n in range(1, _stream_read._RESIDENT_ROWS + 3)
    ]
    _write_stream(tmp_path, records)
    reader = stream_usage.Reader(files=files, directory=tmp_path)
    with pytest.raises(OSError, match="collision scan failed"):
        stream_usage.agent_session_matches(("A",), reader)
    assert files.databases
    for database in files.databases:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            database.execute("SELECT count(*) FROM rows")
    assert files.directories and not any(path.exists() for path in files.directories)
    assert all(files.held_at_close)
    assert list(watched.searches.values()) == [1]
    watched.assert_released()
