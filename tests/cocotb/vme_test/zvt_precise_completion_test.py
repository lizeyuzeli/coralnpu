# Copyright 2026 Google LLC
# Directed test for precise completion: verify waiting for last expected group

import cocotb
from cocotb.triggers import RisingEdge, Timer, ReadOnly, FallingEdge
from cocotb.clock import Clock
from cocotb.utils import get_sim_time
import sys

# Test 1 configuration: only block 0 has work, with 2 groups
EXPECTED_GROUPS_SINGLE = [2, 0, 0, 0]  # Only block 0 active with 2 groups

# Test 2 configuration: multi-block [4,4,2,2] = 12 total groups
EXPECTED_GROUPS_MULTI = [4, 4, 2, 2]

def pack_exp_grp(groups):
    """Pack expected groups into a single value for all blocks (3 bits per block)."""
    val = 0
    for i, g in enumerate(groups):
        val |= (g << (i * 3))
    return val

def clear_signals(dut):
    """Clear all PE input signals without waiting for clock edge."""
    dut.tb_valid_i.value = 0
    dut.tb_block_i.value = 0
    dut.tb_group_i.value = 0
    dut.tb_pass_i.value = 0
    dut.tb_mt_i.value = 0
    dut.tb_sub_i.value = 0
    dut.tb_data_i.value = 0
    dut.tb_slot_i.value = 0
    dut.tb_fpexp_i.value = 0

async def send_write_falling(dut, block, group, pass_num, data_pattern=0x42):
    """Send one write for specified block and group on falling edge."""
    await FallingEdge(dut.clk)

    dut.tb_valid_i.value = 1
    dut.tb_block_i.value = block
    dut.tb_group_i.value = group
    dut.tb_pass_i.value = pass_num
    dut.tb_mt_i.value = group
    dut.tb_sub_i.value = 0
    dut.tb_slot_i.value = 0

    # Create unique data pattern
    data_byte = ((data_pattern << 4) | (block << 2) | group) & 0xFF
    port_data = int(''.join([f'{data_byte:02x}'] * 16), 16)
    dut.tb_data_i.value = port_data

    dut.tb_fpexp_i.value = 0

async def send_idle_falling(dut):
    """Send an idle cycle on falling edge."""
    await FallingEdge(dut.clk)
    clear_signals(dut)

