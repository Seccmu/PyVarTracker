"""
Check workspace isolation, ownership and atomic publication from DESIGN.md sections 2, 3, 5 and 6.
"""

import json
import multiprocessing
import os
import socket
import sqlite3
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from vartrc import storage, workspace
from vartrc.config import SnapshotLimits, StorageLimits
from vartrc.core.models import Snapshot
from vartrc.core.snapshot import Snapshotter


def test_default_paths_follow_the_user_environment(tmp_path, monkeypatch):
    """
    Select each platform's account directory without touching a real user profile.

    Args:
        tmp_path: Stand-in for the user's home directory.
        monkeypatch: Isolate the simulated platform, home and environment.
    """
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    suffix = Path("vartrc/default/state.sqlite3")
    for platform, setting, fallback in (
        ("win32", "LOCALAPPDATA", "AppData/Local"),
        ("linux", "XDG_STATE_HOME", ".local/state"),
    ):
        monkeypatch.setattr(workspace, "sys", SimpleNamespace(platform=platform))
        monkeypatch.delenv(setting, raising=False)
        assert workspace.database_path() == tmp_path / fallback / suffix
        monkeypatch.setenv(setting, "relative")
        assert workspace.database_path() == tmp_path / fallback / suffix
        monkeypatch.setenv(setting, str(tmp_path / "other"))
        assert workspace.database_path() == tmp_path / "other" / suffix
    monkeypatch.setattr(workspace, "sys", SimpleNamespace(platform="darwin"))
    assert workspace.database_path() == tmp_path / "Library/Application Support" / suffix
    assert not list(tmp_path.iterdir())


def test_default_workspace_follows_the_account_across_working_directories(tmp_path, monkeypatch):
    """
    Reopen the default database from a different directory and isolate a second account.

    Args:
        tmp_path: Parent of the simulated account directories.
        monkeypatch: Redirect each account's default location into the temporary directory.
    """
    monkeypatch.setattr(workspace, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "first"))
    with storage.open_writer() as writer:
        owner = writer.claim("app")
    assert (tmp_path / "first/vartrc/default/state.sqlite3").is_file()
    monkeypatch.chdir(tmp_path)
    with storage.open_reader() as reader:
        assert reader.sources() == [owner]
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "second"))
    with storage.open_writer() as writer:
        other = writer.claim("app")
    assert owner.instance != other.instance
    with storage.open_reader(tmp_path / "first/vartrc/default") as reader:
        assert reader.sources() == [owner]


@pytest.mark.parametrize("directory", ["", " \t", "//host/share", r"\\host\share"])
def test_invalid_workspaces_are_rejected(directory):
    """
    Reject blank paths and network shares before creating files.

    Args:
        directory: Invalid workspace argument.
    """
    with pytest.raises(ValueError, match="workspace"):
        workspace.database_path(directory)


def test_explicit_directories_isolate_identical_sources(tmp_path):
    """
    Keep identical identities independent even with URI delimiters in the path.

    Args:
        tmp_path: Parent of the two workspaces.
    """
    for index, directory in enumerate(("工作区 #1", "space%20two")):
        with storage.open_writer(str(tmp_path / directory)) as writer:
            owner = writer.claim("app")
            writer.publish(owner, "c", {"x": Snapshot("int", index)}, version=1, captured_ns=5)
    for directory, expected in (("工作区 #1", "0x0"), ("space%20two", "0x1")):
        assert (tmp_path / directory / "state.sqlite3").is_file()
        with storage.open_reader(tmp_path / directory) as reader:
            value, = reader.variables("app", "c", include_values=True)
            assert json.loads(value.payload)["root"] == {"kind": "int", "value": expected}


