#!/usr/bin/env python3
"""跨重放尝试的累加元素提交唯一性检查器。

检查单位：同一条逻辑指令（G0P0_DISPATCH 到 RT_HANDSHAKE）内，
同一个物理元素 (blk, port, elem, mt, sub) 只能被 VME_FT_COMMIT 写一次。
跨指令写同一地址是合法的（如双乘加）。

退出码：
  0  全部合法，且定向期望都满足
  1  发现重复提交，或缺注错、缺重放、缺应提交元素
  2  输入/用法错误
"""

import re
import sys
from collections import defaultdict

RE_INJECT = re.compile(r"\[VME_FT\]\s+(\d+)\s+inject site=")
RE_ROLLBACK = re.compile(
    r"\[VME_FT_ROLLBACK\]\s+(\d+)\s+ROLLBACK pulse")

# --- regex patterns for the three event types ---
RE_DISPATCH = re.compile(
    r"\[VME_FT_G0P0_DISPATCH\]\s+(\d+)\s+.*?tag=(\d+)")
RE_HANDSHAKE = re.compile(
    r"\[VME_RT_HANDSHAKE\]\s+(\d+)\s+PC=(0x[0-9a-fA-F]+)\s+rob_tag=(\d+)")
RE_COMMIT = re.compile(
    r"\[VME_FT_COMMIT\]\s+(\d+)\s+"
    r"blk=(\d+)\s+port=(\d+)\s+elem=(\d+)\s+bytes=(\d+)\s+"
    r"mt=(\d+)\s+sub=(\d+)\s+data=(0x[0-9a-fA-F]+)\s+"
    r"grp=(\d+)\s+slot=(\d+)")

# ---------------------------------------------------------------------------

class InstructionContext:
    """Tracks commits within one logical instruction dispatch window."""

    def __init__(self, tag, dispatch_time, lineno):
        self.tag = tag
        self.dispatch_time = dispatch_time
        self.dispatch_lineno = lineno
        # key: (blk, port, elem, mt, sub)
        # value: dict with first commit info
        self.committed = {}
        self.duplicates = []
        self.attempts = 1
        self.injects = 0
        self.rollbacks = 0

    def record_commit(self, time, lineno, blk, port, elem, mt, sub,
                      data, grp, slot, bytecnt):
        addr = (blk, port, elem, mt, sub)
        if addr in self.committed:
            first = self.committed[addr]
            self.duplicates.append({
                "addr": addr,
                "first_time": first["time"],
                "first_line": first["lineno"],
                "first_slot": first["slot"],
                "first_data": first["data"],
                "dup_time": time,
                "dup_line": lineno,
                "dup_slot": slot,
                "dup_data": data,
            })
        else:
            self.committed[addr] = {
                "time": time,
                "lineno": lineno,
                "slot": slot,
                "data": data,
                "grp": grp,
                "bytes": bytecnt,
            }

    @property
    def commit_count(self):
        return len(self.committed)

    @property
    def commit_bytes(self):
        return sum(info["bytes"] for info in self.committed.values())


def check_log(filepath):
    """Parse *filepath* and return (instructions, all_duplicates)."""
    instructions = []
    current = None  # type: InstructionContext | None

    # tag -> open InstructionContext (may have been replayed)
    open_by_tag = {}

    with open(filepath) as f:
        for lineno, line in enumerate(f, 1):
            # --- dispatch: same tag = replay of existing instruction ---
            m = RE_DISPATCH.search(line)
            if m:
                tag = int(m.group(2))
                time = int(m.group(1))
                if tag in open_by_tag:
                    # Replay attempt — keep the same context so duplicates
                    # across attempts are detected.
                    current = open_by_tag[tag]
                    current.attempts += 1
                else:
                    current = InstructionContext(tag, time, lineno)
                    instructions.append(current)
                    open_by_tag[tag] = current
                continue

            # --- handshake closes the instruction for that tag ---
            m = RE_HANDSHAKE.search(line)
            if m:
                retire_tag = int(m.group(3))
                if retire_tag in open_by_tag:
                    del open_by_tag[retire_tag]
                    if current is not None and current.tag == retire_tag:
                        current = None
                continue

            # --- inject / rollback belong to the open instruction ---
            if current is not None and RE_INJECT.search(line):
                current.injects += 1
                continue
            if current is not None and RE_ROLLBACK.search(line):
                current.rollbacks += 1
                continue

            # --- commit within the current instruction ---
            m = RE_COMMIT.search(line)
            if m and current is not None:
                current.record_commit(
                    time=int(m.group(1)),
                    lineno=lineno,
                    blk=int(m.group(2)),
                    port=int(m.group(3)),
                    elem=int(m.group(4)),
                    mt=int(m.group(6)),
                    sub=int(m.group(7)),
                    data=m.group(8),
                    grp=int(m.group(9)),
                    slot=int(m.group(10)),
                    bytecnt=int(m.group(5)),
                )

    all_dups = []
    for insn in instructions:
        for d in insn.duplicates:
            all_dups.append({**d, "tag": insn.tag,
                             "dispatch_time": insn.dispatch_time})
    return instructions, all_dups


