"""Tests for matrixone_graph.source_paths — the single test-file classification."""
import pytest

from matrixone_graph.source_paths import is_test_file


@pytest.mark.parametrize("path,expected", [
    ("tests/test_mod.py", True),
    ("tests/helpers.py", True),
    ("test/test_util.py", True),
    ("src/tests/test_foo.py", True),
    ("src/test/integration.py", True),
    ("src/__tests__/bar.ts", True),
    ("__tests__/foo.ts", True),
    ("src/foo.test.ts", True),
    ("src/foo.spec.js", True),
    ("src/foo_test.py", True),
    ("foo_test.go", True),
    ("test_standalone.py", True),
    ("src/test_utils.py", True),
    ("tests\\test_foo.py", True),
    ("src/utils/helper.py", False),
    ("auth/login.py", False),
    ("latest_x.py", False),
    ("src/contest/score.py", False),
    ("", False),
])
def test_is_test_file(path, expected):
    assert is_test_file(path) == expected