@cocotb.test()
async def zvt_precise_completion_tm11_tn11_test(dut):
    """
    Test precise completion with cycle-accurate monitoring.
    - Stimulus applied on falling edge
    - Monitor reads snapshots on every rising edge
    - Track pending (block, group) pairs and ft_pass pulse count
    - Old version: should detect premature ft_pass (FAIL, non-zero exit)
    - New version: should detect exactly one ft_pass after last group (PASS, exit 0)
    """

    # Start clock
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    # Initialize all inputs
    dut.flush.value = 0
    dut.ft_fpexp_rdy_i.value = 1
    dut.rollback_i.value = 0
    dut.rob_tag_i.value = 5

    # Set expected groups: only block 0 has 2 groups
    dut.tb_all_exp_grp_i.value = pack_exp_grp(EXPECTED_GROUPS_SINGLE)

    clear_signals(dut)

    # Reset
    dut.rst_n.value = 0
    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)

    dut._log.info("=== Precise Completion Test with Cycle-Accurate Monitor ===")
    dut._log.info(f"Expected groups: {EXPECTED_GROUPS_SINGLE}")
    dut._log.info("Strategy: Stimulus on falling edge, monitor on rising edge")

    # Track pending (block, group) pairs
    pending = set()
    for blk in range(4):
        for grp in range(EXPECTED_GROUPS_SINGLE[blk]):
            pending.add((blk, grp))

    dut._log.info(f"Initial pending: {pending}")

    ft_pass_count = 0
    premature_ft_pass = False
    premature_cycle = 0

    # Monitor coroutine: reads snapshots on every rising edge
    async def monitor():
        nonlocal ft_pass_count, premature_ft_pass, premature_cycle
        cycle = 0
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()

            # Read snapshots
            mon_ft_pass = int(dut.mon_ft_pass_o.value)

            if mon_ft_pass == 1:
                ft_pass_count += 1
                if len(pending) > 0:
                    premature_ft_pass = True
                    premature_cycle = cycle
                    dut._log.error(f"[CYCLE {cycle}] PREMATURE ft_pass! Pending: {pending}")
                else:
                    dut._log.info(f"[CYCLE {cycle}] ft_pass=1 (all groups complete)")

            cycle += 1

    # Start monitor
    monitor_task = cocotb.start_soon(monitor())

    # Send stimulus on falling edges
    await FallingEdge(dut.clk)

    # Send block 0 group 0 p0
    await send_write_falling(dut, block=0, group=0, pass_num=0)
    dut._log.info("Sent block 0 group 0 p0")

    # Send block 0 group 0 p1 (completes group 0)
    await send_write_falling(dut, block=0, group=0, pass_num=1)
    pending.discard((0, 0))
    dut._log.info(f"Sent block 0 group 0 p1 (completes group 0), pending: {pending}")

    # Send several idle cycles (create gap where dupBuf is empty)
    for i in range(20):
        await send_idle_falling(dut)

    dut._log.info(f"After 20 idle cycles, pending: {pending}")

    # Now send block 0 group 1 p0
    await send_write_falling(dut, block=0, group=1, pass_num=0)
    dut._log.info("Sent block 0 group 1 p0 (still need p1)")

    # Send a few more idles
    for i in range(2):
        await send_idle_falling(dut)

    # Send block 0 group 1 p1 (completes last group)
    await send_write_falling(dut, block=0, group=1, pass_num=1)
    pending.discard((0, 1))
    dut._log.info(f"Sent block 0 group 1 p1 (completes last group), pending: {pending}")

    # Continue monitoring for a few more cycles to count ft_pass pulses
    for i in range(5):
        await send_idle_falling(dut)

    # Stop monitor
    monitor_task.cancel()

    # Report results
    dut._log.info("=" * 70)
    dut._log.info(f"Total ft_pass pulses: {ft_pass_count}")
    dut._log.info(f"Premature ft_pass detected: {premature_ft_pass}")
    if premature_ft_pass:
        dut._log.info(f"Premature ft_pass at cycle: {premature_cycle}")

    # Verdict: use assertions for proper cocotb pass/fail
    assert not premature_ft_pass, \
        f"Premature completion detected at cycle {premature_cycle} with pending groups: {pending}. " \
        "This is the old version bug where ft_pass fires when dupBuf is empty but not all groups are seen."

    assert ft_pass_count > 0, \
        "No ft_pass detected after all groups sent"

    assert ft_pass_count == 1, \
        f"Expected exactly 1 ft_pass, got {ft_pass_count}"

    dut._log.info("=" * 70)
    dut._log.info("PASS: Exactly one ft_pass after all groups complete")
    dut._log.info("=" * 70)


