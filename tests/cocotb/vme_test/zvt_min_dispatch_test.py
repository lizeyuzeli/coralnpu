# Copyright 2026 Google LLC
# Minimum dispatch interval test with automatic verification

import cocotb
from cocotb.triggers import RisingEdge, FallingEdge, ReadOnly, Timer
from cocotb.clock import Clock


class SharedState:
    """Shared state between monitor and stimulus"""
    def __init__(self):
        self.cycle = 0
        self.g0p0_dispatches = []
        self.retire_events = []
        self.tag7_first_valid_cycle = None
        self.tag7_first_valid_seen = False
        self.tag7_waiting_log = []
        self.monitoring_complete = False


async def monitor_task(dut, state, first_tag, second_tag):
    """Background monitor - runs from reset release until both retire"""

    timeout_cycles = 1000

    while not state.monitoring_complete and state.cycle < timeout_cycles:
        await RisingEdge(dut.clk)
        state.cycle += 1
        await ReadOnly()

        # Check tag=7 first appearance on uop interface
        uopVld = int(dut.uopVld_out.value)
        current_tag = int(dut.uop_rob_tag_comb.value)

        if uopVld == 0xF and current_tag == second_tag:
            if not state.tag7_first_valid_seen:
                state.tag7_first_valid_cycle = state.cycle
                state.tag7_first_valid_seen = True
                dut._log.info(f"[INSN2] Cycle {state.cycle}: tag={second_tag} FIRST FOUR-WAY VALID")

            # Record waiting conditions while tag=7 waits for dispatch
            if len(state.g0p0_dispatches) < 2:
                ftInFlight = int(dut.ftInFlight_out.value)
                ftRel = int(dut.ftRel_out.value)
                rtCmdRdy = int(dut.rtCmdRdy_sampled.value)
                peCmdVld = int(dut.peCmdVld_sampled.value)
                hitRaw = int(dut.hitRaw_sampled.value)
                blkCmdRdy_0 = int(dut.blkCmdRdy_0_sampled.value)

                state.tag7_waiting_log.append({
                    'cycle': state.cycle,
                    'ftInFlight': ftInFlight,
                    'ftRel': ftRel,
                    'rtCmdRdy': rtCmdRdy,
                    'peCmdVld': peCmdVld,
                    'hitRaw': hitRaw,
                    'blkCmdRdy_0': blkCmdRdy_0,
                })

        # Check g0p0 dispatches
        g0p0_dispatch = int(dut.g0p0_dispatch_sampled.value)
        if g0p0_dispatch == 1:
            g0p0_tag = int(dut.g0p0_rob_tag_sampled.value)
            g0p0_tile = int(dut.g0p0_tile_sampled.value)
            state.g0p0_dispatches.append((state.cycle, g0p0_tag, g0p0_tile))
            dut._log.info(f"[G0P0] Cycle {state.cycle}: tag={g0p0_tag} tile={g0p0_tile}")

            # Fail if we get more than 2 dispatches
            if len(state.g0p0_dispatches) > 2:
                raise AssertionError(f"FAIL: Got {len(state.g0p0_dispatches)} g0p0 dispatches, expected exactly 2")

        # Check retirements
        vmeRtVld = int(dut.vmeRtVld_sampled.value)
        rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
        vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)

        if vmeRtVld == 1 and vmeRtRdy == 1:
            state.retire_events.append((state.cycle, rob_tag))
            dut._log.info(f"[RETIRE] Cycle {state.cycle}: tag={rob_tag}")

            # Fail if we get more than 2 retirements
            if len(state.retire_events) > 2:
                raise AssertionError(f"FAIL: Got {len(state.retire_events)} retirements, expected exactly 2")

        # Continue monitoring during drain period
        if len(state.retire_events) >= 2 and len(state.g0p0_dispatches) >= 2:
            # Continue for 10 more cycles to catch spurious events
            for _ in range(10):
                await RisingEdge(dut.clk)
                state.cycle += 1
                await ReadOnly()

                # Check for spurious dispatch
                g0p0_dispatch = int(dut.g0p0_dispatch_sampled.value)
                if g0p0_dispatch == 1:
                    g0p0_tag = int(dut.g0p0_rob_tag_sampled.value)
                    raise AssertionError(f"FAIL: Spurious g0p0 dispatch (tag={g0p0_tag}) during drain at cycle {state.cycle}")

                # Check for spurious retirement
                vmeRtVld = int(dut.vmeRtVld_sampled.value)
                vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)
                if vmeRtVld == 1 and vmeRtRdy == 1:
                    rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
                    raise AssertionError(f"FAIL: Spurious retirement (tag={rob_tag}) during drain at cycle {state.cycle}")

            state.monitoring_complete = True
            break

    # Timeout check
    if not state.monitoring_complete:
        raise AssertionError(
            f"FAIL: Timeout after {timeout_cycles} cycles. "
            f"Got {len(state.g0p0_dispatches)} dispatches (expected 2), "
            f"{len(state.retire_events)} retirements (expected 2). "
            f"Dispatch tags: {[tag for _, tag, _ in state.g0p0_dispatches]}, "
            f"Retire tags: {[tag for _, tag in state.retire_events]}"
        )


