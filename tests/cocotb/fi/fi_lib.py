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
"""One gate-level fault trial on a frozen 06 netlist (06 M4, M5).

Workload vme_m4 (M4 pilot) runs the first case of the official
vme_matmul_int8_test (vtmmu mt0, 16x16, tk=3, vtzero init, operands from its
rng seed 42) with the official code unchanged; only run_to_halt is
replaced. The M5 workloads (fi_workloads.py: vme_gemm, rvv_mm) load their
program and operands, then run the same loop. Either way:

  execute_from(entry)                       cycle 0 = first rising edge after
  | main loop: every rising edge, ReadOnly    the host's start write returns
  |   sample io_halted, FT correction monitors (production FT netlist)
  | injector: at rising edge `cycle`
  |   SEU  next falling edge: the UDP state of the flop flipped through its
  |        private async clear/preset net (1 ps force, then release)
  |   SET  edge + offset_ps: Force(~v) on the cell's output pin;
  |        edge + offset_ps + width_ps: Release
  | poller: host status word +0x8 over AXI every POLL_CYCLES
  until io_halted or the cycle budget (TIMEOUT_FACTOR x fault-free cycles)
  then: final status read, the output buffer read over AXI, element compare
  with the numpy reference.
Fault-free runs can also count execution-unit activity (ActivityMonitor).

The host status word is the only detection criterion (fault or nonzero
ft_cause). Netlist signals are read for injection evidence and FT
correction events only.
"""

import importlib.util
import json
import os
import time
import traceback

import cocotb
from cocotb.handle import Force, Immediate, Release
from cocotb.simtime import get_sim_time
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge, Timer, with_timeout
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles

from fi_classify import classify

CSR_STATUS = 0x8  # [0] halted, [1] fault, [3:2] ft_cause
POLL_CYCLES = 20
TIMEOUT_FACTOR = 3
NATURAL_CYCLES = 4      # SEU: cycles after the flip checked for flop behaviour (D->Q or hold)
FT_DRAIN = 1            # zvt_ft state encoding (zvt_ft.sv)
RVV_ROB = 16
BE = "core/rvvCore/rvvCoreWrapper/core/backend"


def info(fmt, *args):
    print("[fi] " + (fmt % args if args else fmt), flush=True)


# ---------------------------------------------------------------------------
# Liberty function evaluation (release evidence for SETs)
# ---------------------------------------------------------------------------
class _Expr:
    """Liberty function: ! and ' (not), ^ (xor), & * space (and), | + (or)."""

    def __init__(self, text):
        self.toks = self._lex(text)
        self.i = 0
        self.tree = self._or()
        assert self.i == len(self.toks), f"trailing tokens in {text!r}"

    @staticmethod
    def _lex(s):
        toks, i = [], 0
        while i < len(s):
            c = s[i]
            if c.isspace():
                i += 1
            elif c in "!'^&*|+()":
                toks.append(c)
                i += 1
            else:
                j = i
                while j < len(s) and (s[j].isalnum() or s[j] in "_[]"):
                    j += 1
                assert j > i, f"bad char {c!r} in {s!r}"
                toks.append(s[i:j])
                i = j
        return toks

    def _peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def _or(self):
        n = self._and()
        while self._peek() in ("|", "+"):
            self.i += 1
            n = ("or", n, self._and())
        return n

    def _and(self):
        n = self._xor()
        while True:
            t = self._peek()
            if t in ("&", "*"):
                self.i += 1
            elif t is None or t in ("|", "+", ")", "^", "'"):
                return n
            n = ("and", n, self._xor())   # explicit or implicit (space) AND

    def _xor(self):
        n = self._un()
        while self._peek() == "^":
            self.i += 1
            n = ("xor", n, self._un())
        return n

    def _un(self):
        if self._peek() == "!":
            self.i += 1
            return ("not", self._un())
        t = self.toks[self.i]
        self.i += 1
        if t == "(":
            n = self._or()
            assert self.toks[self.i] == ")"
            self.i += 1
        else:
            n = ("lit", t)
        while self._peek() == "'":
            self.i += 1
            n = ("not", n)
        return n

    def names(self, n=None):
        n = self.tree if n is None else n
        if n[0] == "lit":
            return set() if n[1] in ("0", "1") else {n[1]}
        return set().union(*(self.names(c) for c in n[1:]))

    def eval(self, env, n=None):
        n = self.tree if n is None else n
        k = n[0]
        if k == "lit":
            return int(n[1]) if n[1] in ("0", "1") else env[n[1]]
        if k == "not":
            return 1 - self.eval(env, n[1])
        a, b = self.eval(env, n[1]), self.eval(env, n[2])
        return {"and": a & b, "or": a | b, "xor": a ^ b}[k]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def hpath(dut, path):
    h = dut
    for p in path.split("/"):
        h = h._id(p, extended=False)
    return h


