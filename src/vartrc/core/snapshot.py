"""
Capture bounded snapshots without invoking application-defined preview hooks.

DESIGN.md sections 2.1 and 6.1–6.3 define the ownership, type safety, and resource limits.
"""

from collections import Counter
from threading import Lock
from typing import Any, Dict, Optional, Set, Tuple, Union

from ..config import SnapshotLimits
from .codec import SnapshotTooLarge, encode_snapshot
from .models import Snapshot


class _Capture:
    """
    Keep traversal state local to one top-level variable.

    Attributes:
        limits: Limits shared by all branches of this traversal.
        nodes_left: Remaining nodes after accounting for any reserved dictionary values.
        bytes_left: Remaining allowance for variable-length scalar data.
        active: Container identities on the current recursion path.
        events: Diagnostic counts to merge when this capture finishes or fails.
    """

    def __init__(self, limits: SnapshotLimits):
        self.limits = limits
        self.nodes_left = limits.max_nodes
        self.bytes_left = limits.max_bytes
        self.active: Set[int] = set()
        self.events = Counter()

    def take(self, value: Any, depth: int = 0) -> Snapshot:
        """
        Charge one node and dispatch to an adapter for the exact input type.

        Args:
            value: Object at the current position in the traversal.
            depth: Distance from the root, starting at zero.

        Returns:
            A detached node, including a type-name preview for unsupported objects.

        Raises:
            SnapshotTooLarge: An integer exceeds the remaining byte allowance.
            RuntimeError: A container size change is detected during traversal.

        Warning:
            Callers must ensure that at least one node remains before descending into a child.
        """
        self.nodes_left -= 1
        value_type = type(value)
        # A custom metaclass can run application code during hashing, equality checks, or class name lookup.
        # Bypass its hooks for both adapter dispatch and the fallback name (DESIGN.md, section 6.1).
        adapter = _ADAPTERS.get(value_type) if type(value_type) is type else None
        if adapter is None:
            self.events["unsupported"] += 1
            name = type.__dict__["__name__"].__get__(value_type)
            return self._text(name if type(name) is str else "?", "unsupported")
        return adapter(self, value, depth)

    def _scalar(self, value: Any, depth: int) -> Snapshot:
        """
        Retain an immutable scalar within the capture budget.

        Args:
            value: None, a boolean, an integer, or a float.
            depth: Current adapter depth. Scalar nodes have no children.

        Returns:
            A node preserving the scalar's exact type.

        Raises:
            SnapshotTooLarge: The full integer magnitude exceeds the remaining byte allowance.
        """
        if type(value) is int:
            # Truncating an arbitrary-precision integer could display a plausible but incorrect measurement.
            self.bytes_left -= (value.bit_length() + 7) // 8
            if self.bytes_left < 0:
                raise SnapshotTooLarge("Integer exceeds max_bytes")
        return Snapshot(type(value).__name__, value)

    def _text(self, value: Union[str, bytes], kind: str) -> Snapshot:
        """
        Capture a bounded prefix and charge it against the shared byte allowance.

        Args:
            value: Text or bytes to retain.
            kind: Node tag, including 'unsupported' when the text is a fallback type name.

        Returns:
            A node with the original length and the limiting budget if the prefix was shortened.
        """
        # Reserving four bytes per code point avoids encoding the input on the caller's thread.
        # JSON escaping can require more space, so the writer checks the final byte count independently.
        width = 4 if type(value) is str else 1
        size = len(value)
        length = min(size, self.limits.max_string_length, self.bytes_left // width)
        self.bytes_left -= length * width
        reason = None
        if length < size:
            reason = (
                "max_string_length"
                if length == self.limits.max_string_length
                else "max_bytes"
            )
            self.events[reason] += 1
        return Snapshot(kind, value[:length], size, reason)

    def _string(self, value: Union[str, bytes], depth: int) -> Snapshot:
        """
        Capture a string or byte string with its original type tag.

        Args:
            value: Built-in string or byte string.
            depth: Current adapter depth. Strings are treated as leaves.

        Returns:
            A bounded string or byte string node.
        """
        return self._text(value, type(value).__name__)

    def _pair(self, item: Tuple[Any, Any], depth: int) -> Tuple[Snapshot, Snapshot]:
        """
        Capture one complete dictionary entry.

        Args:
            item: Dictionary key and value. The traversal must have at least two nodes left.
            depth: Depth shared by the key and value nodes.

        Returns:
            A pair of detached nodes in key, value order.
        """
        key, value = item
        # Reserve the value's node before descending into a compound key that could exhaust the budget.
        self.nodes_left -= 1
        key_node = self.take(key, depth)
        self.nodes_left += 1
        return key_node, self.take(value, depth)

    def _container(self, value, depth: int) -> Snapshot:
        """
        Traverse a built-in container within the remaining budgets.

        Args:
            value: Container selected by exact type dispatch.
            depth: Container depth, with the root at zero.

        Returns:
            A node holding immutable children, or a cycle marker for an active ancestor.

        Raises:
            RuntimeError: A container size change is detected during traversal.
        """
        identity = id(value)
        kind = type(value).__name__
        if identity in self.active:
            self.events["cycle"] += 1
            return Snapshot("cycle", kind)

        size = len(value)
        if size and depth >= self.limits.max_depth:
            self.events["max_depth"] += 1
            return Snapshot(kind, (), size, "max_depth")

        mapping = type(value) is dict
        entries = value.items() if mapping else value
        required_nodes = 2 if mapping else 1
        capture_item = self._pair if mapping else self.take
        items = []
        reason = None
        self.active.add(identity)
        try:
            for item in entries:
                if len(items) >= self.limits.max_items:
                    reason = "max_items"
                    break
                if self.nodes_left < required_nodes:
                    reason = "max_nodes"
                    break
                items.append(capture_item(item, depth + 1))
        finally:
            # A shared child reached through a sibling is valid. Keeping a global visited set would hide it.
            self.active.remove(identity)

        if len(value) != size:
            raise RuntimeError("Container size changed during snapshot capture")
        if reason:
            self.events[reason] += 1
        return Snapshot(kind, tuple(items), size, reason)


# Do not dispatch by isinstance. Built-in subclasses can override iteration and execute application code.
_ADAPTERS = {
    type(None): _Capture._scalar,
    bool: _Capture._scalar,
    int: _Capture._scalar,
    float: _Capture._scalar,
    str: _Capture._string,
    bytes: _Capture._string,
    dict: _Capture._container,
    list: _Capture._container,
    tuple: _Capture._container,
    set: _Capture._container,
    frozenset: _Capture._container,
}


class Snapshotter:
    """
    Capture values synchronously and expose a separate encoding step for the writer.

    Attributes:
        limits: Per-variable capture and encoding limits.
        strict: Whether to propagate synchronous capture failures (DESIGN.md, section 2.6).
    """

    def __init__(
        self, limits: SnapshotLimits = SnapshotLimits(), *, strict: bool = False
    ):
        if not isinstance(limits, SnapshotLimits):
            raise TypeError("limits must be a SnapshotLimits instance")
        if type(strict) is not bool:
            raise TypeError("strict must be a bool")
        self.limits = limits
        self.strict = strict
        self._events = Counter()
        self._lock = Lock()

    def capture(self, value: Any) -> Optional[Snapshot]:
        """
        Detach a value on the calling thread and accumulate diagnostics for this attempt.

        Args:
            value: Current value of one top-level variable.

        Returns:
            A snapshot on success, including a 'NoneType' node for a Python None value.
            A return value of None signals a failed capture in default mode.

        Raises:
            Exception: In strict mode, the original error raised during capture.

        Warning:
            Size checks can miss concurrent in-place updates. For a consistent read, guard capture and
            all mutations with the same application lock (DESIGN.md, section 3.2).
        """
        capture = _Capture(self.limits)
        try:
            return capture.take(value)
        except Exception as error:
            capture.events["capture_failed"] += 1
            if isinstance(error, SnapshotTooLarge):
                capture.events["max_bytes"] += 1
            if self.strict:
                raise
            return None
        finally:
            if capture.events:
                with self._lock:
                    self._events.update(capture.events)

    def encode(self, snapshot: Snapshot) -> Optional[bytes]:
        """
        Encode a captured value and record writer-side failures.

        Args:
            snapshot: A successfully captured root node.

        Returns:
            A complete JSON document as bytes, or None on failure even in strict mode.

        Warning:
            If any variable fails to encode, publishing the remaining values would violate batch
            atomicity (DESIGN.md, section 2.2).
        """
        try:
            return encode_snapshot(snapshot, self.limits.max_bytes)
        except Exception as error:
            with self._lock:
                self._events["encode_failed"] += 1
                if isinstance(error, SnapshotTooLarge):
                    self._events["max_bytes"] += 1
            return None

    def diagnostics(self) -> Dict[str, int]:
        """
        Read cumulative event counts without resetting them.

        Returns:
            A copy of the counters for this instance. One variable may trigger multiple events,
            including separate byte-limit events during capture and encoding.
        """
        with self._lock:
            return dict(self._events)