def test_readers_only_open_existing_wal_databases(tmp_path):
    """
    Leave missing directories alone and enforce read-only access after writer shutdown.

    Args:
        tmp_path: Parent of an initially missing workspace.
    """
    directory = tmp_path / "shared"
    with pytest.raises(sqlite3.OperationalError), storage.open_reader(directory):
        pytest.fail("A reader opened a missing database")
    assert not directory.exists()
    directory.mkdir()
    with pytest.raises(sqlite3.OperationalError), storage.open_reader(directory):
        pytest.fail("A reader created a database")
    assert not list(directory.iterdir())
    with storage.open_writer(directory) as writer:
        source = writer.claim("app")
    with storage.open_reader(directory) as reader:
        assert reader.sources() == [source]
        assert reader._database.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader._database.execute("DELETE FROM sources")
    with pytest.raises(sqlite3.ProgrammingError):
        reader.sources()


def test_writer_rejects_invalid_configuration_and_unavailable_wal(tmp_path, monkeypatch):
    """
    Validate options before creation and reject a database that cannot enable WAL.

    Args:
        tmp_path: Parent of the workspace.
        monkeypatch: Substitute an in-memory SQLite connection without WAL support.
    """
    for option in ("limits", "snapshotter"):
        with pytest.raises(TypeError, match=option), storage.open_writer(tmp_path, **{option: {}}):
            pytest.fail("The writer accepted an invalid option")
    assert not list(tmp_path.iterdir())
    database = sqlite3.connect(":memory:")
    monkeypatch.setattr(sqlite3, "connect", lambda path: database)
    with pytest.raises(sqlite3.OperationalError, match="WAL"), storage.open_writer(tmp_path):
        pytest.fail("The writer accepted a non-WAL database")
    with pytest.raises(sqlite3.ProgrammingError):
        database.execute("SELECT 1")


def test_wal_initialization_retries_only_temporary_contention(monkeypatch):
    """
    Simulate competing journal mode changes, timeout and an unrelated database error.

    Args:
        monkeypatch: Control the retry clock without waiting for a real database lock.
    """
    clock = Mock()
    clock.monotonic.side_effect = [0, 1, 2, 7, 8]
    monkeypatch.setattr(workspace, "time", clock)
    database = Mock()
    cursor = Mock()
    cursor.fetchone.return_value = ("wal",)
    database.execute.side_effect = [
        sqlite3.OperationalError("database is locked"), cursor,
        sqlite3.OperationalError("database is locked"), sqlite3.OperationalError("disk I/O error"),
    ]
    workspace._enable_wal(database)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        workspace._enable_wal(database)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        workspace._enable_wal(database)
    assert database.execute.call_count == 4
    clock.sleep.assert_called_once()


def test_concurrent_writers_share_the_last_source_slot(tmp_path):
    """
    Race two independent connections for a new workspace with room for only one source.

    Args:
        tmp_path: Parent of the new workspace.
    """
    directory = tmp_path / "shared"
    start = Barrier(2, timeout=10)

    def register(name):
        """
        Attempt one registration on the connection's owning thread.

        Args:
            name: Distinct source name for this writer.

        Returns:
            The committed owner or None when the other writer filled the workspace.
        """
        start.wait()
        with storage.open_writer(directory, limits=StorageLimits(max_sources=1)) as writer:
            start.wait()
            try:
                return writer.claim(name)
            except storage.StorageFull as error:
                assert str(error) == "max_sources"
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, ("a", "b")))
    assert results.count(None) == 1
    with storage.open_reader(directory) as reader:
        assert reader.sources() == [result for result in results if result is not None]


