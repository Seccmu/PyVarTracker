"""
Publish and read the latest state of local sources (DESIGN.md, sections 2, 3 and 5).
"""

import os
import socket
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Iterator, List, Mapping, NamedTuple, Optional

from .config import StorageLimits
from .core.models import Snapshot
from .core.snapshot import Snapshotter
from .workspace import Workspace, connect


class StaleInstance(RuntimeError):
    """
    Signal that the calling process no longer owns the source.
    """


class StaleVersion(RuntimeError):
    """
    Reject a batch or removal at or below the last committed source version.
    """


class StorageFull(RuntimeError):
    """
    Identify the logical storage budget that prevented a transaction from committing.
    """


class Source(NamedTuple):
    """
    Describe an owner at claim or read time (DESIGN.md, section 3.3).

    Attributes:
        name: Literal source name in this workspace.
        instance: Unique identifier issued on every takeover.
        host: Hostname of the claiming process.
        pid: Process ID at registration.
        started_ns: Instance registration time in Unix nanoseconds.
        heartbeat_ns: Last independent heartbeat in Unix nanoseconds.
        version: Last committed mutation, initially zero.
    """

    name: str
    instance: str
    host: str
    pid: int
    started_ns: int
    heartbeat_ns: int
    version: int


class Variable(NamedTuple):
    """
    Describe one current top-level variable.

    Attributes:
        name: Literal variable name within the selected category.
        version: Source version that last updated this variable.
        captured_ns: Shared batch capture time in Unix nanoseconds.
        kind: Snapshot root type or marker.
        size: Original root length when available.
        truncation: Root limit when truncated, otherwise None.
        payload: Complete encoded snapshot, or None for a metadata-only query.
    """

    name: str
    version: int
    captured_ns: int
    kind: str
    size: Optional[int]
    truncation: Optional[str]
    payload: Optional[bytes] = None