@cocotb.test()
async def zvt_min_dispatch_interval_test(dut):
    """Measure dispatch interval with tag=7 sent immediately after tag=5 handshake."""

    # Start clock (10 ns period)
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    # Reset
    rst_signal = dut.rst_n
    rst_signal.value = 0
    dut.start_uop.value = 0
    dut.start_second_uop.value = 0
    dut.vmeRtRdy_ctrl.value = 1  # NO BACKPRESSURE
    dut.flush.value = 0

    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    rst_signal.value = 1
    await RisingEdge(dut.clk)

    dut._log.info("=== Minimum Dispatch Interval Test (Full Verification) ===")

    first_tag = 5
    second_tag = 7

    # Shared state
    state = SharedState()

    # Start monitor BEFORE any stimulus
    monitor = cocotb.start_soon(monitor_task(dut, state, first_tag, second_tag))

    # Wait cycles
    for _ in range(5):
        await RisingEdge(dut.clk)

    # Send first instruction
    dut._log.info(f"[INSN1] Cycle {state.cycle}: Sending tag={first_tag}")
    await FallingEdge(dut.clk)
    dut.start_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_uop.value = 0

    # Wait for tag=5 handshake
    tag5_handshake_cycle = None
    for _ in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if dut.uop_done.value == 1:
            tag5_handshake_cycle = state.cycle
            dut._log.info(f"[INSN1] Cycle {state.cycle}: tag={first_tag} handshake")
            break

    assert tag5_handshake_cycle, "tag=5 handshake timeout"

    # Send second instruction IMMEDIATELY
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 1
    dut._log.info(f"[INSN2] Cycle {state.cycle}: Requesting tag={second_tag}")

    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 0

    # Wait for monitor to complete
    await monitor

    # Print analysis
    dut._log.info("=" * 80)
    dut._log.info("TIMING SUMMARY")
    dut._log.info(f"tag={first_tag} handshake: Cycle {tag5_handshake_cycle}")
    dut._log.info(f"tag={second_tag} first valid: Cycle {state.tag7_first_valid_cycle}")
    dut._log.info(f"\ng0p0 dispatches:")
    for cyc, tag, tile in state.g0p0_dispatches:
        dut._log.info(f"  Cycle {cyc}: tag={tag} tile={tile}")
    dut._log.info(f"\nRetirements:")
    for cyc, tag in state.retire_events:
        dut._log.info(f"  Cycle {cyc}: tag={tag}")

    # Find tag=7 waiting period (from first valid to dispatch)
    if state.tag7_first_valid_cycle and len(state.g0p0_dispatches) >= 2:
        tag7_dispatch_cycle = state.g0p0_dispatches[1][0]
        waiting_entries = [e for e in state.tag7_waiting_log
                          if state.tag7_first_valid_cycle <= e['cycle'] <= tag7_dispatch_cycle]

        if waiting_entries:
            dut._log.info(f"\ntag={second_tag} waiting analysis (cycle {state.tag7_first_valid_cycle} to {tag7_dispatch_cycle}):")
            dut._log.info("NOTE: Signals shown are sampled at cycle N (available for use at cycle N+1)")
            dut._log.info(f"{'Cycle':<6} {'ftInFlt':<8} {'ftRel':<7} {'rtRdy':<7} {'peVld':<7} {'hitRaw':<8} {'blkRdy0':<8} {'Blocking'}")

            for entry in waiting_entries:
                # Determine what's blocking dispatch
                blocking = []
                if entry['ftInFlight'] == 1:
                    blocking.append("ftInFlight")
                if entry['rtCmdRdy'] == 0:
                    blocking.append("!rtCmdRdy")
                if entry['peCmdVld'] == 0:
                    blocking.append("!peCmdVld")
                if entry['blkCmdRdy_0'] == 0:
                    blocking.append("!blkRdy[0]")

                blocking_str = ", ".join(blocking) if blocking else "none"

                dut._log.info(f"{entry['cycle']:<6} {entry['ftInFlight']:<8} {entry['ftRel']:<7} "
                            f"{entry['rtCmdRdy']:<7} {entry['peCmdVld']:<7} {entry['hitRaw']:<8} "
                            f"{entry['blkCmdRdy_0']:<8} {blocking_str}")

            # Identify the release cycle (when ftInFlight drops or ftRel asserts)
            release_cycle = None
            for i, entry in enumerate(waiting_entries):
                if i > 0 and waiting_entries[i-1]['ftInFlight'] == 1 and entry['ftInFlight'] == 0:
                    release_cycle = entry['cycle']
                    break
                if entry['ftRel'] == 1 and entry['ftInFlight'] == 1:
                    # ftRel asserted at this cycle, will be used next cycle
                    if i + 1 < len(waiting_entries):
                        release_cycle = waiting_entries[i+1]['cycle']
                    break

            if release_cycle:
                dut._log.info(f"\nRelease: ftRel sampled at cycle {release_cycle-1}, used at cycle {release_cycle}")
                dut._log.info(f"Dispatch: tag={second_tag} dispatched at cycle {tag7_dispatch_cycle}")

            # Summarize blocking conditions
            dut._log.info("\nBlocking summary:")
            dut._log.info(f"- ftInFlight: Blocks dispatch while tag={first_tag} is in FT pipeline")
            dut._log.info(f"- rtCmdRdy: Retire command ready (depends on FT state)")
            dut._log.info(f"- peCmdVld: PE command valid (gated by rtCmdRdy && !ftInFlight)")
            if any(e['hitRaw'] == 1 for e in waiting_entries):
                dut._log.info(f"- hitRaw: Same-tile RAW hazard detected (not independently verified in this test)")
            else:
                dut._log.info(f"- hitRaw: No same-tile RAW hazard (both use tile {state.g0p0_dispatches[0][2]})")

    # AUTOMATIC ASSERTIONS
    dut._log.info("\n" + "=" * 80)
    dut._log.info("AUTOMATIC VERIFICATION")

    # 1. tag=7 must have appeared
    assert state.tag7_first_valid_seen, f"FAIL: tag={second_tag} never appeared on uop interface"
    dut._log.info(f"✓ tag={second_tag} first valid detected at cycle {state.tag7_first_valid_cycle}")

    # 2. Must have exactly 2 g0p0 dispatches
    assert len(state.g0p0_dispatches) == 2, f"FAIL: Expected 2 g0p0 dispatches, got {len(state.g0p0_dispatches)}"

    # 3. g0p0 tag sequence must be [5, 7]
    g0p0_tags = [tag for _, tag, _ in state.g0p0_dispatches]
    assert g0p0_tags == [first_tag, second_tag], f"FAIL: g0p0 tag sequence is {g0p0_tags}, expected [{first_tag}, {second_tag}]"
    dut._log.info(f"✓ g0p0 tag sequence: {g0p0_tags}")

    # 4. Same tile for both
    g0p0_tiles = [tile for _, _, tile in state.g0p0_dispatches]
    assert g0p0_tiles[0] == g0p0_tiles[1], f"FAIL: Different tiles {g0p0_tiles[0]} vs {g0p0_tiles[1]}"
    dut._log.info(f"✓ Same tile: {g0p0_tiles[0]}")

    # 5. Interval >= 6 cycles
    interval = state.g0p0_dispatches[1][0] - state.g0p0_dispatches[0][0]
    assert interval >= 6, f"FAIL: Interval {interval} < 6 cycles (measured {interval}, required 6)"
    dut._log.info(f"✓ Interval: {interval} cycles (>= 6)")

    # 6. Retirement sequence must be [5, 7]
    retire_tags = [tag for _, tag in state.retire_events]
    assert retire_tags == [first_tag, second_tag], f"FAIL: Retirement sequence is {retire_tags}, expected [{first_tag}, {second_tag}]"
    dut._log.info(f"✓ Retirement sequence: {retire_tags}")

    dut._log.info("=" * 80)
    dut._log.info("ALL CHECKS PASSED")
