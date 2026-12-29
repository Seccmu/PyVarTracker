"""
Verify public tracking, ownership and bounded asynchronous publication (DESIGN.md, sections 2, 3 and 6).
"""

import json
import multiprocessing
import os
import sqlite3
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

import vartrc
from vartrc import runtime, storage, workspace
from vartrc.core.codec import SnapshotTooLarge
from vartrc.core.snapshot import Snapshotter


@pytest.fixture(autouse=True)
def session(tmp_path, monkeypatch):
    """
    Give each test a fresh process runtime and stop its thread before removing patches.

    Args:
        tmp_path: Isolated workspace directory.
        monkeypatch: Substitute the test runtime for the process default.

    Yields:
        A configured runtime with no running writer.
    """
    instance = runtime.Runtime()
    monkeypatch.setattr(runtime, "current", instance)
    vartrc.configure(workspace=tmp_path, enabled=True, heartbeat_interval=60)
    yield instance
    instance.stop()


def test_bound_and_top_level_calls_share_one_source(tmp_path):
    """
    Verify atomic batches, literal identities, complete replacement and removal across bindings.

    Args:
        tmp_path: Workspace used by both bindings.
    """
    identity = {"source": "车间 A", "category": "电机/1"}
    first = vartrc.tracker(**identity)
    second = vartrc.tracker(**identity)
    assert not list(tmp_path.iterdir())
    data = {"speed": [1, 2], "rpm": 1000}
    assert first.track_value(data, name="motor")
    assert vartrc.track_values(data, **identity)
    data["speed"].clear()
    data.clear()
    assert vartrc.flush()
    with storage.open_reader(tmp_path) as reader:
        motor, rpm, speed = reader.variables("车间 A", "电机/1", include_values=True)
        assert (motor.name, motor.kind, motor.size, motor.version) == ("motor", "dict", 2, 1)
        assert (rpm.name, speed.name) == ("rpm", "speed")
        assert rpm.version == speed.version == 2
        assert rpm.captured_ns == speed.captured_ns
        assert json.loads(speed.payload)["root"]["value"] == [
            {"kind": "int", "value": "0x1"}, {"kind": "int", "value": "0x2"}
        ]
        owner, = reader.sources()
    assert second.track_values({"motor": {"new": True}, "motor.speed": None})
    assert vartrc.track_value(False, name="rpm", **identity)
    assert first.remove("speed")
    assert vartrc.remove("motor.speed", **identity)
    assert vartrc.flush()
    with storage.open_reader(tmp_path) as reader:
        current, = reader.sources()
        assert current.instance == owner.instance and current.version == 6
        motor, rpm = reader.variables("车间 A", "电机/1", include_values=True)
        assert (motor.name, motor.size, motor.version) == ("motor", 1, 3)
        assert json.loads(motor.payload)["root"]["value"] == [
            [{"kind": "str", "value": "new", "size": 3}, {"kind": "bool", "value": True}]
        ]
        assert (rpm.name, rpm.kind, rpm.version) == ("rpm", "bool", 4)
    assert vartrc.diagnostics() == {"accepted": 6, "committed": 6, "pending": 0}


def test_tracking_uses_the_default_workspace_without_configuration(tmp_path, monkeypatch):
    """
    Exercise the standalone public entry points with their import-time defaults.

    Args:
        tmp_path: Substitute user directory.
        monkeypatch: Isolate the account path and enabled environment variable.
    """
    monkeypatch.delenv("VARTRC_ENABLED", raising=False)
    monkeypatch.setattr(workspace, "_default_directory", lambda: tmp_path)
    instance = runtime.Runtime()
    monkeypatch.setattr(runtime, "current", instance)
    try:
        assert vartrc.track_value(1, name="x", source="a", category="c")
        assert vartrc.track_values({"y": 2}, source="a", category="d")
        assert vartrc.flush()
        with storage.open_reader() as reader:
            assert reader.categories("a") == ["c", "d"]
            assert reader.variables("a", "c")[0].version == 1
            assert reader.variables("a", "d")[0].version == 2
    finally:
        instance.stop()


