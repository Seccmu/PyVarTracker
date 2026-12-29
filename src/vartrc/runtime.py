"""
Coordinate process-local capture, ordered acceptance and background writes (DESIGN.md, sections 2, 3 and 6).
"""

import os
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Mapping
from contextlib import ExitStack
from copy import copy
from dataclasses import dataclass, field, replace
from multiprocessing.util import Finalize
from threading import Condition, Thread, TIMEOUT_MAX
from typing import Any, Dict, NamedTuple, Optional

from . import storage
from .config import SnapshotLimits, StorageLimits
from .core.models import Snapshot
from .core.snapshot import Snapshotter
from .workspace import Workspace, database_path

_BATCH = object()


@dataclass(frozen=True)
class Settings:
    """
    Hold validated options for one process (DESIGN.md, sections 2.6 and 6.2).

    Attributes:
        workspace: Local workspace directory or None for the account default.
        enabled: Whether to accept calls and send heartbeats.
        strict: Whether to propagate synchronous errors.
        snapshot_limits: Per-variable capture and encoding limits.
        storage_limits: State budgets for the writer.
        queue_size: Maximum outstanding mutations, including the one being written.
        heartbeat_interval: Seconds between source activity updates.
    """

    workspace: Workspace = None
    enabled: bool = field(default_factory=lambda: os.environ.get("VARTRC_ENABLED") != "0")
    strict: bool = False
    snapshot_limits: SnapshotLimits = SnapshotLimits()
    storage_limits: StorageLimits = StorageLimits()
    queue_size: int = 256
    heartbeat_interval: float = 1.0

    def __post_init__(self) -> None:
        """
        Reject invalid options before replacing the active configuration.

        Raises:
            TypeError: A switch or limits object has the wrong type.
            ValueError: Queue size or heartbeat interval is outside its supported range.
        """
        if type(self.enabled) is not bool or type(self.strict) is not bool:
            raise TypeError("enabled and strict must be bool")
        if not isinstance(self.snapshot_limits, SnapshotLimits):
            raise TypeError("snapshot_limits must be SnapshotLimits")
        if not isinstance(self.storage_limits, StorageLimits):
            raise TypeError("storage_limits must be StorageLimits")
        if type(self.queue_size) is not int or self.queue_size < 1:
            raise ValueError("queue_size must be a positive integer")
        interval = self.heartbeat_interval
        if type(interval) not in (int, float) or not 0 < interval <= TIMEOUT_MAX:
            raise ValueError("heartbeat_interval must be positive and within the thread timeout range")


@dataclass
class _Source:
    """
    Keep acceptance order and writer ownership separate for each source.

    Attributes:
        name: Literal source name in the selected workspace.
        version: Last accepted mutation, assigned while holding the queue lock.
        owner: Registration held by the writer across reconnects.
        retired: Permanent loss of ownership for this source session.
    """

    name: str
    version: int = 0
    owner: Optional[storage.Source] = None
    retired: bool = False


class _Batch(NamedTuple):
    """
    Retain all inputs for one atomic write, including its configuration, across retries.

    Attributes:
        settings: Options in effect at acceptance.
        snapshotter: Encoder using the original capture limits.
        source: Instance shared by all categories of the source.
        category: Literal category name.
        version: Accepted source version.
        captured_ns: Unix nanoseconds at the start of synchronous capture.
        values: Detached snapshots owned exclusively by this batch.
        removal: Name to remove, or None for a publication.
    """

    settings: Settings
    snapshotter: Snapshotter
    source: _Source
    category: str
    version: int
    captured_ns: int
    values: Dict[str, Snapshot]
    removal: Optional[str]


