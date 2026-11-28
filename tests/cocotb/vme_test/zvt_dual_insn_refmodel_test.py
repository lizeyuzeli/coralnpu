# Copyright 2026 Google LLC
# zvt dual-instruction test with reference model for mtInfo tracking

import cocotb
from cocotb.triggers import RisingEdge, FallingEdge, ReadOnly, Timer
from cocotb.clock import Clock
from collections import deque


class MtInfoRefModel:
    """Reference model tracking mtInfo records per block."""

    def __init__(self, dut):
        self.dut = dut
        self.blocks = [deque() for _ in range(4)]  # 4 block queues
        self.instructions = {}  # {tag: {'pc': ..., 'accepted': True, 'retired': False, 'mismatched': False}}
        self.current_attempt_tag = None

    def on_insn_accept(self, tag, pc):
        """Record instruction acceptance."""
        self.instructions[tag] = {
            'pc': pc,
            'tag': tag,
            'accepted': True,
            'retired': False,
            'mismatched': False,
        }
        self.current_attempt_tag = tag
        self.dut._log.info(f"[RefModel] Instruction accepted: tag={tag} PC={pc:#x}")

    def on_mismatch(self, tag):
        """Mark instruction as mismatched (failed attempt, can be cleared)."""
        if tag in self.instructions:
            self.instructions[tag]['mismatched'] = True
            self.dut._log.info(f"[RefModel] Instruction mismatched: tag={tag}")

    def on_push(self, block_mask, ready_mask):
        """Record successful mtInfo push to blocks (Vld && ready)."""
        for blk in range(4):
            if (block_mask & (1 << blk)) and (ready_mask & (1 << blk)):
                if self.current_attempt_tag is not None:
                    record = {
                        'tag': self.current_attempt_tag,
                        'pc': self.instructions[self.current_attempt_tag]['pc'],
                        'block': blk,
                        'mismatched': self.instructions[self.current_attempt_tag].get('mismatched', False),
                    }
                    self.blocks[blk].append(record)
                    self.dut._log.debug(
                        f"[RefModel] Push: blk={blk} tag={self.current_attempt_tag} "
                        f"queue_len={len(self.blocks[blk])}"
                    )

    def on_handshake(self, retire_tag):
        """
        Process handshake: check all 4 queue heads match retire_tag, then pop and retire.
        FAIL if: empty queue, wrong tag, mismatched attempt consumed, or any inconsistency.
        """
        # Check all 4 blocks have heads
        for blk in range(4):
            if len(self.blocks[blk]) == 0:
                raise AssertionError(
                    f"[RefModel] ✗ HANDSHAKE FAILED: Block {blk} queue is EMPTY "
                    f"when retiring tag={retire_tag}"
                )

        # Check all heads match retire_tag and are not mismatched
        head_tags = []
        for blk in range(4):
            head = self.blocks[blk][0]
            head_tags.append(head['tag'])

            if head['tag'] != retire_tag:
                raise AssertionError(
                    f"[RefModel] ✗ HANDSHAKE FAILED: Block {blk} head tag={head['tag']} "
                    f"does NOT match retire tag={retire_tag}"
                )

            if head.get('mismatched', False):
                raise AssertionError(
                    f"[RefModel] ✗ HANDSHAKE FAILED: Block {blk} head is MISMATCHED attempt "
                    f"(tag={head['tag']}) being retired!"
                )

        # All checks passed, pop all 4 blocks
        for blk in range(4):
            record = self.blocks[blk].popleft()
            self.dut._log.info(
                f"[RefModel] Pop: blk={blk} tag={record['tag']} PC={record['pc']:#x}"
            )

        # Mark instruction as retired
        if retire_tag in self.instructions:
            self.instructions[retire_tag]['retired'] = True
            self.dut._log.info(f"[RefModel] ✓ Handshake valid: tag={retire_tag} retired")

    def on_clear_check(self, expected_tag=None, expected_count=None):
        """
        Check what will be cleared. FAIL if clearing un-retired, non-mismatched instruction.
        If expected_tag and expected_count provided, enforce exact match per block.
        """
        errors = []
        cleared_summary = []

        # Check each block
        for blk in range(4):
            queue_len = len(self.blocks[blk])

            if queue_len == 0:
                cleared_summary.append(f"Block {blk}: EMPTY")
                if expected_count is not None and expected_count > 0:
                    errors.append(f"Block {blk}: EMPTY but expected {expected_count} records")
                continue

            # Check all records in this block's queue
            for idx, record in enumerate(self.blocks[blk]):
                tag = record['tag']
                pc = record.get('pc', 0)
                is_mismatched = record.get('mismatched', False)

                cleared_summary.append(
                    f"Block {blk}[{idx}]: tag={tag} PC={pc:#x} "
                    f"mismatched={is_mismatched}"
                )

                if tag in self.instructions:
                    insn = self.instructions[tag]
                    # Fail if clearing non-mismatched, non-retired instruction
                    if insn['accepted'] and not insn['retired'] and not is_mismatched:
                        errors.append(
                            f"Block {blk}: tag={tag} PC={pc:#x} "
                            f"(accepted, NOT retired, NOT mismatched)"
                        )

            # Check expected count if provided
            if expected_count is not None and queue_len != expected_count:
                errors.append(
                    f"Block {blk}: has {queue_len} records, expected {expected_count}"
                )

            # Check expected tag if provided
            if expected_tag is not None and expected_count is not None:
                for record in self.blocks[blk]:
                    if record['tag'] != expected_tag:
                        errors.append(
                            f"Block {blk}: found tag={record['tag']}, expected tag={expected_tag}"
                        )

        self.dut._log.info(f"[RefModel] Clear check: queues contain:")
        for line in cleared_summary:
            self.dut._log.info(f"  {line}")

        if errors:
            msg = f"[RefModel] ✗ CLEAR CHECK FAILED: Clearing validation failed:\n"
            for err in errors:
                msg += f"  - {err}\n"
            self.dut._log.error(msg)
            raise AssertionError(msg)
        else:
            self.dut._log.info(
                f"[RefModel] ✓ CLEAR CHECK PASSED: "
                f"All validations passed"
            )


