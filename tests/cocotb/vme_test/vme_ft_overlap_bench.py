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
"""VME FT stage 1 acceptance: overlap, rollback, retry, trap (05 M5).

Runs vme_ft_overlap_test.elf on VmeCoreMiniAxi with VME_FT_ON. Each case
writes the operands, appends one [VME_FT_SPEC] line per PE instruction to
the RTL trace (+VME_FT_TRACE), runs, and then checks two things:

  * the tiles read back against a numpy reference;
  * the trace slice of the run with check_commit_uniqueness.Trace: every
    tile write is attributed to the instruction and attempt in its own log
    line, lies in that instruction's footprint, happens only after every
    older instruction passed, and each element is written exactly once;
    instructions pass and retire in order, once.

Each case's trace slice is copied to TEST_UNDECLARED_OUTPUTS_DIR/<case>.log;
the same lines are in test.log.

After every run the host status word (CSR +0x8, read over AXI like any
host would) is checked.  The fault cases use the path software actually
takes: once the task is started, the host polls the status word until
ft_cause (bits 3:2) is nonzero, compares that first value with the code the
case declares up front, and reports DETECTED on a match.  A different code
fails at once; no cause at all fails on a bounded timeout.  The poll never
waits for halted, fault, the handler or a trace line, and the expected code
is never taken from the trace - the trace is only read afterwards, for
diagnosis.  [HOST_STATUS] / [HOST_CAUSE] lines are appended to the case log.

Which faults are injected is fixed per Bazel target by plusargs, so each
injection target runs exactly one of the cases below.
"""

import importlib.util
import os
import shutil

import cocotb
from cocotb.triggers import ClockCycles
from cocotb.utils import get_sim_time
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

def info(fmt, *args):
    # print, not logging: the root logger is not at INFO in these runs
    print("[vme_ft_bench] " + (fmt % args if args else fmt), flush=True)


TE = 16
TRACE = "vme_ft_trace.log"  # must match +VME_FT_TRACE in BUILD
RAW_GAP = 6
_SYMBOLS = ["ov_a", "ov_b", "ov_c_init", "ov_out", "ov_tm", "ov_tn", "ov_tk",
            "ov_fflags", "ov_impl", "ov_pair_diff", "ov_pair_same", "ov_triple",
            "ov_fp_pair", "ov_trap_fe", "ov_trap_rvv"]
_TILES = {
    "ov_pair_diff": (0, 4),
    "ov_pair_same": (0, 0),
    "ov_triple": (0, 4, 8),
    "ov_fp_pair": (0, 4),
    "ov_trap_fe": (0,),
    "ov_trap_rvv": (0,),
}
CSR_STATUS = 0x8  # host status word: [0] halted, [1] fault, [3:2] ft_cause
FT_CAUSE = {0: "none", 1: "rvv_retry", 2: "vme_retry", 3: "vme_rspar"}


def _rtl_retry_max():
    """VME_FT_RETRY_MAX of the compiled RTL, from its [VME_FT_CFG] line."""
    with open(TRACE) as fh:
        for line in fh:
            if line.startswith("[VME_FT_CFG]"):
                return int(line.split("retry_max=")[1].split()[0])
    raise AssertionError("no [VME_FT_CFG] line in the trace")


