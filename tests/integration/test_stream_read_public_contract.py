"""Verify stream read public contract."""

from __future__ import annotations

from test_stream_read import (
    _BASE_INVENTORY,
    _LEFT_OUT_FUNCTIONS,
    _LEFT_OUT_HELPERS,
    _NOT_ADDED_UP_FUNCTIONS,
    _NOT_ADDED_UP_HELPERS,
    _PRIVATE_VALIDATORS,
    _current_inventory,
    collision_store,
    stream_usage,
)


def test_public_inventory_is_unchanged():
    current = _current_inventory()
    base = _BASE_INVENTORY
    assert current["all"] == base["all"]
    assert current["fields"] == base["fields"]
    # No new module-level name, no alias. The interpreter's own dunders (`__cached__` and the like)
    # depend on where the tests run and are not the facade's.
    def own(names):
        return [name for name in names if not name.startswith("__")]

    assert set(own(base["names"])) <= set(own(current["names"]))
    assert set(own(current["names"])) - set(own(base["names"])) == {
        "agent_session_matches",
        *_PRIVATE_VALIDATORS,
        *_LEFT_OUT_HELPERS,
        *_NOT_ADDED_UP_HELPERS,
    }
    added = set(current["sigs"]) - set(base["sigs"])
    assert added == {
        "Files._fold_outcome",
        "Files.fold_outcome",
        "Files.temporary_directory",
        "agent_session_matches",
        *_PRIVATE_VALIDATORS,
        *_LEFT_OUT_FUNCTIONS,
        *_NOT_ADDED_UP_FUNCTIONS,
    }
    assert not set(base["sigs"]) - set(current["sigs"])
    for name, signature in base["sigs"].items():
        assert current["sigs"][name] == signature, name


def test_the_facade_names_signatures_and_fields_are_unchanged():
    """The agent-type order and the check notice add nothing to the facade's surface."""
    test_public_inventory_is_unchanged()
    current = _current_inventory()
    for record in ("SubagentRow", "StreamReport"):
        assert current["fields"][record] == _BASE_INVENTORY["fields"][record]
    # The ordering key, the summary builder and the attempt's property live in the private reader.
    for private in ("_subagent_sort_key", "_agent_type_sort_key", "numeric_agent_types"):
        assert private not in vars(stream_usage)
        assert private not in current["names"]