@cocotb.test()
async def zvt_dual_insn_mismatch_test(dut):
    """Test with reference model: first instruction blocked, second mismatches."""

    # Start clock
    clock = Clock(dut.clk, 10, unit="ns")
    cocotb.start_soon(clock.start())

    # Reset
    rst_signal = dut.rst_n
    rst_signal.value = 0
    dut.start_uop.value = 0
    dut.start_second_uop.value = 0
    dut.vmeRtRdy_ctrl.value = 1
    dut.flush.value = 0

    await Timer(50, unit="ns")
    await RisingEdge(dut.clk)
    rst_signal.value = 1
    await RisingEdge(dut.clk)

    dut._log.info("=== Dual Instruction Test with Reference Model ===")

    # Initialize reference model
    ref_model = MtInfoRefModel(dut)

    first_tag = 5
    first_pc = 0x100
    second_tag = 7
    second_pc = 0x200

    # Event tracking
    events = {
        'prerequisite_met': False,
        'mismatch_detected': False,
        'first_retired': False,
        'clear_checked': False,
        'total_handshakes': 0,
    }

    # Background monitor for ref model updates
    async def ref_model_monitor():
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()

            # Monitor mismatch (mark second instruction as mismatched)
            ft_mismatch = int(dut.ft_mismatch_sampled.value)
            if ft_mismatch == 1:
                # In this test, only second instruction (tag 7) can mismatch (N=3 skips first)
                ref_model.on_mismatch(second_tag)
                if not events['mismatch_detected']:
                    events['mismatch_detected'] = True

            # Monitor push (Vld && ready)
            push_mask = int(dut.mtInfo_push_sampled.value)
            ready_mask = int(dut.mtInfo_pushRdy_sampled.value)
            if push_mask != 0:
                ref_model.on_push(push_mask, ready_mask)

            # Monitor handshake - use combined on_handshake
            vmeRtVld = int(dut.vmeRtVld_sampled.value)
            vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)
            if vmeRtVld == 1 and vmeRtRdy == 1:
                rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
                ref_model.on_handshake(rob_tag)
                events['total_handshakes'] += 1
                if rob_tag == first_tag:
                    events['first_retired'] = True

            # Monitor clear - CHECK BEFORE CLEARING
            mtInfo_clear = int(dut.mtInfo_clear_sampled.value)
            if mtInfo_clear == 1 and not events['clear_checked']:
                events['clear_checked'] = True
                dut._log.warning(f"[CLEAR] mtInfo_clear asserted at handshakes={events['total_handshakes']}")

                # For fixed version: expect exactly 1 tag=7 record per block
                # For old version: will fail because tag=5 not retired
                ref_model.on_clear_check(expected_tag=second_tag, expected_count=1)

                # Clear the model's queues after check passes
                for blk in range(4):
                    ref_model.blocks[blk].clear()
                dut._log.info(f"[CLEAR] Model queues cleared")

    # Start monitor
    cocotb.start_soon(ref_model_monitor())

    # Wait a few cycles
    for _ in range(5):
        await RisingEdge(dut.clk)

    # ========== Send First Instruction ==========
    dut._log.info(f"[INSN1] Sending first instruction tag={first_tag}")
    await FallingEdge(dut.clk)
    dut.start_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_uop.value = 0

    # Wait for acceptance
    for cycle in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if dut.uop_done.value == 1:
            ref_model.on_insn_accept(first_tag, first_pc)
            dut._log.info(f"[INSN1] Accepted at cycle {cycle}")
            break

    # Wait for ftRel and immediately lower ready
    dut._log.info(f"[INSN1] Waiting for ftRel...")
    for cycle in range(10000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if hasattr(dut, 'ftRel_out') and int(dut.ftRel_out.value) == 1:
            dut._log.info(f"[INSN1] ftRel=1 at cycle {cycle}")
            await FallingEdge(dut.clk)
            dut.vmeRtRdy_ctrl.value = 0
            dut._log.info(f"[CTRL] Lowered ready")
            break

    # Wait for prerequisite
    dut._log.info(f"[PREREQ] Waiting for first instruction blocked...")
    for cycle in range(5000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        vmeRtVld = int(dut.vmeRtVld_sampled.value)
        rob_tag = int(dut.vmeRt_rob_tag_sampled.value)
        mtRtInfoVld = int(dut.mtRtInfoVld_sampled.value)
        vmeRtRdy = int(dut.vmeRtRdy_ctrl.value)

        if vmeRtVld == 1 and rob_tag == first_tag and mtRtInfoVld == 0xF and vmeRtRdy == 0:
            dut._log.info(f"[PREREQ] ✓ First instruction blocked at retire")
            events['prerequisite_met'] = True
            for _ in range(5):
                await RisingEdge(dut.clk)
            break

    if not events['prerequisite_met']:
        raise RuntimeError(
            f"[PREREQ] ✗ PREREQUISITE FAILED: First instruction did not reach "
            f"blocked retire state. Test cannot proceed."
        )

    # ========== Send Second Instruction ==========
    for _ in range(10):
        await RisingEdge(dut.clk)

    dut._log.info(f"[INSN2] Sending second instruction tag={second_tag}")
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.start_second_uop.value = 0

    for cycle in range(1000):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if dut.uop_done_second.value == 1:
            ref_model.on_insn_accept(second_tag, second_pc)
            dut._log.info(f"[INSN2] Accepted at cycle {cycle}")
            break

    # Wait for mismatch and sufficient time for drain
    dut._log.info(f"[MONITOR] Waiting for mismatch and drain...")
    mismatch_seen = False
    for cycle in range(20000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if int(dut.ft_mismatch_sampled.value) == 1 and not mismatch_seen:
            mismatch_seen = True
            dut._log.info(f"[FT] Mismatch detected at cycle {cycle}")

    # Release ready
    dut._log.info(f"[CTRL] Releasing ready...")
    await FallingEdge(dut.clk)
    dut.vmeRtRdy_ctrl.value = 1

    # Wait for first instruction retirement
    for cycle in range(5000):
        await RisingEdge(dut.clk)
        await ReadOnly()

        if events['first_retired']:
            dut._log.info(f"[INSN1] First instruction RETIRED at cycle {cycle}")
            # Continue for a bit to allow clear to happen
            for _ in range(100):
                await RisingEdge(dut.clk)
            break

    if not events['first_retired']:
        raise RuntimeError("First instruction did not retire within timeout")

    dut._log.info("=== Test Complete ===")

    # Verify all critical events occurred
    dut._log.info(f"Event checklist:")
    dut._log.info(f"  Prerequisite met: {events['prerequisite_met']}")
    dut._log.info(f"  Mismatch detected: {events['mismatch_detected']}")
    dut._log.info(f"  First instruction retired: {events['first_retired']}")
    dut._log.info(f"  Clear checked: {events['clear_checked']}")
    dut._log.info(f"  Total handshakes: {events['total_handshakes']}")

    # Assert all critical events
    assert events['prerequisite_met'], "Prerequisite was never met"
    assert events['mismatch_detected'], "Mismatch was never detected"
    assert events['first_retired'], "First instruction never retired"
    assert events['clear_checked'], "Clear was never checked"
    assert events['total_handshakes'] == 1, f"Expected 1 handshake, got {events['total_handshakes']}"

    dut._log.info("PASS: All critical events verified, old records protected")