def _load_checker():
    path = runfiles.Create().Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/check_commit_uniqueness.py")
    spec = importlib.util.spec_from_file_location("vme_ft_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHK = _load_checker()


def _int_ref(a, b, c, tm, tn, tk):
    """C[:tm,:tn] += A[:tk,:tm].T @ B[:tk,:tn], uint8 x uint8, int32 wrap."""
    ar = a.reshape(4, TE).astype(np.int64)
    br = b.reshape(4, TE).astype(np.int64)
    ref = c.astype(np.int64).reshape(TE, TE).copy()
    ref[:tm, :tn] += ar[:tk, :tm].T @ br[:tk, :tn]
    return (ref & 0xFFFFFFFF).astype(np.uint32)


def _fp_ref(a, b, c, tm, tn):
    ar = a.view(np.float32)[:TE]
    br = b.view(np.float32)[:TE]
    ref = c.view(np.float32).reshape(TE, TE).copy()
    ref[:tm, :tn] += np.outer(ar[:tm], br[:tn]).astype(np.float32)
    return ref.view(np.uint32)


def _elem_rc(blk, grp, port, elem):
    """Tile (row, col) of a write-port element; inverse of CHK.footprint."""
    bh, bc = blk >> 1, blk & 1
    return (8 * bh + 2 * grp + elem // 2, 8 * bc + 2 * port + elem % 2)


class Case:
    """One program run: inputs, outputs and its trace slice."""

    def __init__(self, name, impl, tm, tn, tk=4, seed=1, fp=False, a=None,
                 b=None, c=None):
        rng = np.random.default_rng(seed)
        self.name, self.impl, self.tm, self.tn, self.tk = name, impl, tm, tn, tk
        self.fp = fp
        if fp:
            self.a = a if a is not None else rng.uniform(
                -2, 2, (3, 4 * TE // 4)).astype(np.float32).view(np.uint8)
            self.b = b if b is not None else rng.uniform(
                -2, 2, TE).astype(np.float32).view(np.uint8)
            self.c = c if c is not None else rng.uniform(
                -4, 4, (3, TE * TE)).astype(np.float32).view(np.uint32)
        else:
            self.a = rng.integers(0, 256, (3, 4 * TE), dtype=np.uint8)
            self.b = rng.integers(0, 256, 4 * TE, dtype=np.uint8)
            self.c = rng.integers(0, 1 << 32, (3, TE * TE), dtype=np.uint32)
        self.tiles = _TILES[impl]

    def specs(self):
        return [dict(tile=t, tm=self.tm, tn=self.tn) for t in self.tiles]

    def expected(self):
        """Reference tiles as read back into ov_out[k] (k = output slot)."""
        outs = {}
        if self.impl == "ov_pair_same":
            c0 = _int_ref(self.a[0], self.b, self.c[0], self.tm, self.tn, self.tk)
            outs[0] = _int_ref(self.a[1], self.b, c0, self.tm, self.tn, self.tk)
            return outs
        for k in range(len(self.tiles)):
            if self.fp:
                outs[k] = _fp_ref(self.a[k], self.b, self.c[k], self.tm, self.tn)
            else:
                outs[k] = _int_ref(self.a[k], self.b, self.c[k], self.tm,
                                   self.tn, self.tk)
        return outs


def _case_log(case, line):
    out_dir = os.environ.get("TEST_UNDECLARED_OUTPUTS_DIR")
    if out_dir:
        with open(os.path.join(out_dir, f"{case.name}.log"), "a") as fh:
            fh.write(line + "\n")


async def _read_status(fixture):
    """One AXI read of the host status word; nothing is logged."""
    core = fixture.core_mini_axi
    raw = await core.read_csr(CSR_STATUS)
    v = int(np.asarray(raw, dtype=np.uint8).view(np.uint32)[0])
    return dict(raw=v, halted=v & 1, fault=(v >> 1) & 1, ft_cause=(v >> 2) & 3)


async def _host_status(fixture, case, what):
    """Read the status word over the host AXI port (0x30008) and log it."""
    core = fixture.core_mini_axi
    st = await _read_status(fixture)
    v = st["raw"]
    line = (f"[HOST_STATUS] {get_sim_time('ns'):.1f}ns {what}: 0x{core.csr_base_addr + CSR_STATUS:x}"
            f"=0x{v:08x} halted={st['halted']} fault={st['fault']} ft_cause={st['ft_cause']}"
            f"({FT_CAUSE[st['ft_cause']]}) io_halted={int(core.dut.io_halted.value)}"
            f" io_fault={int(core.dut.io_fault.value)}")
    info("[%s] %s", case.name, line)
    _case_log(case, line)
    return st


async def _await_cause(fixture, case, expect, timeout_cycles=20000, poll_cycles=10):
    """Poll the status word the way software would; return the first cause.

    The first nonzero ft_cause is compared with the code this case declares
    up front: a match is DETECTED, anything else fails immediately, and a
    timeout only if no cause ever appears.  Nothing here looks at the trace
    or waits for the core to stop.
    """
    core = fixture.core_mini_axi
    allowed = (expect,) if isinstance(expect, int) else tuple(expect)
    cyc = 0
    while True:
        st = await _read_status(fixture)
        if st["ft_cause"]:
            line = (f"[HOST_CAUSE] {get_sim_time('ns'):.1f}ns {case.name}: first nonzero "
                    f"ft_cause={st['ft_cause']} ({FT_CAUSE[st['ft_cause']]}) after {cyc} "
                    f"cycles, expected {expect}; status 0x{st['raw']:08x}")
            info("%s", line)
            _case_log(case, line)
            assert st["ft_cause"] in allowed, (
                f"{case.name}: host read ft_cause={st['ft_cause']} "
                f"({FT_CAUSE[st['ft_cause']]}), expected {expect}")
            return st, cyc
        if cyc >= timeout_cycles:
            raise AssertionError(
                f"{case.name}: no FT cause within {timeout_cycles} cycles, so the host "
                f"would never learn the task failed (status 0x{st['raw']:08x})")
        await ClockCycles(core.dut.io_aclk, poll_cycles)
        cyc += poll_cycles


async def _host_stuck_reset_rerun(fixture, case, want):
    """After an FT trap: still readable later, cleared by the host's core
    reset (CSR +0x0 bit 0), and the next task runs normally."""
    core = fixture.core_mini_axi
    await ClockCycles(core.dut.io_aclk, 2000)
    st = await _host_status(fixture, case, "2000 cycles after the trap")
    assert st["ft_cause"] == want, st
    stuck = not st["halted"]
    # the host starts every task with this reset (execute_from: 1, then 0)
    await core.write_word(core.csr_base_addr, 1)
    await ClockCycles(core.dut.io_aclk, 10)
    st = await _host_status(fixture, case, "core reset held")
    assert st["raw"] == 0, st
    # next task without reloading: no matmul, so nothing is injected
    await fixture.write_word("ov_impl", 0)
    await core.execute_from(fixture.entry_point)
    await core.wait_for_halted(timeout_cycles=20000)
    st = await _host_status(fixture, case, "next task (no matmul) halted")
    assert st["halted"] == 1 and st["fault"] == 0 and st["ft_cause"] == 0, st
    return stuck


async def _run(fixture, case, timeout=300000, wait_halt=True, expect_cause=None,
               settle=200):
    """Reset, load, run one case; return (trace, outputs, fflags).

    `expect_cause` is the ft_cause code this case declares for the first FT
    error it produces (an int, or a tuple for the one case whose two errors
    may come in either order).  With it, the run is followed by the host's
    own poll: the task is started and the status word is read until ft_cause
    is nonzero, then compared with that declared code.  A mismatching code
    fails at once and no cause at all fails on the timeout; nothing waits on
    the trace.  `settle` cycles are run after the detection so that the
    trace still captures the aftermath.
    """
    r = runfiles.Create()
    elf = r.Rlocation("coralnpu_hw/tests/cocotb/vme_test/vme_ft_overlap_test.elf")
    # reload = core reset, so the RTL's per-run counters (pass count, slot,
    # injection) restart and INJ_INSN counts from this run's first matmul
    await fixture.load_elf_and_lookup_symbols(elf, _SYMBOLS)
    await fixture.write("ov_a", np.ascontiguousarray(case.a).view(np.uint8).ravel())
    await fixture.write("ov_b", np.ascontiguousarray(case.b).view(np.uint8).ravel())
    await fixture.write("ov_c_init", np.ascontiguousarray(case.c).view(np.uint32).ravel())
    await fixture.write("ov_out", np.zeros(3 * TE * TE, dtype=np.uint32))
    await fixture.write_word("ov_tm", case.tm)
    await fixture.write_word("ov_tn", case.tn)
    await fixture.write_word("ov_tk", case.tk)
    await fixture.write_word("ov_fflags", 0)
    start = os.path.getsize(TRACE) if os.path.exists(TRACE) else 0
    with open(TRACE, "a") as fh:
        fh.write(f"[VME_FT_RUN] case={case.name} impl={case.impl} tm={case.tm} "
                 f"tn={case.tn} tk={case.tk}\n")
        for k, s in enumerate(case.specs()):
            fh.write(f"[VME_FT_SPEC] seq={k} tile={s['tile']} tm={s['tm']} tn={s['tn']}\n")
    await fixture.write_ptr("ov_impl", case.impl)
    core = fixture.core_mini_axi
    first_cause = None
    if expect_cause is not None:
        await core.execute_from(fixture.entry_point)
        st, waited = await _await_cause(fixture, case, expect_cause,
                                        timeout_cycles=timeout)
        first_cause = st["ft_cause"]
        info("[%s] DETECTED: ft_cause=%d (%s) after %d polled cycles",
             case.name, first_cause, FT_CAUSE[first_cause], waited)
        await ClockCycles(core.dut.io_aclk, settle)
    elif wait_halt:
        await fixture.run_to_halt(timeout_cycles=timeout)
    with open(TRACE) as fh:
        fh.seek(start)
        lines = fh.readlines()
    out_dir = os.environ.get("TEST_UNDECLARED_OUTPUTS_DIR")
    if out_dir:
        with open(os.path.join(out_dir, f"{case.name}.log"), "w") as fh:
            fh.writelines(lines)
    tr = CHK.Trace(lines)
    info("[%s] trace summary:\n%s", case.name, tr.summary())
    tr.host = await _host_status(fixture, case, "after the run")
    if expect_cause is None:
        assert tr.host["ft_cause"] == 0, (
            f"{case.name}: host ft_cause {tr.host['ft_cause']} after a run with no FT error")
    else:
        assert tr.host["ft_cause"] == first_cause, (
            f"{case.name}: ft_cause {tr.host['ft_cause']} after the run, {first_cause} "
            "when first read")
    if wait_halt:
        assert tr.host["halted"] == 1, tr.host
    outs, fflags = {}, None
    if wait_halt:
        raw = await fixture.read("ov_out", 3 * TE * TE * 4)
        allout = np.frombuffer(raw, dtype=np.uint32).reshape(3, TE, TE)
        outs = {k: allout[k] for k in range(3)}
        fflags = await fixture.read_word("ov_fflags")
    return tr, outs, fflags


def _check_values(case, outs, skip=()):
    for k, ref in case.expected().items():
        bad = np.argwhere(outs[k] != ref)
        bad = [tuple(x) for x in bad if tuple(x) not in skip]
        assert not bad, (
            f"{case.name}: tile slot {k}: {len(bad)} wrong elements, first "
            f"{[(r, c, hex(outs[k][r, c]), hex(ref[r, c])) for r, c in bad[:4]]}")


def _check_trace(case, tr, n_insn=None, retire=True):
    assert not tr.errors, f"{case.name}: trace violations:\n  " + "\n  ".join(tr.errors[:20])
    n = len(case.specs()) if n_insn is None else n_insn
    assert len(tr.insns) == n, f"{case.name}: {len(tr.insns)} PE instructions, expected {n}"
    if retire:
        for i in tr.insns:
            assert i.retired == 1, f"{case.name}: {i} retired {i.retired} times"
        rt = [i.retire_time for i in tr.insns]
        assert rt == sorted(rt), f"{case.name}: out-of-order retire {rt}"


def _log_key_events(case, tr, kinds=("ISSUE", "MISMATCH", "PASS", "DRAIN", "ROLLBACK",
                                     "TRAP", "L1_TRAP", "INJECT", "HANDSHAKE", "FLUSH",
                                     "RSPAR")):
    keep = [raw for _, k, _, raw in tr.events if any(k.endswith(x) for x in kinds)
            and not ("HANDSHAKE" in k and "isPe=0" in raw)]
    info("[%s] key events:\n  %s", case.name, "\n  ".join(keep))


def _overlap_facts(case, tr):
    """The two facts that make it overlap, from the trace, logged."""
    a, b = tr.insns[0], tr.insns[1]
    b_commits = sorted(c[3] for c in b.committed.values())
    info(
        "[%s] insn0 tag=%d g0p0 cyc=%d pass cyc=%d | insn1 tag=%d g0p0 cyc=%d "
        "first tile write cyc=%s pass cyc=%d", case.name, a.tag, a.first_issue_cyc,
        a.pass_cyc, b.tag, b.first_issue_cyc, b_commits[0] if b_commits else None,
        b.pass_cyc)
    return a, b, b_commits


# ---------------------------------------------------------------------------
# no injection (vme_ft_overlap target)
# ---------------------------------------------------------------------------

@coralflow_test
async def vme_ft_overlap_diff_tile_test(fixture):
    """Two ready matmuls on different tiles really overlap.

    insn1's g0p0 is accepted by the array before insn0 passes its check; no
    tile write of insn1 happens before insn0's pass; both retire once, in
    order; both tiles are correct.
    """
    case = Case("overlap_diff_tile", "ov_pair_diff", 16, 16, 4, seed=11)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    a, b, b_commits = _overlap_facts(case, tr)
    assert b.first_issue_cyc < a.pass_cyc, (
        f"no overlap: insn1 g0p0 at cyc {b.first_issue_cyc}, insn0 pass at {a.pass_cyc}")
    assert b_commits and b_commits[0] > a.pass_cyc, "insn1 wrote the tile before insn0 passed"
    assert len(tr.drains) == 0 and len(tr.rollbacks) == 0
    _check_values(case, outs)


@coralflow_test
async def vme_ft_overlap_same_tile_test(fixture):
    """Same-tile back-to-back: g0p0 gap >= 6 (RAW), values correct.

    n = groups per instruction: tm=2 -> 1, 4 -> 2, 6 -> 3, 16 -> 4. With
    n <= 2 the natural gap (2n) is below 6, so the RAW check must hold the
    second instruction; with n >= 3 it is 2n.
    """
    rows = []
    for tm in (2, 4, 6, 16):
        case = Case(f"overlap_same_tile_tm{tm}", "ov_pair_same", tm, 16, 4, seed=20 + tm)
        tr, outs, _ = await _run(fixture, case)
        _log_key_events(case, tr)
        _check_trace(case, tr)
        _check_values(case, outs)
        a, b, b_commits = _overlap_facts(case, tr)
        gap = b.first_issue_cyc - a.first_issue_cyc
        n = CHK.expected_groups(tm, 16)[0]
        rows.append((tm, n, a.first_issue_cyc, b.first_issue_cyc, gap))
        assert gap >= RAW_GAP, f"{case.name}: same-tile g0p0 gap {gap} < {RAW_GAP}"
        assert gap == max(RAW_GAP, 2 * n), (
            f"{case.name}: gap {gap}, expected max({RAW_GAP}, 2n={2 * n})")
    info("[same tile] tm n g0p0_0 g0p0_1 gap:\n  %s",
                 "\n  ".join(" ".join(str(x) for x in r) for r in rows))


@coralflow_test
async def vme_ft_overlap_triple_test(fixture):
    """Three matmuls on three tiles: two younger ones in flight at once."""
    case = Case("overlap_triple", "ov_triple", 16, 16, 4, seed=31)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    i0, i1, i2 = tr.insns
    assert i1.first_issue_cyc < i0.pass_cyc and i2.first_issue_cyc < i1.pass_cyc
    info("[overlap_triple] g0p0 %s pass %s", [i.first_issue_cyc for i in tr.insns],
                 [i.pass_cyc for i in tr.insns])
    _check_values(case, outs)


# Shapes of 04 §4.1 part 6 / §6.3 b): group counts 1..4, per-block group
# counts that differ (tm=9..14), blocks idle (tm<=8 or tn<=8), ragged rows
# and columns. (tm, tn, tk).
SHAPES = [(1, 1, 1), (2, 16, 4), (3, 5, 2), (4, 8, 3), (5, 7, 3), (6, 16, 1),
          (7, 9, 4), (8, 8, 2), (9, 16, 4), (10, 3, 2), (11, 11, 3), (12, 10, 4),
          (13, 15, 1), (14, 8, 4), (15, 9, 2), (16, 16, 4), (16, 1, 3)]


@coralflow_test
async def vme_ft_overlap_shapes_test(fixture):
    """Every shape, different-tile and same-tile pairs, no injection."""
    for impl in ("ov_pair_diff", "ov_pair_same"):
        for k, (tm, tn, tk) in enumerate(SHAPES):
            case = Case(f"shape_{impl}_{tm}x{tn}k{tk}", impl, tm, tn, tk, seed=100 + k)
            tr, outs, _ = await _run(fixture, case)
            _check_trace(case, tr)
            assert len(tr.drains) == 0, f"{case.name}: unexpected drain"
            _check_values(case, outs)
            a, b, _ = _overlap_facts(case, tr)
            if impl == "ov_pair_diff":
                assert b.first_issue_cyc < a.pass_cyc, f"{case.name}: no overlap"
            else:
                assert b.first_issue_cyc - a.first_issue_cyc >= RAW_GAP


@coralflow_test
async def vme_ft_overlap_fp_test(fixture):
    """fp32 pair under overlap: values and fflags (OF from insn1 only)."""
    # insn0: ordinary values; insn1 row 0 x col 0 overflows (max * 2).
    rng = np.random.default_rng(41)
    a = rng.uniform(-2, 2, (3, TE)).astype(np.float32)
    b = rng.uniform(-2, 2, TE).astype(np.float32)
    c = rng.uniform(-4, 4, (3, TE * TE)).astype(np.float32)
    a[1, 0] = np.float32(3.4e38)
    b[0] = np.float32(2.0)
    case = Case("overlap_fp_of", "ov_fp_pair", 16, 16, 1, fp=True,
                a=a.view(np.uint8), b=b.view(np.uint8), c=c.view(np.uint32))
    with np.errstate(over="ignore", invalid="ignore"):
        tr, outs, fflags = await _run(fixture, case)
        _check_trace(case, tr)
        _check_values(case, outs)
    assert fflags & 0x4, f"overflow flag missing, fflags=0x{fflags:x}"
    assert not fflags & 0x10, f"spurious invalid flag, fflags=0x{fflags:x}"
    info("[overlap_fp_of] fflags=0x%x", fflags)
    # no exception at all: flags stay clear
    case = Case("overlap_fp_clean", "ov_fp_pair", 11, 9, 1, fp=True, seed=42)
    tr, outs, fflags = await _run(fixture, case)
    _check_trace(case, tr)
    _check_values(case, outs)
    assert fflags == 0, f"spurious fflags 0x{fflags:x}"
    info("[overlap_fp_clean] fflags=0x%x", fflags)


# ---------------------------------------------------------------------------
# injection targets (one case each, plusargs in BUILD)
# ---------------------------------------------------------------------------

def _drains_of(tr, tag):
    return [f for _, f, _ in tr.drains if int(f["head_tag"]) == tag]


@coralflow_test
async def vme_ft_inj_old_young_test(fixture):
    """insn0 fails in its last group (block 3, g3 p1) while insn1 is in flight.

    Expected: the injection hits insn0; at that point insn1 has issued; the
    rollback squashes insn1; both are reissued in order (att 1); insn0's
    elements committed in attempt 0 are not written again; values correct.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_BLK=3 +VME_FT_INJ_GRP=3
    """
    case = Case("inj_old_young", "ov_pair_diff", 16, 16, 4, seed=51)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    i0, i1 = tr.insns
    assert len(tr.injects) == 1, f"{len(tr.injects)} injections"
    inj_t, inj, _ = tr.injects[0]
    assert int(inj["tag"]) == i0.tag and int(inj["blk"]) == 3 and int(inj["grp"]) == 3
    assert i1.issues[0][0] < inj_t, "insn1 was not in flight when insn0 failed"
    assert len(tr.rollbacks) == 1
    rb = tr.rollbacks[0][1]
    assert int(rb["head_tag"]) == i0.tag
    assert int(rb["squashed_slots"], 2) != 0, "rollback squashed no younger slot"
    assert i0.att == 1 and i1.att == 1, f"attempts {i0.att + 1}, {i1.att + 1}"
    assert i0.issues[1][0] > tr.rollbacks[0][0] and i1.issues[1][0] > i0.issues[1][0]
    att0 = sum(1 for v in i0.committed.values() if v[1] == 0)
    att1 = sum(1 for v in i0.committed.values() if v[1] == 1)
    info("[inj_old_young] insn0 commits: attempt0=%d attempt1=%d (256 total); "
                 "insn1 commits all from attempt %s", att0, att1,
                 sorted({v[1] for v in i1.committed.values()}))
    assert att0 > 0 and att1 > 0 and att0 + att1 == 256
    assert {v[1] for v in i1.committed.values()} == {1}
    _check_values(case, outs)


@coralflow_test
async def vme_ft_inj_retry_ok_test(fixture):
    """insn0 fails RETRY_MAX-1 times in a row, its RETRY_MAX-th attempt passes.

    04 §4.1 / §5.2: the trap comes on the RETRY_MAX-th consecutive failure,
    so with the default 3 the first two failures roll back and the third
    attempt must pass in order, with no trap.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_ATT=2 (RETRY_MAX=3)
    """
    retry_max = _rtl_retry_max()
    assert retry_max >= 2, f"needs RETRY_MAX >= 2, RTL has {retry_max}"
    nfail = retry_max - 1
    case = Case("inj_retry_ok", "ov_pair_diff", 16, 16, 4, seed=61)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    i0, i1 = tr.insns
    assert len(tr.injects) == nfail and len(tr.drains) == nfail, (
        f"{len(tr.injects)} injections, {len(tr.drains)} drains, expected {nfail}")
    assert len(tr.rollbacks) == nfail
    assert [int(f["retry"]) for _, f, _ in tr.rollbacks] == list(range(nfail))
    assert [a for _, _, a in i0.issues] == list(range(retry_max)), i0.issues
    assert i0.att == retry_max - 1, f"insn0 attempts {i0.att + 1}"
    assert not tr.traps and not tr.l1_traps
    info("[inj_retry_ok] RETRY_MAX=%d: %d failures, attempt %d passed at cyc %d, "
         "retired in order", retry_max, nfail, i0.att, i0.pass_cyc)
    _check_values(case, outs)
    # corrected by replay: nothing for the host to see
    assert tr.host["ft_cause"] == 0 and tr.host["fault"] == 0, tr.host


@coralflow_test
async def vme_ft_inj_trap_test(fixture):
    """Persistent mismatch: the RETRY_MAX-th failure is reported to the host.

    RETRY_MAX=3: attempts 0, 1, 2 all fail, the first two roll back and the
    third reports cause 2 (VME retries exhausted) to the status word; no 4th
    attempt is ever issued. RETRY_MAX=0 (separate build): the first failure
    reports, nothing is reissued.
    The report is not a trap: the scalar core takes no exception, nothing is
    flushed, and insn0 never passes or retires, so the core stays where it
    was. The host reads the cause over AXI and resets.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_ATT=max(RETRY_MAX,1)
    """
    retry_max = _rtl_retry_max()
    nfail = max(retry_max, 1)
    case = Case("inj_trap", "ov_pair_diff", 16, 16, 4, seed=71)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=2)
    _log_key_events(case, tr)
    assert not tr.errors, "trace violations:\n  " + "\n  ".join(tr.errors[:20])
    # the failing instruction stops: nothing retires, nothing is flushed
    assert not tr.flushes and not tr.l1_traps, (tr.flushes, tr.l1_traps)
    assert len(tr.insns) == 2 and not tr.flushed_insns, (tr.insns, tr.flushed_insns)
    i0 = tr.insns[0]
    issued_att = sorted({a for i in tr.insns for _, _, a in i.issues})
    info("[inj_trap] RETRY_MAX=%d: attempts issued %s, %d drains, %d rollbacks",
         retry_max, issued_att, len(tr.drains), len(tr.rollbacks))
    assert len(tr.injects) == nfail, f"{len(tr.injects)} injections"
    assert [a for _, _, a in i0.issues] == list(range(nfail)), f"insn0 issues {i0.issues}"
    assert issued_att == list(range(nfail)), f"attempts issued {issued_att}"
    assert len(tr.drains) == nfail, f"{len(tr.drains)} drains, expected {nfail}"
    assert len(tr.rollbacks) == nfail - 1, f"{len(tr.rollbacks)} rollbacks"
    # one report from zvt_ft, one from RvvCore for the host, both cause 2
    assert len(tr.traps) == 1 and tr.traps[0][1]["cause"] == "retry", tr.traps
    assert len(tr.errs) == 1 and int(tr.errs[0][1]["cause"]) == 2, tr.errs
    last_iss = max(t for i in tr.insns for t, _, _ in i.issues)
    # issue stops from the cycle after the failing compare (an issue on the
    # very cycle of the last drain is accepted before the stop)
    assert last_iss <= tr.drains[-1][0] < tr.traps[0][0], "issue after the last drain"
    assert i0.pass_cyc is None and i0.retired == 0
    assert all(i.retired == 0 for i in tr.insns)
    info("[inj_trap] report: %s", tr.errs[0][2])
    assert tr.host["ft_cause"] == 2, tr.host
    stuck = await _host_stuck_reset_rerun(fixture, case, 2)
    info("[inj_trap] host ft_cause=2 (VME retries); handler %s; core reset cleared it, "
         "next task ran", "stuck (not halted)" if stuck else "halted")


@coralflow_test
async def vme_ft_inj_young_test(fixture):
    """insn1 fails on its very first compare, the handover cycle.

    insn1's block 0 g0p1 compares in the cycle insn0 passes (handover); the
    flip there makes insn1 the failing new head. insn0 retires untouched.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=2 +VME_FT_INJ_BLK=0 +VME_FT_INJ_GRP=0
    """
    case = Case("inj_young", "ov_pair_diff", 16, 16, 4, seed=81)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    i0, i1 = tr.insns
    assert len(tr.injects) == 1 and int(tr.injects[0][1]["tag"]) == i1.tag
    assert i0.att == 0 and i1.att == 1
    assert len(tr.rollbacks) == 1 and int(tr.rollbacks[0][1]["head_tag"]) == i1.tag
    inj_cyc = int(tr.injects[0][1]["cyc"])
    info("[inj_young] insn0 pass cyc=%d, insn1 injected compare cyc=%d",
                 i0.pass_cyc, inj_cyc)
    _check_values(case, outs)


async def _detect_and_correct(fixture, name, seed=91):
    case = Case(name, "ov_pair_diff", 16, 16, 4, seed=seed)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    assert len(tr.injects) == 1, f"{case.name}: {len(tr.injects)} injections"
    assert len(tr.drains) >= 1 and len(tr.rollbacks) >= 1, f"{case.name}: not detected"
    assert not tr.traps
    _check_values(case, outs)


@coralflow_test
async def vme_ft_inj_bskew_test(fixture):
    """B skew register flip (block 1 copy): detected, rolled back, correct."""
    await _detect_and_correct(fixture, "inj_bskew", 92)


@coralflow_test
async def vme_ft_inj_dupbuf_test(fixture):
    """dupBuf data bit flip: detected, rolled back, correct."""
    await _detect_and_correct(fixture, "inj_dupbuf", 93)


@coralflow_test
async def vme_ft_inj_dupbuf_addr_test(fixture):
    """dupBuf subtile-address bit flip: detected, rolled back, correct."""
    await _detect_and_correct(fixture, "inj_dupbuf_addr", 94)


@coralflow_test
async def vme_ft_inj_done_test(fixture):
    """Contrast: a done bit set early is outside the protection domain.

    The element (blk 0, grp 2, port 0, elem 0) is never written, nothing is
    detected, the tile keeps the old value there (SDC). The trace checker
    sees the missing element; the hardware does not.
    +VME_FT_INJ_SITE=done +VME_FT_INJ_INSN=1 +VME_FT_INJ_BLK=0 +VME_FT_INJ_GRP=2 +VME_FT_INJ_BIT=0
    """
    case = Case("inj_done", "ov_pair_diff", 16, 16, 4, seed=95)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    assert len(tr.injects) == 1 and not tr.drains and not tr.rollbacks, "unexpectedly detected"
    r, c = _elem_rc(0, 2, 0, 0)
    missing = [e for e in tr.errors if "never committed" in e]
    assert len(tr.errors) == 1 and len(missing) == 1, tr.errors
    assert "(0, 2, 0, 0, 0, 8)" in missing[0], missing[0]
    ref = case.expected()[0]
    assert outs[0][r, c] == case.c[0].reshape(TE, TE)[r, c] != ref[r, c]
    _check_values(case, outs, skip={(r, c)})
    info("[inj_done] SDC at (%d,%d): tile 0x%08x, reference 0x%08x, not detected",
                 r, c, outs[0][r, c], ref[r, c])


def _sdc_rows(case, outs):
    ref = case.expected()[0]
    return sorted({int(r) for r, _ in np.argwhere(outs[0] != ref)})


@coralflow_test
async def vme_ft_inj_rs_test(fixture):
    """Contrast: RS payload flipped before issue, both copies agree: SDC.

    +VME_FT_INJ_SITE=rs +VME_FT_INJ_N=1 +VME_FT_INJ_BIT=0 (A[0][0] of insn0)
    """
    case = Case("inj_rs", "ov_pair_diff", 16, 16, 4, seed=96)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    assert not tr.drains and not tr.rollbacks, "unexpectedly detected"
    rows = _sdc_rows(case, outs)
    assert rows == [0], f"expected SDC in row 0 only, got rows {rows}"
    assert np.array_equal(outs[1], case.expected()[1]), "tile of insn1 must be intact"
    info("[inj_rs] SDC in tile 0 row 0, no mismatch, no rollback")


@coralflow_test
async def vme_ft_inj_rs_mid_test(fixture):
    """Contrast: RS entry flipped between g0p0 and g0p1 (replay source).

    The copies differ, so it is detected and rolled back, but the replay
    reads the corrupted entry for both copies and commits the wrong row.
    +VME_FT_INJ_SITE=rs_mid +VME_FT_INJ_N=1 +VME_FT_INJ_BIT=0
    """
    case = Case("inj_rs_mid", "ov_pair_diff", 16, 16, 4, seed=97)
    tr, outs, _ = await _run(fixture, case)
    _log_key_events(case, tr)
    _check_trace(case, tr)
    assert len(tr.drains) == 1 and len(tr.rollbacks) == 1, "expected one detection"
    rows = _sdc_rows(case, outs)
    assert rows == [0], f"expected SDC in row 0 only, got rows {rows}"
    info("[inj_rs_mid] detected (1 rollback), then SDC in row 0 from the replay")


@coralflow_test
async def vme_ft_inj_fp_replay_test(fixture):
    """fp32 replay must not report flags of elements it does not commit.

    C is near the fp32 max so C + A*B is finite but adding A*B twice
    overflows. insn0 fails in group 1 (block 0); on the replay the group-0
    elements are done and recomputed from the already updated C, so their
    adder overflows. Those elements are not committed, so their OF must not
    reach fflags; the result and fflags (0) must equal the fault-free run.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_BLK=0 +VME_FT_INJ_GRP=1
    """
    a = np.ones((3, TE), np.float32)
    b = np.full(TE, np.float32(1.0e38), np.float32)
    c = np.full((3, TE * TE), np.float32(2.0e38), np.float32)
    case = Case("inj_fp_replay", "ov_fp_pair", 16, 16, 1, fp=True,
                a=a.view(np.uint8), b=b.view(np.uint8), c=c.view(np.uint32))
    with np.errstate(over="ignore"):
        tr, outs, fflags = await _run(fixture, case)
        _log_key_events(case, tr)
        _check_trace(case, tr)
        assert len(tr.rollbacks) == 1
        _check_values(case, outs)
    assert fflags == 0, f"spurious fflags 0x{fflags:x} after replay"
    info("[inj_fp_replay] 1 rollback, values 3.0e38, fflags=0x%x", fflags)


@coralflow_test
async def vme_ft_inj_trap_fe_test(fixture):
    """A normal frontend trap while a VME instruction is failing its retries.

    insn0 (vtmmu) fails every attempt and is retrying when a younger vector
    instruction (illegal vwaddu.vx, reaches RvvFrontEnd after a divide) traps
    in the frontend. The frontend trap takes the official path: it is offered
    on trap_valid_o with cause 0 and is the only trap line. It is never taken
    by the scalar core, because the older VME instruction never retires: no
    flush follows, and the FT side is not cleaned up by one. insn0's retries
    still exhaust and are reported with cause 2, after the frontend trap was
    offered, and insn0 never retires.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_ATT=max(RETRY_MAX,1)
    """
    retry_max = _rtl_retry_max()
    nfail = max(retry_max, 1)
    case = Case("inj_trap_fe", "ov_trap_fe", 16, 16, 4, seed=72)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=2)
    _log_key_events(case, tr)
    assert not tr.errors, "trace violations:\n  " + "\n  ".join(tr.errors[:20])
    allins = tr.insns + tr.flushed_insns
    assert len(allins) == 1, allins
    i0 = allins[0]
    fe = [(t, f, r) for t, f, r in tr.l1_traps if f["source"] == "frontend"]
    info("[inj_trap_fe] insn0 tag=%d; L1 traps: %s; FT reports: %s", i0.tag,
         "; ".join(r for _, _, r in tr.l1_traps),
         "; ".join(r for _, _, r in tr.errs))
    assert len(fe) == 1, f"{len(fe)} frontend traps at L1"
    assert int(fe[0][1]["rob_tag"]) != i0.tag
    assert len(tr.l1_traps) == 1, f"{len(tr.l1_traps)} L1 traps: a failed check is not one"
    assert int(fe[0][1]["cause"]) == 0
    assert tr.drains and fe[0][0] > tr.drains[0][0], (
        "the frontend trap came before insn0's first failure; not the retry window")
    assert len(tr.drains) == nfail and len(tr.rollbacks) == nfail - 1
    assert len(tr.errs) == 1 and int(tr.errs[0][1]["cause"]) == 2, tr.errs
    assert fe[0][0] < tr.errs[0][0], "the frontend trap was not offered first"
    # the older VME instruction never retires, so the core never takes the
    # trap and nothing is flushed; the report is all the host gets
    assert not tr.flushes, tr.flushes
    assert i0.retired == 0
    info("[inj_trap_fe] frontend trap offered rob_tag=%s at %d; VME_FT_ERR cause=2 at %d; "
         "no flush, nothing taken", fe[0][1]["rob_tag"], fe[0][0], tr.errs[0][0])


# ---------------------------------------------------------------------------
# RS payload parity (VME_FT_RSPAR_ON, 05 M7): the same RS faults as the
# inj_rs / inj_rs_mid contrasts above, now caught when the corrupted entry is
# about to be read. Expected tags come from the inject lines, which log the
# uop as the dispatcher handed it over (before the flip).
# ---------------------------------------------------------------------------

def _rspar_cfg():
    with open(TRACE) as fh:
        for line in fh:
            if line.startswith("[VME_FT_CFG]") and "rspar=1" in line:
                return line.strip()
    raise AssertionError("no rspar=1 [VME_FT_CFG] line: not a VME_FT_RSPAR_ON build")


def _spec_count_only(tr, n_issued):
    """The only trace error allowed: SPEC entries the trap kept from issuing."""
    other = [e for e in tr.errors if f"{n_issued} PE instructions issued" not in e]
    assert not other, "trace violations:\n  " + "\n  ".join(other[:20])


def _rspar_trap_checks(case, tr, exp_tag):
    """One RS parity report attributed to exp_tag; returns its cycle.

    The report stops issue and sets the host's cause 3. It is not a trap: no
    L1 trap line and no flush follow it, and nothing older than the failing
    entry is affected.
    """
    assert len(tr.traps) == 1, f"{len(tr.traps)} VME_FT_TRAP lines"
    trap_t, trap, _ = tr.traps[0]
    assert trap["cause"] == "rspar", trap
    req = [(t, f) for t, f, _ in tr.rspar if f["err_req"] == "1"]
    assert req, "no error request from the RS"
    assert int(trap["cyc"]) == int(req[0][1]["cyc"]) + 1, (trap, req[0])
    assert len(tr.errs) == 1 and int(tr.errs[0][1]["cause"]) == 3, tr.errs
    assert not tr.l1_traps and not tr.flushes, (tr.l1_traps, tr.flushes)
    info("[%s] report: %s", case.name, tr.errs[0][2])
    return int(trap["cyc"])


def _no_trace_of(tr, tag, what):
    """No PE instruction with this tag compared, committed, passed or retired.

    (Tags are reused, so misc retires with the same tag are not counted.)
    """
    for t, kind, f, raw in tr.events:
        k = kind.replace("VME_FT_", "").replace("VME_RT_", "")
        if k in ("COMMIT", "MISMATCH", "PASS") and int(f["tag"]) == tag:
            raise AssertionError(f"{what}: {raw}")
        if k == "HANDSHAKE" and int(f["rob_tag"]) == tag and f.get("isPe") == "1":
            raise AssertionError(f"{what} retired: {raw}")


@coralflow_test
async def vme_ft_inj_rs_par_test(fixture):
    """RS payload flipped right after it is stored, before the first issue.

    Same fault as vme_ft_inj_rs_test (insn0 lane 0, vs2 bit 0, seed 96), with
    RS parity: the parity was generated from the uop as pushed, so the stored
    entry fails it. insn0 is the oldest RS entry, so its first read (g0p0,
    attempt 0) is blocked and the trap is raised at once with the tag the
    dispatcher gave it. Nothing of insn0 is ever accepted: no issue, no
    compare, no tile write, no retire; insn1 behind it is not issued either.
    +VME_FT_INJ_SITE=rs +VME_FT_INJ_N=1 +VME_FT_INJ_BIT=0
    """
    case = Case("inj_rs_par", "ov_pair_diff", 16, 16, 4, seed=96)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=3)
    info("[%s] %s", case.name, _rspar_cfg())
    _log_key_events(case, tr)
    _spec_count_only(tr, 0)
    assert len(tr.injects) == 1, f"{len(tr.injects)} injections"
    inj = tr.injects[0][1]
    assert inj["site"] == "rs" and int(inj["lane"]) == 0
    tag = int(inj["tag"])
    assert not tr.insns and not tr.flushed_insns, "a PE instruction issued"
    assert not tr.drains and not tr.rollbacks and not tr.mismatches
    first = tr.rspar[0][1]
    assert int(first["lanes"], 2) & 1 and first["read"] == "g0p0" and first["att"] == "0", first
    assert int(first["lane0_tag"]) == tag
    _rspar_trap_checks(case, tr, tag)
    _no_trace_of(tr, tag, "the corrupted instruction")
    info("[%s] stored-payload flip of tag %d caught at its first read (g0p0, att 0): "
         "%s", case.name, tag, tr.rspar[0][2])
    assert [int(f["cause"]) for _, f, _ in tr.errs] == [3], tr.errs
    assert tr.host["ft_cause"] == 3, tr.host
    stuck = await _host_stuck_reset_rerun(fixture, case, 3)
    info("[%s] host ft_cause=3 (VME RS parity); handler %s; core reset cleared it, "
         "next task ran", case.name, "stuck (not halted)" if stuck else "halted")


@coralflow_test
async def vme_ft_host_fe_trap_test(fixture):
    """A non-FT trap only: the host sees fault, and ft_cause stays 0.

    ov_trap_fe without injection: the matmul passes, the illegal vector op
    traps in RvvFrontEnd, the default handler reaches ebreak.
    """
    case = Case("host_fe_trap", "ov_trap_fe", 16, 16, 4, seed=72)
    tr, _, _ = await _run(fixture, case, timeout=20000)
    _log_key_events(case, tr)
    assert [(f["source"], int(f["cause"])) for _, f, _ in tr.l1_traps] == [("frontend", 0)], (
        tr.l1_traps)
    assert tr.host["halted"] == 1 and tr.host["fault"] == 1 and tr.host["ft_cause"] == 0, tr.host
    info("[host_fe_trap] frontend trap: halted=1 fault=1 ft_cause=0")


@coralflow_test
async def vme_ft_inj_two_traps_test(fixture):
    """Two FT errors in one task: the first cause is kept.

    ov_trap_rvv with the VME matmul failing every attempt (insn0, VME
    retries) and RVV injection on every comparison, so the younger vadd.vx
    exhausts its RVV retries too. Both are reported ([VME_FT_ERR], one per
    source) with no trap and no flush in between; the host must read the
    cause of whichever was reported first.
    +VME_FT_INJ_SITE=p1 +VME_FT_INJ_INSN=1 +VME_FT_INJ_ATT=3
    +RVV_FT_INJ_N=1 +RVV_FT_INJ_PERSIST=1
    """
    case = Case("inj_two_traps", "ov_trap_rvv", 16, 16, 4, seed=73)
    # Both sources fail in this one; which one reports first is not fixed by
    # the program, so both codes are accepted as the first nonzero value.
    # The point of the case is that the second one does not replace it.
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=(1, 2), settle=6000)
    _log_key_events(case, tr)
    ft = [(t, f["source"], int(f["cause"])) for t, f, _ in tr.errs if int(f["cause"])]
    info("[inj_two_traps] FT reports (time, source, cause): %s", ft)
    assert len(ft) >= 2 and {c for _, _, c in ft[:2]} == {1, 2}, ft
    assert not tr.l1_traps and not tr.flushes, (tr.l1_traps, tr.flushes)
    first = ft[0][2]
    assert tr.host["ft_cause"] == first, (tr.host, ft)
    stuck = await _host_stuck_reset_rerun(fixture, case, first)
    info("[inj_two_traps] first %s (cause %d), then %s (cause %d): host keeps %d; handler %s",
         ft[0][1], ft[0][2], ft[1][1], ft[1][2], first,
         "stuck (not halted)" if stuck else "halted")