@pytest.mark.parametrize(
    "options",
    [
        {"enabled": 1}, {"strict": None}, {"snapshot_limits": {}}, {"storage_limits": False},
        {"queue_size": 0}, {"queue_size": -1}, {"queue_size": True}, {"queue_size": 1.5},
        {"heartbeat_interval": False}, {"heartbeat_interval": 0}, {"heartbeat_interval": -1},
        {"heartbeat_interval": float("inf")}, {"heartbeat_interval": float("nan")},
        {"workspace": " "}, {"unknown": 1},
    ],
)
def test_invalid_configuration_preserves_previous_options(session, options):
    """
    Require immediate, atomic rejection of an invalid partial configuration.

    Args:
        session: Previously configured runtime.
        options: One invalid setting.
    """
    previous = session.settings
    with pytest.raises((TypeError, ValueError)):
        vartrc.configure(**options)
    assert session.settings is previous
    assert session._thread is None


def test_workspace_changes_do_not_redirect_accepted_batches(tmp_path, monkeypatch):
    """
    Retain the original destination on queued work and reject a configuration race before acceptance.

    Args:
        tmp_path: First workspace and parent of the second one.
        monkeypatch: Switch destinations during capture of a second call.
    """
    other = tmp_path / "other"
    file = tmp_path / "existing.txt"
    file.touch()
    with pytest.raises(ValueError, match="directory"):
        vartrc.configure(workspace=file)
    bound = vartrc.tracker(source="a", category="c")
    assert bound.track_value(1, name="first")
    original = Snapshotter.capture

    def switch(self, value):
        """
        Reconfigure between synchronous capture and acceptance.

        Args:
            value: Current variable value.

        Returns:
            The snapshot taken under the initial settings.
        """
        result = original(self, value)
        vartrc.configure(workspace=other)
        return result

    monkeypatch.setattr(Snapshotter, "capture", switch)
    assert not bound.track_value(2, name="racing")
    assert bound.track_value(3, name="last")
    assert vartrc.flush()
    with storage.open_reader(tmp_path) as reader:
        assert [(row.name, row.version) for row in reader.variables("a", "c")] == [("first", 1)]
    with storage.open_reader(other) as reader:
        assert [(row.name, row.version) for row in reader.variables("a", "c")] == [("last", 1)]


def test_disabled_tracking_skips_capture_and_storage(tmp_path, monkeypatch):
    """
    Verify environment defaults, partial configuration and explicit re-enabling.

    Args:
        tmp_path: Simulated default state directory.
        monkeypatch: Override the environment before constructing a fresh runtime.
    """
    monkeypatch.setenv("VARTRC_ENABLED", "0")
    instance = runtime.Runtime()
    monkeypatch.setattr(runtime, "current", instance)
    bound = vartrc.tracker(source="app", category="c")
    try:
        vartrc.configure(workspace=tmp_path, strict=True, snapshot_limits=vartrc.SnapshotLimits(max_bytes=128))
        assert not bound.track_value(1 << 2048, name="x")
        assert not bound.track_values({})
        assert not bound.remove("x")
        assert instance._thread is None
        assert vartrc.diagnostics() == {"pending": 0}
        assert not list(tmp_path.iterdir())
        vartrc.configure(enabled=True)
        assert bound.track_value(True, name="x")
        assert vartrc.flush()
        vartrc.configure(enabled=False)
        assert not bound.track_value(False, name="x")
        vartrc.configure(enabled=True)
        assert bound.track_value(None, name="y")
        assert vartrc.flush()
        with storage.open_reader(tmp_path) as reader:
            assert [(row.name, row.version) for row in reader.variables("app", "c")] == [("x", 1), ("y", 2)]
    finally:
        instance.stop()


