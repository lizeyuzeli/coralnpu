#!/usr/bin/env python3
"""Exit-condition tests for cross-attempt element commit uniqueness.

The checker is the test's exit condition: a duplicate, a missing inject, a
missing replay, or a missing element must make it return non-zero. The two
signed-off legal regressions must return zero.
"""

import os
import subprocess
import sys
import tempfile
import unittest

from bazel_tools.tools.python.runfiles import runfiles

CHECKER_ENV = "COMMIT_UNIQUENESS_CHECKER"
BUGGY_ENV = "BUGGY_TAG15_LOG"
LEGAL_ENV = "LEGAL_5X7_DUAL_LOG"


def _path(env_name):
    location = os.environ[env_name]
    resolved = runfiles.Create().Rlocation(location)
    if not resolved or not os.path.exists(resolved):
        raise AssertionError(f"runfile missing for {env_name}: {location}")
    return resolved


def _run(log_path, *flags):
    proc = subprocess.run(
        [sys.executable, _path(CHECKER_ENV), log_path, *flags],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _strip(log_path, needle):
    """Copy the log without the first line containing needle."""
    handle = tempfile.NamedTemporaryFile(
        mode="w", suffix=".log", delete=False,
    )
    removed = False
    with open(log_path) as src, handle:
        for line in src:
            if not removed and needle in line:
                removed = True
                continue
            handle.write(line)
    if not removed:
        raise AssertionError(f"needle not in log: {needle}")
    return handle.name


class CommitUniquenessTest(unittest.TestCase):

    def test_buggy_log_fails_on_original_duplicate(self):
        code, out = _run(_path(BUGGY_ENV))
        self.assertEqual(code, 1, out)
        self.assertIn("tag=15", out)
        self.assertIn("blk=0 port=0 elem=0 mt=0 sub=0", out)
        self.assertIn("time=508750", out)
        self.assertIn("slot=0", out)
        self.assertIn("data=0x0000155e", out)
        self.assertIn("time=541250", out)
        self.assertIn("slot=1", out)
        self.assertIn("data=0x00002abc", out)

    def test_buggy_log_expect_fail_exits_zero(self):
        code, out = _run(_path(BUGGY_ENV), "--expect-fail")
        self.assertEqual(code, 0, out)

    def test_legal_directed_passes(self):
        code, out = _run(_path(LEGAL_ENV), "--directed")
        self.assertEqual(code, 0, out)
        self.assertIn("commits=35", out)
        self.assertIn("bytes=140", out)
        self.assertIn("128 bytes total", out)

    def test_missing_inject_fails(self):
        stripped = _strip(_path(LEGAL_ENV), "inject site=p0")
        try:
            code, out = _run(stripped, "--directed")
        finally:
            os.unlink(stripped)
        self.assertEqual(code, 1, out)
        self.assertIn("5x7 missing inject", out)

    def test_missing_replay_fails(self):
        stripped = _strip(_path(LEGAL_ENV), "DISPATCH] 3462500")
        try:
            code, out = _run(stripped, "--directed")
        finally:
            os.unlink(stripped)
        self.assertEqual(code, 1, out)
        self.assertIn("5x7 missing replay", out)

    def test_missing_element_fails(self):
        stripped = _strip(
            _path(LEGAL_ENV),
            "3470000 blk=0 port=0 elem=2 bytes=4 mt=0 sub=8",
        )
        try:
            code, out = _run(stripped, "--directed")
        finally:
            os.unlink(stripped)
        self.assertEqual(code, 1, out)
        self.assertIn("5x7 expected 35 elements / 140 bytes, got 34 / 136", out)

    def test_second_instruction_same_address_is_legal(self):
        # The 4x4 second instruction rewrites addresses the first one wrote.
        code, out = _run(_path(LEGAL_ENV))
        self.assertEqual(code, 0, out)
        self.assertNotIn("FAIL", out)


if __name__ == "__main__":
    unittest.main()