@coralflow_test
async def vme_ft_inj_rs_mid_par_test(fixture):
    """RS entry flipped at the edge that accepts g0p0, caught at g0p1.

    Same fault as vme_ft_inj_rs_mid_test (seed 97). g0p0 of insn0 read the
    good entry and was accepted (ISSUE, cycle X); the flip lands at the end
    of cycle X, so the next read of that entry is g0p1 in cycle X+1. With
    parity that read is blocked: g0p1 never enters the array, so there is no
    compare, no mismatch, no rollback and no replay of the bad entry. The
    trap follows in X+2 with insn0's tag; the lone g0p0 never commits.
    +VME_FT_INJ_SITE=rs_mid +VME_FT_INJ_N=1 +VME_FT_INJ_BIT=0
    """
    case = Case("inj_rs_mid_par", "ov_pair_diff", 16, 16, 4, seed=97)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=3)
    info("[%s] %s", case.name, _rspar_cfg())
    _log_key_events(case, tr)
    _spec_count_only(tr, 1)
    assert len(tr.injects) == 1, f"{len(tr.injects)} injections"
    inj = tr.injects[0][1]
    assert inj["site"] == "rs_mid"
    tag = int(inj["tag"])
    assert len(tr.insns) == 1 and not tr.flushed_insns
    i0 = tr.insns[0]
    assert i0.tag == tag and [a for _, _, a in i0.issues] == [0], i0.issues
    x = i0.first_issue_cyc
    assert int(inj["cyc"]) == x, f"inject at cyc {inj['cyc']}, g0p0 accepted at {x}"
    first = tr.rspar[0][1]
    assert int(first["cyc"]) == x + 1, f"first blocked read at {first['cyc']}, expected {x + 1}"
    assert first["read"] == "g0p1" and first["att"] == "0" and int(first["lanes"], 2) & 1, first
    assert first["err_req"] == "1" and int(first["off"]) == 0
    trap_cyc = _rspar_trap_checks(case, tr, tag)
    assert trap_cyc == x + 2
    assert not tr.drains and not tr.rollbacks and not tr.mismatches, "g0p1 reached the compare"
    _no_trace_of(tr, tag, "the corrupted instruction")
    info("[%s] g0p0 accepted cyc=%d (tag %d), entry flipped at that edge, g0p1 read "
         "blocked cyc=%d, trap cyc=%d", case.name, x, tag, x + 1, trap_cyc)


