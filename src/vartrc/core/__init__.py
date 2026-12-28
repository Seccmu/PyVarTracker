"""
Separate snapshot capture on the caller's thread from encoding on the writer's thread.

Only detached snapshots may cross the thread boundary (DESIGN.md, section 6.3).
"""
