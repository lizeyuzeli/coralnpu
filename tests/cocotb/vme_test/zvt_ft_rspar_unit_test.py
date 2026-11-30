# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""RS payload parity (VME_FT_RSPAR_ON, 05 M7) on the real RS + zvt.

zvt_ft_unit_wrapper with VME_FT_RSPAR_ON and VME_FT_INJECT_ON. The parity
generation, the per-read check, the block and the trap request are the ones
in zvt_ft_rs; the wrapper only feeds uops and flips stored bits (the parity
is always generated from the uop as pushed, so every flip is a storage
fault). What the full-core program cannot set up is driven here: replay
reads, misc reads, a bad entry next to the one being read, pointer wrap
with push compaction, an external flush and reuse, faults in the decode
fields, the rob_tag, the parity bits and the rob_tag copy.

Every case checks, from the [VME_FT_*] trace and the sampled outputs, which
read was blocked, the trap (once, with the tag the dispatcher gave the
instruction), that the corrupted instruction never wrote the tile or
retired, and that older instructions committed and retired normally.
"""

import importlib.util
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from bazel_tools.tools.python.runfiles import runfiles

TRACE = "zvt_ft_unit_trace.log"  # must match +VME_FT_TRACE in BUILD
DRAIN, TRAPPED = 1, 3
F_VS2, F_VS1, F_TAG, F_FUNCT3, F_FIRST, F_LAST, F_ISLSU = range(7)
T_PAYLOAD, T_PARITY, T_TAGCOPY = range(3)
DEPTH = 12  # VME_FT_RS_DEPTH default


def _checker():
    path = runfiles.Create().Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/check_commit_uniqueness.py")
    spec = importlib.util.spec_from_file_location("vme_ft_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHK = _checker()


def info(msg):
    print("[zvt_ft_rspar_unit] " + msg, flush=True)


def _skip(msg):
    """cocotb 2.0 cannot skip at run time: the test returns at 0 ns (listed
    as PASS) after this line."""
    info("skipped: " + msg)


def _needs(**want):
    """True if this run's plusargs are the ones the test is written for.

    Each Bazel target fixes the zvt_ft injection plusargs; tests written for
    other plusargs are skipped in it.
    """
    for k, v in want.items():
        if str(cocotb.plusargs.get(k)) != str(v):
            _skip(f"needs +{k}={v}")
            return False
    if not want and "VME_FT_INJ_SITE" in cocotb.plusargs:
        _skip("written for no zvt_ft injection plusargs")
        return False
    return True


class Run:
    """One reset-to-end run: trace slice and per-cycle samples."""

    def __init__(self, dut):
        self.dut = dut
        self.start = os.path.getsize(TRACE) if os.path.exists(TRACE) else 0
        self.cyc = 0
        self.retires, self.mt_writes, self.traps = [], [], []
        self.samples = []  # (cyc, par_err, par_blk, par_trap, rs_off, rptr, wptr)

    async def reset(self):
        d = self.dut
        d.rst_n.value = 0
        d.flush.value = 0
        d.vmeRtRdy_i.value = 1
        d.hold_i.value = 0
        d.cmd_go.value = 0
        for name in ("cmd_tag", "cmd_tile", "cmd_tm", "cmd_tn", "cmd_a", "cmd_b",
                     "cmd_kind", "cmd_sparse", "cmd_inj_uop", "inj_field", "inj_bit",
                     "inj_now", "inj_head", "inj_lane", "inj_tgt"):
            getattr(d, name).value = 0
        await ClockCycles(d.clk, 5)
        d.rst_n.value = 1
        self.task = cocotb.start_soon(self._mon())
        await ClockCycles(d.clk, 2)

    async def _mon(self):
        d = self.dut
        while True:
            await FallingEdge(d.clk)
            self.cyc += 1
            self.samples.append((self.cyc, int(d.par_err_o.value), int(d.par_blk_o.value),
                                 int(d.par_trap_o.value), int(d.rs_off_o.value),
                                 int(d.rs_rptr_o.value), int(d.rs_wptr_o.value)))
            if int(d.rt_vld_o.value):
                self.retires.append((self.cyc, int(d.rt_tag_o.value), int(d.rt_is_pe_o.value)))
            if int(d.mt_wr_o.value):
                self.mt_writes.append(self.cyc)
            if int(d.ft_trap_o.value):
                self.traps.append((self.cyc, int(d.ft_trap_tag_o.value),
                                   int(d.ft_trap_rspar_o.value)))

    def stop(self):
        self.task.cancel()

    def spec(self, lines):
        with open(TRACE, "a") as fh:
            for k, (tile, tm, tn) in enumerate(lines):
                fh.write(f"[VME_FT_SPEC] seq={k} tile={tile} tm={tm} tn={tn}\n")

    def trace(self):
        with open(TRACE) as fh:
            fh.seek(self.start)
            return CHK.Trace(fh.readlines())

    async def push(self, tag, tile, kind=0, sparse=0, inj_uop=0, field=F_VS2, bit=0,
                   tm=16, tn=16, a=1, b=3):
        """Queue one command. inj_uop = k+1 stores uop k corrupted."""
        d = self.dut
        await FallingEdge(d.clk)
        while not int(d.cmd_rdy.value):
            await FallingEdge(d.clk)
        d.cmd_tag.value, d.cmd_tile.value = tag, tile
        d.cmd_tm.value, d.cmd_tn.value = tm, tn
        d.cmd_a.value, d.cmd_b.value = a, b
        d.cmd_kind.value, d.cmd_sparse.value = kind, sparse
        d.cmd_inj_uop.value = inj_uop
        d.inj_field.value, d.inj_bit.value = field, bit
        d.cmd_go.value = 1
        await FallingEdge(d.clk)
        d.cmd_go.value = 0

    async def wait_idle_push(self):
        """Until the command generator has pushed everything."""
        d = self.dut
        await FallingEdge(d.clk)
        while not int(d.cmd_rdy.value):
            await FallingEdge(d.clk)

    async def flip(self, lane, tgt=T_PAYLOAD, field=F_VS2, bit=0, head=0):
        d = self.dut
        await FallingEdge(d.clk)
        d.inj_lane.value, d.inj_tgt.value, d.inj_head.value = lane, tgt, head
        d.inj_field.value, d.inj_bit.value = field, bit
        d.inj_now.value = 1
        await FallingEdge(d.clk)
        d.inj_now.value = 0

    async def flush(self):
        d = self.dut
        await FallingEdge(d.clk)
        d.flush.value = 1
        await FallingEdge(d.clk)
        d.flush.value = 0

    async def until(self, cond, limit=400, what="condition"):
        for _ in range(limit):
            await FallingEdge(self.dut.clk)
            if cond():
                return self.cyc
        raise AssertionError(f"timeout waiting for {what}")


def _rspar(tr):
    return [(int(f["cyc"]), f, raw) for _, f, raw in tr.rspar]


def _expect_trap(run, tr, tag, what):
    """Exactly one trap, RS cause, with this tag; returns its cyc."""
    assert len(tr.traps) == 1, f"{what}: {len(tr.traps)} traps: {[r for _, _, r in tr.traps]}"
    t = tr.traps[0][1]
    assert t["cause"] == "rspar", f"{what}: {tr.traps[0][2]}"
    assert int(t["tag"]) == tag, f"{what}: trap tag {t['tag']}, expected {tag}"
    assert [tg for _, tg, _ in run.traps] == [tag], f"{what}: ft_trap_o pulses {run.traps}"
    # zvt_ft's cause flag (host ft_cause 3 vs 2) is set on this pulse
    assert [rp for _, _, rp in run.traps] == [1], f"{what}: ft_trap_rspar_o {run.traps}"
    req = [c for c, f, _ in _rspar(tr) if f["trap_req"] == "1"]
    assert req and int(t["cyc"]) == req[0] + 1, f"{what}: request {req[:1]}, trap {t['cyc']}"
    return int(t["cyc"])


def _untouched(tr, tag, what):
    """No PE issue, compare, commit, pass or retire with this tag."""
    for _, kind, f, raw in tr.events:
        k = kind.replace("VME_FT_", "").replace("VME_RT_", "")
        if k in ("ISSUE", "COMMIT", "MISMATCH", "PASS") and int(f["tag"]) == tag:
            raise AssertionError(f"{what}: {raw}")
        if k == "HANDSHAKE" and int(f["rob_tag"]) == tag:
            raise AssertionError(f"{what} retired: {raw}")


def _log(tr, title):
    keep = [raw for _, kind, _, raw in tr.events
            if not kind.endswith("COMMIT") and not kind.endswith("RT_PUSH")]
    info(f"{title}:\n  " + "\n  ".join(keep))


# ---------------------------------------------------------------------------

@cocotb.test()
async def rspar_unit_no_false_alarm_test(dut):
    """No fault: vtzero, three vtmmu (one with sparse push), wrap: no RS event.

    Also the reference for the cycle counts: every instruction passes and
    retires once and par_err is 0 in every sampled cycle.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16), (4, 16, 16), (8, 16, 16), (0, 16, 16)])
    await run.push(1, 12, kind=1)
    await run.push(2, 0)
    await run.push(3, 4, a=5)
    await run.push(4, 8, sparse=1, a=9)
    await run.push(6, 0, a=13)
    await run.until(lambda: len(run.retires) == 5, what="5 retires")
    await ClockCycles(dut.clk, 20)
    run.stop()
    tr = run.trace()
    assert not tr.errors, "trace violations:\n  " + "\n  ".join(tr.errors[:20])
    assert [t for _, t, _ in run.retires] == [1, 2, 3, 4, 6], run.retires
    assert all(i.retired == 1 and len(i.committed) == 256 for i in tr.insns)
    assert not tr.rspar and not tr.traps
    assert all(s[1] == 0 for s in run.samples), "par_err in a fault-free run"
    wrapped = sum(1 for s in run.samples if s[6] < s[5])
    assert wrapped > 0, "the RS pointers never wrapped"
    info(f"fault-free: 5 retires in order {run.retires}, {len(run.samples)} cycles "
         f"sampled with par_err=0, {wrapped} with wptr < rptr (wrapped)")