def _validate_name(field: str, value: str) -> None:
    """
    Validate a literal identity without normalizing it (DESIGN.md, section 2.4).

    Args:
        field: Identity component for error reporting.
        value: Proposed source, category or variable name.

    Raises:
        ValueError: The value is not a string with at least one non-whitespace character.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonblank string")


class Writer:
    """
    Serialize operations on one writing thread using one connection.

    Warning:
        Submit mutations in acceptance order per source. Retry a failed transaction with the same
        version before publishing a later one. A takeover permanently invalidates the old instance.
    """

    def __init__(self, database: sqlite3.Connection, snapshotter: Snapshotter, limits: StorageLimits):
        self._database = database
        self._snapshotter = snapshotter
        self._limits = limits

    def claim(self, source: str) -> Source:
        """
        Start a fresh source instance and atomically discard any former owner's variables.

        Args:
            source: Nonblank source name.

        Returns:
            Initial state identifying the owner for all subsequent operations, including reconnects.

        Raises:
            ValueError: The name is invalid.
            StorageFull: The workspace cannot accommodate this instance.

        Warning:
            Claim once on startup. Reclaiming on a retry would displace a newer owner.
        """
        _validate_name("source", source)
        instance = uuid.uuid4().hex
        host = socket.gethostname()
        state_bytes = len(source.encode()) + len(host.encode()) + len(instance)
        with self._database:
            self._database.execute("BEGIN IMMEDIATE")
            now = time.time_ns()
            owner = Source(source, instance, host, os.getpid(), now, now, 0)
            # The foreign key cascades across every category of this source (DESIGN.md, section 3.3).
            self._database.execute("DELETE FROM sources WHERE name = ?", (source,))
            self._database.execute("INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*owner, state_bytes))
            self._check_workspace()
        return owner

    @contextmanager
    def _transaction(self, owner: Source, version: int) -> Iterator[None]:
        """
        Reserve the writer lock before checking ownership and advancing the source version.

        Args:
            owner: Identity returned by claim.
            version: Increasing positive source version.

        Yields:
            Control inside the transaction, rolling back all changes on failure.

        Raises:
            StaleInstance: The caller is no longer the registered owner.
            StaleVersion: A mutation would replay or reorder a committed operation.
        """
        with self._database:
            self._database.execute("BEGIN IMMEDIATE")
            row = self._database.execute(
                "SELECT version FROM sources WHERE name = ? AND instance = ? AND pid = ?",
                (owner.name, owner.instance, os.getpid()),
            ).fetchone()
            if row is None:
                raise StaleInstance(owner.name)
            if type(version) is not int or version <= row[0]:
                raise StaleVersion(owner.name)
            self._database.execute("UPDATE sources SET version = ? WHERE name = ?", (version, owner.name))
            yield

    def heartbeat(self, owner: Source) -> None:
        """
        Refresh source activity independently of variable updates (DESIGN.md, section 5).

        Args:
            owner: Identity returned by claim.

        Raises:
            StaleInstance: The source has changed owners.
        """
        with self._database:
            update = self._database.execute(
                "UPDATE sources SET heartbeat_ns = ? WHERE name = ? AND instance = ? AND pid = ?",
                (time.time_ns(), owner.name, owner.instance, os.getpid()),
            )
            if not update.rowcount:
                raise StaleInstance(owner.name)

    def publish(
        self, owner: Source, category: str, values: Mapping[str, Snapshot], *, version: int, captured_ns: int
    ) -> None:
        """
        Encode a detached batch before taking the database lock (DESIGN.md, sections 2.2 and 6.3).

        Args:
            owner: Identity returned by claim.
            category: Nonblank category shared by all variables.
            values: Nonempty mapping of literal names to detached snapshots.
            version: Increasing positive mutation number within the source instance.
            captured_ns: Common capture time in Unix nanoseconds.

        Raises:
            ValueError: Invalid batch, name or snapshot encoding.
            StaleInstance: The source has changed owners.
            StaleVersion: The version does not advance the committed state.
            StorageFull: The complete update would exceed a configured budget.
            sqlite3.Error: The database transaction failed.
        """
        _validate_name("category", category)
        if not values:
            raise ValueError("values must contain at least one snapshot")
        if len(values) > self._limits.max_category_variables:
            raise StorageFull("max_category_variables")
        rows = []
        batch_bytes = 0
        category_bytes = len(category.encode())
        for name, snapshot in values.items():
            _validate_name("name", name)
            payload = self._snapshotter.encode(snapshot)
            if payload is None:
                raise ValueError(f"failed to encode variable {name!r}")
            state_bytes = category_bytes + len(name.encode()) + len(payload)
            batch_bytes += state_bytes
            if batch_bytes > self._limits.max_category_bytes:
                raise StorageFull("max_category_bytes")
            rows.append(
                (
                    owner.name, category, name, version, captured_ns, snapshot.kind, snapshot.size,
                    snapshot.truncation, state_bytes, payload,
                )
            )

        with self._transaction(owner, version):
            self._database.executemany(
                "INSERT OR REPLACE INTO variables VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
            self._check_variables(owner.name, category)
            self._check_workspace()

    def remove(self, owner: Source, category: str, name: str, *, version: int) -> None:
        """
        Remove a variable, advancing the version even when it is already absent.

        Args:
            owner: Identity returned by claim.
            category: Nonblank category name.
            name: Literal name of the variable.
            version: Increasing positive mutation number within the source instance.

        Raises:
            ValueError: A name is invalid.
            StaleInstance: The source has changed owners.
            StaleVersion: The version does not advance the committed state.
        """
        _validate_name("category", category)
        _validate_name("name", name)
        with self._transaction(owner, version):
            self._database.execute(
                "DELETE FROM variables WHERE source = ? AND category = ? AND name = ?",
                (owner.name, category, name),
            )

    def _check_variables(self, source: str, category: str) -> None:
        """
        Check the final state so a replacement releases its previous allocation in the same transaction.

        Args:
            source: Updated source name.
            category: Updated category name.

        Raises:
            StorageFull: A category or source would exceed its count or byte limit.
        """
        query = "SELECT COUNT(*), SUM(state_bytes) FROM variables WHERE source = ?"
        count, size = self._database.execute(query + " AND category = ?", (source, category)).fetchone()
        if count > self._limits.max_category_variables:
            raise StorageFull("max_category_variables")
        if size > self._limits.max_category_bytes:
            raise StorageFull("max_category_bytes")
        count, size = self._database.execute(query, (source,)).fetchone()
        if count > self._limits.max_source_variables:
            raise StorageFull("max_source_variables")
        if size > self._limits.max_source_bytes:
            raise StorageFull("max_source_bytes")

    def _check_workspace(self) -> None:
        """
        Account for registered sources even before they publish their first variable.

        Raises:
            StorageFull: The source count or combined logical state exceeds the workspace limit.
        """
        count, size = self._database.execute("SELECT COUNT(*), SUM(state_bytes) FROM sources").fetchone()
        if count > self._limits.max_sources:
            raise StorageFull("max_sources")
        variables = self._database.execute("SELECT COALESCE(SUM(state_bytes), 0) FROM variables").fetchone()[0]
        if size + variables > self._limits.max_workspace_bytes:
            raise StorageFull("max_workspace_bytes")


class Reader:
    """
    Query one consistent viewer refresh without modifying the workspace.
    """

    def __init__(self, database: sqlite3.Connection):
        self._database = database

    def sources(self) -> List[Source]:
        """
        Read current owners including those without any variables.

        Returns:
            Source states in name order.
        """
        rows = self._database.execute(
            "SELECT name, instance, host, pid, started_ns, heartbeat_ns, version FROM sources ORDER BY name"
        )
        return [Source(*row) for row in rows]

    def categories(self, source: str) -> List[str]:
        """
        List categories with at least one remaining variable.

        Args:
            source: Literal source name.

        Returns:
            Sorted distinct names, empty for an unknown source.
        """
        rows = self._database.execute(
            "SELECT DISTINCT category FROM variables WHERE source = ? ORDER BY category", (source,)
        )
        return [row[0] for row in rows]

    def variables(self, source: str, category: str, *, include_values: bool = False) -> List[Variable]:
        """
        Read category metadata and optionally the complete values (DESIGN.md, section 7).

        Args:
            source: Literal source name.
            category: Literal category name.
            include_values: Fetch encoded documents in the same query as the metadata.

        Returns:
            Variables in name order, empty for an unknown source or category.
        """
        columns = "name, version, captured_ns, kind, size, truncation"
        if include_values:
            columns += ", payload"
        rows = self._database.execute(
            f"SELECT {columns} FROM variables WHERE source = ? AND category = ? ORDER BY name",
            (source, category),
        )
        return [Variable(*row) for row in rows]


@contextmanager
def open_writer(
    workspace: Workspace = None, *, snapshotter: Optional[Snapshotter] = None, limits: StorageLimits = StorageLimits()
) -> Iterator[Writer]:
    """
    Open or create a workspace for one writing thread.

    Args:
        workspace: Local directory or None for the current account's default.
        snapshotter: Encoder and diagnostics shared with capture, or None for default limits.
        limits: Logical state budgets to enforce for writes from this connection.

    Yields:
        A writer valid until the context exits.

    Raises:
        TypeError: A configuration argument has the wrong type.
    """
    if not isinstance(limits, StorageLimits):
        raise TypeError("limits must be StorageLimits")
    if snapshotter is None:
        snapshotter = Snapshotter()
    if not isinstance(snapshotter, Snapshotter):
        raise TypeError("snapshotter must be a Snapshotter")
    with connect(workspace, readonly=False) as database:
        yield Writer(database, snapshotter, limits)


@contextmanager
def open_reader(workspace: Workspace = None) -> Iterator[Reader]:
    """
    Open a short read transaction for a single refresh (DESIGN.md, sections 2.2 and 5).

    Args:
        workspace: Existing local directory or None for the current account's default.

    Yields:
        A read-only view fixed by the first query and released on exit.

    Warning:
        Close the view before waiting for the next refresh. Long reads can delay WAL checkpoints.
    """
    with connect(workspace, readonly=True) as database:
        database.execute("BEGIN")
        yield Reader(database)
