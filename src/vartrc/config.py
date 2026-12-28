"""
Define per-variable snapshot limits for bounded capture (DESIGN.md, section 6.2).
"""

from dataclasses import dataclass, fields


@dataclass(frozen=True)
class SnapshotLimits:
    """
    Limit the work and data retained for one top-level variable.

    Attributes:
        max_items: Maximum entries per container. One dictionary pair counts as one entry.
        max_depth: Depth at which container expansion stops. The root is at depth zero.
        max_string_length: Maximum Unicode code points per string or bytes per byte string.
        max_nodes: Total node budget, including the root and separate dictionary keys and values.
        max_bytes: Budget for variable-length data during capture and the complete encoded document.
            JSON escaping and metadata can still cause encoding to exceed this limit.
    """

    # TODO(PLAN.md, phase 6): Revisit these defaults after measuring representative 1,000-element inputs.
    max_items: int = 2048
    max_depth: int = 16
    max_string_length: int = 16384
    max_nodes: int = 20000
    max_bytes: int = 4 * 1024 * 1024

    def __post_init__(self) -> None:
        """
        Validate limits when the configuration is created.

        Raises:
            ValueError: A limit is not an exact int, is negative, or is zero for a field other than max_depth.
        """
        for field in fields(self):
            value = getattr(self, field.name)
            minimum = 0 if field.name == "max_depth" else 1
            # Accepting True as the integer 1 would silently reduce a budget to a single unit.
            if type(value) is not int or value < minimum:
                raise ValueError(f"{field.name} must be an integer >= {minimum}")