@coralflow_test
async def vme_ft_inj_rs_tag_par_test(fixture):
    """The flip hits the rob_tag field of insn0's first uop.

    The payload now names another instruction (tag ^ 1); parity covers that
    field, so the entry fails at its first read and is never issued under
    either tag. The report itself carries no tag any more (there is no tag
    copy to compare against); the trace names the head instruction the block
    applies to, which is insn0.
    +VME_FT_INJ_SITE=rs +VME_FT_INJ_N=1 +VME_FT_INJ_FIELD=tag +VME_FT_INJ_BIT=0
    """
    case = Case("inj_rs_tag_par", "ov_pair_diff", 16, 16, 4, seed=98)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=3)
    _log_key_events(case, tr)
    _spec_count_only(tr, 0)
    inj = tr.injects[0][1]
    assert inj["field"] == "tag" and int(inj["bit"]) == 0
    tag = int(inj["tag"])
    first = tr.rspar[0][1]
    assert int(first["lane0_tag"]) == tag ^ 1, f"payload tag {first['lane0_tag']}, expected {tag ^ 1}"
    assert not tr.insns and not tr.flushed_insns
    _rspar_trap_checks(case, tr, tag)
    _no_trace_of(tr, tag, "the corrupted instruction")
    _no_trace_of(tr, tag ^ 1, "the tag the payload names")
    info("[%s] payload rob_tag %d, head (reported) tag %d", case.name, tag ^ 1, tag)


