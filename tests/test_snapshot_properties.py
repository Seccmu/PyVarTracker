"""
Check snapshot isolation and resource limits over generated inputs (DESIGN.md, sections 2.1 and 6).
"""

import json
from collections import Counter

from hypothesis import given
from hypothesis import strategies as st

from vartrc.config import SnapshotLimits
from vartrc.core.models import Snapshot
from vartrc.core.snapshot import Snapshotter


def _containers(children):
    """
    Build ordered containers with bounded branching for recursive examples.

    Args:
        children: Strategy for the next level of values.

    Returns:
        A strategy for lists, tuples and dictionaries with scalar or compound keys.
    """
    keys = st.one_of(st.integers(), st.text(max_size=12), st.tuples(st.integers(), st.booleans()))
    return st.one_of(
        st.lists(children, max_size=5),
        st.lists(children, max_size=5).map(tuple),
        st.dictionaries(keys, children, max_size=5),
    )


_SCALARS = st.one_of(
    st.none(), st.booleans(), st.integers(), st.floats(), st.text(max_size=32), st.binary(max_size=32)
)
_VALUES = st.recursive(_SCALARS, _containers, max_leaves=20)


def _walk(node, depth=0):
    """
    Inspect the finished tree independently of the traversal's budget counters.

    Args:
        node: Captured subtree to inspect.
        depth: Distance from the root in container edges.

    Yields:
        Each node and its depth, including both members of each dictionary pair.
    """
    yield node, depth
    if node.kind == "dict":
        for key, value in node.value:
            yield from _walk(key, depth + 1)
            yield from _walk(value, depth + 1)
    elif isinstance(node.value, tuple):
        for child in node.value:
            yield from _walk(child, depth + 1)


@given(value=_VALUES)
def test_snapshot_keeps_its_encoding_after_shared_inputs_change(value):
    """
    Detach a shared list and its enclosing dictionary before either can be edited.

    Args:
        value: Generated value nested inside both references to the list.
    """
    shared = [value]
    data = {"first": shared, "second": shared}
    reader = Snapshotter(strict=True)
    snapshot = reader.capture(data)
    original = reader.encode(snapshot)
    first, second = json.loads(original)["root"]["value"]
    assert first[1] == second[1]
    assert first[1]["value"] == [json.loads(reader.encode(reader.capture(value)))["root"]]

    shared.clear()
    data.clear()
    assert reader.encode(snapshot) == original
    assert reader.diagnostics() == {}


@given(
    value=_containers(st.one_of(_VALUES, st.sets(st.integers(), max_size=6), st.frozensets(st.integers(), max_size=6))),
    nodes=st.integers(1, 30),
    depth=st.integers(0, 5),
    items=st.integers(1, 5),
)
def test_nested_captures_obey_all_container_limits_and_report_each_truncation(value, nodes, depth, items):
    """
    Check simultaneous limits against the finished tree and its diagnostic counts.

    Args:
        value: Generated container with nested built-in values.
        nodes: Total allowed nodes, including the root.
        depth: First depth at which containers must stop expanding.
        items: Maximum entries per container.
    """
    limits = SnapshotLimits(max_nodes=nodes, max_depth=depth, max_items=items)
    reader = Snapshotter(limits, strict=True)
    root = reader.capture(value)
    assert root.size == len(value)
    tree = list(_walk(root))
    assert len(tree) <= nodes
    reasons = Counter()
    for node, level in tree:
        assert level <= depth
        if not isinstance(node.value, tuple):
            assert node.truncation is None
            continue
        retained = len(node.value)
        assert retained <= min(items, node.size)
        if retained == node.size:
            assert node.truncation is None
            continue
        if level == depth:
            assert node.truncation == "max_depth"
        elif retained == items:
            assert node.truncation == "max_items"
        else:
            assert node.truncation == "max_nodes"
            assert nodes - len(tree) < (2 if node.kind == "dict" else 1)
        reasons[node.truncation] += 1
    assert reader.diagnostics() == dict(reasons)


