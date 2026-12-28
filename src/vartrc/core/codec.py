"""
Encode detached snapshots as versioned JSON on the writer side (DESIGN.md, section 6.3).
"""

import json

from .models import Snapshot


class SnapshotTooLarge(ValueError):
    """
    Signal that capture or encoding would exceed the byte budget for one variable.
    """


def _encode_node(node: Snapshot) -> dict:
    """
    Convert a node to its version 1 representation for the JSON encoder.

    Args:
        node: Captured node whose children the encoder will visit separately.

    Returns:
        A mapping with a type tag, a value, and any available length and truncation metadata.
    """
    value = node.value
    # Hex avoids Python's decimal digit limit for large integers. An exact type check keeps bool as JSON boolean.
    if type(value) is int:
        value = hex(value)
    elif isinstance(value, (float, bytes)):
        # RFC 8259, section 6 excludes NaN and infinities. float.hex() also preserves signed zero.
        value = value.hex()

    result = {"kind": node.kind, "value": value}
    if node.size is not None:
        result["size"] = node.size
    if node.truncation is not None:
        result["truncation"] = node.truncation
    return result


def encode_snapshot(snapshot: Snapshot, max_bytes: int) -> bytes:
    """
    Encode a complete snapshot with its format version.

    Args:
        snapshot: Root node returned by a successful capture.
        max_bytes: Inclusive size limit for the entire JSON document, including metadata.

    Returns:
        ASCII-encoded JSON bytes suitable for storage.

    Raises:
        TypeError: The root is not a Snapshot.
        SnapshotTooLarge: The document would exceed max_bytes.
    """
    if not isinstance(snapshot, Snapshot):
        raise TypeError("Expected a captured snapshot")
    encoder = json.JSONEncoder(
        default=_encode_node, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    payload = bytearray()
    # The check below counts characters as bytes. Keep ensure_ascii=True or measure encoded chunks instead.
    for chunk in encoder.iterencode({"version": 1, "root": snapshot}):
        if len(payload) + len(chunk) > max_bytes:
            raise SnapshotTooLarge("Encoded snapshot exceeds max_bytes")
        payload.extend(chunk.encode("ascii"))
    return bytes(payload)