class ReceiveChecker:
    """Per-edge checker for the [4,4,2,2] scenario.

    Reads the wrapper's same-edge monitor (mon_rx_*, mon_rtl_db_vld_o,
    mon_rtl_pass_o), which records what zvt_ft actually sampled on an edge.
    The expected (block, group) set is kept here independently of the RTL: a
    group leaves the set only after the DUT was seen to receive a p0 for it
    and then a p1 for the same group that compared equal.
    """

    def __init__(self, dut, exp_groups):
        self.dut = dut
        self.expected = {(b, g) for b in range(4) for g in range(exp_groups[b])}
        self.p0_seen = {}            # block -> group of the open p0
        self.match_count = {}        # (block, group) -> matched p1 count
        self.records = []            # one dict per edge
        self.completions = []        # records with ft_pass=1
        self.first_violation = None  # frozen snapshot, never overwritten
        self.errors = []

    def _violation(self, rec, reason):
        if self.first_violation is None:
            self.first_violation = dict(rec, reason=reason,
                                        outstanding=sorted(self.expected))
            self.dut._log.error(
                f"[VIOLATION cycle={rec['cycle']} t={rec['t_ns']}ns] {reason}; "
                f"outstanding={sorted(self.expected)} "
                f"db_vld=0b{rec['db_vld']:04b}")

    def sample(self):
        d = self.dut
        rec = dict(
            t_ns=int(get_sim_time(unit="ns")),
            cycle=int(d.mon_cycle_o.value),
            rx=int(d.mon_rx_vld_o.value),
            multi=int(d.mon_rx_multi_o.value),
            blk=int(d.mon_rx_blk_o.value),
            grp=int(d.mon_rx_grp_o.value),
            pass_=int(d.mon_rx_pass_o.value),
            match=int(d.mon_rx_match_o.value),
            bad=int(d.mon_rx_bad_o.value),
            db_vld=int(d.mon_rtl_db_vld_o.value),
            ft_pass=int(d.mon_rtl_pass_o.value),
        )
        self.records.append(rec)

        if rec["multi"]:
            self.errors.append(f"cycle {rec['cycle']}: more than one block wrote")
        if rec["bad"]:
            self.errors.append(f"cycle {rec['cycle']}: DUT flagged mismatch")

        if rec["rx"]:
            key = (rec["blk"], rec["grp"])
            tag = "p1" if rec["pass_"] else "p0"
            if rec["pass_"] == 0:
                if key not in self.expected:
                    self.errors.append(f"cycle {rec['cycle']}: p0 for unexpected {key}")
                self.p0_seen[rec["blk"]] = rec["grp"]
            else:
                ok = (self.p0_seen.get(rec["blk"]) == rec["grp"]) and rec["match"]
                if ok:
                    self.match_count[key] = self.match_count.get(key, 0) + 1
                    self.expected.discard(key)
                    del self.p0_seen[rec["blk"]]
                else:
                    self.errors.append(
                        f"cycle {rec['cycle']}: p1 for {key} without legal p0/match "
                        f"(p0_seen={self.p0_seen.get(rec['blk'])} match={rec['match']})")
            d._log.info(
                f"[RX cycle={rec['cycle']}] blk={rec['blk']} grp={rec['grp']} {tag} "
                f"match={rec['match']} db_vld=0b{rec['db_vld']:04b} "
                f"ft_pass={rec['ft_pass']} outstanding={len(self.expected)}")
        # ft_pass is judged after this edge's receive: zvt_ft completes in the
        # cycle the last expected p1 compares equal (the handover to the next
        # instruction needs that), so a group whose matching p1 is sampled on
        # the same edge counts as seen. Anything else outstanding is premature.
        if rec["ft_pass"]:
            self.completions.append(dict(rec, outstanding=sorted(self.expected)))
            if self.expected:
                self._violation(rec, "ft_pass while expected groups outstanding")
            d._log.info(
                f"[FT_PASS cycle={rec['cycle']}] db_vld=0b{rec['db_vld']:04b} "
                f"outstanding={sorted(self.expected)}")
        return rec

    def window(self, c0, c1):
        """Records with c0 <= cycle < c1."""
        return [r for r in self.records if c0 <= r["cycle"] < c1]

