#!/usr/bin/env python3
"""VME FT trace checker: in-order commit, attribution, footprint, uniqueness.

Input is the [VME_FT_*] / [VME_RT_*] trace written by the FT RTL (stdout or
+VME_FT_TRACE=<file>), with one [VME_FT_SPEC] line per PE instruction of the
run, in program order, written by the bench:

  [VME_FT_SPEC] seq=<k> tile=<t> tm=<m> tn=<n>

Every check works on the instruction a line names, not on "the last one
issued":

  ISSUE      g0p0 accepted by block 0: tag, slot, attempt, tile, groups.
             attempt 0 opens a new instruction (the next SPEC entry), a
             higher attempt must continue an open one with attempt + 1.
  COMMIT     an element actually written into zvt_mt, with tag and attempt.
             It must belong to an open instruction, come from its current
             attempt, land inside that instruction's footprint (computed
             here from tile/tm/tn, independently of the RTL), not repeat an
             element already committed by an earlier attempt, and every older
             instruction must have passed its check on an earlier cycle.
  PASS       the head passed: it must be the oldest unpassed instruction.
  HANDSHAKE  retire: PE retires must be the oldest passed, once each.

At the end every passed instruction must have committed exactly its
footprint. Exit codes: 0 legal, 1 violation found, 2 usage/input error.
"""

import re
import sys

TE = 16
GROUPS = 4

_KV = re.compile(r"(\w+)=(0x[0-9a-fA-F]+|[-\w,.]+)")
_HEAD = re.compile(r"^\[(VME_FT_\w+|VME_RT_\w+|VME_FT)\]\s+(\d+)\s*(.*)$")


def _int(v):
    return int(v, 16) if v.startswith("0x") else int(v)


def parse_line(line):
    """Return (kind, time, fields) for a trace line, or None."""
    line = line.strip()
    m = _HEAD.match(line)
    if not m:
        if line.startswith("[VME_FT_SPEC]"):
            f = dict(_KV.findall(line))
            return ("VME_FT_SPEC", -1, f)
        return None
    kind, time, rest = m.group(1), int(m.group(2)), m.group(3)
    fields = dict(_KV.findall(rest))
    if kind == "VME_FT" and "inject" in rest:
        kind = "VME_FT_INJECT"
    return (kind, time, fields)


def expected_groups(tm, tn):
    """Groups per block, as zvt_pe_array computes them (TE=16)."""
    tm1, tn1 = tm - 1, tn - 1
    n0 = GROUPS if tm1 >= TE // 2 else ((tm1 >> 1) & 3) + 1
    n2 = ((tm1 >> 1) & 3) + 1
    hi_a, hi_b = tm1 >= TE // 2, tn1 >= TE // 2
    return (n0, n0 if hi_b else 0, n2 if hi_a else 0, n2 if (hi_a and hi_b) else 0)


