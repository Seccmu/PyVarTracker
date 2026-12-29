"""
PyVarTracker captures explicit variable snapshots for local monitoring.

Each snapshot represents the value at the time of the call (DESIGN.md, section 2.1).
"""

from dataclasses import dataclass
from typing import Any, Dict, Mapping

from . import runtime
from .config import SnapshotLimits, StorageLimits
from .storage import _validate_name

__all__ = [
    "SnapshotLimits", "StorageLimits", "Tracker", "configure", "diagnostics", "flush",
    "remove", "track_value", "track_values", "tracker",
]


def configure(**options) -> None:
    """
    Change process-wide settings without starting a writer (DESIGN.md, sections 2.6 and 3.1).

    Args:
        **options: Supply only settings to change. workspace is a local directory or None for the
            user default. enabled defaults to True unless VARTRC_ENABLED=0 at import. strict defaults
            to False. snapshot_limits and storage_limits take SnapshotLimits and StorageLimits.
            queue_size defaults to 256 outstanding operations and heartbeat_interval to 1 second.

    Raises:
        TypeError: An option is unknown or has the wrong type.
        ValueError: A directory, size or interval is invalid.

    Warning:
        Changing workspace starts a new source session. Already accepted work keeps its destination.
        Disabling tracking stops new submissions and heartbeats while accepted work drains.
    """
    runtime.current.configure(**options)


def track_value(value: Any, *, name: str, source: str, category: str) -> bool:
    """
    Capture one variable, including a dictionary as a single value (DESIGN.md, section 2.2).

    Args:
        value: Current value to detach on the calling thread.
        name: Nonblank literal variable name.
        source: Nonblank source owned by this process.
        category: Nonblank category within the source.

    Returns:
        True when queued, False when disabled or rejected in default mode.

    Raises:
        Exception: The original synchronous error in strict mode.
    """
    return runtime.current.submit(source, category, value, name=name)


def track_values(values: Mapping[str, Any], *, source: str, category: str) -> bool:
    """
    Capture one atomic batch, preserving variables omitted from it (DESIGN.md, sections 2.2–2.3).

    Args:
        values: Nonempty mapping of literal variable names to current values.
        source: Nonblank source owned by this process.
        category: Nonblank category shared by the batch.

    Returns:
        True when the entire batch is queued, False when disabled or rejected in default mode.

    Raises:
        Exception: The original synchronous error in strict mode.

    Warning:
        Synchronize capture with concurrent mutations when consistent inputs are required
        (DESIGN.md, section 3.2). Background failures are reported by diagnostics().
    """
    return runtime.current.submit(source, category, values)


def remove(name: str, *, source: str, category: str) -> bool:
    """
    Queue removal of one variable in the same order as updates (DESIGN.md, section 2.3).

    Args:
        name: Literal top-level variable name.
        source: Source owning the variable.
        category: Category containing the variable.

    Returns:
        True when queued, False when disabled or rejected in default mode.

    Raises:
        Exception: The original synchronous error in strict mode.
    """
    return runtime.current.submit(source, category, None, name=name, remove=True)


@dataclass(frozen=True)
class Tracker:
    """
    Bind names while resolving the current process runtime at each call (DESIGN.md, section 2.5).

    Attributes:
        source: Literal source name.
        category: Literal category name.
    """

    source: str
    category: str

    def __post_init__(self) -> None:
        """
        Validate the binding before it can be used.

        Raises:
            ValueError: Either name is blank or not a string.
        """
        _validate_name("source", self.source)
        _validate_name("category", self.category)

    def track_value(self, value: Any, *, name: str) -> bool:
        """
        Capture one value with the same error and acceptance rules as track_value.

        Args:
            value: Current value to detach.
            name: Literal variable name.

        Returns:
            Whether the operation was queued.
        """
        return track_value(value, name=name, source=self.source, category=self.category)

    def track_values(self, values: Mapping[str, Any]) -> bool:
        """
        Capture an atomic batch with the same error and acceptance rules as track_values.

        Args:
            values: Nonempty mapping of names to current values.

        Returns:
            Whether the entire batch was queued.
        """
        return track_values(values, source=self.source, category=self.category)

    def remove(self, name: str) -> bool:
        """
        Queue a removal shared by every binding to this category.

        Args:
            name: Literal top-level variable name.

        Returns:
            Whether the removal was queued.
        """
        return remove(name, source=self.source, category=self.category)


def tracker(*, source: str, category: str) -> Tracker:
    """
    Bind a source and category without registering an owner or starting a thread.

    Args:
        source: Nonblank source name.
        category: Nonblank category name.

    Returns:
        A binding using the same process-wide state as the top-level functions.

    Raises:
        ValueError: A binding name is invalid.
    """
    return Tracker(source, category)


def diagnostics() -> Dict[str, int]:
    """
    Read this process's cumulative tracking diagnostics.

    Returns:
        A copy of event counts including pending work. Absent events have count zero.
    """
    return runtime.current.diagnostics()


def flush(timeout: float = 5.0) -> bool:
    """
    Wait for all operations accepted before this call to finish processing.

    Args:
        timeout: Maximum wait in seconds. Zero checks once without waiting.

    Returns:
        False on timeout. True includes permanent failures counted by diagnostics()['write_failed'].

    Raises:
        ValueError: The timeout is outside the supported nonnegative range.
    """
    return runtime.current.flush(timeout)