@cocotb.test()
async def rspar_unit_misc_read_test(dut):
    """misc (vtzero) lane 0 stored corrupted: its read is blocked, trap.

    vtzero reads only lane 0 (wide=0); a flipped vs1 bit is not used by it,
    but parity cannot tell which bit is bad, so any failing group blocks the
    read. No tile write, no rtCmd entry, no retire; trap with tag 2.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    run = Run(dut)
    await run.reset()
    await run.push(2, 8, kind=1, inj_uop=1, field=F_VS1, bit=17)
    await run.until(lambda: run.traps, what="trap")
    await ClockCycles(dut.clk, 5)
    await run.flush()
    await ClockCycles(dut.clk, 20)
    run.stop()
    tr = run.trace()
    _log(tr, "misc read")
    ev = _rspar(tr)
    assert ev[0][1]["read"] == "misc" and ev[0][1]["wide"] == "0", ev[0][2]
    assert int(ev[0][1]["lanes"], 2) == 0b0001 and int(ev[0][1]["off"]) == 0
    _expect_trap(run, tr, 2, "misc")
    assert not run.mt_writes, f"tile writes {run.mt_writes}"
    assert not run.retires, run.retires
    info(f"misc read blocked: {ev[0][2]}; trap tag 2, no write, no retire")


@cocotb.test()
async def rspar_unit_decode_fields_test(dut):
    """Corrupted decode fields cannot route the entry around the check.

    Each fault, alone, would otherwise stall or misroute the instruction:
      vtmmu uop0 funct3 bit 1   OPIVV -> OPMVX: not a PE op, not a known misc
      vtmmu uop0 first_uop_valid  the array never starts
      vtmmu uop0 is_lsu           looks like a tile load/store
      vtmmu uop3 last_uop_valid   the array never starts (lane 3, wide read)
      vtzero    funct3 bit 1      OPMVX -> OPIVV: looks like a PE op (wide)
    Each run: trap with the instruction's tag, no issue, no tile write, no
    retire; then flush.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    cases = [
        ("vtmmu uop0 funct3", 0, 1, F_FUNCT3, 1, 0b0001),
        ("vtmmu uop0 first", 0, 1, F_FIRST, 0, 0b0001),
        ("vtmmu uop0 is_lsu", 0, 1, F_ISLSU, 0, 0b0001),
        ("vtmmu uop3 last", 0, 4, F_LAST, 0, 0b1000),
        ("vtzero funct3", 1, 1, F_FUNCT3, 1, 0b0001),
    ]
    for name, kind, uop, field, bit, lanes in cases:
        run = Run(dut)
        await run.reset()
        if kind == 0:
            run.spec([(4, 16, 16)])
        await run.push(7, 4, kind=kind, inj_uop=uop, field=field, bit=bit)
        await run.until(lambda: run.traps, what=f"trap ({name})")
        await ClockCycles(dut.clk, 5)
        await run.flush()
        await ClockCycles(dut.clk, 10)
        run.stop()
        tr = run.trace()
        ev = _rspar(tr)
        assert ev, f"{name}: no RS parity event"
        assert int(ev[0][1]["lanes"], 2) == lanes, f"{name}: {ev[0][2]}"
        _expect_trap(run, tr, 7, name)
        _untouched(tr, 7, name)
        assert not run.mt_writes and not run.retires, (name, run.mt_writes, run.retires)
        info(f"{name}: {ev[0][2]} -> trap tag 7")


