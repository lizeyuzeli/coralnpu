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
"""Gate-level checks of the frozen 06 netlists (06 M2/M3).

Runs on the zero-delay VCS models in tests/cocotb/fi/BUILD with the usual
coralflow fixture and host AXI interface. Programs are loaded over AXI
(COCOTB_USE_FRONTDOOR=1): the DPI backdoor only reaches the RTL SRAMs, not
the SRAM macros of a netlist.

  gls_host_rw_test            host reads/writes of every SRAM macro
  gls_vme_matmul_int8_test    the official vme_matmul_int8_test, unchanged,
                              plus one status-word read (+0x8) after every
                              case's halt: halted=1, fault=0, ft_cause=00
  gls_rspar_rob_tag_flip_test 06 M3 (production FT netlist): one stored
                              rob_tag bit of a VME RS entry is flipped after
                              the entry is written and before it can issue

The host status word is read over AXI as software would; netlist signals
are only read to explain what happened.
"""

import importlib.util
import os

os.environ["COCOTB_USE_FRONTDOOR"] = "1"

import cocotb
from cocotb.handle import Immediate
from cocotb.simtime import get_sim_time
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

CSR_STATUS = 0x8  # host status word: [0] halted, [1] fault, [3:2] ft_cause
FT_CAUSE = {0: "none", 1: "rvv_retry", 2: "vme_retry", 3: "vme_rspar"}


def info(fmt, *args):
    print("[vme_gls] " + (fmt % args if args else fmt), flush=True)


def _load(fname, modname):
    """Import a bench from tests/cocotb/vme_test without registering its tests."""
    path = runfiles.Create().Rlocation("coralnpu_hw/tests/cocotb/vme_test/" + fname)
    assert path and os.path.exists(path), f"{fname} not in runfiles"
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _original(test):
    """The coroutine behind a @coralflow_test (cocotb Test -> wrapper -> func)."""
    return test.func.__wrapped__


async def _status(fixture):
    raw = await fixture.core_mini_axi.read_csr(CSR_STATUS)
    v = int(np.asarray(raw, dtype=np.uint8).view(np.uint32)[0])
    return dict(raw=v, halted=v & 1, fault=(v >> 1) & 1, ft_cause=(v >> 2) & 3)


def _fmt(st):
    return (f"0x{st['raw']:08x} halted={st['halted']} fault={st['fault']} "
            f"ft_cause={st['ft_cause']:02b}({FT_CAUSE[st['ft_cause']]})")


# ---------------------------------------------------------------------------
# Host read/write
# ---------------------------------------------------------------------------
ITCM = (0x00000, 8 * 1024)    # 1 x TS1N12FFCLLULVTA512X128M2SWBSHO
DTCM = (0x10000, 32 * 1024)   # 2 banks x 2 x TS1N12FFCLLULVTA512X128M2SWBSHO


