// Copyright 2026 Google LLC
// Wrapper for zvt_ft module to test precise completion logic

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module zvt_ft_precise_completion_wrapper (
  input  logic clk,
  input  logic rst_n,
  input  logic flush,

  // Simple driving interface: one write at a time
  input  logic        tb_valid_i,       // This cycle has a valid write
  input  logic [1:0]  tb_block_i,       // Which block (0-3)
  input  logic [1:0]  tb_group_i,       // Which group (0-3)
  input  logic        tb_pass_i,        // Pass 0 or 1
  input  logic [3:0]  tb_mt_i,          // MT index
  input  logic [1:0]  tb_sub_i,         // Subtile index
  input  logic [127:0] tb_data_i,       // Data for one port
  input  logic [1:0]  tb_slot_i,        // Slot
  input  RVFEXP_t     tb_fpexp_i,       // FP exception
  input  logic [2:0]  tb_exp_grp_i,     // Expected groups for this block

  // Expected groups for all blocks (3 bits each)
  input  logic [11:0] tb_all_exp_grp_i, // [blk3,blk2,blk1,blk0] 3 bits each

  // FT outputs for monitoring
  output logic                                                            ft_pe_sel_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_wen_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_mt_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_sub_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_data_o,

  output logic    ft_fpexp_vld_o,
  output RVFEXP_t ft_fpexp_o,
  input  logic    ft_fpexp_rdy_i,

  output logic ft_pass_o,
  output logic ft_mismatch_o,

  input  logic rollback_i,

  output logic                      ft_trap_o,
  output logic [`ROB_TAG_WIDTH-1:0] ft_trap_tag_o,
  input  logic [`ROB_TAG_WIDTH-1:0] rob_tag_i,

  // Monitoring snapshots
  output logic mon_ft_pass_o,
  output logic [`NUM_BLK-1:0] mon_p0_accepted_o,
  output logic [`NUM_BLK-1:0] mon_p1_accepted_o,
  output logic [1:0] mon_active_block_o,
  output logic [1:0] mon_active_group_o,
  output logic mon_db_vld_o,

  // Same-edge receive monitor (multi-block checker). All fields below are
  // latched on one rising edge from the values the DUT itself samples on
  // that edge, so a single read gives a consistent per-cycle record.
  output logic [31:0] mon_cycle_o,      // edge index since reset release
  output logic        mon_rx_vld_o,     // DUT saw a write on some block
  output logic        mon_rx_multi_o,   // more than one block wrote (unexpected)
  output logic [1:0]  mon_rx_blk_o,     // block the DUT received
  output logic [1:0]  mon_rx_grp_o,     // pe_grp_i of that block, as received
  output logic        mon_rx_pass_o,    // pe_pass_i of that block (0=p0, 1=p1)
  output logic        mon_rx_match_o,   // p1 compared equal against dupBuf
  output logic        mon_rx_bad_o,     // any block flagged a mismatch
  output logic [3:0]  mon_rtl_db_vld_o, // zvt_ft_inst.db_vld before the edge
  output logic        mon_rtl_pass_o    // ft_pass_o before the edge
);

  // Convert simple interface to packed DUT inputs
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        dut_pe_wen;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      dut_pe_mt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] dut_pe_sub;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      dut_pe_data;
  logic [`NUM_BLK-1:0]                             dut_pe_pass;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0] dut_pe_grp;
  logic [`NUM_BLK-1:0][1:0]                        dut_pe_slot;
  RVFEXP_t [`NUM_BLK-1:0]                          dut_pe_fpexp;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0] dut_pe_exp_grp;

  // Convert testbench inputs to DUT format
  always_comb begin
    // Default: all zeros
    dut_pe_wen = '0;
    dut_pe_mt = '0;
    dut_pe_sub = '0;
    dut_pe_data = '0;
    dut_pe_pass = '0;
    dut_pe_grp = '0;
    dut_pe_slot = '0;
    dut_pe_fpexp = '0;

    // Set expected groups for all blocks from packed input
    for (int b = 0; b < `NUM_BLK; b++) begin
      dut_pe_exp_grp[b] = tb_all_exp_grp_i[b*3 +: 3];
    end

    // If valid, set signals for the specified block
    if (tb_valid_i) begin
      dut_pe_wen[tb_block_i][0] = {`SUBTILE_SIZE{1'b1}};  // Enable all subtiles of port 0
      dut_pe_mt[tb_block_i][0] = tb_mt_i;
      dut_pe_sub[tb_block_i][0] = tb_sub_i;
      dut_pe_data[tb_block_i][0] = tb_data_i;
      dut_pe_pass[tb_block_i] = tb_pass_i;
      dut_pe_grp[tb_block_i] = tb_group_i;
      dut_pe_slot[tb_block_i] = tb_slot_i;
      dut_pe_fpexp[tb_block_i] = tb_fpexp_i;
    end
  end

  // Internal snapshot registers
  logic mon_ft_pass_q;
  logic [`NUM_BLK-1:0] mon_p0_accepted_q;
  logic [`NUM_BLK-1:0] mon_p1_accepted_q;
  logic [1:0] mon_active_block_q;
  logic [1:0] mon_active_group_q;
  logic mon_db_vld_q;

  // Expose snapshots
  assign mon_ft_pass_o = mon_ft_pass_q;
  assign mon_p0_accepted_o = mon_p0_accepted_q;
  assign mon_p1_accepted_o = mon_p1_accepted_q;
  assign mon_active_block_o = mon_active_block_q;
  assign mon_active_group_o = mon_active_group_q;
  assign mon_db_vld_o = mon_db_vld_q;

  // Capture snapshots on rising edge
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      mon_ft_pass_q <= 1'b0;
      mon_p0_accepted_q <= '0;
      mon_p1_accepted_q <= '0;
      mon_active_block_q <= '0;
      mon_active_group_q <= '0;
      mon_db_vld_q <= '0;
    end else begin
      mon_ft_pass_q <= ft_pass_o;

      // Capture which block/group was active
      if (tb_valid_i) begin
        mon_active_block_q <= tb_block_i;
        mon_active_group_q <= tb_group_i;
      end

      // Capture p0/p1 acceptance per block
      for (int blk = 0; blk < `NUM_BLK; blk++) begin
        mon_p0_accepted_q[blk] <= dut_pe_pass[blk] == 0 && (|dut_pe_wen[blk]);
        mon_p1_accepted_q[blk] <= dut_pe_pass[blk] == 1 && (|dut_pe_wen[blk]);
      end

      mon_db_vld_q <= |ft_wen_o;  // Any write enable means dupBuf has data
    end
  end

