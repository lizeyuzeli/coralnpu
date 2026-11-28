# Copyright 2026 Google LLC
# zvt retire interface backpressure test

import cocotb
from cocotb.triggers import RisingEdge, FallingEdge, ReadOnly, Timer
from cocotb.clock import Clock


@cocotb.test()
async def zvt_retire_backpressure_single_vtmmu(dut):
    """Test zvt retire backpressure with single vtmmu.tvv instruction."""

    # Debug: list available signals
    dut._log.info(f"DUT type: {type(dut)}")
    dut._log.info(f"DUT signals: {dir(dut)}")

    # Start clock
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    # Reset (try different possible names)
    if hasattr(dut, 'rst_n'):
        rst_signal = dut.rst_n
    elif hasattr(dut, 'reset_n'):
        rst_signal = dut.reset_n
    elif hasattr(dut, 'reset'):
        rst_signal = dut.reset
    else:
        # Find any reset-like signal
        rst_names = [n for n in dir(dut) if 'rst' in n.lower() or 'reset' in n.lower()]
        dut._log.error(f"Cannot find reset signal. Available reset-like: {rst_names}")
        raise RuntimeError("No reset signal found")

    rst_signal.value = 0
    dut.start_uop.value = 0
    dut.vmeRtRdy_ctrl.value = 1
    dut.flush.value = 0

    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    rst_signal.value = 1
    await RisingEdge(dut.clk)

    dut._log.info("Reset complete")

    target_tag = 5  # Expected rob_tag

    # Wait a few cycles
    for _ in range(5):
        await RisingEdge(dut.clk)

    # Trigger UOP send
    dut._log.info("Triggering UOP send")
    await FallingEdge(dut.clk)
    dut.start_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_uop.value = 0

    # Wait for UOP to be accepted
    for cycle in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if dut.uop_done.value == 1:
            uopVld = int(dut.uopVld_out.value)
            uopRdy = int(dut.uopRdy_out.value)
            dut._log.info(
                f"UOP accepted at cycle {cycle}: uopVld={uopVld:04b} uopRdy={uopRdy:04b} tag={target_tag}"
            )
            break

    if dut.uop_done.value != 1:
        raise RuntimeError("UOP not accepted within 1000 cycles")

    # Monitor retire interface
    retire_log = []
    handshake_count = 0
    target_seen = False
    stall_cycles = 0
    blocked_started = False
    last_valid_tag = None

    # Pre-lower ready on negedge before target arrives
    await FallingEdge(dut.clk)
    dut.vmeRtRdy_ctrl.value = 0
    dut._log.info("Pre-lowered vmeRtRdy_ctrl before target arrival")

    for cycle in range(10000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        # Read sampled signals
        vmeRtVld = int(dut.vmeRtVld_sampled.value)
        rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
        vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)

        # Only log when valid or when we're tracking target
        if vmeRtVld == 1 or (target_seen and stall_cycles > 0):
            retire_log.append({
                'cycle': cycle,
                'valid': vmeRtVld,
                'ready': vmeRtRdy,
                'rob_tag': rob_tag,
                'handshakes': handshake_count,
            })

        # Event ①: Target reached retire with ready=0
        if vmeRtVld == 1 and rob_tag == target_tag and not target_seen:
            target_seen = True
            last_valid_tag = rob_tag
            dut._log.info(
                f"Event ①: cycle={cycle} valid=1 ready={vmeRtRdy} rob_tag={rob_tag} "
                f"(target reached retire)"
            )

        # Track stall cycles
        if vmeRtVld == 1 and rob_tag == target_tag and vmeRtRdy == 0:
            if not blocked_started:
                blocked_started = True
                dut._log.info(
                    f"Event ②: cycle={cycle} valid=1 ready=0 rob_tag={rob_tag} "
                    f"(blockage begins)"
                )
            stall_cycles += 1

            # Verify payload stability
            if last_valid_tag is not None and rob_tag != last_valid_tag:
                raise RuntimeError(
                    f"Payload changed during stall: {rob_tag} != {last_valid_tag}"
                )
            last_valid_tag = rob_tag

            # After 3 stall cycles, release ready on negedge
            if stall_cycles >= 3:
                await FallingEdge(dut.clk)
                dut.vmeRtRdy_ctrl.value = 1
                dut._log.info(f"Released vmeRtRdy_ctrl after {stall_cycles} stall cycles")
                # Continue to next rising edge
                continue

        # Event ③: Handshake (valid=1, ready=1)
        if vmeRtVld == 1 and rob_tag == target_tag and vmeRtRdy == 1:
            handshake_count += 1
            dut._log.info(
                f"Event ③: cycle={cycle} valid=1 ready=1 rob_tag={rob_tag} "
                f"HANDSHAKE (count={handshake_count})"
            )

        # Exit condition: handshake完成后再等待足够长时间确保排空
        if handshake_count > 0 and cycle > retire_log[-1]['cycle'] + 200:
            break

        # Safety: check for unexpected tags
        if vmeRtVld == 1 and rob_tag != target_tag and rob_tag != 0:
            dut._log.warning(f"Unexpected rob_tag={rob_tag} at cycle {cycle}")

    # Print detailed log
    dut._log.info("=== Retire Interface Log ===")
    dut._log.info("cycle / valid / ready / rob_tag / handshakes")
    for entry in retire_log:
        dut._log.info(
            f"{entry['cycle']:5d} / {entry['valid']:5d} / {entry['ready']:5d} / "
            f"{entry['rob_tag']:7d} / {entry['handshakes']:10d}"
        )

    # Assertions
    assert target_seen, "Target instruction never reached retire interface"
    assert blocked_started and stall_cycles >= 2, \
        f"Blockage did not last at least 2 cycles (got {stall_cycles})"
    assert handshake_count == 1, \
        f"Expected exactly 1 handshake, got {handshake_count}"

    # Verify valid stayed high during stall
    stall_entries = [e for e in retire_log
                     if e['valid'] == 1 and e['ready'] == 0 and e['rob_tag'] == target_tag]
    assert len(stall_entries) >= 2, \
        f"Did not capture at least 2 consecutive stall cycles (got {len(stall_entries)})"

    dut._log.info(f"PASS: All assertions passed")
    dut._log.info(f"  - Target tag {target_tag} reached retire")
    dut._log.info(f"  - Blocked for {stall_cycles} cycles")
    dut._log.info(f"  - Handshake count: {handshake_count}")
