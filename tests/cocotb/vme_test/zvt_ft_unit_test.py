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
"""VME FT module-level tests on the real RS + zvt (zvt_ft_unit_wrapper).

These cover what a full-core program cannot drive: an external trap flush
in the middle of a rollback drain, and retire backpressure held across a
younger instruction's rollback. Every run's [VME_FT_*] trace is checked with
check_commit_uniqueness.Trace as in the full-core bench.
"""

import importlib.util
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from bazel_tools.tools.python.runfiles import runfiles

TRACE = "zvt_ft_unit_trace.log"  # must match +VME_FT_TRACE in BUILD
DRAIN = 1


def _checker():
    path = runfiles.Create().Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/check_commit_uniqueness.py")
    spec = importlib.util.spec_from_file_location("vme_ft_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHK = _checker()


def info(msg):
    print("[zvt_ft_unit] " + msg, flush=True)


async def _reset(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.flush.value = 0
    dut.vmeRtRdy_i.value = 1
    dut.hold_i.value = 0
    dut.cmd_go.value = 0
    for name in ("cmd_tag", "cmd_tile", "cmd_tm", "cmd_tn", "cmd_a", "cmd_b"):
        getattr(dut, name).value = 0
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)


def _spec(lines):
    with open(TRACE, "a") as fh:
        for k, (tile, tm, tn) in enumerate(lines):
            fh.write(f"[VME_FT_SPEC] seq={k} tile={tile} tm={tm} tn={tn}\n")


async def _push(dut, tag, tile, tm=16, tn=16, a=1, b=3):
    await FallingEdge(dut.clk)
    while not int(dut.cmd_rdy.value):
        await FallingEdge(dut.clk)
    dut.cmd_tag.value, dut.cmd_tile.value = tag, tile
    dut.cmd_tm.value, dut.cmd_tn.value = tm, tn
    dut.cmd_a.value, dut.cmd_b.value = a, b
    dut.cmd_go.value = 1
    await FallingEdge(dut.clk)
    dut.cmd_go.value = 0


class Mon:
    """Per-cycle record of the sampled outputs (all 1-cycle delayed)."""

    def __init__(self, dut):
        self.dut, self.cyc, self.retires, self.mt_writes = dut, 0, [], []
        self.states = []
        self.errs = []   # uncorrectable-error reports (cycle, rspar)
        cocotb.start_soon(self._run())

    async def _run(self):
        d = self.dut
        while True:
            await RisingEdge(d.clk)
            self.cyc += 1
            st = int(d.ft_state_o.value)
            self.states.append(st)
            if int(d.rt_vld_o.value):
                self.retires.append((self.cyc, int(d.rt_tag_o.value), int(d.rt_is_pe_o.value)))
            if int(d.mt_wr_o.value):
                self.mt_writes.append(self.cyc)
            if int(d.ft_err_o.value):
                self.errs.append((self.cyc, int(d.ft_err_rspar_o.value)))


def _needs(**want):
    """True if this run's plusargs are the ones the test is written for."""
    for k, v in want.items():
        if str(cocotb.plusargs.get(k)) != str(v):
            print(f"[zvt_ft_unit] skipped: needs +{k}={v}", flush=True)
            return False
    return True


async def _push_two(dut, b_tile=4):
    """A (tag 3, mt0) and B (tag 5): both in the RS before A issues."""
    dut.hold_i.value = 1
    await _push(dut, tag=3, tile=0)
    await _push(dut, tag=5, tile=b_tile, a=7)
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.hold_i.value = 0


def _trace():
    with open(TRACE) as fh:
        return CHK.Trace(fh.readlines())


@cocotb.test()
async def zvt_ft_unit_flush_in_drain_test(dut):
    """trap flush while draining after a mismatch, with a younger in flight.

    Plusargs: +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_BLK=3
    +VME_FT_INJ_GRP=3: A's last compare, attempt 0 only, so B is in flight.
    After the flush: FT idle, RS / retire queue / mtInfo empty, no tile write,
    no retire of A or B. A new instruction C then runs and retires once.
    """
    if not _needs(VME_FT_INJ_SITE="p1", VME_FT_INJ_INSN=1, VME_FT_INJ_GRP=3):
        return
    await _reset(dut)
    mon = Mon(dut)
    _spec([(0, 16, 16), (4, 16, 16), (8, 16, 16)])
    await _push_two(dut)
    for _ in range(200):
        await RisingEdge(dut.clk)
        if int(dut.ft_state_o.value) == DRAIN:
            break
    assert int(dut.ft_state_o.value) == DRAIN, "never entered DRAIN"
    await ClockCycles(dut.clk, 3)
    assert int(dut.ft_state_o.value) == DRAIN, "drain ended before the flush"
    assert int(dut.rs_count_o.value) == 8, f"RS holds {int(dut.rs_count_o.value)} entries"
    assert int(dut.rtq_count_o.value) == 2, "B was not in flight (no rtCmd entry)"
    await FallingEdge(dut.clk)
    dut.flush.value = 1
    await FallingEdge(dut.clk)
    dut.flush.value = 0
    t_flush = mon.cyc
    await ClockCycles(dut.clk, 60)
    late_writes = [c for c in mon.mt_writes if c > t_flush + 1]
    assert not late_writes, f"tile writes after the flush at cycles {late_writes[:5]}"
    assert not mon.retires, f"retires after/without check: {mon.retires}"
    # the flush cancelled the work before its retries ran out: nothing to report
    assert not mon.errs, f"uncorrectable-error report for cancelled work: {mon.errs}"
    for sig in ("ft_state_o", "rs_count_o", "rs_off_o", "rtq_count_o", "mtinfo_count_o"):
        assert int(getattr(dut, sig).value) == 0, f"{sig}={int(getattr(dut, sig).value)} after flush"
    assert not int(dut.zvt_busy_o.value), "zvt still busy after flush"
    info(f"flush at cycle {t_flush} during DRAIN: state, RS, rtCmd, mtInfo all empty, "
         f"no tile write or retire in the next 60 cycles")
    await _push(dut, tag=9, tile=8, a=11)
    for _ in range(200):
        await RisingEdge(dut.clk)
        if mon.retires:
            break
    await ClockCycles(dut.clk, 30)
    assert [(t, pe) for _, t, pe in mon.retires] == [(9, 1)], f"retires {mon.retires}"
    tr = _trace()
    assert not tr.errors, "trace violations:\n  " + "\n  ".join(tr.errors[:20])
    assert len(tr.flushes) == 1 and len(tr.flushed_insns) == 2
    assert len(tr.insns) == 1 and tr.insns[0].tag == 9 and tr.insns[0].retired == 1
    assert len(tr.insns[0].committed) == 256 and tr.insns[0].att == 0
    info("after flush: C (tag 9) committed its 256 elements once and retired once")
    info(tr.summary())


@cocotb.test()
async def zvt_ft_unit_backpressure_test(dut):
    """Old record kept under retire backpressure while the younger rolls back.

    Plusargs: +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=2 (B's first attempt).
    vmeRtRdy is low throughout: A passes, B fails, is redone and passes. Each
    has exactly one rtCmd and one mtInfo entry; nothing retires. On release
    A retires, then B (the last one, with nothing behind it), once each.
    """
    if not _needs(VME_FT_INJ_SITE="p1", VME_FT_INJ_INSN=2):
        return
    await _reset(dut)
    dut.vmeRtRdy_i.value = 0
    mon = Mon(dut)
    _spec([(0, 16, 16), (4, 16, 16)])
    await _push_two(dut)
    await ClockCycles(dut.clk, 150)
    tr = _trace()
    assert len(tr.rollbacks) == 1 and int(tr.rollbacks[0][1]["head_tag"]) == 5, tr.rollbacks
    assert all(i.pass_cyc is not None for i in tr.insns), "not both passed"
    assert not mon.retires, f"retired under backpressure: {mon.retires}"
    rtq = int(dut.rtq_count_o.value)
    mc = int(dut.snap_mti_cnt_o.value)
    mti = [(mc >> (4 * i)) & 0xF for i in range(4)]
    assert rtq == 2 and mti == [2, 2, 2, 2], (
        f"rtCmd {rtq}, mtInfo {mti}: expected one entry per instruction in each")
    info(f"backpressure: A passed, B rolled back and passed; real occupancy rtCmd={rtq} "
         f"mtInfo[0..3]={mti}, 0 retires")
    await FallingEdge(dut.clk)
    dut.vmeRtRdy_i.value = 1
    await ClockCycles(dut.clk, 40)
    assert [(t, pe) for _, t, pe in mon.retires] == [(3, 1), (5, 1)], f"retires {mon.retires}"
    assert int(dut.rtq_count_o.value) == 0 and int(dut.mtinfo_count_o.value) == 0
    tr = _trace()
    assert not tr.errors, "trace violations:\n  " + "\n  ".join(tr.errors[:20])
    assert [i.retired for i in tr.insns] == [1, 1]
    info(f"released: retires {mon.retires}")
    info(tr.summary())


# ---------------------------------------------------------------------------
# external flush while a passed instruction's retire record is in flight
# ---------------------------------------------------------------------------

class Snap:
    """Per-cycle retire-side snapshot (snap_*_o), keyed by zvt_ft's cyc."""

    def __init__(self, dut):
        self.dut, self.rows = dut, []
        self._task = cocotb.start_soon(self._run())

    async def _run(self):
        d = self.dut
        while True:
            await FallingEdge(d.clk)
            if not int(d.rst_n.value):
                continue
            mc = int(d.snap_mti_cnt_o.value)
            self.rows.append(dict(
                cyc=int(d.snap_cyc_o.value),
                flush=int(d.snap_flush_o.value),
                pass_=int(d.snap_pass_o.value),
                pass_raw=int(d.snap_pass_raw_o.value),
                blkrt=int(d.snap_blkrt_o.value),
                mti_push=int(d.snap_mti_push_o.value),
                mti_cnt=[(mc >> (4 * i)) & 0xF for i in range(4)],
                rtq_push=int(d.snap_rtq_push_o.value),
                rtq_cnt=int(d.snap_rtq_cnt_o.value),
                hs=int(d.snap_hs_o.value),
                hs_tag=int(d.snap_hs_tag_o.value)))

    def stop(self):
        self._task.cancel()

    def by_cyc(self):
        return {r["cyc"]: r for r in self.rows}


def _fmt(r):
    return (f"cyc={r['cyc']:4d} flush={r['flush']} pass_now={r['pass_raw']} ft_pass={r['pass_']} "
            f"blkRtVld={r['blkrt']:04b} mtInfo_push={r['mti_push']:04b} "
            f"mtInfo_cnt={','.join(str(c) for c in r['mti_cnt'])} "
            f"rtCmd_push={r['rtq_push']} rtCmd_cnt={r['rtq_cnt']} "
            f"rt_hs={r['hs']}" + (f" rt_tag={r['hs_tag']}" if r["hs"] else ""))


async def _reset_only(dut):
    dut.rst_n.value = 0
    dut.flush.value = 0
    dut.vmeRtRdy_i.value = 1
    dut.hold_i.value = 0
    dut.cmd_go.value = 0
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)