@cocotb.test()
async def rspar_unit_adjacent_lanes_test(dut):
    """A bad entry visible next to the read does not trap or block early.

    (a) vtzero Z (tag 2, good) in lane 0, vtmmu B (tag 3) behind it with its
        uop0 stored corrupted, in view lane 1. Z reads only lane 0: par_err
        shows lane 1, but nothing is blocked and nothing traps; Z writes its
        tile and retires. Then B is at lane 0: blocked, trap with tag 3.
    (b) vtmmu A (tag 4) issues; B (tag 5) behind it has uop3 corrupted. While
        A is unchecked B's read is blocked without a trap request (off=4); A
        commits its tile once, passes and retires; then the trap, tag 5.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    # (a)
    run = Run(dut)
    await run.reset()
    run.spec([(4, 16, 16)])
    dut.hold_i.value = 1
    await run.push(2, 8, kind=1)
    await run.push(3, 4, inj_uop=1, field=F_VS2, bit=7)
    await run.wait_idle_push()
    await ClockCycles(dut.clk, 3)
    seen = run.samples[-1]
    assert seen[1] == 0b0010 and seen[2] == 0 and seen[3] == 0, (
        f"(a) with Z in lane 0: par_err={seen[1]:04b} par_blk={seen[2]} par_trap={seen[3]}")
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: run.traps, what="(a) trap")
    await ClockCycles(dut.clk, 5)
    await run.flush()
    await ClockCycles(dut.clk, 10)
    run.stop()
    tr = run.trace()
    _log(tr, "(a)")
    assert [(t, pe) for _, t, pe in run.retires] == [(2, 0)], f"(a) retires {run.retires}"
    z_writes = [c for c in run.mt_writes if c < run.traps[0][0]]
    assert z_writes, "(a) Z wrote nothing"
    trap_cyc = _expect_trap(run, tr, 3, "(a)")
    first = _rspar(tr)[0]
    assert int(first[1]["lanes"], 2) == 0b0001 and first[1]["read"] == "g0p0", first[2]
    assert first[0] > int([f for _, k, f, _ in tr.events if k == "VME_RT_HANDSHAKE"][0]["cyc"]) - 3
    _untouched(tr, 3, "(a) B")
    info(f"(a) par_err=0010 next to Z, no block; Z retired; B blocked {first[2]}; "
         f"trap cyc {trap_cyc}")
    # (b)
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16), (4, 16, 16)])
    dut.hold_i.value = 1
    await run.push(4, 0)
    await run.push(5, 4, inj_uop=4, field=F_VS1, bit=100, a=7)
    await run.wait_idle_push()
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: run.traps, what="(b) trap")
    await ClockCycles(dut.clk, 10)
    await run.flush()
    await ClockCycles(dut.clk, 10)
    run.stop()
    tr = run.trace()
    _log(tr, "(b)")
    ev = _rspar(tr)
    assert int(ev[0][1]["off"]) == 4 and ev[0][1]["trap_req"] == "0", ev[0][2]
    assert int(ev[0][1]["lanes"], 2) == 0b1000 and ev[0][1]["wide"] == "1", ev[0][2]
    a = [i for i in tr.insns if i.tag == 4]
    assert a and a[0].pass_cyc is not None and len(a[0].committed) == 256, tr.summary()
    assert a[0].retired == 1 and (4, 1) in [(t, pe) for _, t, pe in run.retires]
    blocked = [s for s in run.samples if s[2] and not s[3]]
    assert blocked, "(b) B never blocked without a trap request"
    trap_cyc = _expect_trap(run, tr, 5, "(b)")
    assert trap_cyc > a[0].pass_cyc
    _untouched(tr, 5, "(b) B")
    info(f"(b) B blocked from cyc {ev[0][0]} (off=4, no request), A passed cyc "
         f"{a[0].pass_cyc} and retired, trap cyc {trap_cyc} tag 5")


@cocotb.test()
async def rspar_unit_wrap_sparse_test(dut):
    """Parity follows the entry through push compaction and pointer wrap.

    vtzero Z (tag 1) + A (tag 2) + B (tag 3) fill entries 0..8; C (tag 4) is
    pushed sparse (uops 0,1 on slots 1,2, then 2,3 on slots 0,2) into 9, 10,
    11 and, wrapped, 0, with its uop3 (slot 2 of the second push, compacted
    to the second entry) stored corrupted. A and B pass and retire; C is
    blocked at lane 3 and traps with tag 4 only when it is the oldest.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16), (4, 16, 16), (8, 16, 16)])
    await run.push(1, 12, kind=1)
    await run.push(2, 0)
    await run.push(3, 4, a=5)
    await run.until(lambda: int(dut.rs_wptr_o.value) == 9, what="wptr 9")
    await run.push(4, 8, sparse=1, inj_uop=4, field=F_VS2, bit=33, a=9)
    await run.wait_idle_push()
    await run.until(lambda: run.traps, what="trap")
    w_after = int(dut.rs_wptr_o.value)
    await ClockCycles(dut.clk, 5)
    await run.flush()
    await ClockCycles(dut.clk, 10)
    run.stop()
    tr = run.trace()
    _log(tr, "wrap + sparse")
    assert w_after == 1, f"wptr {w_after} after C, expected 1 (C's last uop in entry 0)"
    inj = [s for s in run.samples if s[1]]
    assert inj, "no par_err"
    assert [(t, pe) for _, t, pe in run.retires] == [(1, 0), (2, 1), (3, 1)], run.retires
    ins = {i.tag: i for i in tr.insns}
    assert all(len(ins[t].committed) == 256 and ins[t].retired == 1 for t in (2, 3))
    ev = _rspar(tr)
    assert int(ev[0][1]["lanes"], 2) == 0b1000, ev[0][2]
    trap_cyc = _expect_trap(run, tr, 4, "wrap")
    assert trap_cyc > ins[3].pass_cyc
    _untouched(tr, 4, "C")
    info(f"C in entries 9,10,11,0 (sparse push); blocked {ev[0][2]}; A, B retired; "
         f"trap cyc {trap_cyc} tag 4")


