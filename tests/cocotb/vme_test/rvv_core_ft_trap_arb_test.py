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
"""RvvCore FT trap merge (rvv_core_ft_trap_arb), module level.

Directed orders and same-cycle collisions of the three trap sources, then
random traffic. Every cycle is checked against properties that do not
depend on how the merge is built:

  priority   RVV FT on a cycle -> it is the output; otherwise a VME report
             wins over a frontend trap; a frontend trap alone passes.
  progress   a VME pulse not cancelled by a flush is reported, with its own
             rob_tag and the VME sentinel, on the first cycle without an RVV
             FT trap at or after the pulse.
  once       at most one VME report between two flushes; none on a flush
             cycle; a pulse on a flush cycle is dropped.
  cause      cause_o is the FT cause of the trap sent this cycle: 1 for RVV
             FT, 2/3 for VME (retries / RS parity, from the pulse's own
             vme_rspar, also when the report is deferred), 0 otherwise.
  sticky     ft_cause_o is the first nonzero cause_o since reset; flushes
             and later traps do not change it, reset clears it.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer

SRC = {0: "none", 1: "frontend", 2: "rvv_ft", 3: "vme_ft"}
STORE, LOAD, RVV = 1, 0, 2


def info(msg):
    print("[trap_arb] " + msg, flush=True)


class Checker:

    def __init__(self):
        self.pending = None      # (pulse cycle, tag, rspar) of an unreported VME pulse
        self.sent = False        # VME reported since the last flush
        self.cyc = 0
        self.log = []
        self.vme_reports = []
        self.ft_cause = 0        # expected ft_cause_o (registered)
        self.causes = []         # (cycle, cause) of every nonzero cause_o

    def reset(self):
        self.pending = None
        self.sent = False
        self.ft_cause = 0

    def step(self, i, o):
        """i: inputs of this cycle, o: outputs of this cycle."""
        c = self.cyc
        line = (f"cyc={c} flush={i['flush']} fe={i['fe']}/{i['fe_tag']} "
                f"rvv={i['rvv']}/{i['rvv_tag']} vme={i['vme']}/{i['vme_tag']}/r{i['vme_rspar']} -> "
                f"trap_valid={o['valid']} rob_tag={o['tag']} src={SRC[o['src']]} "
                f"cause={o['cause']} ft_cause={o['ft_cause']}")
        self.log.append(line)
        err = lambda m: (_ for _ in ()).throw(AssertionError(f"{m}\n  {line}"))
        if o["ft_cause"] != self.ft_cause:
            err(f"ft_cause {o['ft_cause']} != expected {self.ft_cause}")
        if i["vme"] and not i["flush"] and not self.sent and self.pending is None:
            self.pending = (c, i["vme_tag"], i["vme_rspar"])
        want_cause = 0
        want_valid = i["fe"] or i["rvv"] or (self.pending is not None and not i["flush"])
        if bool(o["valid"]) != bool(want_valid):
            err("trap_valid wrong")
        if i["rvv"]:
            if o["src"] != 2 or o["tag"] != i["rvv_tag"] or o["opcode"] != LOAD:
                err("RVV FT trap must win")
            want_cause = 1
        elif self.pending is not None and not i["flush"]:
            if o["src"] != 3 or o["tag"] != self.pending[1]:
                err(f"VME trap (pulse at cyc {self.pending[0]}, tag {self.pending[1]}) not reported")
            if o["opcode"] != STORE or o["bits"] != (1 << 25) - 1:
                err("VME sentinel wrong")
            want_cause = 3 if self.pending[2] else 2
        elif i["fe"]:
            if o["src"] != 1 or o["tag"] != i["fe_tag"]:
                err("frontend trap must pass")
        if o["cause"] != want_cause:
            err(f"cause {o['cause']} != expected {want_cause}")
        if want_cause:
            self.causes.append((c, want_cause))
            if self.ft_cause == 0:
                self.ft_cause = want_cause
        if o["src"] == 3:
            if self.sent or i["flush"]:
                err("VME reported twice / on a flush")
            self.vme_reports.append((c, o["tag"]))
            self.sent = True
            self.pending = None
        if i["flush"]:
            self.pending = None
            self.sent = False
        self.cyc += 1


async def _setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for n in ("flush", "fe_valid", "fe_tag", "rvv_valid", "rvv_tag", "vme_valid", "vme_tag",
              "vme_rspar"):
        getattr(dut, n).value = 0
    dut.rstn.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rstn.value = 1


async def _cycle(dut, chk, flush=0, fe=0, fe_tag=0, rvv=0, rvv_tag=0, vme=0, vme_tag=0,
                 vme_rspar=0):
    """Drive one cycle from a falling edge, check the outputs mid-cycle.

    vme_rspar is meaningful only with vme; it is driven on other cycles too,
    so a deferred report that took the live input instead of its pulse's
    flag would be caught.
    """
    i = dict(flush=flush, fe=fe, fe_tag=fe_tag, rvv=rvv, rvv_tag=rvv_tag, vme=vme,
             vme_tag=vme_tag, vme_rspar=vme_rspar)
    dut.flush.value, dut.fe_valid.value, dut.fe_tag.value = flush, fe, fe_tag
    dut.rvv_valid.value, dut.rvv_tag.value = rvv, rvv_tag
    dut.vme_valid.value, dut.vme_tag.value, dut.vme_rspar.value = vme, vme_tag, vme_rspar
    await Timer(1, unit="ns")
    o = dict(valid=int(dut.trap_valid.value), tag=int(dut.trap_tag.value),
             src=int(dut.trap_src.value), opcode=int(dut.trap_opcode.value),
             bits=int(dut.trap_bits.value), cause=int(dut.trap_cause.value),
             ft_cause=int(dut.ft_cause.value))
    chk.step(i, o)
    await FallingEdge(dut.clk)
    return o


async def _idle(dut, chk, n=1):
    for _ in range(n):
        await _cycle(dut, chk)


async def _reset(dut, chk):
    """Core reset (async, from a falling edge); ft_cause must read 0 after."""
    dut.rstn.value = 0
    for n in ("flush", "fe_valid", "rvv_valid", "vme_valid", "vme_rspar"):
        getattr(dut, n).value = 0
    await Timer(1, unit="ns")
    assert int(dut.ft_cause.value) == 0, "ft_cause not cleared by reset"
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.rstn.value = 1
    chk.reset()


@cocotb.test()
async def trap_arb_directed_test(dut):
    await _setup(dut)
    chk = Checker()

    async def case(name, seq, expect):
        """seq: list of per-cycle kwargs; expect: [(cycle offset, src, tag)]."""
        start = chk.cyc
        outs = []
        for kw in seq:
            o = await _cycle(dut, chk, **kw)
            outs.append(o)
        got = [(k, SRC[o["src"]], o["tag"]) for k, o in enumerate(outs) if o["valid"]]
        info(f"{name}:")
        for line in chk.log[start:start + len(seq)]:
            if "trap_valid=1" in line or "=1/" in line:
                info("  " + line)
        assert got == expect, f"{name}: reports {got}, expected {expect}"
        # end every case with a flush so the next starts clean
        await _cycle(dut, chk, flush=1)
        await _idle(dut, chk, 2)

    await case("vme alone", [dict(vme=1, vme_tag=4), {}], [(0, "vme_ft", 4)])
    await case("frontend first, VME later (younger trap must not block the older)",
               [dict(fe=1, fe_tag=6)] + [{}] * 19 + [dict(vme=1, vme_tag=4), {}],
               [(0, "frontend", 6), (20, "vme_ft", 4)])
    await case("RVV FT and VME same cycle", [dict(rvv=1, rvv_tag=2, vme=1, vme_tag=4), {}],
               [(0, "rvv_ft", 2), (1, "vme_ft", 4)])
    await case("RVV FT first, VME later", [dict(rvv=1, rvv_tag=7)] + [{}] * 5 +
               [dict(vme=1, vme_tag=4)], [(0, "rvv_ft", 7), (6, "vme_ft", 4)])
    await case("RVV FT held 3 cycles over the VME pulse",
               [dict(rvv=1, rvv_tag=2, vme=1, vme_tag=4), dict(rvv=1, rvv_tag=2),
                dict(rvv=1, rvv_tag=2), {}],
               [(0, "rvv_ft", 2), (1, "rvv_ft", 2), (2, "rvv_ft", 2), (3, "vme_ft", 4)])
    await case("VME and frontend same cycle", [dict(fe=1, fe_tag=6, vme=1, vme_tag=4), {}],
               [(0, "vme_ft", 4)])
    await case("pending VME and frontend on its release cycle",
               [dict(rvv=1, rvv_tag=2, vme=1, vme_tag=4), dict(fe=1, fe_tag=6)],
               [(0, "rvv_ft", 2), (1, "vme_ft", 4)])
    await case("VME twice before a flush: reported once",
               [dict(vme=1, vme_tag=4), {}, {}, dict(vme=1, vme_tag=5), {}],
               [(0, "vme_ft", 4)])
    # VME pulse on the flush cycle: dropped; the next epoch reports again
    start = chk.cyc
    o = await _cycle(dut, chk, flush=1, vme=1, vme_tag=4)
    o2 = await _cycle(dut, chk)
    o3 = await _cycle(dut, chk, vme=1, vme_tag=9)
    info("VME pulse on the flush cycle, then a new one:")
    for line in chk.log[start:start + 3]:
        info("  " + line)
    assert not o["valid"] and not o2["valid"] and o3["valid"] and o3["src"] == 3 and o3["tag"] == 9
    # RVV FT pending across a flush is dropped
    start = chk.cyc
    await _cycle(dut, chk, flush=1)
    o = await _cycle(dut, chk, rvv=1, rvv_tag=2, vme=1, vme_tag=4)
    o2 = await _cycle(dut, chk, flush=1)
    o3 = await _cycle(dut, chk)
    info("VME held back by RVV FT, then a flush: dropped")
    for line in chk.log[start:start + 4]:
        info("  " + line)
    assert o["src"] == 2 and not o2["valid"] and not o3["valid"]
    info(f"directed: {len(chk.vme_reports)} VME reports, all checks passed")


@cocotb.test()
async def trap_arb_cause_test(dut):
    """Cause codes travel with their own trap; the first one is held."""
    await _setup(dut)
    chk = Checker()

    async def run(name, seq, want_causes, want_ft):
        start = chk.cyc
        for kw in seq:
            await _cycle(dut, chk, **kw)
        got = [(c - start, k) for c, k in chk.causes if c >= start]
        info(f"{name}:")
        for line in chk.log[start:]:
            if "trap_valid=1" in line or "=1/" in line:
                info("  " + line)
        info(f"  -> causes {got}, ft_cause {int(dut.ft_cause.value)}")
        assert got == want_causes, f"{name}: causes {got}, expected {want_causes}"
        assert int(dut.ft_cause.value) == want_ft, f"{name}: ft_cause {int(dut.ft_cause.value)}"

    # RVV FT wins the cycle; the VME retry trap goes next with cause 2,
    # while the live vme_rspar input says 1
    await run("RVV and VME (retries) same cycle",
              [dict(rvv=1, rvv_tag=2, vme=1, vme_tag=4, vme_rspar=0),
               dict(vme_rspar=1), dict(flush=1)],
              [(0, 1), (1, 2)], 1)
    await _reset(dut, chk)
    # VME parity pulse held back 3 cycles, live input 0 meanwhile
    await run("VME (RS parity) deferred 3 cycles by RVV FT",
              [dict(rvv=1, rvv_tag=2, vme=1, vme_tag=4, vme_rspar=1),
               dict(rvv=1, rvv_tag=3), dict(rvv=1, rvv_tag=5), {}, dict(flush=1)],
              [(0, 1), (1, 1), (2, 1), (3, 3)], 1)
    await _reset(dut, chk)
    await run("frontend trap only", [dict(fe=1, fe_tag=6), {}, dict(flush=1), {}], [], 0)
    await run("then VME RS parity: first FT cause", [dict(vme=1, vme_tag=4, vme_rspar=1), {},
                                                    dict(flush=1)], [(0, 3)], 3)
    await run("then VME retries and RVV FT: no overwrite",
              [dict(vme=1, vme_tag=5), {}, dict(flush=1), dict(rvv=1, rvv_tag=1), {},
               dict(flush=1), {}], [(0, 2), (3, 1)], 3)
    await _reset(dut, chk)
    await run("after reset: VME retries", [dict(vme=1, vme_tag=7, vme_rspar=0), {}], [(0, 2)], 2)
    await _reset(dut, chk)
    await run("pulse on a flush cycle is dropped with its cause",
              [dict(flush=1, vme=1, vme_tag=4, vme_rspar=1), {}, {}], [], 0)
    info("cause: all checks passed")


@cocotb.test()
async def trap_arb_random_test(dut):
    await _setup(dut)
    rng = random.Random(int(cocotb.plusargs.get("ARB_SEED", 7)))
    chk = Checker()
    pulses = reports_fe = reports_rvv = resets = 0
    for epoch in range(4000):
        if epoch % 400 == 399:
            await _reset(dut, chk)
            resets += 1
        # one flush epoch: 1..40 cycles; at most one VME pulse (zvt_ft waits
        # for the flush after it), RVV FT and frontend traps at random
        n = rng.randint(1, 40)
        vme_at = rng.randrange(n) if rng.random() < 0.8 else -1
        flush_at = n - 1 if rng.random() < 0.9 else -1
        for k in range(n):
            kw = {}
            kw.update(vme_rspar=rng.randrange(2))
            if k == vme_at:
                kw.update(vme=1, vme_tag=rng.randrange(16))
                pulses += 1
            if rng.random() < 0.08:
                kw.update(rvv=1, rvv_tag=rng.randrange(16))
            if rng.random() < 0.08:
                kw.update(fe=1, fe_tag=rng.randrange(16))
            if k == flush_at:
                kw.update(flush=1)
            o = await _cycle(dut, chk, **kw)
            reports_fe += o["src"] == 1
            reports_rvv += o["src"] == 2
    by_cause = {k: sum(1 for _, c in chk.causes if c == k) for k in (1, 2, 3)}
    info(f"random: {chk.cyc} cycles, {pulses} VME pulses, {len(chk.vme_reports)} VME "
         f"reports, {reports_rvv} RVV FT, {reports_fe} frontend, causes {by_cause}, "
         f"{resets} resets; all checks passed")
    assert len(chk.vme_reports) > 1000