async def _flush_after_pass(dut, k, rdy):
    """A (tag 3) and B (tag 5) in flight; one-cycle flush k cycles after A's
    ft_pass (k=0: the pass cycle itself). Then C (tag 9) alone.

    Returns (flush_cyc, pass cyc of A, snapshot rows, trace slice)."""
    await _reset_only(dut)
    dut.vmeRtRdy_i.value = rdy
    start = os.path.getsize(TRACE) if os.path.exists(TRACE) else 0
    with open(TRACE, "a") as fh:
        fh.write(f"[VME_FT_RUN] case=flush_after_pass k={k} rdy={rdy}\n")
    _spec([(0, 16, 16), (4, 16, 16), (8, 16, 16)])
    snap = Snap(dut)
    await _push_two(dut)
    # find A's pass on a falling edge (combinational, stable mid-cycle)
    for _ in range(300):
        await FallingEdge(dut.clk)
        if int(dut.pass_now_o.value):
            break
    assert int(dut.pass_now_o.value), "A never passed"
    for _ in range(k):
        await FallingEdge(dut.clk)
    dut.flush.value = 1
    await FallingEdge(dut.clk)
    dut.flush.value = 0
    await ClockCycles(dut.clk, 20)
    dut.vmeRtRdy_i.value = 1
    await _push(dut, tag=9, tile=8, a=11)
    await ClockCycles(dut.clk, 120)
    await FallingEdge(dut.clk)
    snap.stop()
    with open(TRACE) as fh:
        fh.seek(start)
        lines = fh.readlines()
    return snap.rows, lines