def bit(h):
    s = str(h.value)
    return int(s) if s in ("0", "1") else s


async def read_status(fixture):
    raw = await fixture.core_mini_axi.read_csr(CSR_STATUS)
    v = int(np.asarray(raw, dtype=np.uint8).view(np.uint32)[0])
    return dict(raw=v, halted=v & 1, fault=(v >> 1) & 1, ft_cause=(v >> 2) & 3)


def sim_precision_ps():
    from cocotb import simulator
    return 10.0 ** (simulator.get_precision() + 12)


def load_vme_bench(modname="vme_test_bench_fi"):
    path = runfiles.Create().Rlocation("coralnpu_hw/tests/cocotb/vme_test/vme_test_bench.py")
    assert path and os.path.exists(path), "vme_test_bench.py not in runfiles"
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _StopAfterFirstCase(Exception):
    pass


# ---------------------------------------------------------------------------
# FT correction-event monitor (production FT netlist only)
# ---------------------------------------------------------------------------
class CorrMonitor:
    """Successful-correction precursors, sampled once per cycle.

    VME: zvt_ft.rollback_o pulse with zvt_ft in FT_DRAIN the cycle before,
         i.e. a failed check (fail_now) that had retries left and rewound.
    RVV: rvv_backend_ft retry[e] counts up by one and pend[e] becomes 2 on
         the same edge, i.e. a mismatch that replays both copies.
    zvt_ft.ft_mismatch_o has no load in the netlist (DC left it dangling),
    so it is not used.
    """

    def __init__(self, dut):
        self.ok = True
        try:
            ft = hpath(dut, BE + "/vme/u_zvt_ft")
            self.rb = ft.rollback_o
            self.st = [ft._id(f"state_reg_{i}_", extended=False).Q for i in range(2)]
            u = hpath(dut, BE + "/u_ft")
            self.retry = [[u._id(f"retry_reg_{e}__{b}_", extended=False).Q for b in range(2)]
                          for e in range(RVV_ROB)]
            self.pend = [[u._id(f"pend_reg_{e}__{b}_", extended=False).Q for b in range(2)]
                         for e in range(RVV_ROB)]
        except AttributeError:
            self.ok = False
        self.prev = None
        self.vme = []
        self.rvv = []

    @staticmethod
    def _v(bits):
        v = 0
        for i, h in enumerate(bits):
            b = bit(h)
            if b not in (0, 1):
                return None
            v |= b << i
        return v

    def sample(self, cyc):
        if not self.ok:
            return
        st = self._v(self.st)
        rb = bit(self.rb)
        retry = [self._v(r) for r in self.retry]
        pend = [self._v(p) for p in self.pend]
        if self.prev is not None:
            pst, pretry = self.prev
            if rb == 1 and pst == FT_DRAIN:
                self.vme.append(cyc)
            for e in range(RVV_ROB):
                if (retry[e] is not None and pretry[e] is not None and retry[e] == pretry[e] + 1
                        and pend[e] == 2):
                    self.rvv.append((cyc, e))
        self.prev = (st, retry)