@cocotb.test()
async def rspar_unit_flush_reuse_test(dut):
    """External flush while a bad young entry waits; the entries are reused.

    A (tag 3) issues, B (tag 5, uop2 corrupted) is blocked behind it. A flush
    while A is unchecked drops both: no trap ever. C (tag 9) and D (tag 10)
    then go into the same physical entries 0..7 (pointers restart at 0) and
    must pass and retire with no RS parity event: the stale parity of the old
    entries is rewritten on push.
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16), (4, 16, 16), (0, 16, 16), (4, 16, 16)])
    dut.hold_i.value = 1
    await run.push(3, 0)
    await run.push(5, 4, inj_uop=3, field=F_VS2, bit=64, a=7)
    await run.wait_idle_push()
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: run.samples[-1][2] == 1 and run.samples[-1][4] == 4,
                    what="B blocked behind A")
    assert run.samples[-1][3] == 0
    await run.flush()
    t_flush = run.cyc
    await ClockCycles(dut.clk, 30)
    assert not run.traps, f"trap after the flush: {run.traps}"
    assert not run.retires, f"retires {run.retires}"
    n_ev = len(run.trace().rspar)
    await run.push(9, 0, a=21)
    await run.push(10, 4, a=23)
    await run.until(lambda: len(run.retires) == 2, what="C and D retire")
    await ClockCycles(dut.clk, 10)
    run.stop()
    tr = run.trace()
    _log(tr, "flush + reuse")
    assert [(t, pe) for _, t, pe in run.retires] == [(9, 1), (10, 1)], run.retires
    assert len(tr.rspar) == n_ev, "RS parity event after the flush"
    assert not tr.traps
    after = [s for s in run.samples if s[0] > t_flush + 1]
    assert all(s[1] == 0 for s in after), "par_err after the flush"
    reuse = [i for i in tr.insns if i.tag in (9, 10)]
    assert len(reuse) == 2 and all(len(i.committed) == 256 for i in reuse)
    info(f"flush at cyc {t_flush} with B blocked: no trap; C, D reused entries 0..7, "
         f"passed and retired, no parity event")


@cocotb.test()
async def rspar_unit_tag_test(dut):
    """Faults in the rob_tag field, in the rob_tag copy and in a parity bit.

    (a) payload rob_tag bit 0 of A's uop0 (tag 6 -> 7): trap with 6, the copy.
    (b) only the copy flipped (lane 0, while held): the payload is intact,
        nothing fails, A passes and retires as tag 6 (the copy is not used).
    (c) a stored parity bit of A's uop2 flipped: the payload is intact but
        the entry fails; it is blocked and traps with tag 6 (a false alarm,
        never a wrong result).
    """
    if not _needs():
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    # (a)
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16)])
    await run.push(6, 0, inj_uop=1, field=F_TAG, bit=0)
    await run.until(lambda: run.traps, what="(a) trap")
    await ClockCycles(dut.clk, 5)
    await run.flush()
    run.stop()
    tr = run.trace()
    ev = _rspar(tr)
    assert int(ev[0][1]["lane0_tag"]) == 7 and int(ev[0][1]["tag_copy"]) == 6, ev[0][2]
    _expect_trap(run, tr, 6, "(a)")
    _untouched(tr, 6, "(a)")
    _untouched(tr, 7, "(a) payload tag")
    info(f"(a) {ev[0][2]} -> trap tag 6")
    # (b)
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16)])
    dut.hold_i.value = 1
    await run.push(6, 0)
    await run.wait_idle_push()
    await run.flip(0, tgt=T_TAGCOPY, bit=2)
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: run.retires, what="(b) retire")
    await ClockCycles(dut.clk, 5)
    run.stop()
    tr = run.trace()
    assert not tr.rspar and not tr.traps and not run.traps
    assert [(t, pe) for _, t, pe in run.retires] == [(6, 1)], run.retires
    assert not tr.errors and len(tr.insns[0].committed) == 256
    info("(b) copy flipped only: no parity event, A retired as tag 6")
    # (c)
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16)])
    dut.hold_i.value = 1
    await run.push(6, 0)
    await run.wait_idle_push()
    await run.flip(2, tgt=T_PARITY, bit=5)
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: run.traps, what="(c) trap")
    await ClockCycles(dut.clk, 5)
    await run.flush()
    run.stop()
    tr = run.trace()
    ev = _rspar(tr)
    assert int(ev[0][1]["lanes"], 2) == 0b0100, ev[0][2]
    _expect_trap(run, tr, 6, "(c)")
    _untouched(tr, 6, "(c)")
    info(f"(c) parity bit flipped: {ev[0][2]} -> trap tag 6")


@cocotb.test()
async def rspar_unit_replay_read_test(dut):
    """A replay reads an entry that went bad after the first attempt.

    Plusargs: +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_BLK=3
    +VME_FT_INJ_GRP=3: A (tag 3) fails its last compare (attempt 0) with B
    (tag 5) in flight. During the drain A's stored uop1 (head-relative entry
    1) gets a vs1 flip. After the rollback the view is back at A (off=0); the
    replay's g0p0 (attempt 1) is blocked and traps with tag 3. A issues only
    attempt 0, commits nothing in attempt 1, and neither retires.
    """
    if not _needs(VME_FT_INJ_SITE="p1", VME_FT_INJ_INSN=1, VME_FT_INJ_GRP=3):
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    run = Run(dut)
    await run.reset()
    run.spec([(0, 16, 16), (4, 16, 16)])
    dut.hold_i.value = 1
    await run.push(3, 0)
    await run.push(5, 4, a=7)
    await run.wait_idle_push()
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0
    await run.until(lambda: int(dut.ft_state_o.value) == DRAIN, what="DRAIN")
    await run.flip(1, tgt=T_PAYLOAD, field=F_VS1, bit=3, head=1)
    await run.until(lambda: run.traps, what="trap")
    await ClockCycles(dut.clk, 5)
    await run.flush()
    await ClockCycles(dut.clk, 10)
    run.stop()
    tr = run.trace()
    _log(tr, "replay read")
    assert len(tr.drains) == 1 and len(tr.rollbacks) == 1, (tr.drains, tr.rollbacks)
    ev = _rspar(tr)
    assert ev[0][0] > int(tr.rollbacks[0][1]["cyc"]), "blocked before the rollback"
    assert ev[0][1]["read"] == "g0p0" and ev[0][1]["att"] == "1", ev[0][2]
    assert int(ev[0][1]["off"]) == 0 and int(ev[0][1]["lanes"], 2) == 0b0010
    _expect_trap(run, tr, 3, "replay")
    a = [i for i in tr.insns + tr.flushed_insns if i.tag == 3][0]
    assert [att for _, _, att in a.issues] == [0], f"A issues {a.issues}"
    assert all(v[1] == 0 for v in a.committed.values()), "commit from the replay"
    assert not run.retires, run.retires
    info(f"replay of A blocked: {ev[0][2]}; trap tag 3; A attempt-0 commits "
         f"{len(a.committed)}, none from attempt 1, no retire")
