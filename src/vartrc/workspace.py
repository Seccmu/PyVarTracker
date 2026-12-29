"""
Locate and open a local SQLite workspace (DESIGN.md, sections 3.1 and 5).
"""

import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator, Optional, Union

Workspace = Optional[Union[str, os.PathLike]]


def _default_directory() -> Path:
    """
    Select the current account's state directory independently of the Python environment.

    Returns:
        The default workspace directory without creating it.
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", ""))
        if not base.is_absolute():
            base = Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        # XDG Base Directory Specification, section 3: relative environment paths are invalid.
        base = Path(os.environ.get("XDG_STATE_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".local" / "state"
    return base / "vartrc" / "default"


def database_path(workspace: Workspace = None) -> Path:
    """
    Resolve the database filename without creating any files.

    Args:
        workspace: Local directory, relative to the calling process if needed, or None for the user default.

    Returns:
        Absolute path shared by writers and viewers.

    Raises:
        ValueError: The directory is blank or uses a network share path.

    Warning:
        Mapped drives and mounted filesystems must also be local for WAL shared memory to work.
    """
    if workspace is None:
        directory = _default_directory()
    else:
        if not os.fspath(workspace).strip():
            raise ValueError("workspace must be a nonempty directory path")
        directory = Path(workspace).expanduser()
    if str(directory).startswith(("\\\\", "//")):
        raise ValueError("workspace must be on a local disk")
    return directory.resolve() / "state.sqlite3"


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sources (
    name TEXT PRIMARY KEY NOT NULL,
    instance TEXT NOT NULL,
    host TEXT NOT NULL,
    pid INTEGER NOT NULL,
    started_ns INTEGER NOT NULL,
    heartbeat_ns INTEGER NOT NULL,
    version INTEGER NOT NULL,
    state_bytes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS variables (
    source TEXT NOT NULL REFERENCES sources(name) ON DELETE CASCADE,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    captured_ns INTEGER NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER,
    truncation TEXT,
    state_bytes INTEGER NOT NULL,
    payload BLOB NOT NULL,
    PRIMARY KEY (source, category, name)
);
CREATE INDEX IF NOT EXISTS variable_usage ON variables(source, category, state_bytes);
COMMIT;
"""


def _enable_wal(database: sqlite3.Connection) -> None:
    """
    Handle competing journal mode changes when writers start together on an empty database.

    Args:
        database: New writer connection outside a transaction.

    Raises:
        sqlite3.OperationalError: WAL is unavailable or contention persists.
    """
    # A shared-to-exclusive lock upgrade can return SQLITE_BUSY without invoking the busy handler.
    # Older Python versions expose only the error text (SQLite sqlite3_busy_handler documentation).
    deadline = time.monotonic() + 5
    while True:
        try:
            mode = database.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            break
        except sqlite3.OperationalError as error:
            if str(error) != "database is locked" or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
    if mode != "wal":
        raise sqlite3.OperationalError("workspace requires SQLite WAL mode")


@contextmanager
def connect(workspace: Workspace, *, readonly: bool) -> Iterator[sqlite3.Connection]:
    """
    Own a connection on the opening thread until the context exits.

    Args:
        workspace: Local directory or None for the default workspace.
        readonly: Open an existing database in SQLite read-only mode for a viewer.

    Yields:
        A connection ready for explicit transactions.

    Raises:
        OSError: The directory cannot be created.
        sqlite3.Error: Opening the database, enabling WAL or initializing the schema failed.
    """
    path = database_path(workspace)
    if readonly:
        # URI escaping keeps literal percent signs and fragments in directory names (SQLite URI filenames).
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
            yield database
        return

    path.parent.mkdir(mode=0o700 if workspace is None else 0o777, parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(path))) as database:
        _enable_wal(database)
        database.execute("PRAGMA foreign_keys = ON")
        database.executescript(_SCHEMA)
        yield database