def test_invalid_calls_follow_the_error_mode(session):
    """
    Reject invalid identities and batches before starting a writer, even for a dictionary value.

    Args:
        session: Runtime whose lazy initialization is being checked.
    """
    with pytest.raises(ValueError, match="source"):
        vartrc.tracker(source=" ", category="c")
    with pytest.raises(ValueError, match="category"):
        vartrc.tracker(source="a", category=None)
    with pytest.raises(TypeError):
        vartrc.track_value(1, name="x")
    bound = vartrc.tracker(source="a", category="c")
    assert not bound.track_value({"x": 1}, name=None)
    assert not bound.track_values({"good": 1, " ": 2})
    assert not bound.track_values([])
    assert not bound.remove(1)
    assert not vartrc.track_values({"a": 1}, source="", category="c")
    vartrc.configure(strict=True)
    with pytest.raises(ValueError, match="category"):
        vartrc.remove("x", source="a", category=" ")
    with pytest.raises(ValueError, match="values"):
        bound.track_values({})
    with pytest.raises(ValueError, match="name"):
        bound.track_value(1, name=[])
    assert session._thread is None
    assert vartrc.diagnostics() == {"rejected": 8, "pending": 0}
    for timeout in (True, -1, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="timeout"):
            vartrc.flush(timeout)
    assert vartrc.flush(0)


def test_capture_failure_rejects_the_whole_batch(tmp_path):
    """
    Preserve capture counters and reject every member on failure in either error mode.

    Args:
        tmp_path: Workspace that must remain empty until a complete valid batch arrives.
    """
    bound = vartrc.tracker(source="a", category="c")
    vartrc.configure(snapshot_limits=vartrc.SnapshotLimits(max_bytes=1))
    assert not bound.track_values({"first": True, "bad": 256})
    vartrc.configure(strict=True)
    with pytest.raises(SnapshotTooLarge):
        bound.track_values({"first": True, "bad": 256})
    assert not list(tmp_path.iterdir())
    vartrc.configure(snapshot_limits=vartrc.SnapshotLimits())
    assert bound.track_value(None, name="n")
    assert vartrc.flush()
    assert vartrc.diagnostics() == {
        "rejected": 2, "capture_failed": 2, "max_bytes": 2, "accepted": 1, "committed": 1, "pending": 0,
    }
    with storage.open_reader(tmp_path) as reader:
        row, = reader.variables("a", "c")
        assert (row.name, row.version, row.kind) == ("n", 1, "NoneType")


def test_concurrent_calls_follow_acceptance_order(tmp_path, monkeypatch):
    """
    Delay the earlier capture and confirm the last accepted call gets the newer version.

    Args:
        tmp_path: Shared destination for both calling threads.
        monkeypatch: Place a barrier before the first capture completes.
    """
    entered = Event()
    release = Event()
    original = Snapshotter.capture
    callers = []

    def capture(self, value):
        """
        Hold the first caller until its competing update is accepted.

        Args:
            value: Test integer identifying this call.

        Returns:
            The original capture result.
        """
        callers.append(get_ident())
        if value == 1:
            entered.set()
            assert release.wait(5)
        return original(self, value)

    monkeypatch.setattr(Snapshotter, "capture", capture)
    bound = vartrc.tracker(source="a", category="c")
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(bound.track_value, 1, name="x")
        try:
            assert entered.wait(5)
            assert bound.track_value(2, name="x")
        finally:
            release.set()
        assert first.result(timeout=5)
    assert callers[0] != callers[1] == get_ident()
    assert vartrc.flush()
    with storage.open_reader(tmp_path) as reader:
        row, = reader.variables("a", "c", include_values=True)
        assert row.version == 2
        assert json.loads(row.payload)["root"]["value"] == "0x1"


