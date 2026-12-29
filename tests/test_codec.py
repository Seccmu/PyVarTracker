"""
Verify snapshot metadata, size limits and writer failures from DESIGN.md sections 2.6 and 6.
"""

import json

import pytest

from vartrc.config import SnapshotLimits
from vartrc.core.codec import SnapshotTooLarge, encode_snapshot
from vartrc.core.models import Snapshot
from vartrc.core.snapshot import Snapshotter


def test_encoding_preserves_nested_truncation_and_original_sizes():
    """
    Keep the root and child truncation reasons visible in the complete JSON document.
    """
    reader = Snapshotter(SnapshotLimits(max_items=2, max_string_length=2), strict=True)
    payload = reader.encode(reader.capture(["温度值", True, 3]))
    root = json.loads(payload)["root"]
    assert root == {
        "kind": "list",
        "size": 3,
        "truncation": "max_items",
        "value": [
            {
                "kind": "str",
                "value": "温度",
                "size": 3,
                "truncation": "max_string_length",
            },
            {"kind": "bool", "value": True},
        ],
    }
    assert root["value"][1]["value"] is True
    assert reader.diagnostics() == {"max_items": 1, "max_string_length": 1}


def test_encoding_accepts_the_exact_document_size_and_rejects_one_byte_less():
    """
    Count the complete encoded document including metadata and Unicode escapes.
    """
    snapshot = Snapshot("str", "温", 1)
    payload = encode_snapshot(snapshot, max_bytes=1024)
    assert isinstance(payload, bytes)
    assert json.loads(payload)["root"] == {"kind": "str", "value": "温", "size": 1}
    assert encode_snapshot(snapshot, len(payload) + 1) == payload
    assert encode_snapshot(snapshot, len(payload)) == payload
    with pytest.raises(SnapshotTooLarge):
        encode_snapshot(snapshot, len(payload) - 1)


def test_strict_mode_records_oversized_documents_and_recovers():
    """
    Keep writer failures separate from strict synchronous capture errors.
    """
    reader = Snapshotter(SnapshotLimits(max_bytes=128), strict=True)
    snapshot = reader.capture("温" * 30)
    assert snapshot.truncation is None
    assert reader.encode(snapshot) is None
    assert json.loads(reader.encode(reader.capture(False)))["root"]["value"] is False
    assert reader.diagnostics() == {"encode_failed": 1, "max_bytes": 1}


@pytest.mark.parametrize("strict", [False, True])
def test_encoding_reports_invalid_roots_without_charging_the_byte_limit(strict):
    """
    Reject a failed capture passed to the codec and record the writer failure once.

    Args:
        strict: Whether synchronous capture errors would propagate.
    """
    with pytest.raises(TypeError):
        encode_snapshot(None, max_bytes=128)
    reader = Snapshotter(strict=strict)
    assert reader.encode(None) is None
    assert reader.diagnostics() == {"encode_failed": 1}


def test_default_limits_preserve_a_thousand_dictionary_entries():
    """
    Verify every reading in a representative payload from DESIGN.md section 6.2.
    """
    reader = Snapshotter(strict=True)
    data = {f"sensor-{index}": index for index in range(1000)}
    root = json.loads(reader.encode(reader.capture(data)))["root"]
    assert root["kind"] == "dict"
    assert root["size"] == len(root["value"]) == 1000
    assert "truncation" not in root
    for index, (key, value) in enumerate(root["value"]):
        name = f"sensor-{index}"
        assert key == {"kind": "str", "value": name, "size": len(name)}
        assert value == {"kind": "int", "value": hex(index)}
    assert reader.diagnostics() == {}
