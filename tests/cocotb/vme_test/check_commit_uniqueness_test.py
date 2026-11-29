#!/usr/bin/env python3
"""Exit-condition tests for the VME FT trace checker.

The legal inputs are real trace slices from the stage-1 runs (testdata/
legal_*.log). Each mutation changes one thing a broken RTL could do and must
make the checker return non-zero with the matching reason:

  * a commit moved to another address of the same tile, the total unchanged
    (5x7: one sub=0 element written as sub=12);
  * a commit attributed to the other instruction;
  * an element committed again by a later attempt (the old tag-15 bug);
  * a commit from a stale attempt;
  * a younger instruction writing before the older one passed;
  * an element never committed;
  * passes or retires out of order, or twice.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest

from bazel_tools.tools.python.runfiles import runfiles


def _path(env_name):
    location = os.environ[env_name]
    resolved = runfiles.Create().Rlocation(location)
    if not resolved or not os.path.exists(resolved):
        raise AssertionError(f"runfile missing for {env_name}: {location}")
    return resolved


def _read(env_name):
    with open(_path(env_name)) as fh:
        return fh.read().splitlines(keepends=True)


def _run_lines(lines, *flags):
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as fh:
        fh.writelines(lines)
        name = fh.name
    try:
        proc = subprocess.run(
            [sys.executable, _path("COMMIT_UNIQUENESS_CHECKER"), name, *flags],
            capture_output=True, text=True, check=False)
        return proc.returncode, proc.stdout + proc.stderr
    finally:
        os.unlink(name)


def _first(lines, pred):
    for i, l in enumerate(lines):
        if pred(l):
            return i
    raise AssertionError("no matching line")


def _set(line, key, value):
    return re.sub(rf"\b{key}=\S+", f"{key}={value}", line, count=1)


class CheckerExit(unittest.TestCase):

    def assertLegal(self, lines):
        rc, out = _run_lines(lines, "--require-retire")
        self.assertEqual(rc, 0, out)
        self.assertIn("PASS", out)

    def assertCaught(self, lines, reason):
        rc, out = _run_lines(lines)
        self.assertEqual(rc, 1, out)
        self.assertIn(reason, out)
        rc, out = _run_lines(lines, "--expect-fail")
        self.assertEqual(rc, 0, out)

    # --- legal real traces -------------------------------------------------
    def test_legal_traces(self):
        for env in ("LEGAL_OVERLAP_LOG", "LEGAL_5X7_LOG", "LEGAL_OLD_YOUNG_LOG"):
            with self.subTest(env=env):
                self.assertLegal(_read(env))

    # --- 5x7: one element moved to sub=12, count unchanged ------------------
    def test_wrong_address_same_count(self):
        lines = _read("LEGAL_5X7_LOG")
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " sub=0 " in l)
        lines[i] = _set(lines[i], "sub", 12)
        n = sum("VME_FT_COMMIT" in l for l in lines)
        self.assertEqual(n, 70)  # same total as the legal run
        self.assertCaught(lines, "outside its footprint")
        rc, out = _run_lines(lines)
        self.assertIn("never committed", out)

    # --- a commit of insn1 attributed to insn0 ------------------------------
    def test_commit_attributed_to_other_instruction(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=5 " in l)
        lines[i] = _set(lines[i], "tag", 4)
        self.assertCaught(lines, "outside its footprint")

    # --- an element of insn0 committed again by its replay -------------------
    def test_duplicate_across_attempts(self):
        lines = _read("LEGAL_OLD_YOUNG_LOG")
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=4 att=0 " in l)
        j = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=4 att=1 " in l)
        dup = _set(_set(lines[i], "att", 1), "cyc",
                   re.search(r"cyc=(\d+)", lines[j]).group(1))
        dup = re.sub(r"^\[VME_FT_COMMIT\] \d+",
                     "[VME_FT_COMMIT] " + lines[j].split()[1], dup)
        lines.insert(j + 1, dup)
        self.assertCaught(lines, "committed twice")

    # --- a commit from the squashed attempt after the rollback ---------------
    def test_stale_attempt(self):
        lines = _read("LEGAL_OLD_YOUNG_LOG")
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=4 att=1 " in l)
        lines[i] = _set(lines[i], "att", 0)
        self.assertCaught(lines, "from attempt 0, current attempt 1")

    # --- insn1 writes before insn0 passed -----------------------------------
    def test_younger_writes_early(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        p = _first(lines, lambda l: "VME_FT_PASS" in l and " tag=4 " in l)
        t_pass = int(lines[p].split()[1])
        cyc_pass = int(re.search(r"cyc=(\d+)", lines[p]).group(1))
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=5 " in l)
        early = re.sub(r"^\[VME_FT_COMMIT\] \d+", f"[VME_FT_COMMIT] {t_pass - 1250}", lines[i])
        lines[i] = _set(early, "cyc", cyc_pass - 1)
        self.assertCaught(lines, "before older")

    # --- an element missing --------------------------------------------------
    def test_missing_element(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        i = _first(lines, lambda l: "VME_FT_COMMIT" in l and " tag=4 " in l)
        del lines[i]
        self.assertCaught(lines, "never committed")

    # --- passes out of order -------------------------------------------------
    def test_pass_out_of_order(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        a = _first(lines, lambda l: "VME_FT_PASS" in l and " tag=4 " in l)
        b = _first(lines, lambda l: "VME_FT_PASS" in l and " tag=5 " in l)
        ta, tb = lines[a].split()[1], lines[b].split()[1]
        lines[a] = lines[a].replace(f" {ta} ", f" {tb} ", 1)
        lines[b] = lines[b].replace(f" {tb} ", f" {ta} ", 1)
        self.assertCaught(lines, "passed before older")

    # --- a PE instruction retired twice / out of order -----------------------
    def test_retire_twice(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        i = _first(lines, lambda l: "VME_RT_HANDSHAKE" in l and "isPe=1" in l)
        lines.insert(i + 1, lines[i])
        self.assertCaught(lines, "PE retire of tag 4")

    def test_retire_out_of_order(self):
        lines = _read("LEGAL_OVERLAP_LOG")
        a = _first(lines, lambda l: "VME_RT_HANDSHAKE" in l and "rob_tag=4 isPe=1" in l)
        b = _first(lines, lambda l: "VME_RT_HANDSHAKE" in l and "rob_tag=5 isPe=1" in l)
        ta, tb = lines[a].split()[1], lines[b].split()[1]
        lines[a] = lines[a].replace(f" {ta} ", f" {tb} ", 1)
        lines[b] = lines[b].replace(f" {tb} ", f" {ta} ", 1)
        self.assertCaught(lines, "oldest checked is")


if __name__ == "__main__":
    unittest.main()