def footprint(tile, tm, tn):
    """Every (blk, grp, port, elem, mt, sub) a matmul C[:tm,:tn] writes.

    Derived from the tile layout (TEW=32, 16x16 accumulator in 4 MTs), not
    from the RTL's write-address logic: block = (row half, col half), two
    rows per group, a port covers two columns of both rows, element
    {row[0], col[0]} inside the port.
    """
    out = set()
    for r in range(tm):
        for c in range(tn):
            bh, bc = int(r >= TE // 2), int(c >= TE // 2)
            rr, cc = r % (TE // 2), c % (TE // 2)
            grp, i = rr // 2, rr % 2
            port = cc // 2
            elem = 2 * i + (cc % 2)
            mt = 4 * (tile >> 2) + 2 * bh + ((cc >> 1) & 1)
            sub = 2 * bc + 4 * grp + (cc >> 2)
            out.add((2 * bh + bc, grp, port, elem, mt, sub))
    return out


class Insn:
    def __init__(self, seq, tag, spec, time, cyc):
        self.seq = seq
        self.tag = tag
        self.spec = spec
        self.att = 0
        self.issues = [(time, cyc, 0)]
        self.pass_time = None
        self.pass_cyc = None
        self.retired = 0
        self.retire_time = None
        self.committed = {}
        self.expected = footprint(spec["tile"], spec["tm"],
                                  spec["tn"]) if spec else None

    @property
    def first_issue_cyc(self):
        return self.issues[0][1]

    def __repr__(self):
        return f"insn#{self.seq}(tag={self.tag})"


class Trace:
    """Replays one run's trace and records violations."""

    def __init__(self, lines):
        self.errors = []
        self.specs = []
        self.insns = []
        self.open = {}  # tag -> Insn not yet retired
        self.injects = []
        self.drains = []
        self.rollbacks = []
        self.traps = []      # zvt_ft's uncorrectable-error reports
        self.errs = []       # RvvCore's host-visible reports ([VME_FT_ERR])
        self.l1_traps = []
        self.mismatches = []
        self.flushes = []
        self.flushed_insns = []
        self.rspar = []  # RS payload parity blocks (VME_FT_RSPAR_ON)
        self.events = []
        evs = []
        for n, line in enumerate(lines, 1):
            p = parse_line(line)
            if p is None:
                continue
            kind, time, f = p
            if kind == "VME_FT_SPEC":
                self.specs.append({
                    "tile": int(f["tile"]),
                    "tm": int(f["tm"]),
                    "tn": int(f["tn"])
                })
                continue
            evs.append((time, n, kind, f, line.strip()))
        evs.sort(key=lambda e: (e[0], e[1]))
        for time, n, kind, f, raw in evs:
            self.events.append((time, kind, f, raw))
            getattr(self, "_on_" + kind, self._ignore)(time, n, f, raw)
        self._finish()

    def _err(self, n, msg):
        self.errors.append(f"line {n}: {msg}")

    def _ignore(self, *_):
        pass

    def _oldest_unpassed(self):
        for i in self.insns:
            if i.pass_cyc is None:
                return i
        return None

    def _on_VME_FT_ISSUE(self, time, n, f, raw):
        tag, att, cyc = int(f["tag"]), int(f["att"]), int(f["cyc"])
        if att == 0:
            if tag in self.open:
                self._err(n, f"tag {tag} issued as new while {self.open[tag]} is open")
            seq = len(self.insns) + len(self.flushed_insns)
            spec = self.specs[seq] if seq < len(self.specs) else None
            if self.specs and spec is None:
                self._err(n, f"PE instruction #{seq} (tag {tag}) has no SPEC entry")
            insn = Insn(seq, tag, spec, time, cyc)
            self.insns.append(insn)
            self.open[tag] = insn
            if spec:
                if int(f["tile"]) != spec["tile"]:
                    self._err(n, f"{insn} issued tile {f['tile']}, spec {spec['tile']}")
                exp = tuple(int(x) for x in f["exp"].split(","))
                want = expected_groups(spec["tm"], spec["tn"])
                if exp != want:
                    self._err(n, f"{insn} expected groups {exp}, spec {want}")
        else:
            insn = self.open.get(tag)
            if insn is None:
                self._err(n, f"reissue (att {att}) of tag {tag} that is not open")
                return
            if att != insn.att + 1:
                self._err(n, f"{insn} reissued as attempt {att} after {insn.att}")
            if insn.pass_cyc is not None:
                self._err(n, f"{insn} reissued after it passed")
            insn.att = att
            insn.issues.append((time, cyc, att))

    def _on_VME_FT_COMMIT(self, time, n, f, raw):
        tag, att, cyc = int(f["tag"]), int(f["att"]), int(f["cyc"])
        insn = self.open.get(tag)
        if insn is None:
            self._err(n, f"commit names tag {tag}, no such open instruction")
            return
        if att != insn.att:
            self._err(n, f"{insn} commit from attempt {att}, current attempt {insn.att}")
        if insn.pass_cyc is not None and cyc > insn.pass_cyc + 1:
            self._err(n, f"{insn} commit at cyc {cyc}, after it passed at {insn.pass_cyc}")
        for older in self.insns[:self.insns.index(insn)]:
            if older.pass_cyc is None or older.pass_cyc >= cyc:
                self._err(n, f"{insn} wrote the tile at cyc {cyc} before older "
                          f"{older} passed (pass cyc {older.pass_cyc})")
                break
        key = tuple(int(f[k]) for k in ("blk", "grp", "port", "elem", "mt", "sub"))
        if insn.expected is not None and key not in insn.expected:
            self._err(n, f"{insn} commit outside its footprint: blk/grp/port/elem/mt/sub={key}")
        if key in insn.committed:
            first = insn.committed[key]
            self._err(n, f"{insn} element {key} committed twice: line {first[0]} "
                      f"(att {first[1]}) and line {n} (att {att})")
        else:
            insn.committed[key] = (n, att, f["data"], cyc)

    def _on_VME_FT_PASS(self, time, n, f, raw):
        tag, att, cyc = int(f["tag"]), int(f["att"]), int(f["cyc"])
        insn = self.open.get(tag)
        if insn is None:
            self._err(n, f"pass of tag {tag}, no such open instruction")
            return
        oldest = self._oldest_unpassed()
        if oldest is not insn:
            self._err(n, f"{insn} passed before older {oldest}")
        if att != insn.att:
            self._err(n, f"{insn} passed with attempt {att}, current {insn.att}")
        if insn.pass_cyc is not None:
            self._err(n, f"{insn} passed twice")
        insn.pass_cyc, insn.pass_time = cyc, time

    def _on_VME_RT_HANDSHAKE(self, time, n, f, raw):
        if int(f.get("isPe", "0")) != 1:
            return
        tag = int(f["rob_tag"])
        cand = [i for i in self.insns if i.pass_cyc is not None and i.retired == 0]
        if not cand:
            self._err(n, f"PE retire of tag {tag} with no checked instruction waiting")
            return
        if cand[0].tag != tag:
            self._err(n, f"PE retire of tag {tag}, oldest checked is {cand[0]}")
            return
        cand[0].retired += 1
        cand[0].retire_time = time
        self.open.pop(tag, None)

    def _on_VME_FT_FLUSH(self, time, n, f, raw):
        # trap flush: everything not yet retired is dropped (the tile is not
        # rolled back, software reruns); those instructions leave the order
        self.flushes.append((time, f, raw))
        for i in list(self.open.values()):
            i.flushed = True
        self.insns = [i for i in self.insns if not getattr(i, "flushed", False)]
        self.flushed_insns.extend(self.open.values())
        self.open = {}

    def _on_VME_FT_INJECT(self, time, n, f, raw):
        self.injects.append((time, f, raw))

    def _on_VME_FT_DRAIN(self, time, n, f, raw):
        self.drains.append((time, f, raw))

    def _on_VME_FT_ROLLBACK(self, time, n, f, raw):
        self.rollbacks.append((time, f, raw))

    def _on_VME_FT_TRAP(self, time, n, f, raw):
        self.traps.append((time, f, raw))

    def _on_VME_FT_ERR(self, time, n, f, raw):
        self.errs.append((time, f, raw))

    def _on_VME_FT_L1_TRAP(self, time, n, f, raw):
        self.l1_traps.append((time, f, raw))

    def _on_VME_FT_RSPAR(self, time, n, f, raw):
        self.rspar.append((time, f, raw))

    def _on_VME_FT_MISMATCH(self, time, n, f, raw):
        self.mismatches.append((time, f, raw))

    def _on_VME_FT_ORPHAN(self, time, n, f, raw):
        self._err(n, "compare for a slot that is neither head nor handover")

    def _on_VME_FT_PROTO(self, time, n, f, raw):
        self._err(n, "dupBuf protocol error")

    def _finish(self):
        n_issued = len(self.insns) + len(self.flushed_insns)
        if self.specs and n_issued != len(self.specs):
            self.errors.append(f"{len(self.specs)} SPEC entries, "
                               f"{n_issued} PE instructions issued")
        for i in self.insns:
            if i.pass_cyc is None:
                continue
            if i.expected is not None:
                missing = i.expected - set(i.committed)
                if missing:
                    self.errors.append(f"{i} passed but never committed "
                                       f"{len(missing)} element(s), e.g. {sorted(missing)[:3]}")
            if i.retired > 1:
                self.errors.append(f"{i} retired {i.retired} times")

    # --- report ---
    def summary(self):
        out = []
        for i in self.insns:
            out.append(
                f"{i} tile={i.spec['tile'] if i.spec else '?'} "
                f"attempts={i.att + 1} first_g0p0_cyc={i.first_issue_cyc} "
                f"pass_cyc={i.pass_cyc} commits={len(i.committed)} "
                f"retired={i.retired}")
        out.append(f"injects={len(self.injects)} drains={len(self.drains)} "
                   f"rollbacks={len(self.rollbacks)} traps={len(self.traps)} "
                   f"l1_traps={len(self.l1_traps)} rspar={len(self.rspar)}")
        return "\n".join(out)


def check_lines(lines):
    return Trace(lines)


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        print(f"Usage: {sys.argv[0]} <trace> [--expect-fail] [--require-retire]",
              file=sys.stderr)
        sys.exit(2)
    try:
        with open(args[0]) as fh:
            tr = Trace(fh.readlines())
    except FileNotFoundError:
        print(f"Error: file not found: {args[0]}", file=sys.stderr)
        sys.exit(2)
    if not tr.insns:
        print("Error: no PE instruction issue events in trace", file=sys.stderr)
        sys.exit(2)
    errors = list(tr.errors)
    if "--require-retire" in args:
        for i in tr.insns:
            if i.retired != 1:
                errors.append(f"{i} retired {i.retired} times, expected once")
    print(tr.summary())
    if "--expect-fail" in args:
        if errors:
            print("(--expect-fail) violations found as expected:")
            for e in errors:
                print("  " + e)
            sys.exit(0)
        print("(--expect-fail) expected a violation but the trace is legal",
              file=sys.stderr)
        sys.exit(1)
    if errors:
        print("FAIL:")
        for e in errors:
            print("  " + e)
        sys.exit(1)
    print("PASS")
    sys.exit(0)


if __name__ == "__main__":
    main()