@cocotb.test()
async def zvt_precise_completion_multiblock_4_4_2_2_test(dut):
    """[4,4,2,2]: 11 of 12 groups, idle with dupBuf empty, last group p0, then p1.

    Pass criteria (all checked on the DUT-side same-edge monitor):
      A. The first 11 groups each matched exactly once; only (3,1) is outstanding.
      B. Zero ft_pass in the idle window while the real zvt_ft db_vld is 0.
      C. Zero ft_pass while (3,1) has only its p0 in dupBuf.
      D. Exactly one ft_pass overall, after (3,1) p1 matched, with nothing outstanding.
    Any ft_pass while groups are outstanding freezes a snapshot (cycle,
    outstanding set, db_vld) that is reported by the first assertion.
    """
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    dut.flush.value = 0
    dut.ft_fpexp_rdy_i.value = 1
    dut.rollback_i.value = 0
    dut.rob_tag_i.value = 5
    dut.tb_all_exp_grp_i.value = pack_exp_grp(EXPECTED_GROUPS_MULTI)
    clear_signals(dut)

    dut.rst_n.value = 0
    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = ReceiveChecker(dut, EXPECTED_GROUPS_MULTI)
    log = dut._log
    log.info("=== multiblock [4,4,2,2]: expected %s ===", sorted(chk.expected))

    async def monitor():
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            chk.sample()

    mon = cocotb.start_soon(monitor())

    def next_edge():
        """Cycle index of the edge that will sample what is driven now."""
        return chk.records[-1]["cycle"] + 1 if chk.records else 0

    # Phase 1: the 11 groups other than (3,1), p0 then p1, back to back.
    for blk in range(4):
        for grp in range(EXPECTED_GROUPS_MULTI[blk]):
            if (blk, grp) == (3, 1):
                continue
            await send_write_falling(dut, blk, grp, 0)
            await send_write_falling(dut, blk, grp, 1)

    # Phase 2: idle window.
    IDLE = 30
    await send_idle_falling(dut)
    idle_c0 = next_edge()                  # edge sampling the first idle
    idle_c1 = idle_c0 + IDLE
    for _ in range(IDLE - 1):
        await send_idle_falling(dut)
    after_11 = sorted(chk.expected)
    counts_11 = dict(chk.match_count)

    # Phase 3: (3,1) p0 only.
    await send_write_falling(dut, 3, 1, 0)
    p0_c0 = next_edge()                    # edge sampling (3,1) p0
    P0_IDLE = 5
    p0_c1 = p0_c0 + 1 + P0_IDLE
    for _ in range(P0_IDLE):
        await send_idle_falling(dut)

    # Phase 4: (3,1) p1, then observe.
    await send_write_falling(dut, 3, 1, 1)
    p1_cycle = next_edge()
    for _ in range(10):
        await send_idle_falling(dut)
    await RisingEdge(dut.clk)
    await ReadOnly()
    mon.cancel()

    idle = chk.window(idle_c0, idle_c1)
    idle_empty = [r for r in idle if r["db_vld"] == 0]
    p0win = chk.window(p0_c0 + 1, p0_c1)

    log.info("=" * 70)
    log.info("after 11 groups: outstanding=%s match_count=%s", after_11,
             {k: counts_11[k] for k in sorted(counts_11)})
    log.info("idle window cycles [%d,%d): %d edges, %d with db_vld==0, ft_pass=%d",
             idle_c0, idle_c1, len(idle), len(idle_empty),
             sum(r["ft_pass"] for r in idle))
    log.info("p0-only window cycles [%d,%d): db_vld=%s ft_pass=%d",
             p0_c0 + 1, p0_c1, sorted({f"0b{r['db_vld']:04b}" for r in p0win}),
             sum(r["ft_pass"] for r in p0win))
    log.info("(3,1) p1 sampled at cycle %d", p1_cycle)
    for c in chk.completions:
        log.info(f"completion: cycle={c['cycle']} t={c['t_ns']}ns "
                 f"db_vld=0b{c['db_vld']:04b} outstanding={c['outstanding']}")
    log.info("total completions: %d", len(chk.completions))
    if chk.first_violation:
        v = chk.first_violation
        log.info(f"FIRST VIOLATION: cycle={v['cycle']} t={v['t_ns']}ns "
                 f"outstanding={v['outstanding']} db_vld=0b{v['db_vld']:04b}")
    log.info("=" * 70)

    v = chk.first_violation
    assert v is None, (
        f"premature ft_pass at cycle {v['cycle']} (t={v['t_ns']}ns): "
        f"outstanding={v['outstanding']} db_vld=0b{v['db_vld']:04b}")
    assert not chk.errors, f"checker errors: {chk.errors}"

    first11 = [(b, g) for b in range(4) for g in range(EXPECTED_GROUPS_MULTI[b])
               if (b, g) != (3, 1)]
    assert after_11 == [(3, 1)], f"A: outstanding after 11 groups = {after_11}"
    assert all(counts_11.get(k) == 1 for k in first11) and len(counts_11) == 11, \
        f"A: match counts = {counts_11}"

    assert len(idle_empty) >= 20, \
        f"B: only {len(idle_empty)} idle edges had db_vld==0"
    assert sum(r["ft_pass"] for r in idle_empty) == 0, "B: ft_pass with db_vld==0"

    assert p0win and all(r["db_vld"] == 0b1000 for r in p0win), \
        f"C: db_vld in p0 window = {[r['db_vld'] for r in p0win]}"
    assert sum(r["ft_pass"] for r in p0win) == 0, "C: ft_pass with only p0"

    assert len(chk.completions) == 1, f"D: {len(chk.completions)} completions"
    c = chk.completions[0]
    # completion on the edge that samples (3,1)'s p1, dupBuf still holding
    # that p0 before the edge
    assert c["cycle"] == p1_cycle and c["outstanding"] == [] and c["db_vld"] == 0b1000, \
        f"D: completion {c} vs p1 at {p1_cycle}"
    log.info("PASS: A/B/C/D satisfied; single completion at cycle %d", c["cycle"])