@coralflow_test
async def vme_ft_inj_rs_young_par_test(fixture):
    """A younger instruction's stored entry is bad while an older one runs.

    insn1's uop 2 (vs1 bit 5) is stored corrupted. insn0 issues normally;
    when insn1 comes into the view (off=4) its read is blocked, but insn0 is
    still unchecked, so no trap yet. insn0 compares, commits its whole tile
    once, passes and retires; only then (off=0) the trap is raised with
    insn1's tag. insn1 never issues.
    +VME_FT_INJ_SITE=rs +VME_FT_INJ_N=2 +VME_FT_INJ_LANE=2 +VME_FT_INJ_FIELD=vs1 +VME_FT_INJ_BIT=5
    """
    case = Case("inj_rs_young_par", "ov_pair_diff", 16, 16, 4, seed=99)
    tr, _, _ = await _run(fixture, case, timeout=20000, wait_halt=False,
                          expect_cause=3)
    _log_key_events(case, tr)
    _spec_count_only(tr, 1)
    inj = tr.injects[0][1]
    t1 = int(inj["tag"])
    assert len(tr.insns) == 1, tr.insns
    i0 = tr.insns[0]
    assert i0.tag != t1 and i0.att == 0 and i0.pass_cyc is not None
    assert i0.retired == 1, f"insn0 retired {i0.retired} times"
    assert len(i0.committed) == 256
    first = tr.rspar[0][1]
    assert int(first["off"]) == 4 and first["err_req"] == "0" and first["wide"] == "1", first
    assert int(first["lanes"], 2) == 0b0100, first
    assert int(first["cyc"]) < i0.pass_cyc, "insn1 was not blocked while insn0 was in flight"
    req = [f for _, f, _ in tr.rspar if f["err_req"] == "1"]
    assert int(req[0]["cyc"]) > i0.pass_cyc, "reported before insn0 passed"
    _rspar_trap_checks(case, tr, t1)
    _no_trace_of(tr, t1, "the corrupted younger instruction")
    assert not tr.flushes, "an FT error must not flush"
    info("[%s] insn1 (tag %d) blocked from cyc %s with insn0 (tag %d) in flight; insn0 "
         "pass cyc=%d, retired; report request cyc=%s", case.name, t1, first["cyc"],
         i0.tag, i0.pass_cyc, req[0]["cyc"])


if __name__ == "__main__":
    coralflow_main()