@given(
    keys=st.lists(st.lists(st.integers(), max_size=6).map(tuple), min_size=1, max_size=8),
    nodes=st.integers(1, 32),
)
def test_compound_keys_keep_their_matching_values_under_node_pressure(keys, nodes):
    """
    Preserve each retained pair even when the key itself is truncated.

    Args:
        keys: Tuple keys in write order, including possible repeated keys.
        nodes: Shared budget for the dictionary, keys, elements and values.
    """
    reader = Snapshotter(SnapshotLimits(max_nodes=nodes), strict=True)
    data = {key: index for index, key in enumerate(keys)}
    root = reader.capture(data)
    assert root.size == len(data)
    assert len(root.value) <= len(data)
    assert bool(root.value) == (nodes >= 3)
    for (key, value), (source, index) in zip(root.value, data.items()):
        assert key.kind == "tuple"
        assert key.size == len(source)
        assert key.value == tuple(Snapshot("int", item) for item in source[: len(key.value)])
        assert key.truncation == ("max_nodes" if len(key.value) < len(source) else None)
        assert value == Snapshot("int", index)
    used = sum(1 for _ in _walk(root))
    assert used <= nodes
    if len(root.value) < len(data):
        assert root.truncation == "max_nodes"
        assert nodes - used < 2
    else:
        assert root.truncation is None


@given(value=st.one_of(st.text(max_size=128), st.binary(max_size=128)), limit=st.integers(1, 32))
def test_text_and_bytes_keep_the_longest_allowed_prefix(value, limit):
    """
    Preserve the exact prefix, original length and observable truncation state.

    Args:
        value: Unicode text or raw bytes.
        limit: Prefix limit in code points or bytes respectively.
    """
    reader = Snapshotter(SnapshotLimits(max_string_length=limit), strict=True)
    reason = "max_string_length" if len(value) > limit else None
    assert reader.capture(value) == Snapshot(type(value).__name__, value[:limit], len(value), reason)
    assert reader.diagnostics() == ({"max_string_length": 1} if reason else {})


@given(value=_VALUES, limit=st.integers(1, 2048))
def test_encoding_succeeds_exactly_when_the_complete_document_fits(value, limit):
    """
    Compare the same detached tree under different writer budgets (DESIGN.md, section 6.3).

    Args:
        value: Generated scalar or nested container.
        limit: Maximum document length in bytes.
    """
    reader = Snapshotter(strict=True)
    snapshot = reader.capture(value)
    payload = reader.encode(snapshot)
    assert json.loads(payload)["version"] == 1
    for budget in (limit, len(payload) - 1, len(payload), len(payload) + 1):
        writer = Snapshotter(SnapshotLimits(max_bytes=budget), strict=True)
        if len(payload) <= budget:
            assert writer.encode(snapshot) == payload
            assert writer.diagnostics() == {}
        else:
            assert writer.encode(snapshot) is None
            assert writer.diagnostics() == {"encode_failed": 1, "max_bytes": 1}


@given(value=_VALUES, nodes=st.integers(1, 30))
def test_repeated_captures_match_a_fresh_reader_after_truncation(value, nodes):
    """
    Verify deterministic encoding and independent node budgets after truncation.

    Args:
        value: Generated value with stable iteration order.
        nodes: Node budget for each capture.
    """
    limits = SnapshotLimits(max_nodes=nodes)
    reader = Snapshotter(limits, strict=True)
    fresh = Snapshotter(limits, strict=True)
    expected = fresh.encode(fresh.capture(value))
    assert expected is not None
    assert reader.capture([None] * nodes).truncation == "max_nodes"
    for _ in range(2):
        assert reader.encode(reader.capture(value)) == expected


@given(data=st.binary(min_size=1, max_size=128))
def test_capture_restores_the_full_byte_budget_after_failure(data):
    """
    Consume the full allowance and fail on the next byte, then reuse the entire allowance.

    Args:
        data: Raw bytes whose length determines the capture budget.
    """
    reader = Snapshotter(SnapshotLimits(max_bytes=len(data)))
    assert reader.capture([data, 1]) is None
    assert reader.capture(data) == Snapshot("bytes", data, len(data))
    assert reader.diagnostics() == {"capture_failed": 1, "max_bytes": 1}