def test_queue_capacity_includes_the_inflight_batch(tmp_path, monkeypatch):
    """
    Block the encoder and check detachment, rejection, timeout and recovery at capacity one.

    Args:
        tmp_path: Database containing only the accepted values.
        monkeypatch: Hold the writer before encoding the first value.
    """
    entered = Event()
    release = Event()
    original = Snapshotter.encode
    encoders = []

    def encode(self, snapshot):
        """
        Record the thread and hold its detached input until released.

        Args:
            snapshot: Immutable root passed by the writer.

        Returns:
            The original encoded document.
        """
        encoders.append(get_ident())
        entered.set()
        assert release.wait(5)
        return original(self, snapshot)

    monkeypatch.setattr(Snapshotter, "encode", encode)
    vartrc.configure(queue_size=1)
    bound = vartrc.tracker(source="a", category="c")
    value = [1]
    try:
        assert bound.track_value(value, name="x")
        assert entered.wait(5)
        value.clear()
        assert not vartrc.flush(0)
        assert not bound.track_values({"x": 2, "y": 3})
        vartrc.configure(strict=True)
        with pytest.raises(BufferError):
            bound.remove("x")
        assert vartrc.diagnostics() == {"accepted": 1, "queue_full": 2, "rejected": 2, "pending": 1}
    finally:
        release.set()
    assert vartrc.flush()
    assert bound.track_value(False, name="z")
    assert vartrc.flush()
    assert encoders[0] == encoders[1] != get_ident()
    with storage.open_reader(tmp_path) as reader:
        x, z = reader.variables("a", "c", include_values=True)
        assert (x.name, x.version, z.name, z.version) == ("x", 1, "z", 2)
        assert json.loads(x.payload)["root"]["value"] == [{"kind": "int", "value": "0x1"}]


def test_transient_failures_retry_the_same_batch_in_order(tmp_path, monkeypatch):
    """
    Fail a publication after registration and check that the same owner retries before removal.

    Args:
        tmp_path: Workspace reopened by the background worker.
        monkeypatch: Inject a recoverable SQLite failure on the second version.
    """
    original = storage.Writer.publish
    attempts = []

    def publish(self, owner, category, values, *, version, captured_ns):
        """
        Record the complete write identity before simulating a transient error.

        Args:
            owner: Registered source instance.
            category: Batch category.
            values: Detached snapshots.
            version: Accepted source version.
            captured_ns: Original Unix capture time in nanoseconds.

        Raises:
            sqlite3.OperationalError: Once, before the second version commits.
        """
        attempts.append((owner.instance, version, captured_ns, values))
        if len(attempts) == 2:
            raise sqlite3.OperationalError("database is locked")
        original(self, owner, category, values, version=version, captured_ns=captured_ns)

    monkeypatch.setattr(storage.Writer, "publish", publish)
    bound = vartrc.tracker(source="app", category="c")
    assert bound.track_value(1, name="keep")
    assert bound.track_values({"a": 2, "b": 3})
    assert bound.remove("b")
    assert vartrc.flush()
    assert [attempt[1] for attempt in attempts] == [1, 2, 2]
    assert attempts[0][0] == attempts[1][0]
    assert attempts[1] == attempts[2]
    assert attempts[1][3] is attempts[2][3]
    assert vartrc.diagnostics() == {"accepted": 3, "committed": 3, "storage_error": 1, "retries": 1, "pending": 0}
    with storage.open_reader(tmp_path) as reader:
        assert [(row.name, row.version) for row in reader.variables("app", "c")] == [("a", 2), ("keep", 1)]
        assert reader.sources()[0].version == 3


def test_background_rejections_are_observable_and_recoverable(tmp_path):
    """
    Reject one update for storage capacity and another for encoding even with strict capture.

    Args:
        tmp_path: Workspace for checking rollback and a later accepted update.
    """
    vartrc.configure(
        strict=True, snapshot_limits=vartrc.SnapshotLimits(max_bytes=128),
        storage_limits=vartrc.StorageLimits(max_category_variables=2, max_sources=1),
    )
    bound = vartrc.tracker(source="app", category="c")
    assert bound.track_values({"x": True, "y": False})
    with pytest.raises(storage.StorageFull, match="max_sources"):
        vartrc.remove("z", source="other", category="c")
    with pytest.raises(storage.StorageFull, match="max_category_variables"):
        bound.track_values({"x": 1, "y": 2, "z": 3})
    assert bound.track_values({"x": 2, "z": 3})
    assert bound.track_values({"x": 4, "y": "温" * 30})
    assert bound.track_value(5, name="y")
    assert vartrc.flush()
    counts = vartrc.diagnostics()
    assert counts["accepted"] == 4 and counts["committed"] == 2
    assert counts["storage_full"] == 3 and counts["rejected"] == 2
    assert counts["write_failed"] == 2 and counts["encode_failed"] == 1
    assert counts["max_bytes"] == 1 and counts["writer_error"] == 1
    counts.clear()
    assert vartrc.diagnostics()["committed"] == 2
    with storage.open_reader(tmp_path) as reader:
        x, y = reader.variables("app", "c", include_values=True)
        assert x.version == 1 and json.loads(x.payload)["root"]["value"] is True
        assert y.version == 4 and json.loads(y.payload)["root"]["value"] == "0x5"