@coralflow_test
async def gls_host_rw_test(fixture):
    """Every row of all five SRAM macros written and read back over AXI.

    The first three checks are those of the upstream
    core_mini_axi_basic_write_read_memory; then ITCM (8 KB) and DTCM (32 KB)
    are filled with random bytes and read back in full, and 3-byte strobed
    writes at odd offsets check that neighbouring bytes are kept.
    """
    core = fixture.core_mini_axi
    st = await _status(fixture)
    info("status after reset: %s", _fmt(st))
    assert st["fault"] == 0 and st["ft_cause"] == 0, st

    # upstream basic checks
    await core.write_word(0x100, 0x42)
    await core.write_word(0x104, 0x43)
    rdata = (await core.read(0x100, 16)).view(np.uint32)
    assert (rdata[0:2] == np.array([0x42, 0x43])).all(), rdata
    await core.write(0x0, np.arange(48, dtype=np.uint8))
    rdata = await core.read(0x8, 16)
    assert (np.arange(8, 24, dtype=np.uint8) == rdata).all(), rdata
    wdata = np.arange(20, dtype=np.uint8)
    await core.write(0x204, wdata)
    rdata = await core.read(0x200, 32)
    assert (wdata == rdata[4:24]).all(), rdata
    info("upstream basic word/burst/unaligned checks: pass")

    rng = np.random.default_rng(606)
    for name, (base, size) in (("ITCM", ITCM), ("DTCM", DTCM)):
        data = rng.integers(0, 256, size, dtype=np.uint8)
        await core.write(base, data)
        back = np.asarray(await core.read(base, size), dtype=np.uint8)
        bad = np.flatnonzero(back != data)
        info("%s full fill 0x%05x..0x%05x (%d bytes): %d mismatching bytes",
             name, base, base + size - 1, size, len(bad))
        assert len(bad) == 0, f"{name}: first bad offsets {bad[:8]}"

    strobe_lines = [ITCM[0], ITCM[0] + ITCM[1] - 16]
    strobe_lines += [DTCM[0] + k * 0x2000 for k in range(4)]
    strobe_lines += [DTCM[0] + k * 0x2000 + 0x1FF0 for k in range(4)]
    pat = np.array([0xA5, 0x5A, 0x3C], dtype=np.uint8)
    for line in strobe_lines:
        before = np.asarray(await core.read(line, 16), dtype=np.uint8)
        await core.write(line + 5, pat)
        after = np.asarray(await core.read(line, 16), dtype=np.uint8)
        exp = before.copy()
        exp[5:8] = pat
        assert (after == exp).all(), f"0x{line:05x}: {before} -> {after}"
    info("strobed 3-byte writes at +5 of %d lines (first/last line of each 8 KB): pass",
         len(strobe_lines))

    st = await _status(fixture)
    info("status at end: %s", _fmt(st))
    assert st["fault"] == 0 and st["ft_cause"] == 0, st


# ---------------------------------------------------------------------------
# Official VME INT8 matmul, status word after every case
# ---------------------------------------------------------------------------
class _StatusAfterHalt:
    """Fixture proxy: after each run_to_halt, read the status word over AXI.

    The test itself is vme_test_bench.vme_matmul_int8_test, run unchanged:
    it writes the operands, runs to halt, reads mm_out back over AXI and
    compares it with its numpy reference. The proxy only adds the status
    read (before the next case's core reset clears ft_cause) and counts the
    output read-backs.
    """

    def __init__(self, fixture):
        self._f = fixture
        self.halts = []
        self.out_reads = 0

    def __getattr__(self, name):
        return getattr(self._f, name)

    async def run_to_halt(self, *args, **kwargs):
        cyc = await self._f.run_to_halt(*args, **kwargs)
        st = await _status(self._f)
        self.halts.append((cyc, st))
        info("case %d halted after %d cycles; status %s", len(self.halts), cyc, _fmt(st))
        assert st["halted"] == 1 and st["fault"] == 0 and st["ft_cause"] == 0, st
        return cyc

    async def read(self, symbol, *args, **kwargs):
        data = await self._f.read(symbol, *args, **kwargs)
        if symbol == "mm_out":
            self.out_reads += 1
            words = np.asarray(data, dtype=np.uint8).view(np.uint32)
            info("case %d mm_out read back: %d words, sum=0x%08x", len(self.halts),
                 len(words), int(words.astype(np.uint64).sum()) & 0xFFFFFFFF)
        return data


@coralflow_test
async def gls_vme_matmul_int8_test(fixture):
    vtb = _load("vme_test_bench.py", "vme_test_bench_gls")
    proxy = _StatusAfterHalt(fixture)
    await _original(vtb.vme_matmul_int8_test)(proxy)
    assert len(proxy.halts) == 6 and proxy.out_reads == 6, (len(proxy.halts), proxy.out_reads)
    info("vme_matmul_int8_test: %d cases, every mm_out equal to the numpy reference, "
         "ft_cause=00 after every halt", len(proxy.halts))


# ---------------------------------------------------------------------------
# 06 M3: rob_tag bit of a VME RS entry, production FT netlist
# ---------------------------------------------------------------------------
# zvt_ft_rs payload ZVT_RS_t (372 bits, TB_SUPPORT): uop_pc[371:340],
# rob_tag[339:336], ...; even parity per 32 bits, group 10 covers rob_tag.
RS_W = 372
TAG_LSB = 336
TAG_W = 4
RS_DEPTH = 12
RS_N = 4      # issue view lanes (ZVT_LMUL)
RS_M = 3      # push slots
FLIP_BIT = 0  # rob_tag bit flipped (as in the RTL case vme_ft_inj_rs_tag_par)


