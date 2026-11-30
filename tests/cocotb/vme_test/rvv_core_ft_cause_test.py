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
"""RvvCore's FT cause latch (rvv_core_ft_cause), module level.

The latch turns the two one-cycle error pulses into the host-visible reason
code. Checked here, without depending on how it is built:

  cause      rvv_err -> 1, vme_err without rspar -> 2, vme_err with rspar
             -> 3, nothing -> 0. vme_rspar alone is not an event.
  priority   both sources on one cycle: RVV FT (1) wins.
  sticky     the first nonzero cause since reset is held; later pulses of
             any kind do not change it.
  reset      only the core reset clears it; there is no flush input, because
             a pulse only exists for a failure that was already confirmed
             (work that a flush cancels never produces one).
  latency    a pulse in cycle T is visible in cycle T+1.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer


def info(msg):
    print("[ft_cause] " + msg, flush=True)


class Checker:

    def __init__(self):
        self.cyc = 0
        self.expect = 0        # value the latch holds during this cycle
        self.log = []
        self.causes = []       # (cycle, cause) of every pulse seen

    def reset(self):
        self.expect = 0

    def step(self, i, got):
        line = (f"cyc={self.cyc} rvv={i['rvv']} vme={i['vme']}/r{i['rspar']} "
                f"-> ft_cause={got} (expected {self.expect})")
        self.log.append(line)
        if got != self.expect:
            raise AssertionError(f"ft_cause {got} != expected {self.expect}\n  {line}")
        cause = 1 if i["rvv"] else (3 if (i["vme"] and i["rspar"]) else (2 if i["vme"] else 0))
        if cause:
            self.causes.append((self.cyc, cause))
            if self.expect == 0:
                self.expect = cause
        self.cyc += 1


async def _setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for n in ("rvv_err", "vme_err", "vme_rspar"):
        getattr(dut, n).value = 0
    dut.rstn.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rstn.value = 1


async def _cycle(dut, chk, rvv=0, vme=0, rspar=0):
    """Drive one cycle from a falling edge, check the output mid-cycle."""
    i = dict(rvv=rvv, vme=vme, rspar=rspar)
    dut.rvv_err.value, dut.vme_err.value, dut.vme_rspar.value = rvv, vme, rspar
    await Timer(1, unit="ns")
    chk.step(i, int(dut.ft_cause.value))
    await FallingEdge(dut.clk)


async def _reset(dut, chk):
    """Core reset (async, from a falling edge); the cause must read 0."""
    dut.rstn.value = 0
    dut.rvv_err.value, dut.vme_err.value, dut.vme_rspar.value = 0, 0, 0
    await Timer(1, unit="ns")
    assert int(dut.ft_cause.value) == 0, "ft_cause not cleared by reset"
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.rstn.value = 1
    chk.reset()


@cocotb.test()
async def ft_cause_directed_test(dut):
    """Each source, the same-cycle collision, holding, and reset."""
    await _setup(dut)
    chk = Checker()

    async def run(name, seq, want_ft, reset_after=True):
        start = chk.cyc
        for kw in seq:
            await _cycle(dut, chk, **kw)
        got = int(dut.ft_cause.value)
        info(f"{name}: ft_cause={got}")
        assert got == want_ft, f"{name}: ft_cause {got}, expected {want_ft}"
        info("  " + chk.log[start])
        if reset_after:
            await _reset(dut, chk)

    # RVV retries exhausted
    await run("RVV FT alone", [dict(rvv=1), {}], 1)
    # VME retries exhausted
    await run("VME FT alone", [dict(vme=1), {}, {}], 2)
    # VME RS payload parity
    await run("VME RS parity alone", [dict(vme=1, rspar=1), {}], 3)
    # RS parity flag without an event changes nothing
    await run("rspar flag without vme_err", [dict(rspar=1), {}, dict(rspar=1)], 0)
    # same cycle: RVV wins
    await run("RVV and VME retries same cycle", [dict(rvv=1, vme=1), {}], 1)
    await run("RVV and VME parity same cycle", [dict(rvv=1, vme=1, rspar=1), {}], 1)
    # first nonzero is held
    await run("VME parity then RVV", [dict(vme=1, rspar=1), {}, dict(rvv=1), {}], 3)
    await run("VME retries then parity", [dict(vme=1), {}, dict(vme=1, rspar=1), {}], 2)
    await run("RVV then VME parity", [dict(rvv=1), {}, dict(vme=1, rspar=1), {}], 1)
    # one-cycle pulse only
    await run("pulse is one cycle", [dict(rvv=1), {}, {}, {}], 1)
    info(f"directed: {len(chk.causes)} pulses, all checks passed")


@cocotb.test()
async def ft_cause_random_test(dut):
    """Random pulses and resets; the held cause is checked every cycle."""
    await _setup(dut)
    rng = random.Random(int(cocotb.plusargs.get("CAUSE_SEED", 11)))
    chk = Checker()
    resets = 0
    for _ in range(4000):
        if rng.random() < 0.002:
            await _reset(dut, chk)
            resets += 1
        await _cycle(dut, chk,
                     rvv=rng.random() < 0.10,
                     vme=rng.random() < 0.10,
                     rspar=rng.randrange(2))
    by_cause = {k: sum(1 for _, c in chk.causes if c == k) for k in (1, 2, 3)}
    info(f"random: {chk.cyc} cycles, {resets} resets, pulses by cause {by_cause}; "
         "all checks passed")
    assert all(by_cause[k] > 100 for k in (1, 2, 3)), by_cause