def test_batches_replace_only_named_values_and_preserve_literal_names(tmp_path):
    """
    Preserve case, Unicode, punctuation, timestamps, root metadata and omitted variables.

    Args:
        tmp_path: Isolated workspace.
    """
    capture = Snapshotter(SnapshotLimits(max_items=1))
    category = " 设备/1[0] "
    source = "entry's data"
    with storage.open_writer(tmp_path, snapshotter=capture) as writer:
        owner = writer.claim(source)
        values = {"Motor.speed": capture.capture([1, 2]), "motor.speed": capture.capture({"rpm": 60})}
        writer.publish(owner, category, values, version=1, captured_ns=101)
        with storage.open_reader(tmp_path) as reader:
            assert reader.categories(source) == [category]
            assert reader.categories(source.upper()) == []
            assert reader.variables(source, category.strip()) == []
            assert reader.variables(source, category) == [
                storage.Variable("Motor.speed", 1, 101, "list", 2, "max_items"),
                storage.Variable("motor.speed", 1, 101, "dict", 1, None),
            ]
        writer.publish(owner, category, {"motor.speed": capture.capture(None)}, version=2, captured_ns=202)
        with storage.open_reader(tmp_path) as reader:
            first, second = reader.variables(source, category, include_values=True)
            assert first.version == 1 and first.captured_ns == 101
            assert json.loads(first.payload)["root"] == {
                "kind": "list", "size": 2, "truncation": "max_items", "value": [{"kind": "int", "value": "0x1"}]
            }
            assert second.version == 2 and second.captured_ns == 202
            assert second.kind == "NoneType" and second.size is None
            assert json.loads(second.payload)["root"] == {"kind": "NoneType", "value": None}
        writer.remove(owner, category, "Motor.speed", version=3)
        with storage.open_reader(tmp_path) as reader:
            assert reader.variables(source, category, include_values=True) == [second]
        writer.remove(owner, category, "motor.speed", version=4)
        with storage.open_reader(tmp_path) as reader:
            assert reader.categories(source) == []


@pytest.mark.parametrize("invalid", ["", " \t\n", 1, None])
def test_invalid_names_leave_the_previous_batch_intact(tmp_path, invalid):
    """
    Reject all invalid identity components and empty batches without consuming a version.

    Args:
        tmp_path: Isolated workspace.
        invalid: Invalid source, category or variable name.
    """
    with storage.open_writer(tmp_path) as writer:
        owner = writer.claim("app")
        values = {"x": Snapshot("int", 1)}
        writer.publish(owner, "c", values, version=1, captured_ns=10)
        with pytest.raises(ValueError, match="source"):
            writer.claim(invalid)
        with pytest.raises(ValueError, match="category"):
            writer.publish(owner, invalid, values, version=2, captured_ns=20)
        with pytest.raises(ValueError, match="name"):
            writer.publish(owner, "c", {"y": values["x"], invalid: values["x"]}, version=2, captured_ns=20)
        with pytest.raises(ValueError, match="values"):
            writer.publish(owner, "c", {}, version=2, captured_ns=20)
        with pytest.raises(ValueError, match="category"):
            writer.remove(owner, invalid, "x", version=2)
        with pytest.raises(ValueError, match="name"):
            writer.remove(owner, "c", invalid, version=2)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [owner._replace(version=1)]
        assert reader.variables("app", "c") == [storage.Variable("x", 1, 10, "int", None, None)]


def test_heartbeats_are_independent_of_variable_updates(tmp_path, monkeypatch):
    """
    Use a controlled clock to distinguish registration, capture, publishing and heartbeat times.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Control wall-clock readings in the storage layer.
    """
    clock = SimpleNamespace(time_ns=lambda: 100)
    monkeypatch.setattr(storage, "time", clock)
    with storage.open_writer(tmp_path) as writer:
        owner = writer.claim("app")
        assert owner.host == socket.gethostname() and owner.pid == os.getpid()
        assert owner.started_ns == owner.heartbeat_ns == 100
        clock.time_ns = lambda: 200
        writer.publish(owner, "c", {"x": Snapshot("bool", True)}, version=1, captured_ns=150)
        with storage.open_reader(tmp_path) as reader:
            assert reader.sources() == [owner._replace(version=1)]
            previous = reader.variables("app", "c", include_values=True)
        clock.time_ns = lambda: 300
        writer.heartbeat(owner)
        with storage.open_reader(tmp_path) as reader:
            assert reader.sources() == [owner._replace(version=1, heartbeat_ns=300)]
            assert reader.variables("app", "c", include_values=True) == previous


