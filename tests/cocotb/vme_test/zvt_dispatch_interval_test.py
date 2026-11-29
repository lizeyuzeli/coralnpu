# Copyright 2026 Google LLC
# zvt dual-instruction dispatch interval measurement (no injection, no backpressure)

import cocotb
from cocotb.triggers import RisingEdge, FallingEdge, ReadOnly, Timer
from cocotb.clock import Clock


@cocotb.test()
async def zvt_dispatch_interval_test(dut):
    """Measure g0p0 dispatch interval for two instructions without injection or backpressure."""

    # Start clock
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    # Reset
    if hasattr(dut, 'rst_n'):
        rst_signal = dut.rst_n
    else:
        raise RuntimeError("No reset signal found")

    rst_signal.value = 0
    dut.start_uop.value = 0
    dut.start_second_uop.value = 0
    dut.vmeRtRdy_ctrl.value = 1  # NO BACKPRESSURE
    dut.flush.value = 0

    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    rst_signal.value = 1
    await RisingEdge(dut.clk)

    dut._log.info("=== Dispatch Interval Measurement Test Start ===")
    dut._log.info("Configuration: NO injection, NO backpressure")

    # Track both instructions
    first_tag = 5
    second_tag = 7
    first_insn_retired = False
    second_insn_retired = False

    # Wait a few cycles
    for _ in range(5):
        await RisingEdge(dut.clk)

    # ========== Send First Instruction ==========
    dut._log.info(f"[INSN1] Sending first instruction tag={first_tag} PC=0x100")
    await FallingEdge(dut.clk)
    dut.start_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_uop.value = 0

    # Wait for first UOP acceptance
    for cycle in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if dut.uop_done.value == 1:
            dut._log.info(f"[INSN1] First instruction accepted at cycle {cycle}")
            break

    if dut.uop_done.value != 1:
        raise RuntimeError("First instruction not accepted")

    # Wait for first instruction to complete processing
    for cycle in range(5000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        # Check if first instruction retired
        if hasattr(dut, 'vmeRtVld_sampled') and hasattr(dut, 'vmeRt_rob_tag_sampled'):
            vmeRtVld = int(dut.vmeRtVld_sampled.value)
            rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
            vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)

            if vmeRtVld == 1 and vmeRtRdy == 1 and rob_tag == first_tag:
                first_insn_retired = True
                dut._log.info(f"[INSN1] First instruction RETIRED at cycle {cycle}")
                break

    if not first_insn_retired:
        dut._log.warning("[INSN1] First instruction did not retire yet, proceeding anyway")

    # Wait a bit to ensure separation
    for _ in range(10):
        await RisingEdge(dut.clk)

    # ========== Send Second Instruction ==========
    dut._log.info(f"[INSN2] Sending second instruction tag={second_tag} PC=0x200")
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 0

    # Wait for second UOP acceptance
    for cycle in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if dut.uop_done_second.value == 1:
            dut._log.info(f"[INSN2] Second instruction accepted at cycle {cycle}")
            break

    # Wait for second instruction to complete
    for cycle in range(5000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if hasattr(dut, 'vmeRtVld_sampled') and hasattr(dut, 'vmeRt_rob_tag_sampled'):
            vmeRtVld = int(dut.vmeRtVld_sampled.value)
            rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
            vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)

            if vmeRtVld == 1 and vmeRtRdy == 1 and rob_tag == second_tag:
                second_insn_retired = True
                dut._log.info(f"[INSN2] Second instruction RETIRED at cycle {cycle}")
                break

    # Allow some extra time for all operations to complete
    for _ in range(100):
        await RisingEdge(dut.clk)

    # Print summary
    dut._log.info("=== Test Summary ===")
    dut._log.info(f"First instruction (tag={first_tag}) retired: {first_insn_retired}")
    dut._log.info(f"Second instruction (tag={second_tag}) retired: {second_insn_retired}")
    dut._log.info("Check test.log for [VME_FT_G0P0_DISPATCH] entries to extract dispatch times")

    # Assertions - at least first should retire in no-backpressure case
    assert first_insn_retired, "First instruction did not retire"

    dut._log.info("PASS: Dispatch interval test completed")