# ---------------------------------------------------------------------------
# Execution-unit activity (fault-free runs: which unit a workload exercises)
# ---------------------------------------------------------------------------
# name: (instance under BE, port[, qualifying ready port]). Ports of the
# hierarchical instances, present in both netlists.
ACTIVITY_PORTS = {
    "vme_pe_cmd_accept": ("vme/zvtPeArray", "peCmdVld", "peCmdRdy"),
    "vme_pe_busy": ("vme/zvtPeArray", "busy", None),
    "vme_pe_mt_write": ("vme/zvtPeArray", "writeEn", None),
    "vme_pe_retire": ("vme/zvtPeArray", "peRtVld", None),
    "rvv_alu_result": ("u_alu", "result_valid", "result_ready"),
    "rvv_mul_result": ("u_mulmac", "res_valid_ex2rob", "res_ready_rob2ex"),
    "rvv_pmtrdt_result": ("u_pmtrdt", "result_valid_ex2rob", "result_ready_rob2ex"),
    "rvv_lsu_result": ("u_lsu_remap", "result_valid", "result_ready"),
    "rvv_vrf_write": ("u_vrf", "rt2vrf_wr_valid", None),
}


class ActivityMonitor:
    """Per port, bit by bit (a netlist port can have undriven bits, which
    read as z): a bit is an event when it is 1 and its ready bit, where one
    is given, is 1 too. Kept: cycles with at least one event, events summed
    over cycles, first and last active cycle, and the bits that were never
    0/1 (undriven in the netlist)."""

    def __init__(self, dut):
        self.h = {}
        for name, (inst, port, rdy) in ACTIVITY_PORTS.items():
            i = hpath(dut, f"{BE}/{inst}")
            self.h[name] = (i._id(port, extended=False),
                            i._id(rdy, extended=False) if rdy else None)
        self.stats = {n: dict(cycles=0, events=0, first=None, last=None, width=None,
                              nonbinary_bits=None, valid_cycles=0, valid_events=0,
                              ready_nonbinary_cycles=0) for n in self.h}
        self._nb = {n: None for n in self.h}

    def sample(self, cyc):
        for n, (v, r) in self.h.items():
            vs = str(v.value)
            rs = str(r.value) if r is not None else "1" * len(vs)
            s = self.stats[n]
            nb = {i for i, c in enumerate(vs) if c not in "01"}
            self._nb[n] = nb if self._nb[n] is None else (self._nb[n] & nb)
            hit = sum(1 for a, b in zip(vs, rs) if a == "1" and b == "1")
            vhit = vs.count("1")
            if vhit:
                s["valid_cycles"] += 1
                s["valid_events"] += vhit
            if any(c not in "01" for c in rs):
                s["ready_nonbinary_cycles"] += 1
            if hit:
                s["cycles"] += 1
                s["events"] += hit
                s["first"] = cyc if s["first"] is None else s["first"]
                s["last"] = cyc
            s["width"] = len(vs)
            # bit positions as LSB = 0 (the string is MSB first)
            s["nonbinary_bits"] = sorted(len(vs) - 1 - i for i in self._nb[n])


# ---------------------------------------------------------------------------
# Injectors
# ---------------------------------------------------------------------------
def _cell_net(cell, *names):
    """First of `names` that exists inside the library cell instance."""
    for n in names:
        try:
            return n, cell._id(n, extended=False)
        except AttributeError:
            continue
    raise AttributeError(f"none of {names} in {cell._path}")