def _take_over(directory):
    """
    Replace a live process's ownership through a separate connection.

    Args:
        directory: Shared local workspace.

    Returns:
        The new instance at registration.
    """
    with storage.open_writer(directory) as writer:
        owner = writer.claim("app")
        with storage.open_reader(directory) as reader:
            assert reader.categories("app") == []
            assert reader.categories("other") == ["c"]
        writer.publish(owner, "c", {"x": Snapshot("bool", True)}, version=1, captured_ns=30)
        return owner


def test_a_new_process_takes_over_only_its_source(tmp_path):
    """
    Invalidate stale updates, removals and heartbeats even after reconnecting or reusing a PID.

    Args:
        tmp_path: Workspace shared with the spawned process.
    """
    with storage.open_writer(tmp_path) as writer:
        first = writer.claim("app")
        old = writer.claim("app")
        values = {"x": Snapshot("int", 1)}
        with pytest.raises(storage.StaleInstance):
            writer.publish(first, "c", values, version=1, captured_ns=10)
        with pytest.raises(storage.StaleInstance):
            writer.remove(first, "c", "x", version=1)
        with pytest.raises(storage.StaleInstance):
            writer.heartbeat(first)
        other = writer.claim("other")
        writer.publish(other, "c", values, version=1, captured_ns=10)
        writer.publish(old, "c", values, version=1, captured_ns=10)
        writer.publish(old, "d", values, version=2, captured_ns=20)
        with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
            current = pool.submit(_take_over, tmp_path).result(timeout=30)
        assert current.pid != old.pid and current.instance != old.instance
        with pytest.raises(storage.StaleInstance):
            writer.publish(old, "c", values, version=3, captured_ns=40)
        with pytest.raises(storage.StaleInstance):
            writer.remove(old, "c", "x", version=3)
        with pytest.raises(storage.StaleInstance):
            writer.heartbeat(old)
    with storage.open_writer(tmp_path) as writer:
        with pytest.raises(storage.StaleInstance):
            writer.publish(old, "d", values, version=4, captured_ns=50)
        with pytest.raises(storage.StaleInstance):
            writer.heartbeat(current)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [current._replace(version=1), other._replace(version=1)]
        assert reader.categories("app") == ["c"]
        assert reader.variables("app", "c") == [storage.Variable("x", 1, 30, "bool", None, None)]
        assert reader.variables("other", "c") == [storage.Variable("x", 1, 10, "int", None, None)]


def test_a_reader_sees_one_generation_during_a_concurrent_commit(tmp_path):
    """
    Commit on another connection between metadata and value reads in a pinned WAL view.

    Args:
        tmp_path: Shared workspace.
    """
    with storage.open_writer(tmp_path) as writer:
        owner = writer.claim("app")
        first = {"a": Snapshot("int", 1), "b": Snapshot("int", 2)}
        second = {"a": Snapshot("int", 3), "b": Snapshot("int", 4)}
        writer.publish(owner, "c", first, version=1, captured_ns=10)
        with storage.open_reader(tmp_path) as previous:
            assert previous.sources() == [owner._replace(version=1)]
            writer.publish(owner, "c", second, version=2, captured_ns=20)
            with storage.open_reader(tmp_path) as current:
                assert current.sources() == [owner._replace(version=2)]
                new = current.variables("app", "c", include_values=True)
            old = previous.variables("app", "c", include_values=True)
            assert previous.sources() == [owner._replace(version=1)]
    assert [(item.version, item.captured_ns) for item in old] == [(1, 10), (1, 10)]
    assert [(item.version, item.captured_ns) for item in new] == [(2, 20), (2, 20)]
    assert [json.loads(item.payload)["root"]["value"] for item in old] == ["0x1", "0x2"]
    assert [json.loads(item.payload)["root"]["value"] for item in new] == ["0x3", "0x4"]