@cocotb.test()
async def zvt_ft_unit_flush_retire_sweep_test(dut):
    """External flush on A's pass cycle and on each cycle after it.

    A (tag 3) passes; its retire record goes blkRtVld[0] -> [1]/[2] -> [3]
    into the four mtInfo FIFOs over the next three cycles, and retires on the
    fourth unless vmeRtRdy is low. A one-cycle trap flush lands k cycles after
    the pass (k=0: same cycle), with and without retire backpressure. After
    the flush: no push into any mtInfo FIFO or rtCmd, all occupancies 0, no
    retire of A or B. Then C (tag 9): zero retires before its own ft_pass,
    exactly one after, with tag 9, and its 256 elements committed once.
    Runs in the same simulation as zvt_ft_unit_backpressure_test (internal
    rollback must keep the old record), same plusargs.
    """
    if not _needs(VME_FT_INJ_SITE="p1", VME_FT_INJ_INSN=2):
        return
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for name in ("cmd_tag", "cmd_tile", "cmd_tm", "cmd_tn", "cmd_a", "cmd_b"):
        getattr(dut, name).value = 0
    fails = []
    for rdy, ks in ((1, (0, 1, 2, 3, 4)), (0, (0, 1, 2, 3, 4, 6))):
        for k in ks:
            rows, lines = await _flush_after_pass(dut, k, rdy)
            name = f"k={k} vmeRtRdy={rdy}"
            byc = {r["cyc"]: r for r in rows}
            fl = [r["cyc"] for r in rows if r["flush"]]
            assert len(fl) == 1, f"{name}: flush cycles {fl}"
            F = fl[0]
            # A's pass, located on zvt_ft's own pass_now (ft_pass is masked on
            # the flush cycle, so for k=0 it never shows)
            pa = [r["cyc"] for r in rows if r["pass_raw"] and r["cyc"] <= F]
            T = pa[-1] if pa else None
            # raw rows around the flush, for the record
            info(f"--- {name}: A pass cyc={T}, flush cyc={F}")
            for c in range((T or F) - 1, F + 6):
                if c in byc:
                    info("  " + _fmt(byc[c]))
            errs = []
            if T is None or F - T != k:
                errs.append(f"flush at cyc {F}, A's pass at {T}: offset != {k}")
            pre = [r for r in rows if r["cyc"] < F and r["hs"]]
            want_pre = 1 if (rdy and k > 4) else 0
            if len(pre) != want_pre:
                errs.append(f"{len(pre)} retires before the flush, expected {want_pre}")
            # after the flush and before C exists: nothing pushed, all empty
            post = [r for r in rows if r["cyc"] > F]
            cp = [r["cyc"] for r in post if r["pass_"]]
            if len(cp) != 1:
                errs.append(f"{len(cp)} passes after the flush (C only expected)")
                fails.append((name, errs))
                continue
            Tc = cp[0]
            c_iss = [r["cyc"] for r in post if r["rtq_push"]]
            quiet = [r for r in post if r["cyc"] < (c_iss[0] if c_iss else Tc)]
            for r in quiet:
                if r["mti_push"] or r["rtq_push"] or r["hs"] or any(r["mti_cnt"]) or r["rtq_cnt"]:
                    errs.append("stale record after the flush: " + _fmt(r))
                    break
            before = [r for r in post if r["hs"] and r["cyc"] <= Tc]
            after = [r for r in post if r["hs"] and r["cyc"] > Tc]
            if before:
                errs.append(f"{len(before)} retire(s) before C's pass at {Tc}: "
                            + "; ".join(_fmt(r) for r in before))
            if [r["hs_tag"] for r in after] != [9]:
                errs.append(f"retires after C's pass: tags {[r['hs_tag'] for r in after]}")
            last = rows[-1]
            if any(last["mti_cnt"]) or last["rtq_cnt"]:
                errs.append("queues not empty at the end: " + _fmt(last))
            tr = CHK.Trace(lines)
            if tr.errors:
                errs.append("trace: " + "; ".join(tr.errors[:5]))
            if not (len(tr.insns) == 1 and tr.insns[0].tag == 9 and tr.insns[0].retired == 1
                    and len(tr.insns[0].committed) == 256):
                errs.append("trace: C " + tr.summary().replace("\n", " | "))
            if len(tr.flushed_insns) != (2 if want_pre == 0 else 1):
                errs.append(f"trace: {len(tr.flushed_insns)} instructions flushed")
            info(f"    C: rtCmd push cyc={c_iss[0] if c_iss else None} pass cyc={Tc} "
                 f"retire cyc={[r['cyc'] for r in after]} tags={[r['hs_tag'] for r in after]}")
            if errs:
                fails.append((name, errs))
            else:
                info(f"    {name}: OK (no record after the flush, C retired once after its pass)")
    assert not fails, "flush-after-pass sweep failed:\n" + "\n".join(
        f"  {n}: " + " | ".join(e) for n, e in fails)
