"""
Exercise snapshot isolation, safe traversal, and encoding limits from DESIGN.md sections 2.1 and 6.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from vartrc.config import SnapshotLimits
from vartrc.core.codec import SnapshotTooLarge
from vartrc.core.models import Snapshot
from vartrc.core.snapshot import Snapshotter, _ADAPTERS


def test_capture_preserves_shared_children_when_they_reference_an_ancestor():
    """
    Verify that sibling references survive capture and only ancestor references become cycles.
    """
    shared = [10]
    data = {1: shared, "1": shared}
    shared.append(data)
    reader = Snapshotter(strict=True)
    snapshot = reader.capture(data)

    shared.clear()
    data.clear()
    first, second = snapshot.value
    assert first[0] == Snapshot("int", 1)
    assert second[0] == Snapshot("str", "1", 1)
    assert (
        first[1]
        == second[1]
        == Snapshot("list", (Snapshot("int", 10), Snapshot("cycle", "dict")), 2)
    )
    assert reader.diagnostics() == {"cycle": 2}


def test_capture_skips_user_hooks_for_unsupported_list_subclasses():
    """
    Reject any preview path that invokes user hooks on an object or its metaclass.
    """

    class Meta(type):
        """
        Expose unsafe class lookups during adapter dispatch.
        """

        def __hash__(cls):
            """
            Catch use of the application class as a dictionary key.

            Raises:
                AssertionError: Always, because hashing would execute application code.
            """
            raise AssertionError("custom hash")

        def __getattribute__(cls, name):
            """
            Catch attribute access through the custom metaclass.

            Args:
                name: Requested class attribute.

            Raises:
                AssertionError: Always, even for a type name lookup.
            """
            raise AssertionError("class attribute lookup")

    class Custom(list, metaclass=Meta):
        """
        Expose unsafe fallback behavior on a subclass of a supported container.
        """

        def __getattribute__(self, name):
            """
            Catch attempts to inspect the instance.

            Args:
                name: Requested instance attribute.

            Raises:
                AssertionError: Always, because attribute reads may have side effects.
            """
            raise AssertionError("attribute lookup")

        def __repr__(self):
            """
            Catch attempts to render an unsupported object.

            Raises:
                AssertionError: Always, because a custom representation can run arbitrary code.
            """
            raise AssertionError("custom repr")

        def __iter__(self):
            """
            Catch traversal through an overridden iterator.

            Raises:
                AssertionError: Always, because this subclass requires an explicit adapter.
            """
            raise AssertionError("custom iterator")

    reader = Snapshotter(strict=True)
    assert reader.capture(Custom()) == Snapshot("unsupported", "Custom", 6)
    assert reader.diagnostics() == {"unsupported": 1}


def test_capture_preserves_the_value_when_a_tuple_key_is_truncated():
    """
    Require a complete dictionary pair even when a tuple key exhausts its share of the budget.
    """
    reader = Snapshotter(SnapshotLimits(max_nodes=4), strict=True)
    snapshot = reader.capture({(10, 20): True, 30: False})
    assert snapshot.truncation == "max_nodes"
    assert len(snapshot.value) == 1
    key, value = snapshot.value[0]
    assert key == Snapshot("tuple", (Snapshot("int", 10),), 2, "max_nodes")
    assert value == Snapshot("bool", True)


def test_capture_resets_budgets_after_nested_truncation():
    """
    Check that limits apply independently to nested nodes and reset for each new capture.
    """
    limits = SnapshotLimits(max_items=2, max_depth=1, max_string_length=2, max_nodes=3)
    reader = Snapshotter(limits, strict=True)
    snapshot = reader.capture(["温度值", (1,), 3])
    assert snapshot.size == 3
    assert snapshot.truncation == "max_items"
    assert snapshot.value == (
        Snapshot("str", "温度", 3, "max_string_length"),
        Snapshot("tuple", (), 1, "max_depth"),
    )
    assert reader.capture([1, 2]).truncation is None
    assert reader.diagnostics() == {
        "max_items": 1,
        "max_depth": 1,
        "max_string_length": 1,
    }


def test_encoding_preserves_key_types_when_keys_look_alike_as_strings():
    """
    Check version 1 representations for mixed keys, large integers, special floats, and bytes.
    """
    reader = Snapshotter(strict=True)
    number = 1 << 16000
    values = (None, number, -0.0, float("inf"), float("nan"), bytes([0, 255]))
    payload = reader.encode(reader.capture({1: values, "1": [set(), frozenset()]}))
    document = json.loads(payload)
    assert document["version"] == 1
    (first_key, first), (second_key, second) = document["root"]["value"]
    assert (first_key["kind"], second_key["kind"]) == ("int", "str")
    assert first["kind"] == "tuple"
    assert [item["value"] for item in first["value"]] == [
        None,
        hex(number),
        "-0x0.0p+0",
        "inf",
        "nan",
        "00ff",
    ]
    assert [item["kind"] for item in second["value"]] == ["set", "frozenset"]


def test_encoding_rejects_the_snapshot_when_unicode_escapes_exceed_the_byte_limit():
    """
    Verify that escaped Unicode can exceed the wire budget even after capture truncates the input.
    """
    reader = Snapshotter(SnapshotLimits(max_bytes=128))
    snapshot = reader.capture("温" * 40)
    assert snapshot.truncation == "max_bytes"
    assert reader.encode(snapshot) is None
    assert reader.diagnostics() == {"max_bytes": 2, "encode_failed": 1}


def test_capture_rejects_oversized_integers_but_accepts_none():
    """
    Distinguish an oversized integer from a valid None value and check strict error propagation.
    """
    limits = SnapshotLimits(max_bytes=128)
    reader = Snapshotter(limits)
    assert reader.capture(1 << 1024) is None
    assert reader.diagnostics() == {"max_bytes": 1, "capture_failed": 1}
    assert reader.capture(None) == Snapshot("NoneType", None)
    with pytest.raises(SnapshotTooLarge):
        Snapshotter(limits, strict=True).capture(1 << 1024)


def test_capture_detaches_nonempty_sets_without_assuming_iteration_order():
    """
    Preserve both set kinds and their elements after the mutable input changes.
    """
    reader = Snapshotter(strict=True)
    source = {1, 2}
    mutable = reader.capture(source)
    frozen = reader.capture(frozenset(source))
    source.clear()
    assert mutable.kind == "set"
    assert frozen.kind == "frozenset"
    for snapshot in (mutable, frozen):
        assert snapshot.size == len(snapshot.value) == 2
        assert isinstance(snapshot.value, tuple)
        assert set(snapshot.value) == {Snapshot("int", 1), Snapshot("int", 2)}
        assert snapshot.truncation is None
    assert reader.diagnostics() == {}


@pytest.mark.parametrize("strict", [False, True])
def test_capture_handles_a_list_size_change_during_traversal(monkeypatch, strict):
    """
    Detect a mid-iteration mutation and allow the next capture to succeed (DESIGN.md, section 3.2).

    Args:
        monkeypatch: Fixture restoring the integer adapter after the test.
        strict: Whether the caller receives the original traversal error.
    """
    reader = Snapshotter(strict=strict)
    data = [1, 2]
    capture_int = _ADAPTERS[int]

    def remove_sibling(capture, value, depth):
        """
        Remove a child after iteration starts, without relying on another thread's timing.

        Args:
            capture: State for the current traversal.
            value: First list element.
            depth: Element depth relative to the root.

        Returns:
            The original integer adapter's snapshot.
        """
        data.pop()
        return capture_int(capture, value, depth)

    monkeypatch.setitem(_ADAPTERS, int, remove_sibling)
    if strict:
        with pytest.raises(RuntimeError, match="size changed"):
            reader.capture(data)
    else:
        assert reader.capture(data) is None
    assert reader.capture([True]) == Snapshot("list", (Snapshot("bool", True),), 1)
    assert reader.diagnostics() == {"capture_failed": 1}


def test_concurrent_captures_isolate_budgets_and_accumulate_diagnostics(monkeypatch):
    """
    Overlap traversals of a shared child on one reader (DESIGN.md, section 3.2).

    Args:
        monkeypatch: Fixture restoring the integer adapter after all workers exit.
    """
    workers = 4
    barrier = Barrier(workers, timeout=10)
    capture_int = _ADAPTERS[int]

    def capture_together(capture, value, depth):
        """
        Wait until all readers are inside the shared list before completing the leaf.

        Args:
            capture: State for one worker's traversal.
            value: Shared integer leaf.
            depth: Leaf depth relative to the root.

        Returns:
            The original integer adapter's snapshot.

        Raises:
            BrokenBarrierError: The workers did not reach the leaf together in time.
        """
        barrier.wait()
        return capture_int(capture, value, depth)

    monkeypatch.setitem(_ADAPTERS, int, capture_together)
    reader = Snapshotter(SnapshotLimits(max_nodes=4), strict=True)
    shared = [42, 43]
    names = [f"worker-{index}" for index in range(workers)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        snapshots = list(pool.map(reader.capture, [(name, shared) for name in names]))

    child = Snapshot("list", (Snapshot("int", 42),), 2, "max_nodes")
    for name, snapshot in zip(names, snapshots):
        assert snapshot == Snapshot(
            "tuple", (Snapshot("str", name, len(name)), child), 2
        )
    assert reader.diagnostics() == {"max_nodes": workers}


def test_diagnostics_return_independent_copies_of_cumulative_counts():
    """
    Protect previous reports and internal counts from mutations in either direction.
    """
    reader = Snapshotter(strict=True)
    reader.capture(object())
    first = reader.diagnostics()
    reader.capture(object())
    assert first == {"unsupported": 1}
    first.clear()
    assert reader.diagnostics() == {"unsupported": 2}
    assert Snapshotter().diagnostics() == {}