def print_report(instructions, duplicates):
    """Print a human-readable summary."""
    total_commits = sum(i.commit_count for i in instructions)
    total_bytes = sum(i.commit_bytes for i in instructions)
    print(f"Instructions: {len(instructions)}  "
          f"Total unique commits: {total_commits}  "
          f"Total bytes: {total_bytes}")

    for insn in instructions:
        print(f"  tag={insn.tag}  dispatch@{insn.dispatch_time}  "
              f"attempts={insn.attempts}  injects={insn.injects}  "
              f"commits={insn.commit_count}  bytes={insn.commit_bytes}  "
              f"dups={len(insn.duplicates)}")

    if duplicates:
        print(f"\nFAIL: {len(duplicates)} duplicate commit(s) detected:")
        for d in duplicates:
            blk, port, elem, mt, sub = d["addr"]
            print(f"  tag={d['tag']}  addr=(blk={blk} port={port} "
                  f"elem={elem} mt={mt} sub={sub})")
            print(f"    first: line {d['first_line']}  "
                  f"time={d['first_time']}  slot={d['first_slot']}  "
                  f"data={d['first_data']}")
            print(f"    dup:   line {d['dup_line']}  "
                  f"time={d['dup_time']}  slot={d['dup_slot']}  "
                  f"data={d['dup_data']}")
    else:
        print("\nPASS: no duplicate element commits within any instruction.")


def find_insn(instructions, tag, dispatch_time):
    """Return the one instruction with this tag and first dispatch time."""
    matches = [
        insn for insn in instructions
        if insn.tag == tag and insn.dispatch_time == dispatch_time
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def check_directed(instructions, duplicates):
    """Directed acceptance for the two signed-off legal regressions.

    5x7: one logical instruction, one inject and one replay, 35 distinct
    elements and 140 bytes.
    4x4 dual macc: two logical instructions, each committing 16 elements
    once, 128 bytes together. Rewriting the same address on the second
    instruction is legal and must not be counted as a duplicate.
    """
    errors = []
    if duplicates:
        errors.append(f"{len(duplicates)} duplicate commit(s)")

    five = find_insn(instructions, tag=4, dispatch_time=3430000)
    if five is None:
        errors.append("5x7 instruction tag=4 dispatch@3430000 missing")
    else:
        if five.injects < 1:
            errors.append(
                f"5x7 missing inject (injects={five.injects})")
        if five.attempts < 2:
            errors.append(
                f"5x7 missing replay (attempts={five.attempts})")
        if five.commit_count != 35 or five.commit_bytes != 140:
            errors.append(
                f"5x7 expected 35 elements / 140 bytes, got "
                f"{five.commit_count} / {five.commit_bytes}")

    first = find_insn(instructions, tag=15, dispatch_time=246250)
    second = find_insn(instructions, tag=2, dispatch_time=288750)
    dual = []
    for label, insn in (("first", first), ("second", second)):
        if insn is None:
            errors.append(f"4x4 {label} instruction missing")
            continue
        dual.append(insn)
        if insn.commit_count != 16 or insn.commit_bytes != 64:
            errors.append(
                f"4x4 {label} tag={insn.tag} expected 16 elements / "
                f"64 bytes, got {insn.commit_count} / {insn.commit_bytes}")
    if first is not None and first.attempts < 2:
        errors.append(
            f"4x4 first instruction missing replay "
            f"(attempts={first.attempts})")
    if first is not None and first.injects < 1:
        errors.append(
            f"4x4 first instruction missing inject "
            f"(injects={first.injects})")
    if len(dual) == 2:
        total = sum(insn.commit_bytes for insn in dual)
        if total != 128:
            errors.append(f"4x4 expected 128 bytes total, got {total}")
    return errors


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        print(
            f"Usage: {sys.argv[0]} <log_file> [--expect-fail] [--directed]",
            file=sys.stderr,
        )
        sys.exit(2)

    filepath = args[0]
    expect_fail = "--expect-fail" in args
    directed = "--directed" in args

    try:
        instructions, duplicates = check_log(filepath)
    except FileNotFoundError:
        print(f"Error: file not found: {filepath}", file=sys.stderr)
        sys.exit(2)

    if not instructions:
        print("Error: no PE dispatch events found in log", file=sys.stderr)
        sys.exit(2)

    print_report(instructions, duplicates)

    errors = []
    if duplicates:
        errors.append(f"{len(duplicates)} duplicate commit(s)")
    if directed:
        errors = check_directed(instructions, duplicates)
        if not errors:
            print(
                "DIRECTED PASS: 5x7 is 35 elements / 140 bytes; "
                "4x4 is two instructions of 16 elements, 128 bytes total."
            )

    if expect_fail:
        if errors:
            print("\n(--expect-fail) Failure detected as expected:")
            for err in errors:
                print(f"  {err}")
            sys.exit(0)
        print("\n(--expect-fail) Expected a failure but the log passed.",
              file=sys.stderr)
        sys.exit(1)

    if errors:
        print("\nFAIL:")
        for err in errors:
            print(f"  {err}")
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