`ifdef VME_FT_ON
  // --- same-edge receive monitor ---------------------------------------
  // Decode which block the DUT is receiving from the DUT-side packed
  // inputs (not from tb_*), then latch it together with the real dupBuf
  // valid bits, the compare outcome and ft_pass_o on the same edge.
  logic [31:0] cycle_cnt;
  logic        rx_vld, rx_multi, rx_pass, rx_match;
  logic [1:0]  rx_blk, rx_grp;

  always_comb begin
    rx_vld   = 1'b0;
    rx_multi = 1'b0;
    rx_blk   = '0;
    for (int b = 0; b < `NUM_BLK; b++) begin
      if (|dut_pe_wen[b]) begin
        if (rx_vld) rx_multi = 1'b1;
        else        rx_blk   = 2'(b);
        rx_vld = 1'b1;
      end
    end
    rx_grp   = 2'(dut_pe_grp[rx_blk]);
    rx_pass  = dut_pe_pass[rx_blk];
    rx_match = rx_vld && rx_pass
               && zvt_ft_inst.meta_ok[rx_blk] && !zvt_ft_inst.blk_bad[rx_blk];
  end

  logic [31:0] mon_cycle_q;
  logic        mon_rx_vld_q, mon_rx_multi_q, mon_rx_pass_q, mon_rx_match_q, mon_rx_bad_q;
  logic [1:0]  mon_rx_blk_q, mon_rx_grp_q;
  logic [3:0]  mon_rtl_db_vld_q;
  logic        mon_rtl_pass_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      cycle_cnt        <= '0;
      mon_cycle_q      <= '0;
      mon_rx_vld_q     <= 1'b0;
      mon_rx_multi_q   <= 1'b0;
      mon_rx_blk_q     <= '0;
      mon_rx_grp_q     <= '0;
      mon_rx_pass_q    <= 1'b0;
      mon_rx_match_q   <= 1'b0;
      mon_rx_bad_q     <= 1'b0;
      mon_rtl_db_vld_q <= '0;
      mon_rtl_pass_q   <= 1'b0;
    end else begin
      cycle_cnt        <= cycle_cnt + 1;
      mon_cycle_q      <= cycle_cnt;
      mon_rx_vld_q     <= rx_vld;
      mon_rx_multi_q   <= rx_multi;
      mon_rx_blk_q     <= rx_blk;
      mon_rx_grp_q     <= rx_grp;
      mon_rx_pass_q    <= rx_pass;
      mon_rx_match_q   <= rx_match;
      mon_rx_bad_q     <= |zvt_ft_inst.blk_bad;
      mon_rtl_db_vld_q <= 4'(zvt_ft_inst.db_vld);
      mon_rtl_pass_q   <= ft_pass_o;
    end
  end

  assign mon_cycle_o      = mon_cycle_q;
  assign mon_rx_vld_o     = mon_rx_vld_q;
  assign mon_rx_multi_o   = mon_rx_multi_q;
  assign mon_rx_blk_o     = mon_rx_blk_q;
  assign mon_rx_grp_o     = mon_rx_grp_q;
  assign mon_rx_pass_o    = mon_rx_pass_q;
  assign mon_rx_match_o   = mon_rx_match_q;
  assign mon_rx_bad_o     = mon_rx_bad_q;
  assign mon_rtl_db_vld_o = mon_rtl_db_vld_q;
  assign mon_rtl_pass_o   = mon_rtl_pass_q;