def test_writer_reports_an_already_committed_version_without_reclaiming(tmp_path):
    """
    Reproduce a duplicate version and verify that a later operation can still commit.

    Args:
        tmp_path: Workspace shared by the runtime and an independent connection.
    """
    bound = vartrc.tracker(source="app", category="c")
    assert bound.track_value(True, name="x")
    assert vartrc.flush()
    with storage.open_reader(tmp_path) as reader:
        owner, = reader.sources()
    with storage.open_writer(tmp_path) as writer:
        writer.remove(owner, "c", "x", version=2)
    assert bound.track_value(2, name="x")
    assert bound.track_value(3, name="y")
    assert vartrc.flush()
    assert vartrc.diagnostics()["stale_version"] == 1
    assert vartrc.diagnostics()["write_failed"] == 1
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources()[0].instance == owner.instance
        assert [(row.name, row.version) for row in reader.variables("app", "c")] == [("y", 3)]


def test_shutdown_finishes_pending_work_without_unbounded_retries(session, monkeypatch):
    """
    Release a blocked write during shutdown and check that the worker stops retrying.

    Args:
        session: Runtime being shut down.
        monkeypatch: Hold a recoverable storage error until shutdown begins.
    """
    entered = Event()

    def fail(self, *args, **kwargs):
        """
        Fail the final publication after the shutdown notification.

        Args:
            *args: Source, category and detached values.
            **kwargs: Version and capture time.

        Raises:
            OSError: Simulated storage outage during shutdown.
        """
        with session._condition:
            entered.set()
            assert session._condition.wait_for(lambda: session._stopping, timeout=5)
        raise OSError("device unavailable")

    monkeypatch.setattr(storage.Writer, "publish", fail)
    session._last_heartbeat -= 61
    assert vartrc.track_value(1, name="x", source="a", category="c")
    assert entered.wait(5)
    session.stop()
    assert not session._thread.is_alive()
    assert vartrc.flush(0)
    assert vartrc.diagnostics() == {"accepted": 1, "storage_error": 1, "write_failed": 1, "pending": 0}


def test_heartbeat_retires_only_the_displaced_source(tmp_path, session, monkeypatch):
    """
    Advance one heartbeat deadline without waiting for the normal interval or submitting an update.

    Args:
        tmp_path: Workspace shared with an independent owner.
        session: Runtime whose heartbeat deadline is controlled.
        monkeypatch: Record completion of the heartbeat for the unaffected source.
    """
    old = vartrc.tracker(source="a", category="c")
    active = vartrc.tracker(source="b", category="c")
    assert old.track_value(1, name="x")
    assert active.track_value(2, name="y")
    assert vartrc.flush()
    with storage.open_writer(tmp_path) as writer:
        replacement = writer.claim("a")
    with storage.open_reader(tmp_path) as reader:
        before = reader.sources()[1]
    completed = Event()
    original = storage.Writer.heartbeat
    calls = []

    def heartbeat(self, owner):
        """
        Signal after a heartbeat on the surviving source has committed.

        Args:
            owner: Instance being refreshed.
        """
        calls.append(owner.name)
        original(self, owner)
        completed.set()

    monkeypatch.setattr(storage, "time", SimpleNamespace(time_ns=lambda: before.heartbeat_ns + 10))
    monkeypatch.setattr(storage.Writer, "heartbeat", heartbeat)
    for expected in (["a", "b"], ["a", "b", "b"]):
        completed.clear()
        with session._condition:
            session._last_heartbeat -= 61
            session._condition.notify_all()
        assert completed.wait(5)
        assert calls == expected
    assert not old.track_value(3, name="x")
    assert not old.remove("x")
    assert vartrc.diagnostics()["stale_instance"] == 1
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [replacement, before._replace(heartbeat_ns=before.heartbeat_ns + 10)]
        assert reader.variables("a", "c") == []
    assert active.remove("y")
    assert vartrc.flush()