def _s(h):
    return str(h.value)


def _bit(s, i):
    """Bit i of a MSB-first binary string."""
    return s[len(s) - 1 - i]


def _field(s, lsb, width):
    v = 0
    for i in range(width):
        c = _bit(s, lsb + i)
        if c not in "01":
            return None
        v |= int(c) << i
    return v


def _reg(scope, name, width):
    v = 0
    for i in range(width):
        c = _s(getattr(scope, f"{name}_reg_{i}_").Q)
        assert c in "01", f"{name}_reg_{i}_ = {c}"
        v |= int(c) << i
    return v


class RsMonitor:
    """Samples the RS, zvt_ft and ft_cause ports once per cycle.

    Sampled after each falling edge (ReadOnly), so a sample shows the state
    after the preceding rising edge and the controls the next rising edge
    acts on. Entries are tracked by push ordinal (program order into the RS).
    With inject_ordinal set, the flip happens at the falling edge right
    after the rising edge that writes that entry, before the sample.
    """

    def __init__(self, dut, inject_ordinal=None):
        be = dut.core.rvvCore.rvvCoreWrapper.core.backend
        self.dut = dut
        self.rs = be.u_zvt_rs
        self.ft = be.vme.u_zvt_ft
        self.cause = dut.core.rvvCore.rvvCoreWrapper.core.u_ft_cause
        self.inject_ordinal = inject_ordinal
        self.cyc = 0
        self.pushes = []      # dict(ord, entry, tag, cyc)
        self.owner = {}       # entry -> ordinal
        self.issues = []      # dict(kind, ord, entry, tag, cyc)
        self.events = []      # printable per-cycle activity
        self.g0 = []          # (cyc, tag, tile) zvt_ft accepted an instruction's g0p0
        self.passes = []      # (cyc, tile) ft_pass
        self.rels = []        # (cyc, ords)
        self.par = []         # (cyc, issue_vld, issue_go, par_trap, off, lane0_ord): held or trap
        self.seen = {}        # ord -> [(cyc, lane, rob_tag[FLIP_BIT] in view, vld, go, off)]
        self.err = []         # (cyc, ft_err, rspar, vme_err_i, vme_rspar_i, cause)
        self.inj = None
        self.track = []       # (cyc, Q_buf, Q, D, CDN, view_lane, view_tag_bit, issue_vld, issue_go)
        self._stop = False
        self._target = None   # (entry, tag, cyc)

    def stop(self):
        self._stop = True

    def _view_lane(self, entry, rptr, off, count):
        for lane in range(RS_N):
            if off + lane < count and (rptr + off + lane) % RS_DEPTH == entry:
                return lane
        return None

    async def run(self):
        while not self._stop:
            await FallingEdge(self.dut.io_aclk)
            if self._target is not None and self.inj is None:
                self._inject()
            await ReadOnly()
            self._sample()
            self.cyc += 1

    def _cell(self, entry):
        return getattr(self.rs, f"mem_reg_{entry}__rob_tag__{FLIP_BIT}_")

    def _inject(self):
        entry, tag, pcyc = self._target
        cell = self._cell(entry)
        v = (tag >> FLIP_BIT) & 1
        pre = dict(q_buf=_s(cell.Q_buf), q=_s(cell.Q), d=_s(cell.D), cdn=_s(cell.CDN))
        assert pre["q_buf"] == pre["q"] == str(v), (
            f"entry {entry} rob_tag[{FLIP_BIT}] holds {pre}, written as {v}")
        assert not any(i["ord"] == self.inject_ordinal for i in self.issues)
        # the stored state of the flip-flop: the output of its UDP (tsmc_dff),
        # Q is buf(Q_buf). Written once, nothing is forced or released.
        cell.Q_buf.value = Immediate(1 - v)
        self.inj = dict(cyc=self.cyc, ns=get_sim_time("ns"), entry=entry, tag=tag, bit=FLIP_BIT,
                        old=v, new=1 - v, pre=pre, push_cyc=pcyc,
                        cell=f"core/rvvCore/rvvCoreWrapper/core/backend/u_zvt_rs/"
                             f"mem_reg_{entry}__rob_tag__{FLIP_BIT}_")
        info("INJECT %.3f ns (sample cycle %d): %s (DFCNQD1BWP6T16P96CPD) Q_buf %d -> %d; "
             "entry %d of push ordinal %d (rob_tag %d -> %d), written at the rising edge "
             "after sample %d; before: %s", self.inj["ns"], self.cyc, self.inj["cell"], v,
             1 - v, entry, self.inject_ordinal, tag, tag ^ (1 << FLIP_BIT), pcyc, pre)

    def _sample(self):
        rs, c = self.rs, self.cyc
        if _s(rs.rst_n) != "1":
            self.pushes.clear()
            self.owner.clear()
            return
        rptr = _reg(rs, "rptr", 4)
        wptr = _reg(rs, "wptr", 4)
        count = _reg(rs, "entry_count", 4)
        off = (int(_s(rs.off_reg_2_.Q)) << 2) | (int(_s(rs.off_reg_3_.Q)) << 3)
        push = _s(rs.push)
        iss, rel, mpop = _s(rs.iss), _s(rs.rel), _s(rs.misc_pop)
        rollback, clear = _s(rs.rollback), _s(rs.clear)
        # par_err/par_blk have no load outside zvt_ft_rs, so DC left them
        # undriven; the parity result leaves the RS only as issue_go
        # (issue_vld with par_blk applied) and par_trap.
        trap = _s(rs.par_trap)
        go, vld = _s(rs.issue_go), _s(rs.issue_vld)
        data = _s(rs.issue_data)
        lane0_ord = self.owner.get((rptr + off) % RS_DEPTH)
        act = []
        if "1" in push:
            din = _s(rs.datain)
            n = 0
            for k in range(RS_M):
                if _bit(push, k) == "1":
                    entry = (wptr + n) % RS_DEPTH
                    tag = _field(din, k * RS_W + TAG_LSB, TAG_W)
                    o = len(self.pushes)
                    self.pushes.append(dict(ord=o, entry=entry, tag=tag, cyc=c))
                    self.owner[entry] = o
                    act.append(f"push ord={o} entry={entry} tag={tag}")
                    if o == self.inject_ordinal:
                        self._target = (entry, tag, c)
                    n += 1
        if iss == "1":
            e = (rptr + off) % RS_DEPTH
            self.issues.append(dict(kind="iss", ord=self.owner.get(e), entry=e,
                                    tag=_field(data, TAG_LSB, TAG_W), cyc=c))
            act.append(f"iss lane0 ord={self.owner.get(e)} entry={e} tag={_field(data, TAG_LSB, TAG_W)}")
        if mpop == "1":
            self.issues.append(dict(kind="misc_pop", ord=self.owner.get(rptr), entry=rptr,
                                    tag=_field(data, TAG_LSB, TAG_W), cyc=c))
            act.append(f"misc_pop ord={self.owner.get(rptr)} entry={rptr}")
        if rel == "1":
            ords = [self.owner.get((rptr + i) % RS_DEPTH) for i in range(RS_N)]
            self.rels.append((c, ords))
            act.append(f"rel ords={ords}")
        if rollback == "1" or clear == "1":
            act.append(f"rollback={rollback} clear={clear}")
        for lane in range(RS_N):
            if off + lane < count:
                o = self.owner.get((rptr + off + lane) % RS_DEPTH)
                self.seen.setdefault(o, []).append(
                    (c, lane, _bit(data, lane * RS_W + TAG_LSB + FLIP_BIT), _bit(vld, lane),
                     _bit(go, lane), off))
        held = any(_bit(vld, i) == "1" and _bit(go, i) == "0" for i in range(RS_N))
        if held or trap == "1":
            self.par.append((c, vld, go, trap, off, lane0_ord))
            act.append(f"held: issue_vld={vld} issue_go={go} par_trap={trap} off={off} "
                       f"lane0_ord={lane0_ord}")
        # zvt_ft's iss_tag_i/iss_tile_i/pass_tile_o only feed simulation
        # traces in the RTL; in the netlist they are dangling, so only the
        # strobes are used here and the instruction is named by the RS view.
        if _s(self.ft.iss_g0_i) == "1":
            self.g0.append((c, lane0_ord))
            act.append(f"zvt_ft g0p0 (RS lane0 ord={lane0_ord})")
        if _s(self.ft.ft_pass_o) == "1":
            self.passes.append((c, None))
            act.append("zvt_ft ft_pass")
        fe, fr = _s(self.ft.ft_err_o), _s(self.ft.ft_err_rspar_o)
        ve, vr = _s(self.cause.vme_err_i), _s(self.cause.vme_rspar_i)
        fc = _s(self.cause.ft_cause_o)
        if "1" in (fe + fr + ve + vr) or (self.err and self.err[-1][5] != fc):
            self.err.append((c, fe, fr, ve, vr, fc))
            act.append(f"zvt_ft ft_err={fe} ft_err_rspar={fr}; u_ft_cause vme_err_i={ve} "
                       f"vme_rspar_i={vr} ft_cause_o={fc}")
        elif not self.err:
            self.err.append((c, fe, fr, ve, vr, fc))
        if self.inj is not None:
            cell = self._cell(self.inj["entry"])
            lane = self._view_lane(self.inj["entry"], rptr, off, count)
            vbit = _bit(data, lane * RS_W + TAG_LSB + FLIP_BIT) if lane is not None else "-"
            self.track.append((c, _s(cell.Q_buf), _s(cell.Q), _s(cell.D), _s(cell.CDN),
                               lane, vbit, _bit(vld, lane) if lane is not None else "-",
                               _bit(go, lane) if lane is not None else "-"))
        if act:
            line = f"cyc={c} t={get_sim_time('ns'):.3f}ns rptr={rptr} off={off} count={count} " + "; ".join(act)
            self.events.append(line)
            info("RS %s", line)