async def inject_seu(dut, clk, spec, rec, simulate=None):
    """Flip the stored state of a flip-flop once, at the falling edge after
    rising edge `cycle`; afterwards the flop follows its own D and CP, which
    is checked on the next NATURAL_CYCLES cycles.

    The state is the sequential UDP tsmc_dff inside the cell (output Q_buf,
    Q = buf/not of it). A VPI write of the Q_buf net does not change the
    UDP's internal state: the written value then stays on the net until the
    UDP's own output next changes, so a flop whose D equals its old state
    keeps the flipped value past clock edges. The state is therefore set
    through the UDP's asynchronous inputs, using the cell's private nets
    (never its CDN port, which is shared with other flops): clear via CDN_i
    (cells with a CDN pin) or the internal pull-up CDN, preset via SDN_i or
    the internal pull-up SDN. The net is forced low for 1 ps and released;
    the UDP ignores the rising edge of the release, so its state stays
    flipped and nothing remains forced.
    simulate="noop": nothing is written (inject_fail check).
    simulate="deposit_only": the old Q_buf net write (negative control)."""
    cell = hpath(dut, spec["instance"])
    await FallingEdge(clk)
    pre = dict(q_buf=bit(cell.Q_buf), d=bit(cell.D))
    qpin = "Q" if hasattr(cell, "Q") else "QN"
    pre["out"] = bit(cell._id(qpin, extended=False))
    rec["inj_ns"] = get_sim_time("ns")
    rec["inj_pre"] = pre
    if pre["q_buf"] not in (0, 1):
        rec["inject_effective"] = False
        rec["inj_note"] = f"stored state is {pre['q_buf']}, cannot flip"
        return
    new = 1 - pre["q_buf"]
    if simulate == "noop":
        rec["inj_method"] = "none (simulated)"
    elif simulate == "deposit_only":
        cell.Q_buf.value = Immediate(new)
        rec["inj_method"] = "Q_buf net write (negative control)"
    else:
        name, net = (_cell_net(cell, "CDN_i", "CDN") if new == 0 else
                     _cell_net(cell, "SDN_i", "SDN"))
        net.value = Force(0)
        await Timer(1, unit="ps")
        net.value = Release()
        rec["inj_method"] = f"{name} forced 0 for 1 ps, released"
    await ReadOnly()
    post = dict(q_buf=bit(cell.Q_buf), out=bit(cell._id(qpin, extended=False)))
    rec["inj_post"] = post
    want_out = new if qpin == "Q" else 1 - new
    rec["inject_effective"] = (post["q_buf"] == new and post["out"] == want_out)
    # natural evolution: over the next io_aclk cycles the flop behaves as a
    # flop again -- if its own CP rose (CP may be a gated clock), Q_buf is the
    # D it saw before the edge; if CP did not rise, Q_buf holds. D and CP are
    # read in ReadOnly after the falling edge, Q_buf and CP after the rising.
    nat = []
    d_before, cp_before, q_before = bit(cell.D), bit(cell.CP), bit(cell.Q_buf)
    for _ in range(NATURAL_CYCLES):
        await RisingEdge(clk)
        await ReadOnly()
        cp_after, q_after = bit(cell.CP), bit(cell.Q_buf)
        rose = cp_before == 0 and cp_after == 1
        nat.append(dict(d=d_before, cp_rose=rose, q_before=q_before, q_after=q_after,
                        ok=q_after == (d_before if rose else q_before)))
        await FallingEdge(clk)
        await ReadOnly()
        d_before, cp_before, q_before = bit(cell.D), bit(cell.CP), bit(cell.Q_buf)
    rec["seu_natural"] = nat
    rec["seu_natural_ok"] = all(n["ok"] for n in nat)


