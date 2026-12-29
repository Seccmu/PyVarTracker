"""
Define limits for capture and stored state (DESIGN.md, section 6.2).
"""

from dataclasses import dataclass, fields


def _validate_limits(limits) -> None:
    """
    Validate integer budgets at configuration time.

    Args:
        limits: Snapshot or storage limits being initialized.

    Raises:
        ValueError: A budget is not an exact integer or falls below its minimum.
    """
    for field in fields(limits):
        value = getattr(limits, field.name)
        minimum = 0 if field.name == "max_depth" else 1
        # Accepting True as the integer 1 would silently reduce a budget to a single unit.
        if type(value) is not int or value < minimum:
            raise ValueError(f"{field.name} must be an integer >= {minimum}")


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
        _validate_limits(self)


@dataclass(frozen=True)
class StorageLimits:
    """
    Bound the latest state after each transaction (DESIGN.md, section 6.2).

    Attributes:
        max_category_variables: Maximum variables in one category of one source.
        max_category_bytes: Encoded payloads and UTF-8 category and variable names per category.
        max_source_variables: Maximum variables across all categories of one source.
        max_source_bytes: Combined category bytes per source.
        max_sources: Maximum registered sources, including inactive ones.
        max_workspace_bytes: Combined source bytes plus UTF-8 source names, hosts and instance IDs.
            SQLite pages, indexes and temporary WAL growth are outside this logical budget.
    """

    max_category_variables: int = 2048
    max_category_bytes: int = 32 * 1024 * 1024
    max_source_variables: int = 8192
    max_source_bytes: int = 128 * 1024 * 1024
    max_sources: int = 256
    max_workspace_bytes: int = 512 * 1024 * 1024

    def __post_init__(self) -> None:
        """
        Require positive integer limits.

        Raises:
            ValueError: Any budget is zero, negative or not an exact integer.
        """
        _validate_limits(self)