async def _run_pair_diff(fixture, ovb, case, inject_ordinal=None, timeout=300000):
    """Load, write the operands, start the monitor; run to halt or poll."""
    elf = runfiles.Create().Rlocation("coralnpu_hw/tests/cocotb/vme_test/vme_ft_overlap_test.elf")
    await fixture.load_elf_and_lookup_symbols(elf, ovb._SYMBOLS)
    await fixture.write("ov_a", np.ascontiguousarray(case.a).view(np.uint8).ravel())
    await fixture.write("ov_b", np.ascontiguousarray(case.b).view(np.uint8).ravel())
    await fixture.write("ov_c_init", np.ascontiguousarray(case.c).view(np.uint32).ravel())
    await fixture.write("ov_out", np.zeros(3 * ovb.TE * ovb.TE, dtype=np.uint32))
    await fixture.write_word("ov_tm", case.tm)
    await fixture.write_word("ov_tn", case.tn)
    await fixture.write_word("ov_tk", case.tk)
    await fixture.write_word("ov_fflags", 0)
    await fixture.write_ptr("ov_impl", case.impl)
    core = fixture.core_mini_axi
    mon = RsMonitor(core.dut, inject_ordinal)
    task = cocotb.start_soon(mon.run())
    return core, mon, task


@coralflow_test
async def gls_rspar_rob_tag_flip_test(fixture):
    """06 M3 directed check on the production FT netlist.

    Program: vme_ft_overlap_test ov_pair_diff (vtmmu mt0 ; vtmmu mt4), the
    same case as the RTL vme_ft_inj_rs_tag_par (16x16, tk=4, seed 98).
    Run 1, no fault: both matmuls issue and pass, the tiles match numpy,
    the core halts with ft_cause=00. The target is the lane-0 entry of the
    second matmul (insn1), chosen from run 1's issue order.
    Run 2, same load: rob_tag bit 0 of that entry is flipped at the falling
    edge right after the rising edge that wrote it. The host starts the task
    and polls +0x8 over AXI until ft_cause is nonzero: 11 is DETECTED.
    """
    ovb = _load("vme_ft_overlap_bench.py", "vme_ft_overlap_bench_gls")
    case = ovb.Case("gls_rs_tag", "ov_pair_diff", 16, 16, 4, seed=98)

    # --- run 1: fault-free reference --------------------------------------
    core, ref, task = await _run_pair_diff(fixture, ovb, case)
    cyc = await fixture.run_to_halt(timeout_cycles=300000)
    await ClockCycles(core.dut.io_aclk, 20)
    ref.stop()
    await task
    st = await _status(fixture)
    info("[ref] halted after %d cycles; status %s", cyc, _fmt(st))
    assert st["halted"] == 1 and st["fault"] == 0 and st["ft_cause"] == 0, st
    raw = await fixture.read("ov_out", 3 * ovb.TE * ovb.TE * 4)
    outs = np.frombuffer(raw, dtype=np.uint32).reshape(3, ovb.TE, ovb.TE)
    for k, exp in case.expected().items():
        bad = np.argwhere(outs[k] != exp)
        info("[ref] ov_out[%d] (tile mt%d): %d mismatching elements", k, case.tiles[k], len(bad))
        assert len(bad) == 0, bad[:8]
    pe = [i for i in ref.issues if i["kind"] == "iss"]
    info("[ref] PE issues: %s", pe)
    info("[ref] zvt_ft g0p0: %s; ft_pass: %s; rel: %s", ref.g0, ref.passes, ref.rels)
    assert len(pe) == 2 and len(ref.g0) == 2 and len(ref.passes) == 2, (pe, ref.g0, ref.passes)
    assert not ref.par, ref.par
    target = pe[1]
    tpush = ref.pushes[target["ord"]]
    assert tpush["entry"] == target["entry"] and tpush["tag"] == target["tag"], (tpush, target)
    assert target["cyc"] >= tpush["cyc"] + 1
    info("[ref] target: insn1 lane 0 = push ordinal %d, entry %d, rob_tag %d; pushed at sample "
         "%d (written at the next rising edge), issued at sample %d (issue edge after it): "
         "window %d cycles", target["ord"], target["entry"], target["tag"], tpush["cyc"],
         target["cyc"], target["cyc"] - tpush["cyc"])

    # --- run 2: same load, the stored bit flipped ---------------------------
    core, mon, task = await _run_pair_diff(fixture, ovb, case, inject_ordinal=target["ord"])
    await core.execute_from(fixture.entry_point)
    polled, first = 0, None
    while polled <= 20000:
        st = await _status(fixture)
        if st["ft_cause"]:
            first = st
            break
        await ClockCycles(core.dut.io_aclk, 10)
        polled += 10
    assert first is not None, f"no ft_cause within 20000 cycles (status {_fmt(st)})"
    info("[inj] host poll of +0x8: first nonzero status %s after %d polled cycles (%.3f ns)",
         _fmt(first), polled, get_sim_time("ns"))
    assert first["ft_cause"] == 3, f"host read {_fmt(first)}, expected ft_cause=11"
    info("[inj] DETECTED: ft_cause=11 (vme_rspar)")
    await ClockCycles(core.dut.io_aclk, 300)
    mon.stop()
    await task
    st = await _status(fixture)
    info("[inj] 300 cycles later: status %s", _fmt(st))
    assert st["ft_cause"] == 3, st

    # --- evidence ----------------------------------------------------------
    inj = mon.inj
    assert inj is not None, "the target entry was never pushed"
    tp = mon.pushes[target["ord"]]
    assert (tp["entry"], tp["tag"]) == (target["entry"], target["tag"]), (tp, target)
    pre_ref = [(p["ord"], p["entry"], p["tag"]) for p in ref.pushes[:target["ord"] + 1]]
    pre_inj = [(p["ord"], p["entry"], p["tag"]) for p in mon.pushes[:target["ord"] + 1]]
    assert pre_ref == pre_inj, "push sequence up to the target differs from the reference"
    info("[inj] pushes up to the target identical to run 1 (%d pushes); target push at sample "
         "%d (run 1: %d)", len(pre_inj), tp["cyc"], tpush["cyc"])

    # (2) the stored bit changed, and the parity check reads the changed value
    assert mon.track, "no samples after the injection"
    for (c, qb, q, d, cdn, lane, vb, vl, go) in mon.track:
        assert qb == q == d == str(inj["new"]) and cdn == "1", (
            f"cycle {c}: Q_buf={qb} Q={q} D={d} CDN={cdn}, flipped value {inj['new']}")
    first_vis = next((t for t in mon.track if t[5] is not None), None)
    assert first_vis is not None, "the corrupted entry never entered the issue view"
    info("[inj] stored state after the flip: Q_buf=Q=%d and D=%d (hold path) in all %d samples "
         "from %d to %d, CDN=1: the flop re-latched the flipped value at %d rising edges, "
         "nothing forced", inj["new"], inj["new"], len(mon.track), mon.track[0][0],
         mon.track[-1][0], len(mon.track) - 1)
    vis = [t for t in mon.track if t[5] is not None]
    for (c, qb, q, d, cdn, lane, vb, vl, go) in vis:
        assert vb == str(inj["new"]) and vl == "1" and go == "0", (c, lane, vb, vl, go)
    info("[inj] entry in the issue view in %d samples (lanes %s, first at sample %d): the view's "
         "rob_tag[%d] = %d (flipped), issue_vld=1 and issue_go=0 for that lane in every one",
         len(vis), sorted({t[5] for t in vis}), vis[0][0], FLIP_BIT, inj["new"])
    tord = target["ord"]
    ref_vis = ref.seen.get(tord, [])
    assert ref_vis and all(v[2] == str(inj["old"]) for v in ref_vis), ref_vis
    assert any(v[4] == "1" for v in ref_vis), ref_vis
    info("[ref] the same entry in the issue view in %d samples (first %s, last %s): rob_tag[%d] "
         "= %d, issue_go=1 in %d of them, never held", len(ref_vis), ref_vis[0], ref_vis[-1],
         FLIP_BIT, inj["old"], sum(v[4] == "1" for v in ref_vis))

    # (3) the entry is never issued; older work goes on
    assert not any(i["ord"] == tord for i in mon.issues), [i for i in mon.issues if i["ord"] == tord]
    assert not any(i["ord"] is not None and i["ord"] > tord for i in mon.issues), mon.issues
    insn0 = pe[0]["ord"]
    assert len(mon.g0) == 1, f"zvt_ft g0p0 {mon.g0}: only insn0 may start"
    assert len(mon.passes) == 1, f"ft_pass {mon.passes}: only insn0 may pass"
    rel_insn0 = [r for r in mon.rels if insn0 in r[1]]
    assert rel_insn0 and rel_insn0[0][0] > inj["cyc"], (mon.rels, inj["cyc"])
    info("[inj] insn1 (ordinal %d, mt4) never issued: no iss/misc_pop for it or any younger "
         "entry, one zvt_ft g0p0 and one ft_pass in the run (run 1: two each). insn0 "
         "(ordinal %d, mt0) went on after the flip: g0p0 %s, ft_pass %s, released at sample "
         "%d", tord, insn0, mon.g0, mon.passes, rel_insn0[0][0])

    # (4) report path: blocked while younger, reported once it is the oldest
    traps = [p for p in mon.par if p[3] == "1"]
    held_young = [p for p in mon.par if p[3] == "0" and p[4] != 0 and p[5] == tord]
    assert traps and traps[0][4] == 0 and traps[0][5] == tord, traps[:3]
    assert all(p[5] == tord for p in mon.par), [p for p in mon.par if p[5] != tord][:3]
    errs = [e for e in mon.err if e[2] == "1" or e[4] == "1"]
    assert errs, mon.err
    info("[inj] held without a report while younger (off!=0): %d samples, first %s; par_trap "
         "at off=0 with lane0 = ordinal %d first at sample %d; every held sample has the "
         "target in lane 0; error path: %s", len(held_young),
         held_young[0] if held_young else None, tord, traps[0][0], errs[:3])
    info("[inj] ft_cause_o samples: %s", [e for e in mon.err if e[5] != "00"][:3])

    out_dir = os.environ.get("TEST_UNDECLARED_OUTPUTS_DIR")
    if out_dir:
        for name, m in (("ref", ref), ("inj", mon)):
            with open(os.path.join(out_dir, f"rs_events_{name}.log"), "w") as fh:
                fh.write("\n".join(m.events) + "\n")
        with open(os.path.join(out_dir, "rs_target_track.log"), "w") as fh:
            fh.write(f"inject {inj}\n")
            fh.write("cyc Q_buf Q D CDN view_lane view_tag_bit issue_vld issue_go\n")
            for t in mon.track:
                fh.write(" ".join(str(x) for x in t) + "\n")


if __name__ == "__main__":
    coralflow_main()