async def inject_set(dut, clk, spec, rec, edge_ps, simulate=None):
    """Force one output pin of a combinational cell to the opposite value for
    width_ps, starting offset_ps after rising edge `cycle`; then release it
    and check it returns to the value the cell drives (its Liberty function
    of the current inputs)."""
    cell = hpath(dut, spec["instance"])
    node = cell._id(spec["pin"], extended=False)
    fn = _Expr(spec["pin_function"]) if spec.get("pin_function") else None
    ins = {n: cell._id(n, extended=False) for n in (fn.names() if fn else ())}

    def driven():
        if fn is None:
            return None
        env = {}
        for n, h in ins.items():
            b = bit(h)
            if b not in (0, 1):
                return None
            env[n] = b
        return fn.eval(env)

    off, width = int(spec["set_offset_ps"]), int(spec["set_width_ps"])
    await Timer(off, unit="ps")
    t_start = get_sim_time("ps")
    v = bit(node)
    f_pre = driven()
    rec["inj_ns"] = t_start / 1000.0
    rec["inj_pre"] = dict(node=v, f=f_pre)
    if v not in (0, 1):
        rec["inject_effective"] = False
        rec["inj_note"] = f"node is {v}, cannot invert"
        return
    forced = v if simulate == "noop" else 1 - v
    node.value = Force(forced)
    await ReadOnly()
    during = bit(node)
    await Timer(width, unit="ps")
    t_end = get_sim_time("ps")
    during_end = bit(node)
    node.value = Release()
    await ReadOnly()
    after = bit(node)
    f_after = driven()
    rec["inj_post"] = dict(node_forced=during, node_before_release=during_end,
                           node_after_release=after, f_after=f_after)
    rec["set_window_ps"] = (t_start, t_end)
    rec["set_edges_covered"] = sum(1 for e in edge_ps if t_start < e < t_end)
    rec["inject_effective"] = (during == 1 - v and during_end == 1 - v)
    rec["set_release_ok"] = (f_after is not None and after == f_after)
    rec["set_f_pre_ok"] = (f_pre is not None and f_pre == v)


# ---------------------------------------------------------------------------
# The trial
# ---------------------------------------------------------------------------
class _TrialProxy:
    """Fixture proxy handed to the official vme_matmul_int8_test: forwards
    everything, replaces run_to_halt with the injected run, records the
    first case's output compare, then stops the test."""

    def __init__(self, fixture, trial):
        self._f = fixture
        self._t = trial

    def __getattr__(self, name):
        return getattr(self._f, name)

    async def run_to_halt(self, timeout_sec=None, timeout_cycles=None):
        return await self._t.run(self._f)

    async def read(self, symbol, *args, **kwargs):
        t = self._t
        if t.rec.get("halted") or t.rec.get("timeout"):
            try:
                return await with_timeout(self._f.read(symbol, *args, **kwargs),
                                          t.axi_timeout_ns, "ns")
            except Exception as e:  # core wedged: the output cannot be read
                t.rec["output_read"] = False
                t.rec["output_note"] = f"{type(e).__name__}: {e}"
                raise _StopAfterFirstCase()
        return await self._f.read(symbol, *args, **kwargs)


