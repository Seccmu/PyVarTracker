"""
Exercise a dedicated local workspace from separate terminals (DESIGN.md, sections 3, 5 and 6.3).

Warning:
    Use a new test directory for each run. Each writer takes ownership of its probe source.
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from vartrc.core.snapshot import Snapshotter
from vartrc.storage import Reader, open_reader, open_writer
from vartrc.workspace import database_path

UPDATES = 600
ITEMS = 1000


def write(directory: Path, source: str) -> None:
    """
    Submit a counter and a dictionary together every 100 ms or longer.

    Args:
        directory: Dedicated shared test directory.
        source: Unique probe source for this process.
    """
    capture = Snapshotter(strict=True)
    with open_writer(directory, snapshotter=capture) as writer:
        owner = writer.claim(source)
        print(f"Claimed {source} instance {owner.instance}", flush=True)
        for version in range(1, UPDATES + 1):
            started = time.monotonic()
            readings = {f"{source}-{index}": version + index for index in range(ITEMS)}
            captured_ns = time.time_ns()
            values = {"counter": capture.capture(version), "readings": capture.capture(readings)}
            writer.publish(owner, "probe", values, version=version, captured_ns=captured_ns)
            if version % 10 == 0:
                writer.heartbeat(owner)
            if version % 100 == 0:
                print(f"{source} committed {version}/{UPDATES}", flush=True)
            time.sleep(max(0.0, started + 0.1 - time.monotonic()))


def read_version(reader: Reader, source: str, version: int) -> None:
    """
    Check one batch against the source version observed in the same transaction.

    Args:
        reader: View for the current refresh.
        source: Probe source whose payloads must be independent of other writers.
        version: Expected committed update number.

    Raises:
        RuntimeError: The batch is incomplete, mixed or contains unexpected data.
    """
    rows = reader.variables(source, "probe", include_values=True)
    if [row.name for row in rows] != ["counter", "readings"]:
        raise RuntimeError(f"{source} v{version}: incomplete batch")
    counter, readings = rows
    if counter.version != version or readings.version != version or counter.captured_ns != readings.captured_ns:
        raise RuntimeError(f"{source} v{version}: mixed versions or timestamps")
    number = json.loads(counter.payload)["root"]
    data = json.loads(readings.payload)["root"]
    if number["kind"] != "int" or int(number["value"], 16) != version:
        raise RuntimeError(f"{source} v{version}: incorrect counter")
    if data["kind"] != "dict" or data["size"] != ITEMS or len(data["value"]) != ITEMS:
        raise RuntimeError(f"{source} v{version}: incomplete dictionary")
    for index, (key, value) in enumerate(data["value"]):
        if key["value"] != f"{source}-{index}" or int(value["value"], 16) != version + index:
            raise RuntimeError(f"{source} v{version}: incorrect reading at {index}")


def check(directory: Path, sources: list, live: bool) -> None:
    """
    Observe overlapping writes or verify final values after the writers have exited.

    Args:
        directory: Existing test workspace.
        sources: All expected probe source names.
        live: Require progress from every source while they are active together.

    Raises:
        RuntimeError: An owner changes, a version regresses or the required observations are missing.
        TimeoutError: At least one writer has not reached its final version within the observation window.
    """
    deadline = time.monotonic() + 120
    instances = {}
    previous = dict.fromkeys(sources, 0)
    baseline = None
    progressed = False
    refreshes = 0
    while True:
        with open_reader(directory) as reader:
            owners = {owner.name: owner for owner in reader.sources()}
            for source in sources:
                owner = owners.get(source)
                if owner is None and source not in instances:
                    continue
                if owner is None or instances.setdefault(source, owner.instance) != owner.instance:
                    raise RuntimeError(f"{source}: missing or replaced instance")
                if not previous[source] <= owner.version <= UPDATES:
                    raise RuntimeError(f"{source}: unexpected version {owner.version} after {previous[source]}")
                if owner.version:
                    read_version(reader, source, owner.version)
                previous[source] = owner.version
        refreshes += 1
        if all(0 < version < UPDATES for version in previous.values()):
            if baseline is None:
                baseline = previous.copy()
            progressed = all(previous[name] > baseline[name] for name in sources)
        if all(version == UPDATES for version in previous.values()):
            if live and not progressed:
                raise RuntimeError("No overlapping progress observed. Start the reader earlier in a fresh run.")
            print(f"PASS after {refreshes} refreshes: {previous}")
            return
        if not live:
            raise RuntimeError(f"Expected final version {UPDATES} for every source, observed {previous}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Incomplete run: {previous}")
        time.sleep(0.05)


def main() -> None:
    """
    Select a writer, a live observer or a late reader for a manual integration run.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("write", "live", "verify"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("sources", nargs="+", choices=("A", "B"))
    args = parser.parse_args()
    if len(args.sources) != len(set(args.sources)) or (args.mode == "write" and len(args.sources) != 1):
        parser.error("Use one source per writer and distinct source names per reader.")
    print(f"{sys.platform} Python {sys.version.split()[0]} SQLite {sqlite3.sqlite_version} PID {os.getpid()}")
    print(database_path(args.directory), flush=True)
    sources = [f"probe-{name}" for name in args.sources]
    if args.mode == "write":
        write(args.directory, sources[0])
    else:
        check(args.directory, sources, args.mode == "live")


if __name__ == "__main__":
    main()
