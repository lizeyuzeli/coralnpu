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
"""rvv_backend_ft retry exhaustion, module level.

The RVV FT tracker abandons an entry once its retries are gone: the entry is
not replayed, its result never reaches the ROB, and one pulse on err_valid_o
tells the host.  The exhaustion decision belongs to the entry; only the host
report is a single bit, so two different entries that reach the limit in the
same cycle must both be abandoned and must both stay abandoned.

`ft_dup_exhaust_same_cycle_test` is the directed case for exactly that: two
different ROB entries compare (and mismatch) in the same cycle with both
retry counters at the limit.  It checks the report, that neither entry is
replayed afterwards, that neither retry counter wraps, and that neither
result is forwarded to the ROB.  With the decision merged into the report
bit, the later entry is replayed after its last retry (and its counter wraps
to 0) - a final check on ft_cause alone cannot see this, so every cycle is
checked here.

`ft_exhaust_single_and_pair_test` keeps the neighbouring behaviour honest:
a same-entry pair is compared once and forwarded exactly once, and a single
entry that exhausts is reported once and then left alone.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer

ENT_W = 4        # ROB_DEPTH_WIDTH, ROB_TAG_WIDTH (ROB_DEPTH = RTBUF = 16)
VLEN = 128       # VLEN_128


def info(msg):
    print("[ft_dup_err] " + msg, flush=True)


class Bench:
    """One cycle at a time: drive, sample combinatorially, then sample state."""

    def __init__(self, dut):
        self.dut = dut
        self.np = len(dut.res_valid.value)
        self.ndp = len(dut.dp_valid.value)
        self.rw = int(dut.dbg_rw.value)
        self.cyc = 0
        self.errors = []      # cycle numbers with an err_valid_o pulse
        self.copy2 = 0        # copy-2 issues seen on the ALU RS

    def retry(self, e):
        return (int(self.dut.dbg_retry.value) >> (e * self.rw)) & ((1 << self.rw) - 1)

    def pend(self, e):
        return (int(self.dut.dbg_pend.value) >> (e * self.rw)) & ((1 << self.rw) - 1)

    def vld(self, e):
        return (int(self.dut.dbg_vld.value) >> e) & 1

    async def step(self, dp=(), res=()):
        """One clock cycle.

        dp:  [(rob_entry, rob_tag), ...] for the first dispatch slots.
        res: [(port, rob_entry, w_data), ...]; the port's w_valid follows.
        Returns the combinational outputs of this cycle; the registered ones
        (err_valid_o, vld/pend/retry) are read at the end of it.
        """
        dut = self.dut
        dpv = dpe = dpt = 0
        for i, (e, tag) in enumerate(dp):
            dpv |= 1 << i
            dpe |= (e & 0xF) << (i * ENT_W)
            dpt |= (tag & 0xF) << (i * ENT_W)
        rv = re = rw = 0
        rd = 0
        for port, e, data in res:
            rv |= 1 << port
            re |= (e & 0xF) << (port * ENT_W)
            rw |= 1 << port
            rd |= (data & ((1 << VLEN) - 1)) << (port * VLEN)
        dut.dp_valid.value = dpv
        dut.dp_entry.value = dpe
        dut.dp_tag.value = dpt
        dut.res_valid.value = rv
        dut.res_entry.value = re
        dut.res_wvalid.value = rw
        dut.res_wdata.value = rd

        await Timer(1, unit="ns")
        comb = dict(fwd=int(dut.res_valid_ft2rob.value),
                    copy2=int(dut.rs_valid_ft2alu.value))
        await FallingEdge(dut.clk)
        self.copy2 += bin(comb["copy2"]).count("1")
        err = int(dut.err_valid_o.value)
        if err:
            self.errors.append(self.cyc)
        comb["err"] = err
        self.cyc += 1
        return comb

    async def idle(self, n=1):
        out = None
        for _ in range(n):
            out = await self.step()
        return out


async def _setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.flush.value = 0
    for name in ("dp_valid", "dp_entry", "dp_tag", "res_valid", "res_entry",
                 "res_wvalid", "res_wdata"):
        getattr(dut, name).value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    b = Bench(dut)
    assert int(dut.dbg_vld.value) == 0, "an entry is tracked out of reset"
    assert b.rw == 2, f"pend/retry width {b.rw}: the sequence below assumes RVV_FT_RETRY_MAX=3"
    assert b.ndp >= 2, f"{b.ndp} dispatch slots, need 2 for the two entries"
    assert b.np >= 4, f"{b.np} result ports, need 4 (two entries, two copies each)"
    return b


@cocotb.test()
async def ft_dup_exhaust_same_cycle_test(dut):
    """Two entries exhaust in one cycle: both are abandoned, one report."""
    b = await _setup(dut)
    rmax = (1 << b.rw) - 1          # RVV_FT_RETRY_MAX
    A, B = 1, 2
    base = 0x0123_4567

    await b.step(dp=[(A, 0xA), (B, 0xB)])
    for e in (A, B):
        assert b.vld(e) == 1 and b.retry(e) == 0 and b.pend(e) == 1, (
            f"entry {e}: not allocated cleanly")
    # The copy-2 of each entry is issued right after dispatch; drain it so
    # that what follows only sees replay traffic.
    await b.idle(2)
    assert b.pend(A) == 0 and b.pend(B) == 0, (b.pend(A), b.pend(B))
    copy2_start = b.copy2

    # Mismatching compares that still have a retry left.  Each one replays
    # both copies, so the copy-2 traffic below shows the harness can see a
    # replay at all: "no replay after the last retry" is not vacuous.
    for e, ports in ((A, (0, 1)), (B, (2, 3))):
        for r in range(rmax):
            comb = await b.step(res=[(ports[0], e, base), (ports[1], e, base ^ 1)])
            assert comb["fwd"] == 0, f"entry {e} round {r}: an unverified result was forwarded"
            assert comb["err"] == 0, f"entry {e} round {r}: reported while retries were left"
            assert b.retry(e) == r + 1, f"entry {e}: retry {b.retry(e)}, expected {r + 1}"
            assert b.pend(e) == 2, f"entry {e}: not scheduled for replay"
            await b.idle(2)              # both copies reissued
            assert b.pend(e) == 0, f"entry {e}: replay not drained"
    assert not b.errors, f"reported before the retries were gone: cycles {b.errors}"
    assert b.copy2 - copy2_start == 2 * rmax * 2, (
        f"{b.copy2 - copy2_start} copy-2 issues over {rmax} replays of two entries, "
        f"expected {2 * rmax * 2}")

    # The cycle under test: A on ports 0/1, B on ports 2/3, both at the
    # limit, both mismatching.  Different entries are compared independently.
    copy2_before = b.copy2
    err_cycle = b.cyc
    comb = await b.step(res=[(0, A, base), (1, A, base ^ 1),
                             (2, B, base), (3, B, base ^ 1)])
    assert comb["fwd"] == 0, f"an unverified result was forwarded: 0b{comb['fwd']:b}"
    assert comb["err"] == 1, "the exhaustion was not reported"

    await b.idle(12)
    assert b.copy2 == copy2_before, (
        f"{b.copy2 - copy2_before} copy-2 issues after the last retry: the later entry "
        "was replayed although it had none left")
    assert b.retry(A) == rmax, f"entry A retry {b.retry(A)}: counter wrapped"
    assert b.retry(B) == rmax, f"entry B retry {b.retry(B)}: counter wrapped"
    assert b.pend(A) == 0 and b.pend(B) == 0, (b.pend(A), b.pend(B))
    assert b.vld(A) == 1 and b.vld(B) == 1, "an abandoned entry lost its tracking"
    assert b.errors == [err_cycle], f"report cycles {b.errors}, expected exactly one"
    info(f"both entries at retry={rmax} mismatched on one cycle: one report at cycle "
         f"{err_cycle}, neither replayed, neither retry wrapped, nothing forwarded")


@cocotb.test()
async def ft_exhaust_single_and_pair_test(dut):
    """A same-entry pair is one comparison; a lone entry reports once."""
    b = await _setup(dut)
    rmax = (1 << b.rw) - 1
    base = 0x7654_3210

    # Two results of the same ROB entry in one cycle: one comparison, one
    # verified result to the ROB, entry released.
    e = 3
    await b.step(dp=[(e, 0x3)])
    comb = await b.step(res=[(0, e, base), (1, e, base)])
    assert comb["fwd"] == 0b0001, f"forwarded 0b{comb['fwd']:b}: expected port 0 only"
    assert b.vld(e) == 0, "a verified entry is still tracked"
    assert b.retry(e) == 0 and not b.errors
    info("same-entry pair: compared once, port 0 forwarded, entry released")

    # One entry to exhaustion, alone.
    e = 4
    await b.step(dp=[(e, 0x4)])
    for r in range(rmax):
        await b.step(res=[(0, e, base), (1, e, base ^ 5)])
        await b.idle(2)
    n_copy2 = b.copy2
    comb = await b.step(res=[(0, e, base), (1, e, base ^ 5)])
    assert comb["fwd"] == 0, "an exhausted result was forwarded"
    assert comb["err"] == 1 and len(b.errors) == 1, f"report cycles {b.errors}"
    await b.idle(8)
    assert b.copy2 == n_copy2, "an abandoned entry was replayed"
    assert b.retry(e) == rmax, f"retry {b.retry(e)} after exhaustion, expected {rmax}"
    assert b.pend(e) == 0 and b.vld(e) == 1
    info(f"single entry: retries exhausted at {rmax}, one report, no replay")