class Trial:

    def __init__(self, dut, spec, golden_cycles=None, budget=None, probes=(), simulate=None,
                 activity=False):
        self.dut = dut
        self.activity = ActivityMonitor(dut) if activity else None
        self.clk = dut.io_aclk
        self.spec = spec
        self.golden_cycles = golden_cycles
        self.budget = budget or (TIMEOUT_FACTOR * golden_cycles if golden_cycles else 20000)
        self.probes = list(probes)
        self.simulate = simulate
        self.t_created = time.time()
        self.rec = dict(spec)
        self.rec.update(budget_cycles=self.budget, golden_cycles=golden_cycles,
                        timeout_factor=TIMEOUT_FACTOR, poll_cycles=POLL_CYCLES)
        self.trace = []           # per-cycle probe values
        self.axi_timeout_ns = 4000 * 1.25
        self.poll_dead = False

    async def _poller(self, fixture):
        while not self._stop:
            try:
                st = await with_timeout(read_status(fixture), self.axi_timeout_ns, "ns")
            except Exception as e:  # noqa: BLE001 -- a wedged host port ends polling
                self.rec["poll_note"] = f"poll {self.rec['polls']}: {type(e).__name__}: {e}"
                self.poll_dead = True
                return
            self.rec["polls"] += 1
            if (st["fault"] or st["ft_cause"]) and self.rec.get("first_detect") is None:
                self.rec["first_detect"] = dict(cycle=self._cyc, ns=get_sim_time("ns"), **st)
            for _ in range(POLL_CYCLES):
                if self._stop:
                    break
                await RisingEdge(self.clk)

    async def _inject(self, edge_ps):
        spec = self.spec
        model = spec.get("fault_model", "NONE")
        try:
            for _ in range(int(spec["cycle"]) + 1):
                await RisingEdge(self.clk)
            if model == "SEU":
                await inject_seu(self.dut, self.clk, spec, self.rec, self.simulate)
            elif model == "SET":
                await inject_set(self.dut, self.clk, spec, self.rec, edge_ps, self.simulate)
            else:
                raise ValueError(f"fault model {model!r}")
        except Exception as e:  # noqa: BLE001 -- e.g. no such instance: sim_fail record
            self.rec["sim_error"] = f"injector: {type(e).__name__}: {e}"
            self.rec.setdefault("inject_effective", False)
            return
        self.rec["inj_done"] = True

    async def run(self, fixture):
        rec = self.rec
        dut, clk = self.dut, self.clk
        core = fixture.core_mini_axi
        corr = CorrMonitor(dut)
        rec["corr_monitor"] = corr.ok
        rec["wall_to_exec_s"] = round(time.time() - self.t_created, 3)
        await core.execute_from(fixture.entry_point)
        t_exec = time.time()
        self._cyc = 0
        self._stop = False
        rec["polls"] = 0
        rec["first_detect"] = None
        edge_ps = []
        inj = None
        if rec.get("fault_model", "NONE") != "NONE":
            inj = cocotb.start_soon(self._inject(edge_ps))
        poll = cocotb.start_soon(self._poller(fixture))
        t_start_ns = None
        halted = False
        cyc = 0
        while True:
            await RisingEdge(clk)
            edge_ps.append(get_sim_time("ps"))
            if t_start_ns is None:
                t_start_ns = edge_ps[0] / 1000.0
            await ReadOnly()
            self._cyc = cyc
            corr.sample(cyc)
            if self.activity is not None:
                self.activity.sample(cyc)
            if self.probes:
                self.trace.append([bit(p) for p in self.probes])
            if bit(dut.io_halted) == 1:
                halted = True
                break
            if cyc + 1 >= self.budget:
                break
            cyc += 1
        rec["exec_start_ns"] = t_start_ns
        rec["clock_period_ps"] = edge_ps[1] - edge_ps[0] if len(edge_ps) > 1 else None
        rec["clock_period_ps_max_dev"] = (max(abs((b - a) - rec["clock_period_ps"])
                                              for a, b in zip(edge_ps, edge_ps[1:]))
                                          if len(edge_ps) > 2 else None)
        rec["sim_precision_ps"] = sim_precision_ps()
        rec["halted"] = halted
        rec["halt_cycle"] = cyc if halted else None
        rec["timeout"] = not halted
        rec["cycles_run"] = cyc + 1
        rec["wall_run_s"] = round(time.time() - t_exec, 3)
        self._stop = True
        await RisingEdge(clk)
        if inj is not None and not inj.done():
            inj.cancel()
            rec.setdefault("inj_note", "injection time not reached before the run ended")
            rec.setdefault("inject_effective", False)
        await poll
        st = None
        if self.poll_dead:
            rec["status_note"] = "host port wedged during polling; no final read"
        else:
            try:
                st = await with_timeout(read_status(fixture), self.axi_timeout_ns, "ns")
            except Exception as e:  # noqa: BLE001
                rec["status_note"] = f"{type(e).__name__}: {e}"
        rec["status_final"] = st
        fd = rec["first_detect"]
        rec["det_fault"] = int(bool((st and st["fault"]) or (fd and fd["fault"])))
        rec["det_ft_cause"] = (st["ft_cause"] if st and st["ft_cause"] else
                               (fd["ft_cause"] if fd else 0))
        rec["corr_vme"] = len(corr.vme)
        rec["corr_rvv"] = len(corr.rvv)
        rec["corr_events"] = dict(vme=corr.vme[:16], rvv=corr.rvv[:16])
        if self.activity is not None:
            rec["activity"] = self.activity.stats
        info("run ended: halted=%s cycles=%d status=%s first_detect=%s corr vme=%s rvv=%s",
             halted, cyc + 1, st, fd, corr.vme[:4], corr.rvv[:4])
        return cyc + 1