def test_takeover_rejects_inflight_and_queued_operations(tmp_path, monkeypatch):
    """
    Displace the owner between registration and its first transaction and forbid another claim.

    Args:
        tmp_path: Workspace shared by competing source instances.
        monkeypatch: Suspend the old owner before it publishes.
    """
    entered = Event()
    release = Event()
    original = storage.Writer.publish

    def publish(self, *args, **kwargs):
        """
        Pause a batch while its original identity is still known by the writer.

        Args:
            *args: Source, category and values.
            **kwargs: Assigned version and capture time.
        """
        entered.set()
        assert release.wait(5)
        original(self, *args, **kwargs)

    monkeypatch.setattr(storage.Writer, "publish", publish)
    bound = vartrc.tracker(source="app", category="c")
    try:
        assert bound.track_value(True, name="x")
        assert entered.wait(5)
        assert bound.remove("x")
        with storage.open_writer(tmp_path) as writer:
            replacement = writer.claim("app")
    finally:
        release.set()
    assert vartrc.flush()
    vartrc.configure(strict=True)
    with pytest.raises(storage.StaleInstance):
        bound.track_value(2, name="x")
    assert vartrc.diagnostics()["write_failed"] == 2
    assert vartrc.diagnostics()["stale_instance"] == 1
    with storage.open_reader(tmp_path) as reader:
        assert reader.sources() == [replacement]


def _child_publish(directory):
    """
    Use a fresh runtime in the child and rely on normal worker shutdown to drain its queue.

    Args:
        directory: Shared workspace explicitly configured for all start methods.

    Returns:
        The child's PID, initial counters and acceptance result.
    """
    initial = vartrc.diagnostics()
    vartrc.configure(enabled=True, workspace=directory)
    accepted = vartrc.track_value(True, name="x", source="child", category="c")
    return os.getpid(), initial, accepted


def test_fork_hook_preserves_settings_and_replaces_runtime_state(session, monkeypatch):
    """
    Simulate both platform hook capabilities and invoke the registered child callback directly.

    Args:
        session: Parent state used to verify isolation.
        monkeypatch: Provide a local hook registry without changing global fork handlers.
    """
    callbacks = {}
    monkeypatch.setattr(runtime, "os", SimpleNamespace())
    runtime._register_fork_handler()
    assert callbacks == {}
    monkeypatch.setattr(runtime, "os", SimpleNamespace(register_at_fork=callbacks.update))
    runtime._register_fork_handler()
    callbacks["after_in_child"]()
    child = runtime.current
    assert child.settings == session.settings
    assert child._condition is not session._condition
    assert child._queue is not session._queue
    assert child._sources is not session._sources
    assert child._snapshotter is not session._snapshotter
    assert child._thread is None


@pytest.mark.parametrize("method", multiprocessing.get_all_start_methods())
def test_child_runtime_is_independent_of_the_parent(tmp_path, method):
    """
    Check fresh queue, counters and writer ownership in a worker process with every available start method.

    Args:
        tmp_path: Workspace shared by the parent and child.
        method: Platform-supported multiprocessing start method.
    """
    parent = vartrc.tracker(source="parent", category="c")
    assert parent.track_value(1, name="x")
    assert vartrc.flush()
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context(method)) as pool:
        pid, initial, accepted = pool.submit(_child_publish, tmp_path).result(timeout=30)
    assert pid != os.getpid() and initial == {"pending": 0} and accepted
    assert parent.track_value(2, name="x")
    assert vartrc.flush()
    assert vartrc.diagnostics() == {"accepted": 2, "committed": 2, "pending": 0}
    with storage.open_reader(tmp_path) as reader:
        child, current = reader.sources()
        assert (child.name, child.pid, child.version) == ("child", pid, 1)
        assert (current.name, current.pid, current.version) == ("parent", os.getpid(), 2)
        assert child.instance != current.instance
