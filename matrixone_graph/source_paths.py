"""Classification of repository-relative source paths."""
from __future__ import annotations

_TEST_DIRS = frozenset(("tests", "test", "__tests__"))


def is_test_file(rel_path: str) -> bool:
    """Return True when a repository-relative path names a test file."""
    parts = rel_path.replace("\\", "/").split("/")
    basename = parts[-1]
    if basename.startswith("test_") or ".test." in basename or ".spec." in basename or "_test." in basename:
        return True
    return any(p in _TEST_DIRS for p in parts[:-1])