async def _run_workload(fixture, tr, workload):
    """06 M5 workloads (fi_workloads.py): load the program and operands over
    AXI, run, read the output over AXI (bounded: a wedged core cannot answer)
    and compare it with the numpy reference."""
    import fi_workloads
    rec = tr.rec
    w = fi_workloads.make(workload)
    rec["workload_case"] = w.describe()
    await w.load(fixture)
    await tr.run(fixture)
    try:
        actual = await with_timeout(w.read_output(fixture), tr.axi_timeout_ns, "ns")
    except Exception as e:  # noqa: BLE001 -- core wedged: the output cannot be read
        rec["output_read"] = False
        rec["output_note"] = f"{type(e).__name__}: {e}"
        return
    rec.update(fi_workloads.compare(actual, w.expected))


async def run_trial(fixture, spec, golden_cycles=None, budget=None, probes=(), simulate=None,
                    workload="vme_m4", activity=False):
    """Run one trial; returns the raw record with its category.

    workload: vme_m4 (the M4 pilot: first case of the official
    vme_matmul_int8_test) or a fi_workloads name (vme_gemm, rvv_mm)."""
    t0 = time.time()
    dut = fixture.core_mini_axi.dut
    tr = Trial(dut, spec, golden_cycles, budget, probes, simulate, activity)
    rec = tr.rec
    rec["workload"] = workload
    if workload != "vme_m4":
        try:
            await _run_workload(fixture, tr, workload)
        except Exception as e:  # noqa: BLE001 -- any failure is the sim_fail record
            rec["sim_error"] = f"{type(e).__name__}: {e}"
            rec["sim_traceback"] = traceback.format_exc()[-3000:]
        return _finish(rec, tr, t0)
    vtb = load_vme_bench()

    def capture(name, case, actual, expected):
        bad = np.argwhere(actual != expected)
        rec["output_read"] = True
        rec["output_mismatch"] = int(len(bad))
        rec["output_match"] = len(bad) == 0
        rec["output_first_bad"] = [[int(m), int(n), int(expected[m, n]), int(actual[m, n])]
                                   for m, n in bad[:4]]
        rec["workload_case"] = dict(case)
        raise _StopAfterFirstCase()

    vtb._check_matmul_result = capture
    try:
        await _original(vtb.vme_matmul_int8_test)(_TrialProxy(fixture, tr))
        raise AssertionError("vme_matmul_int8_test returned without running a case")
    except _StopAfterFirstCase:
        pass
    except Exception as e:  # noqa: BLE001 -- any failure is the sim_fail record
        rec["sim_error"] = f"{type(e).__name__}: {e}"
        rec["sim_traceback"] = traceback.format_exc()[-3000:]
    return _finish(rec, tr, t0)


def _finish(rec, tr, t0):
    rec.setdefault("output_read", False)
    rec.setdefault("output_match", None)
    if rec.get("fault_model", "NONE") == "NONE":
        rec["inject_effective"] = True     # fault-free reference: nothing to inject
    cat, both = classify(rec)
    rec["category"] = cat
    rec["detected_and_timeout"] = both
    rec["trial_wall_s"] = round(time.time() - t0, 3)
    rec["sim_end_ns"] = get_sim_time("ns")
    tr_out = dict(trace=tr.trace)
    info("RESULT %s: %s (detected_and_timeout=%s) inject_effective=%s output_match=%s "
         "det_fault=%s det_ft_cause=%s", rec.get("fault_id"), cat, both,
         rec.get("inject_effective"), rec.get("output_match"), rec.get("det_fault"),
         rec.get("det_ft_cause"))
    return rec, tr_out


def _original(test):
    """The coroutine behind a @coralflow_test (cocotb Test -> wrapper -> func)."""
    return test.func.__wrapped__


def write_result(rec, name=None):
    out = os.environ.get("FI_RESULT_DIR") or os.environ.get("TEST_UNDECLARED_OUTPUTS_DIR")
    if not out:
        return None
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"{name or rec.get('fault_id', 'trial')}.json")
    with open(path, "w") as fh:
        json.dump(rec, fh, indent=1, default=str)
    return path