def test_versions_prevent_replayed_updates_and_removals(tmp_path):
    """
    Reject stale operations across reconnects and preserve a deletion even for an absent name.

    Args:
        tmp_path: Workspace shared across two writer lifetimes.
    """
    values = {"x": Snapshot("int", 1)}
    with storage.open_writer(tmp_path) as writer:
        owner = writer.claim("app")
        writer.publish(owner, "c", values, version=2, captured_ns=10)
    with storage.open_writer(tmp_path) as writer:
        for version in (None, True, 2.5, 1, 2):
            with pytest.raises(storage.StaleVersion):
                writer.remove(owner, "c", "x", version=version)
            with pytest.raises(storage.StaleVersion):
                writer.publish(owner, "c", values, version=version, captured_ns=20)
        with storage.open_reader(tmp_path) as reader:
            assert reader.variables("app", "c") == [storage.Variable("x", 2, 10, "int", None, None)]
        writer.remove(owner, "c", "x", version=3)
        writer.remove(owner, "c", "x", version=4)
        with pytest.raises(storage.StaleVersion):
            writer.publish(owner, "c", values, version=4, captured_ns=30)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [owner._replace(version=4)]
        assert reader.categories("app") == []


def test_failed_batches_preserve_values_and_allow_retry(tmp_path):
    """
    Fail encoding and then abort the second SQL insert after the first replacement has run.

    Args:
        tmp_path: Isolated workspace for a temporary failure trigger.
    """
    capture = Snapshotter(SnapshotLimits(max_bytes=128))
    initial = {"a": capture.capture(1), "b": capture.capture(2)}
    updated = {"a": capture.capture(3), "b": capture.capture(4)}
    with storage.open_writer(tmp_path, snapshotter=capture) as writer:
        owner = writer.claim("app")
        writer.publish(owner, "c", initial, version=1, captured_ns=10)
        with storage.open_reader(tmp_path) as reader:
            previous = reader.variables("app", "c", include_values=True)
        invalid = {"a": updated["a"], "b": capture.capture("温" * 30)}
        with pytest.raises(ValueError, match="encode.*'b'"):
            writer.publish(owner, "c", invalid, version=2, captured_ns=20)
        assert capture.diagnostics() == {"encode_failed": 1, "max_bytes": 1}
        with storage.open_reader(tmp_path) as reader:
            assert reader.variables("app", "c", include_values=True) == previous
            assert reader.sources() == [owner._replace(version=1)]
        with closing(sqlite3.connect(str(workspace.database_path(tmp_path)))) as control:
            control.execute(
                "CREATE TRIGGER reject_b BEFORE INSERT ON variables WHEN NEW.name = 'b' "
                "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
            )
            with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
                writer.publish(owner, "c", updated, version=2, captured_ns=20)
            with storage.open_reader(tmp_path) as reader:
                assert reader.variables("app", "c", include_values=True) == previous
                assert reader.sources() == [owner._replace(version=1)]
            control.execute("DROP TRIGGER reject_b")
        writer.publish(owner, "c", updated, version=2, captured_ns=20)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [owner._replace(version=2)]
        new = reader.variables("app", "c", include_values=True)
        assert [json.loads(item.payload)["root"]["value"] for item in new] == ["0x3", "0x4"]


@pytest.mark.parametrize(
    "field",
    [
        "max_category_variables", "max_category_bytes", "max_source_variables", "max_source_bytes",
        "max_sources", "max_workspace_bytes",
    ],
)
def test_storage_limits_require_positive_integers(field):
    """
    Reject nonpositive numbers, fractions and booleans for every storage budget.

    Args:
        field: Storage configuration field under test.
    """
    for value in (-1, 0, 1.5, True, False):
        with pytest.raises(ValueError, match=field):
            StorageLimits(**{field: value})
    assert getattr(StorageLimits(**{field: 1}), field) == 1