`else
  assign mon_cycle_o      = '0;
  assign mon_rx_vld_o     = 1'b0;
  assign mon_rx_multi_o   = 1'b0;
  assign mon_rx_blk_o     = '0;
  assign mon_rx_grp_o     = '0;
  assign mon_rx_pass_o    = 1'b0;
  assign mon_rx_match_o   = 1'b0;
  assign mon_rx_bad_o     = 1'b0;
  assign mon_rtl_db_vld_o = '0;
  assign mon_rtl_pass_o   = 1'b0;
`endif

`ifdef VME_FT_ON
  // The current zvt_ft learns an instruction's expected groups from the
  // array's g0p0 issue strobe. This fixture has no array: it issues slot 0
  // with tb_all_exp_grp_i on the first write after reset, and again after a
  // pass, so each run of writes is one instruction. Flags: tb_fpexp_i's
  // OF/NV as the group's mul-stage flags; no per-element adder flags.
  // rollback_i and rob_tag_i: rollback is internal now; the tag is the
  // issued instruction's.
  logic       iss_pending;
  logic [1:0] iss_slot;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      iss_pending <= 1'b1;
      iss_slot    <= '0;
    end else if (flush) begin
      iss_pending <= 1'b1;
      iss_slot    <= '0;
    end else begin
      if (tb_valid_i && iss_pending) iss_pending <= 1'b0;
      if (ft_pass_o) begin
        iss_pending <= 1'b1;
        iss_slot    <= iss_slot + 2'd1;
      end
    end
  end
  logic [`NUM_BLK-1:0][1:0] dut_pe_mulst;
  always_comb
    for (int b = 0; b < `NUM_BLK; b++)
      dut_pe_mulst[b] = {dut_pe_fpexp[b].of, dut_pe_fpexp[b].nv};
  logic [`NUM_BLK-1:0][1:0] dut_pe_slot_iss;
  always_comb
    for (int b = 0; b < `NUM_BLK; b++)
      dut_pe_slot_iss[b] = iss_slot;

  zvt_ft zvt_ft_inst (
    .clk(clk),
    .rst_n(rst_n),
    .flush(flush),

    .iss_g0_i(tb_valid_i && iss_pending),
    .iss_slot_i(iss_slot),
    .iss_exp_i(dut_pe_exp_grp),
    .iss_tag_i(rob_tag_i),
    .iss_pc_i('0),
    .iss_tile_i('0),
    .arr_busy_i(1'b0),

    .pe_wen_i(dut_pe_wen),
    .pe_mt_i(dut_pe_mt),
    .pe_sub_i(dut_pe_sub),
    .pe_data_i(dut_pe_data),
    .pe_pass_i(dut_pe_pass),
    .pe_grp_i(dut_pe_grp),
    .pe_slot_i(dut_pe_slot_iss),
    .pe_mulst_i(dut_pe_mulst),
    .pe_addst_i('0),

    .pe_sel_o(ft_pe_sel_o),
    .ft_wen_o(ft_wen_o),
    .ft_mt_o(ft_mt_o),
    .ft_sub_o(ft_sub_o),
    .ft_data_o(ft_data_o),

    .ft_fpexp_vld_o(ft_fpexp_vld_o),
    .ft_fpexp_o(ft_fpexp_o),
    .ft_fpexp_rdy_i(ft_fpexp_rdy_i),

    .ft_pass_o(ft_pass_o),
    .pass_tag_o(),
    .pass_pc_o(),
    .pass_tile_o(),
    .stop_o(),
    .rollback_o(),
    .head_slot_o(),
    .busy_o(),
    .ft_mismatch_o(ft_mismatch_o),
    .ft_trap_o(ft_trap_o),
    .ft_trap_tag_o(ft_trap_tag_o),
    .ft_trap_rspar_o()
  );
`else
  // If FT is not enabled, tie off outputs
  assign ft_pe_sel_o = 1'b0;
  assign ft_wen_o = '0;
  assign ft_mt_o = '0;
  assign ft_sub_o = '0;
  assign ft_data_o = '0;
  assign ft_fpexp_vld_o = 1'b0;
  assign ft_fpexp_o = '0;
  assign ft_pass_o = 1'b0;
  assign ft_mismatch_o = 1'b0;
  assign ft_trap_o = 1'b0;
  assign ft_trap_tag_o = '0;
`endif

endmodule
