"""
Check configuration errors and per-variable limits from DESIGN.md sections 2.6 and 6.2.
"""

import pytest

from vartrc.config import SnapshotLimits
from vartrc.core.models import Snapshot
from vartrc.core.snapshot import Snapshotter


@pytest.mark.parametrize(
    "field", ["max_items", "max_depth", "max_string_length", "max_nodes", "max_bytes"]
)
@pytest.mark.parametrize("value", [-1, 1.5, True, False])
def test_limits_reject_invalid_numbers(field, value):
    """
    Reject negative numbers, fractional limits and booleans at configuration time.

    Args:
        field: Name of the limit under test.
        value: Invalid input for every limit.
    """
    with pytest.raises(ValueError, match=field):
        SnapshotLimits(**{field: value})


@pytest.mark.parametrize(
    "field", ["max_items", "max_string_length", "max_nodes", "max_bytes"]
)
def test_positive_limits_reject_zero_and_accept_one(field):
    """
    Check both sides of the minimum for each positive budget.

    Args:
        field: Name of a limit that must be positive.
    """
    with pytest.raises(ValueError, match=field):
        SnapshotLimits(**{field: 0})
    assert getattr(SnapshotLimits(**{field: 1}), field) == 1


def test_snapshotter_rejects_invalid_options_before_capture():
    """
    Require a limits object and an explicit boolean for strict mode.
    """
    with pytest.raises(TypeError, match="limits"):
        Snapshotter(limits={})
    with pytest.raises(TypeError, match="strict"):
        Snapshotter(strict=1)


def test_zero_depth_truncates_only_nonempty_containers():
    """
    Stop expansion at the root while preserving leaves and empty containers.
    """
    reader = Snapshotter(SnapshotLimits(max_depth=0), strict=True)
    assert reader.capture([1]) == Snapshot("list", (), 1, "max_depth")
    assert reader.capture({}) == Snapshot("dict", (), 0)
    assert reader.capture(1) == Snapshot("int", 1)
    assert reader.diagnostics() == {"max_depth": 1}


def test_item_limit_counts_dictionary_pairs_per_container():
    """
    Check one, two and three entries against a two-item limit, including a nested list.
    """
    reader = Snapshotter(SnapshotLimits(max_items=2), strict=True)
    first = (
        Snapshot("int", 1),
        Snapshot("list", (Snapshot("int", 4), Snapshot("int", 5)), 2),
    )
    second = (Snapshot("int", 2), Snapshot("bool", False))
    data = {1: [4, 5]}
    assert reader.capture(data) == Snapshot("dict", (first,), 1)
    data[2] = False
    assert reader.capture(data) == Snapshot("dict", (first, second), 2)
    data[3] = None
    assert reader.capture(data) == Snapshot("dict", (first, second), 3, "max_items")
    assert reader.diagnostics() == {"max_items": 1}


def test_one_node_keeps_only_the_root():
    """
    Charge the root itself and report truncation only when children are omitted.
    """
    reader = Snapshotter(SnapshotLimits(max_nodes=1), strict=True)
    assert reader.capture([]) == Snapshot("list", (), 0)
    assert reader.capture([1]) == Snapshot("list", (), 1, "max_nodes")
    assert reader.diagnostics() == {"max_nodes": 1}


def test_node_limit_requires_room_for_both_key_and_value():
    """
    Prevent partial pairs with one node short, exactly enough nodes and one spare node.
    """
    data = {1: True}
    pair = (Snapshot("int", 1), Snapshot("bool", True))
    reader = Snapshotter(SnapshotLimits(max_nodes=2), strict=True)
    assert reader.capture(data) == Snapshot("dict", (), 1, "max_nodes")
    assert reader.diagnostics() == {"max_nodes": 1}
    for budget in (3, 4):
        reader = Snapshotter(SnapshotLimits(max_nodes=budget), strict=True)
        assert reader.capture(data) == Snapshot("dict", (pair,), 1)
        assert reader.diagnostics() == {}


@pytest.mark.parametrize("value", ["温度值", bytes([0, 255, 128])])
def test_string_limit_counts_code_points_or_raw_bytes(value):
    """
    Preserve the original length and mark only inputs longer than two units.

    Args:
        value: Three Unicode code points or three raw bytes.
    """
    reader = Snapshotter(SnapshotLimits(max_string_length=2), strict=True)
    kind = type(value).__name__
    assert reader.capture(value[:1]) == Snapshot(kind, value[:1], 1)
    assert reader.capture(value[:2]) == Snapshot(kind, value[:2], 2)
    assert reader.capture(value) == Snapshot(kind, value[:2], 3, "max_string_length")
    assert reader.diagnostics() == {"max_string_length": 1}


def test_capture_shares_the_byte_budget_across_siblings_and_resets_after_failure():
    """
    Truncate bytes to the remaining space and reject integers that cannot fit intact.
    """
    reader = Snapshotter(SnapshotLimits(max_bytes=3))
    assert reader.capture([256, b"ab"]) == Snapshot(
        "list", (Snapshot("int", 256), Snapshot("bytes", b"a", 2, "max_bytes")), 2
    )
    assert reader.capture([b"ab", 256]) is None
    assert reader.capture([b"ab", 255]) == Snapshot(
        "list", (Snapshot("bytes", b"ab", 2), Snapshot("int", 255)), 2
    )
    assert reader.diagnostics() == {"max_bytes": 2, "capture_failed": 1}