@pytest.mark.parametrize("scope", ["category", "source"])
@pytest.mark.parametrize("unit", ["variables", "bytes"])
def test_variable_limits_apply_to_the_final_state(tmp_path, scope, unit):
    """
    Exercise the limit and both neighbors, then reclaim capacity by removal.

    Args:
        tmp_path: Isolated workspace.
        scope: A single category or two categories in the same source.
        unit: Count variables or bytes of the stored items.
    """
    field = f"max_{scope}_{unit}"
    size = len(b'{"version":1,"root":{"kind":"str","value":"ab","size":2}}')
    limit = 2 if unit == "variables" else 2 * (size + 3 + 1)
    limits = StorageLimits(**{field: limit})
    category = "甲" if scope == "category" else "乙"
    item = Snapshot("str", "ab", 2)
    with storage.open_writer(tmp_path, limits=limits) as writer:
        owner = writer.claim("app")
        writer.publish(owner, "甲", {"a": item}, version=1, captured_ns=10)
        if unit == "bytes":
            writer.publish(owner, category, {"b": Snapshot("str", "a", 1)}, version=2, captured_ns=20)
        writer.publish(owner, category, {"b": item}, version=3, captured_ns=30)
        extra = {"c": item} if unit == "variables" else {"b": Snapshot("str", "abc", 3)}
        with pytest.raises(storage.StorageFull, match=field):
            writer.publish(owner, category, extra, version=4, captured_ns=40)
        with storage.open_reader(tmp_path) as reader:
            assert reader.sources() == [owner._replace(version=3)]
            assert reader.variables("app", category)[-1] == storage.Variable("b", 3, 30, "str", 2, None)
        if scope == "category":
            with pytest.raises(storage.StorageFull, match=field):
                writer.publish(owner, category, {"a": item, "b": item, "c": item}, version=4, captured_ns=40)
        writer.remove(owner, "甲", "a", version=4)
        writer.publish(owner, category, extra, version=5, captured_ns=50)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [owner._replace(version=5)]
        assert reader.variables("app", category)[-1].version == 5


def test_workspace_limits_include_sources_and_release_replaced_values(tmp_path):
    """
    Charge both sources and their payloads, then verify takeover releases the former values.

    Args:
        tmp_path: Workspace shared by two sources.
    """
    source_bytes = 1 + len(socket.gethostname().encode()) + 32
    variable_bytes = 2 + len(b'{"version":1,"root":{"kind":"str","value":"ab","size":2}}')
    limit = 2 * (source_bytes + variable_bytes)
    limits = StorageLimits(max_sources=2, max_workspace_bytes=limit)
    with storage.open_writer(tmp_path, limits=limits) as writer:
        first = writer.claim("a")
        second = writer.claim("b")
        with pytest.raises(storage.StorageFull, match="max_sources"):
            writer.claim("c")
        item = {"x": Snapshot("str", "ab", 2)}
        writer.publish(first, "c", item, version=1, captured_ns=10)
        writer.publish(second, "c", {"x": Snapshot("str", "a", 1)}, version=1, captured_ns=20)
        writer.publish(second, "c", item, version=2, captured_ns=30)
        larger = {"x": Snapshot("str", "abc", 3)}
        with pytest.raises(storage.StorageFull, match="max_workspace_bytes"):
            writer.publish(second, "c", larger, version=3, captured_ns=40)
        with storage.open_reader(tmp_path) as reader:
            assert reader.sources() == [first._replace(version=1), second._replace(version=2)]
            assert reader.variables("b", "c") == [storage.Variable("x", 2, 30, "str", 2, None)]
        replacement = writer.claim("a")
        writer.publish(second, "c", larger, version=3, captured_ns=40)
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [replacement, second._replace(version=3)]
        assert reader.categories("a") == []
        assert reader.variables("b", "c") == [storage.Variable("x", 3, 40, "str", 3, None)]
