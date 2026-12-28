"""
Represent detached values shared by snapshot capture and encoding (DESIGN.md, section 2.1).
"""

from dataclasses import dataclass
from typing import Optional, Tuple, Union

Scalar = Union[None, bool, int, float, str, bytes]
SequenceItems = Tuple["Snapshot", ...]
MappingItems = Tuple[Tuple["Snapshot", "Snapshot"], ...]


@dataclass(frozen=True)
class Snapshot:
    """
    Represent one node in a captured value.

    Attributes:
        kind: Exact built-in type name or a marker such as 'cycle' or 'unsupported'.
        value: Scalar, tuple of children, tuple of dictionary pairs, or type name for a marker.
            Keeping keys as nodes preserves the distinction between keys such as 1 and '1'.
        size: Original length of a container, string, or byte string before truncation, if available.
        truncation: Limit reached at this node, or None. Children may have their own truncation markers.

    Warning:
        A frozen dataclass only protects its fields from reassignment. Adapters must detach mutable
        input and use tuples for children before passing a node to the writer.
    """

    kind: str
    value: Union[Scalar, SequenceItems, MappingItems]
    size: Optional[int] = None
    truncation: Optional[str] = None