class Runtime:
    """
    Own a bounded FIFO and a lazy writer for one process.

    The condition protects acceptance, configuration and counters. Capture, SQLite operations and
    encoding run outside the condition so a blocked writer cannot hold up callers (DESIGN.md, section 6.3).
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or Settings()
        self._snapshotter = Snapshotter(self.settings.snapshot_limits, strict=True)
        self._condition = Condition()
        self._queue = deque()
        self._sources = {}  # type: Dict[str, _Source]
        self._events = Counter()
        self._thread = None  # type: Optional[Thread]
        self._stopping = False
        self._last_heartbeat = time.monotonic()

    def configure(self, **options) -> None:
        """
        Apply a validated partial update while keeping accepted work bound to its original destination.

        Args:
            **options: Fields of Settings to change.

        Raises:
            ValueError: The workspace points to a file or a setting has an invalid value.
            TypeError: A setting is unknown or has the wrong type.
        """
        if options.get("workspace") is not None:
            directory = database_path(options["workspace"]).parent
            if directory.is_file():
                raise ValueError("workspace must be a directory")
            options["workspace"] = directory
        with self._condition:
            settings = replace(self.settings, **options)
            if settings == self.settings:
                return
            if settings.workspace != self.settings.workspace:
                self._sources = {}
            if settings.snapshot_limits != self.settings.snapshot_limits:
                # Share the diagnostic counter and its lock while queued batches keep their original limits.
                self._snapshotter = copy(self._snapshotter)
                self._snapshotter.limits = settings.snapshot_limits
            self.settings = settings
            self._condition.notify_all()

    def submit(self, source: str, category: str, values: Any, *, name: Any = _BATCH, remove: bool = False) -> bool:
        """
        Detach every input on the calling thread and accept the mutation as one unit.

        Args:
            source: Literal source name.
            category: Category shared by the batch.
            values: A mapping of top-level names to values, or a single value when name is given.
            name: Single variable name for an update or removal.
            remove: Request deletion of name instead of capture.

        Returns:
            True on acceptance, False when disabled or rejected in default mode.

        Raises:
            Exception: The original synchronous error in strict mode.
        """
        with self._condition:
            settings = self.settings
            snapshotter = self._snapshotter
        if not settings.enabled:
            return False
        try:
            storage._validate_name("source", source)
            storage._validate_name("category", category)
            captured_ns = time.time_ns()
            snapshots = {}
            if name is not _BATCH:
                storage._validate_name("name", name)
                if not remove:
                    snapshots[name] = snapshotter.capture(values)
            else:
                if not isinstance(values, Mapping) or not values:
                    raise ValueError("values must be a nonempty mapping")
                if len(values) > settings.storage_limits.max_category_variables:
                    raise storage.StorageFull("max_category_variables")
                for key, value in values.items():
                    storage._validate_name("name", key)
                    snapshots[key] = snapshotter.capture(value)
            self._accept(settings, source, category, captured_ns, snapshots, name if remove else None)
            return True
        except Exception as error:
            with self._condition:
                self._events["rejected"] += 1
                if isinstance(error, storage.StorageFull):
                    self._events["storage_full"] += 1
            if settings.strict:
                raise
            return False

    def _accept(
        self, settings: Settings, source: str, category: str, captured_ns: int,
        snapshots: Dict[str, Snapshot], removal: Optional[str],
    ) -> None:
        """
        Assign a version and append under the same lock (DESIGN.md, section 2.4).

        Args:
            settings: Options observed before capture.
            source: Validated source name.
            category: Validated category name.
            captured_ns: Capture time in Unix nanoseconds.
            snapshots: Detached values transferred to the queue.
            removal: Name to remove, or None for updates.

        Raises:
            RuntimeError: The session changed, the source is unavailable or the writer could not start.
            BufferError: The bounded FIFO is full.
        """
        with self._condition:
            if self._stopping or settings is not self.settings:
                raise RuntimeError("tracking configuration changed during capture")
            state = self._sources.get(source)
            if state is None:
                if len(self._sources) >= settings.storage_limits.max_sources:
                    raise storage.StorageFull("max_sources")
                state = _Source(source)
            if state.retired:
                raise storage.StaleInstance(source)
            if len(self._queue) >= settings.queue_size:
                self._events["queue_full"] += 1
                raise BufferError("tracking queue is full")
            if self._thread is None:
                thread = Thread(target=self._run, name="vartrc-writer", daemon=True)
                thread.start()
                self._thread = thread
                # multiprocessing workers can bypass normal atexit callbacks (DESIGN.md, section 3.3).
                Finalize(None, self.stop, exitpriority=10)
            batch = _Batch(
                settings, self._snapshotter, state, category, state.version + 1, captured_ns, snapshots, removal
            )
            self._queue.append(batch)
            state.version = batch.version
            self._sources[source] = state
            self._events["accepted"] += 1
            self._condition.notify_all()

    def diagnostics(self) -> Dict[str, int]:
        """
        Read counters without resetting them.

        Returns:
            A detached copy of capture and writer events plus the current pending count.
        """
        with self._condition:
            events = self._events.copy()
            events.update(self._snapshotter.diagnostics())
            events["pending"] = len(self._queue)
            return dict(events)

    def flush(self, timeout: float) -> bool:
        """
        Wait only for mutations accepted before this call.

        Args:
            timeout: Maximum wait in seconds. Zero polls once.

        Returns:
            True when all prior mutations have committed or failed permanently.

        Raises:
            ValueError: The timeout is invalid.
        """
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("timeout must be within the nonnegative thread timeout range")
        with self._condition:
            target = self._events["accepted"]
            return self._condition.wait_for(
                lambda: self._events["committed"] + self._events["write_failed"] >= target, timeout
            )

    def stop(self) -> None:
        """
        Request a bounded best-effort drain during normal process shutdown (DESIGN.md, section 3.3).
        """
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def _next(self, sent_heartbeat: bool):
        """
        Wait for a queued batch or the independent heartbeat deadline.

        Args:
            sent_heartbeat: Give a waiting batch priority immediately after a heartbeat round.

        Returns:
            Writer settings, encoder, batch and heartbeat targets, or None after shutdown drains the queue.
        """
        with self._condition:
            while not self._stopping or self._queue:
                settings = self.settings
                delay = None
                if settings.enabled and self._sources and not self._stopping and not (sent_heartbeat and self._queue):
                    now = time.monotonic()
                    delay = settings.heartbeat_interval - (now - self._last_heartbeat)
                    if delay <= 0:
                        self._last_heartbeat = now
                        owners = [state for state in self._sources.values() if state.owner and not state.retired]
                        if owners:
                            return settings, self._snapshotter, None, owners
                        delay = None
                if self._queue:
                    batch = self._queue[0]
                    return batch.settings, batch.snapshotter, batch, ()
                self._condition.wait(delay)
            return None

    def _retire(self, state: _Source) -> None:
        """
        Prevent stale retries and future heartbeats after takeover (DESIGN.md, section 3.3).

        Args:
            state: Source whose ownership was lost.
        """
        with self._condition:
            state.retired = True
            self._events["stale_instance"] += 1

    def _apply(self, writer: storage.Writer, batch: _Batch) -> bool:
        """
        Register each source once and reuse its original identity on reconnect.

        Args:
            writer: Connection owned by this background thread.
            batch: Head of the queue, retained until a terminal outcome.

        Returns:
            True for a committed operation, False if this source was displaced.
        """
        state = batch.source
        if state.retired:
            return False
        if state.owner is None:
            state.owner = writer.claim(state.name)
        try:
            if batch.removal is None:
                writer.publish(
                    state.owner, batch.category, batch.values, version=batch.version, captured_ns=batch.captured_ns
                )
            else:
                writer.remove(state.owner, batch.category, batch.removal, version=batch.version)
        except storage.StaleInstance:
            self._retire(state)
            return False
        return True

    def _run(self) -> None:
        """
        Keep the head batch on transient failure and reconnect without taking ownership again.

        Only this thread uses the SQLite connection. Queue length includes the in-flight batch
        so neither contention nor a retry can create unbounded pending work (DESIGN.md, section 6.3).
        """
        with ExitStack() as connections:
            active = None
            sent_heartbeat = False
            while True:
                work = self._next(sent_heartbeat)
                if work is None:
                    return
                settings, snapshotter, batch, owners = work
                sent_heartbeat = batch is None
                committed = False
                try:
                    if active is not settings:
                        active = None
                        connections.close()
                        connection = storage.open_writer(
                            settings.workspace, snapshotter=snapshotter, limits=settings.storage_limits
                        )
                        writer = connections.enter_context(connection)
                        active = settings
                    if batch is not None:
                        committed = self._apply(writer, batch)
                    for state in owners:
                        try:
                            writer.heartbeat(state.owner)
                        except storage.StaleInstance:
                            self._retire(state)
                except (sqlite3.OperationalError, OSError):
                    active = None
                    connections.close()
                    with self._condition:
                        self._events["storage_error"] += 1
                        if not self._stopping:
                            self._events["retries"] += 1
                            self._condition.wait_for(lambda: self._stopping, timeout=0.1)
                            continue
                except Exception as error:
                    with self._condition:
                        if isinstance(error, storage.StorageFull):
                            self._events["storage_full"] += 1
                        elif isinstance(error, storage.StaleVersion):
                            self._events["stale_version"] += 1
                        else:
                            self._events["writer_error"] += 1
                if batch is not None:
                    with self._condition:
                        self._queue.popleft()
                        self._events["committed" if committed else "write_failed"] += 1
                        self._condition.notify_all()
                    # Release potentially large snapshots before blocking on an idle queue.
                    del work, batch


current = Runtime()


def _after_fork() -> None:
    """
    Retain settings but replace inherited locks, queue, ownership and writer (DESIGN.md, section 3.3).
    """
    global current
    current = Runtime(current.settings)


def _register_fork_handler() -> None:
    """
    Install the child reset hook on platforms supporting fork, including direct os.fork calls.
    """
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=_after_fork)


_register_fork_handler()
