// zvt_ft: compare-and-commit unit in front of the zvt_mt write ports
// (04-vme-ft-design.md §4.1 part 2, 05 M2).
//
// Each group of a matmul is issued twice, back to back. The first copy's
// write (byte enables, tile/subtile address, data, the pass/group/slot and
// the block's reduced OF/NV flags) is held in dupBuf; the second copy is
// compared against it. The comparison is at the granularity the write ports
// expose: per block, per port, per byte. Bytes that agree are written one
// cycle later, unless their done bit is already set.
//
// The write ports are packed [NUM_BLKPORT][SUBTILE_SIZE*8]; writeEn has one
// bit per byte. Element layout inside a port (zvt_pe_block) is not reproduced
// here, so there is nothing for this module to get wrong about it: it copies
// a byte through exactly when the enable bit for that byte is set in both
// copies and the two data bytes match.
//
// Stage 1 issues one instruction at a time (the RS pops on issue), so the
// in-order commit rule holds trivially and one done mask is enough. The
// per-slot machinery is kept so the first compare of the next instruction can
// precede this instruction's check once M3 decouples issue from release.
//
// Not done yet: driving the retire chain, retry counting, rollback, trap. A
// mismatch squashes the rest of the current instruction's writes and is
// reported on ft_mismatch_o. The rewrite source of the write mux
// (VME_FT_WCHK_ON) is wired in stage 2.

`ifdef VME_FT_ON

module zvt_ft (
  input  logic clk,
  input  logic rst_n,
  input  logic flush,

  // write ports from the PE array, before the mux into zvt_mt
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        pe_wen_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      pe_mt_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] pe_sub_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      pe_data_i,
  // which copy / group / slot these ports belong to, and the block's flags
  input  logic [`NUM_BLK-1:0]                             pe_pass_i,
  input  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0] pe_grp_i,
  input  logic [`NUM_BLK-1:0][1:0]                        pe_slot_i,
  input  RVFEXP_t [`NUM_BLK-1:0]                          pe_fpexp_i,
  // how many groups each block is expected to produce for the oldest instruction
  input  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0] pe_exp_grp_i,

  // write ports towards zvt_mt. pe_sel_o picks the delayed FT write; misc
  // writes (vtle, vtzero, vtmv.t.v) pass through in zvt.sv unchanged.
  output logic                                                            pe_sel_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_wen_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_mt_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_sub_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_data_o,

  // floating-point flags of compared-equal groups, towards the retire unit.
  // Flags are sticky in fcsr, so they are OR-merged while waiting for ready
  // and the PE pipeline is never stalled for them.
  output logic    ft_fpexp_vld_o,
  output RVFEXP_t ft_fpexp_o,
  input  logic    ft_fpexp_rdy_i,

  // oldest instruction fully checked and no mismatch -> release & retire
  output logic ft_pass_o,

  // a check found a mismatch; the rest of that instruction is squashed
  output logic ft_mismatch_o,

  // rollback command: clear done mask but keep dupBuf for the failing instruction
  input  logic rollback_i,

  // trap: retry exhausted for the oldest instruction
  output logic                      ft_trap_o,
  output logic [`ROB_TAG_WIDTH-1:0] ft_trap_tag_o,
  input  logic [`ROB_TAG_WIDTH-1:0] rob_tag_i  // rob_tag of oldest instruction
);

  localparam NB  = `NUM_BLK;
  localparam NP  = `NUM_BLKPORT;
  localparam NBY = `SUBTILE_SIZE;           // bytes (= enable bits) per port
  localparam NG  = `PROCESS_DELAY;
  localparam GW  = $clog2(`PROCESS_DELAY);

  logic ft_squash;
  logic ft_squash_set;

  // Fault injection (VME_FT_INJECT_ON, simulation only). One data bit of one
  // block is flipped, either in the first copy as it enters dupBuf (p0) or
  // in the second copy at the compare (p1). The commit writes the dupBuf
  // copy, so p0 is the site where a missed compare would corrupt the tile.
  //   +VME_FT_INJ_SITE=p0|p1   site (default p0)
  //   +VME_FT_INJ_N=<n>        fire on the n-th eligible write (0 = off)
  //   +VME_FT_INJ_PERSIST=1    ... and on every later one
  //   +VME_FT_INJ_BLK=<b>      block (default 0)
  //   +VME_FT_INJ_BIT=<i>      bit within the block's write data (default 0)
  // A write is eligible when it is the chosen copy of the chosen block and
  // the byte holding the chosen bit is enabled, so every fire is observable.
  logic [NB-1:0][NP-1:0][NBY*8-1:0] inj_p0_mask, inj_p1_mask;

  // --- dupBuf: the first copy, held for one cycle ----------------------
  logic [NB-1:0]                                   db_vld;
  logic [NB-1:0][NP-1:0][NBY-1:0]                  db_wen;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_MT)-1:0]      db_mt;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_SUBTILE)-1:0] db_sub;
  logic [NB-1:0][NP-1:0][NBY*8-1:0]                db_data;
  logic [NB-1:0][GW-1:0]                           db_grp;
  logic [NB-1:0][1:0]                              db_slot;
  RVFEXP_t [NB-1:0]                                db_fpexp;

  // A block presents a copy on any cycle it drives a write.
  logic [NB-1:0] blk_wr;
  logic [NB-1:0] cap_p0, cap_p1;
  always_comb begin
    for (int b = 0; b < NB; b++) begin
      blk_wr[b] = |pe_wen_i[b];
      cap_p0[b] = blk_wr[b] && (pe_pass_i[b] == 1'b0);
      cap_p1[b] = blk_wr[b] && (pe_pass_i[b] == 1'b1);
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      db_vld <= '0;
    end else if (flush) begin
      db_vld <= '0;
    end else begin
      for (int b = 0; b < NB; b++) begin
        if (cap_p0[b]) begin
          db_vld[b]  <= 1'b1;
          db_wen[b]  <= pe_wen_i[b];
          db_mt[b]   <= pe_mt_i[b];
          db_sub[b]  <= pe_sub_i[b];
          db_data[b] <= pe_data_i[b] ^ inj_p0_mask[b];
          db_grp[b]  <= pe_grp_i[b];
          db_slot[b] <= pe_slot_i[b];
          db_fpexp[b] <= pe_fpexp_i[b];
        end else if (cap_p1[b] || ft_squash_set) begin
          db_vld[b]  <= 1'b0;
        end
      end
    end
  end

  // --- compare, per block / port / byte --------------------------------
  // The group metadata (grp, slot, address, the block's OF/NV for this
  // write) must match for the copy to be comparable at all; then each enabled
  // byte must agree. A byte enabled in exactly one copy is a mismatch.
  // OF/NV are compared per block, reduced over the block's elements, which is
  // the granularity they are reported at.
  logic [NB-1:0]                   meta_ok;
  logic [NB-1:0][NP-1:0][NBY-1:0]  byte_ok;
  logic [NB-1:0]                   blk_bad;
  logic [NB-1:0][NP-1:0][NBY*8-1:0] cmp_data;
  assign cmp_data = pe_data_i ^ inj_p1_mask;

  always_comb begin
    for (int b = 0; b < NB; b++) begin
      meta_ok[b] = cap_p1[b] && db_vld[b]
                   && (db_grp[b]  == pe_grp_i[b])
                   && (db_slot[b] == pe_slot_i[b])
                   && (db_fpexp[b].of == pe_fpexp_i[b].of)
                   && (db_fpexp[b].nv == pe_fpexp_i[b].nv);
      blk_bad[b] = cap_p1[b] && !ft_squash
                   && (!db_vld[b] || !meta_ok[b]);
      for (int p = 0; p < NP; p++) begin
        if (meta_ok[b] && (db_mt[b][p] == pe_mt_i[b][p])
                       && (db_sub[b][p] == pe_sub_i[b][p])) begin
          for (int k = 0; k < NBY; k++) begin
            byte_ok[b][p][k] = db_wen[b][p][k] && pe_wen_i[b][p][k]
                               && (db_data[b][p][k*8 +: 8] == cmp_data[b][p][k*8 +: 8]);
            if ((db_wen[b][p][k] ^ pe_wen_i[b][p][k])
                || (db_wen[b][p][k] && pe_wen_i[b][p][k]
                    && (db_data[b][p][k*8 +: 8] != cmp_data[b][p][k*8 +: 8])))
              blk_bad[b] = 1'b1;
          end
        end else begin
          byte_ok[b][p] = '0;
          if (meta_ok[b]) blk_bad[b] = 1'b1;   // address mismatch
        end
      end
    end
  end

  assign ft_squash_set = |blk_bad;
  assign ft_mismatch_o = ft_squash_set;

  // --- retry counter and trap generation (M4) ---------------------------
  localparam RETRY_MAX = `VME_FT_RETRY_MAX;
  localparam RETRY_W = $clog2(RETRY_MAX + 2);  // +2 to hold max+1 for comparison
  logic [RETRY_W-1:0] retry_cnt;
  logic               retry_exhausted;

  assign retry_exhausted = (retry_cnt >= RETRY_MAX);
  assign ft_trap_o = ft_squash_set && retry_exhausted;
  assign ft_trap_tag_o = rob_tag_i;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush) begin
      retry_cnt <= '0;
    end else if (inst_complete) begin
      retry_cnt <= '0;  // success, reset for next instruction
    end else if (ft_squash_set && !retry_exhausted) begin
      retry_cnt <= retry_cnt + 1'b1;  // mismatch, increment
    end
  end

  // --- done mask, one bit per byte of the current instruction ----------
  logic [NB-1:0][NG-1:0][NP-1:0][NBY-1:0] done;
  logic [NB-1:0][NG-1:0][NP-1:0][NBY-1:0] done_next;

  // --- precise completion: track expected groups per block (04 §4.1) ----
  // Save pe_exp_grp_i when first p0 arrives, track which groups seen
  logic [NB-1:0][$clog2(`PROCESS_DELAY+1)-1:0] exp_grp_saved;
  logic                                         exp_grp_captured;
  logic [NB-1:0][NG-1:0]                        grp_seen;
  logic [NB-1:0]                                blk_all_grp_seen;

  // --- completeness: every enabled byte of every expected group seen ---
  // Block completion if any p0 arrives this cycle (dupBuf register not yet updated)
  logic blk_complete_simple;
  logic inst_complete;
  logic had_data;

  always_comb begin
    blk_complete_simple = 1'b1;
    // Prevent completion on the same cycle new p0 arrives (dupBuf update pending)
    if (|cap_p0)
      blk_complete_simple = 1'b0;
    // Check dupBuf pending bytes
    for (int b = 0; b < NB; b++)
      for (int p = 0; p < NP; p++)
        for (int k = 0; k < NBY; k++)
          if (db_vld[b] && db_wen[b][p][k]
              && !done[b][db_grp[b]][p][k] && !byte_ok[b][p][k])
            blk_complete_simple = 1'b0;
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush)
      had_data <= 1'b0;
    else if (inst_complete)
      had_data <= 1'b0;  // Priority: clear on complete even if new p0 arrives
    else if (rollback_i)
      had_data <= 1'b0;  // M4: clear on rollback, wait for retry
    else if (|cap_p0)
      had_data <= 1'b1;
  end

  // M5: Capture expected groups when first data arrives for precise completion
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush) begin
      exp_grp_saved    <= '0;
      exp_grp_captured <= 1'b0;
      grp_seen         <= '0;
    end else if (inst_complete) begin
      exp_grp_captured <= 1'b0;  // Reset for next instruction
      grp_seen         <= '0;
    end else if (rollback_i) begin
      // M5: Clear grp_seen on rollback - retry must rebuild completion from scratch
      // Preserve exp_grp_saved since it's the same logical instruction
      grp_seen         <= '0;
    end else begin
      // Capture expected groups on first p0
      if (!exp_grp_captured && |cap_p0) begin
        exp_grp_saved    <= pe_exp_grp_i;
        exp_grp_captured <= 1'b1;
      end
      // Track which groups have been seen (p1 arrived and cleared dupBuf)
      // A group is complete when p1 arrives, compares, and dupBuf clears
      for (int b = 0; b < NB; b++)
        if (cap_p1[b] && db_vld[b])
          grp_seen[b][db_grp[b]] <= 1'b1;
    end
  end

  // M5: Check if all expected groups have been seen for each enabled block
  always_comb begin
    for (int b = 0; b < NB; b++) begin
      blk_all_grp_seen[b] = 1'b1;
      // Check if this block is enabled (exp_grp > 0)
      if (exp_grp_saved[b] > 0) begin
        // Check all expected groups (0 to exp_grp-1) have been seen
        for (int g = 0; g < NG; g++)
          if (g < exp_grp_saved[b] && !grp_seen[b][g])
            blk_all_grp_seen[b] = 1'b0;
      end
    end
  end

  // M5: Precise completion - all enabled blocks must have seen all expected groups
  // and dupBuf must be empty (no pending compares)
  assign inst_complete = exp_grp_captured && (&blk_all_grp_seen)
                         && blk_complete_simple && (&(~db_vld))
                         && !ft_squash && !retry_exhausted;
  assign ft_pass_o = inst_complete;

`ifndef SYNTHESIS
  // Enhanced debug for M3: track slot/group and completeness
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      // M5: Log expected groups capture
      if (!exp_grp_captured && |cap_p0) begin
        $display("[VME_FT_EXP_GRP] %0t Captured expected groups: blk0=%0d blk1=%0d blk2=%0d blk3=%0d",
                 $time, pe_exp_grp_i[0], pe_exp_grp_i[1], pe_exp_grp_i[2], pe_exp_grp_i[3]);
      end

      // Log each p0/p1 arrival with slot and group info
      for (int b = 0; b < NB; b++) begin
        if (cap_p0[b])
          $display("[VME_FT_P0] %0t blk=%0d grp=%0d slot=%0d", $time, b, pe_grp_i[b], pe_slot_i[b]);
        if (cap_p1[b]) begin
          $display("[VME_FT_P1] %0t blk=%0d grp=%0d slot=%0d match=%b meta_ok=%b db_vld=%b db_slot=%0d db_grp=%0d",
                   $time, b, pe_grp_i[b], pe_slot_i[b], meta_ok[b] && !blk_bad[b], meta_ok[b],
                   db_vld[b], db_slot[b], db_grp[b]);
          // On mismatch, report first differing byte
          if (meta_ok[b] && blk_bad[b]) begin
            for (int p = 0; p < NP; p++) begin
              for (int k = 0; k < NBY; k++) begin
                if ((db_wen[b][p][k] ^ pe_wen_i[b][p][k]) ||
                    (db_wen[b][p][k] && pe_wen_i[b][p][k] &&
                     (db_data[b][p][k*8 +: 8] != cmp_data[b][p][k*8 +: 8]))) begin
                  $display("[VME_FT_MISMATCH] %0t blk=%0d port=%0d byte=%0d db_wen=%b pe_wen=%b db_data=0x%02x pe_data=0x%02x mt=%0d sub=%0d",
                           $time, b, p, k, db_wen[b][p][k], pe_wen_i[b][p][k],
                           db_data[b][p][k*8 +: 8], cmp_data[b][p][k*8 +: 8],
                           db_mt[b][p], db_sub[b][p]);
                  break; // Report only first mismatch per block
                end
              end
            end
          end
        end
      end

      // M5: Log inst_complete with precise completion state
      if (inst_complete) begin
        $display("[VME_FT_COMPLETE] %0t ft_squash=%b blk_complete=%b db_vld=%b all_grp_seen=%b",
                 $time, ft_squash, blk_complete_simple, db_vld, blk_all_grp_seen);
        for (int b = 0; b < NB; b++)
          if (exp_grp_saved[b] > 0)
            $display("  blk=%0d exp_grp=%0d seen_mask=%b", b, exp_grp_saved[b], grp_seen[b]);
      end

      // Log ft_squash transitions
      if (ft_squash_set && !ft_squash)
        $display("[VME_FT_SQUASH] %0t SET blk_bad=%b", $time, blk_bad);
    end
  end
`endif

  // --- delayed write ----------------------------------------------------
  // M4: Commit at int32 element granularity (4 bytes) to avoid partial writes
  // on mismatch. An element commits only when all 4 bytes match and are not done.
  localparam ELEM_BYTES = 4;  // int32 element size
  localparam NUM_ELEM = NBY / ELEM_BYTES;  // elements per port

  logic                                            commit_vld;
  logic [NB-1:0][NP-1:0][NBY-1:0]                  cmt_wen;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_MT)-1:0]      cmt_mt;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_SUBTILE)-1:0] cmt_sub;
  logic [NB-1:0][NP-1:0][NBY*8-1:0]                cmt_data;
  logic [NB-1:0][NP-1:0][NUM_ELEM-1:0]             elem_ok;  // per-element match

  always_comb begin
    // Check if each element (4 consecutive bytes) is fully matched
    for (int b = 0; b < NB; b++)
      for (int p = 0; p < NP; p++)
        for (int e = 0; e < NUM_ELEM; e++) begin
          elem_ok[b][p][e] = 1'b1;
          for (int i = 0; i < ELEM_BYTES; i++) begin
            automatic int k = e * ELEM_BYTES + i;
            if (!byte_ok[b][p][k] || done[b][db_grp[b]][p][k])
              elem_ok[b][p][e] = 1'b0;
          end
        end

    // Commit all bytes of matched elements atomically
    cmt_wen  = '0;
    cmt_mt   = db_mt;
    cmt_sub  = db_sub;
    cmt_data = db_data;
    for (int b = 0; b < NB; b++)
      for (int p = 0; p < NP; p++)
        for (int e = 0; e < NUM_ELEM; e++)
          if (elem_ok[b][p][e] && !ft_squash)
            for (int i = 0; i < ELEM_BYTES; i++)
              cmt_wen[b][p][e*ELEM_BYTES+i] = 1'b1;
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      commit_vld <= 1'b0;
      ft_wen_o   <= '0;
    end else begin
      commit_vld <= (|cmt_wen) && !flush;
      ft_wen_o   <= cmt_wen;
      ft_mt_o    <= cmt_mt;
      ft_sub_o   <= cmt_sub;
      ft_data_o  <= cmt_data;
    end
  end
  assign pe_sel_o = commit_vld;

`ifndef SYNTHESIS
  // M4: Debug element-level commits to track 128 vs 156 bytes issue
  always_ff @(posedge clk) begin
    if (rst_n && !flush && (|cmt_wen)) begin
      for (int b = 0; b < NB; b++)
        for (int p = 0; p < NP; p++)
          for (int e = 0; e < NUM_ELEM; e++)
            if (elem_ok[b][p][e] && !ft_squash) begin
              automatic int byte_cnt = 0;
              for (int i = 0; i < ELEM_BYTES; i++)
                if (cmt_wen[b][p][e*ELEM_BYTES+i]) byte_cnt++;
              if (byte_cnt > 0)
                $display("[VME_FT_COMMIT] %0t blk=%0d port=%0d elem=%0d bytes=%0d mt=%0d sub=%0d data=0x%08x grp=%0d slot=%0d",
                         $time, b, p, e, byte_cnt, db_mt[b][p], db_sub[b][p],
                         db_data[b][p][(e*ELEM_BYTES)*8 +: 32], db_grp[b], db_slot[b]);
            end
    end
  end
`endif

  // --- floating-point flags ---------------------------------------------
  // A block's flags are reported when its two copies compare equal. A group
  // compared again after a retry ORs in the same flags, which is harmless.
  RVFEXP_t fpexp_new, fpexp_acc;
  logic    fpexp_acc_vld;
  always_comb begin
    fpexp_new = '0;
    for (int b = 0; b < NB; b++)
      if (meta_ok[b] && !blk_bad[b] && !ft_squash) begin
        fpexp_new.of = fpexp_new.of | pe_fpexp_i[b].of;
        fpexp_new.nv = fpexp_new.nv | pe_fpexp_i[b].nv;
      end
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      fpexp_acc_vld <= 1'b0;
      fpexp_acc     <= '0;
    end else if (fpexp_acc_vld && ft_fpexp_rdy_i) begin
      fpexp_acc_vld <= |fpexp_new;
      fpexp_acc     <= fpexp_new;
    end else if (|fpexp_new) begin
      fpexp_acc_vld <= 1'b1;
      fpexp_acc     <= fpexp_acc | fpexp_new;
    end
  end
  assign ft_fpexp_vld_o = fpexp_acc_vld;
  assign ft_fpexp_o     = fpexp_acc;

  // --- done / squash state ----------------------------------------------
  // M4: Update done at element granularity to match commit granularity
  always_comb begin
    done_next = done;
    for (int b = 0; b < NB; b++)
      for (int p = 0; p < NP; p++)
        for (int e = 0; e < NUM_ELEM; e++)
          if (elem_ok[b][p][e] && !ft_squash)
            for (int i = 0; i < ELEM_BYTES; i++)
              done_next[b][db_grp[b]][p][e*ELEM_BYTES+i] = 1'b1;
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush) begin
      done      <= '0;
      ft_squash <= 1'b0;
    end else if (ft_pass_o) begin
      // M4: Clear done when instruction passes (releases from RS), so next
      // instruction starts with clean done mask.
      done      <= '0;
      ft_squash <= 1'b0;
  `ifndef SYNTHESIS
      $display("[VME_FT_DONE_CLEAR] %0t ft_pass clears done for next instruction", $time);
  `endif
    end else if (rollback_i) begin
      // M4: On rollback, preserve done for already-committed elements (04 §4.1 ②).
      // This avoids re-writing successfully committed elements on retry.
      // Note: done is NOT cleared here, only ft_squash.
      ft_squash <= 1'b0;         // clear squash to allow retry
  `ifndef SYNTHESIS
      $display("[VME_FT_ROLLBACK_DONE] %0t rollback preserves done mask", $time);
  `endif
    end else begin
      done      <= done_next;
      if (ft_squash_set) ft_squash <= 1'b1;
    end
  end

`ifdef VME_FT_INJECT_ON
  localparam BW = NP*NBY*8;                 // write data bits per block
  int unsigned inj_n, inj_persist, inj_blk, inj_bit, inj_p1, inj_cnt;
  string       inj_site;
  initial begin
    if (!$value$plusargs("VME_FT_INJ_N=%d", inj_n))             inj_n       = 0;
    if (!$value$plusargs("VME_FT_INJ_PERSIST=%d", inj_persist)) inj_persist = 0;
    if (!$value$plusargs("VME_FT_INJ_BLK=%d", inj_blk))         inj_blk     = 0;
    if (!$value$plusargs("VME_FT_INJ_BIT=%d", inj_bit))         inj_bit     = 0;
    if (!$value$plusargs("VME_FT_INJ_SITE=%s", inj_site))       inj_site    = "p0";
    inj_p1 = (inj_site == "p1");
    if ((inj_site != "p0") && (inj_site != "p1"))
      $error("zvt_ft: +VME_FT_INJ_SITE=%s not implemented (p0, p1)", inj_site);
    if ((inj_blk >= NB) || (inj_bit >= BW))
      $error("zvt_ft: +VME_FT_INJ_BLK=%0d / +VME_FT_INJ_BIT=%0d out of range", inj_blk, inj_bit);
  end

  logic inj_elig, inj_fire;
  always_comb begin
    int unsigned port, pbit;
    port     = inj_bit / (NBY*8);
    pbit     = inj_bit % (NBY*8);
    inj_elig = (inj_n != 0) && (inj_blk < NB) && (inj_bit < BW) && !flush
               && (inj_p1 ? cap_p1[inj_blk] : cap_p0[inj_blk])
               && pe_wen_i[inj_blk][port][pbit/8];
    inj_fire = inj_elig && ((inj_persist != 0) ? (inj_cnt + 1 >= inj_n)
                                               : (inj_cnt + 1 == inj_n));
    inj_p0_mask = '0;
    inj_p1_mask = '0;
    if (inj_fire) begin
      if (inj_p1) inj_p1_mask[inj_blk][port][pbit] = 1'b1;
      else        inj_p0_mask[inj_blk][port][pbit] = 1'b1;
    end
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)        inj_cnt <= 0;
    else if (inj_elig) inj_cnt <= inj_cnt + 1;
  end

  // [VME_FT] log and end-of-simulation counts.
  longint unsigned st_cmp, st_mismatch, st_inject, st_commit_bytes;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      st_cmp <= 0; st_mismatch <= 0; st_inject <= 0; st_commit_bytes <= 0;
    end else begin
      st_cmp          <= st_cmp + $countones(cap_p1);
      st_mismatch     <= st_mismatch + 64'(ft_squash_set);
      st_inject       <= st_inject + 64'(inj_fire);
      st_commit_bytes <= st_commit_bytes + $countones(cmt_wen);
    end
  end
  always_ff @(posedge clk) begin
    if (rst_n && inj_fire)
      $display("[VME_FT] %0t inject site=%s blk=%0d bit=%0d grp=%0d slot=%0d", $time,
               inj_site, inj_blk, inj_bit, pe_grp_i[inj_blk], pe_slot_i[inj_blk]);
    if (rst_n && ft_squash_set)
      for (int b = 0; b < NB; b++)
        if (blk_bad[b])
          $display("[VME_FT] %0t mismatch blk=%0d grp=%0d slot=%0d -> squash", $time,
                   b, pe_grp_i[b], pe_slot_i[b]);
  end
  final
    $display("[VME_FT] stats: compares=%0d mismatch=%0d inject=%0d commit_bytes=%0d",
             st_cmp, st_mismatch, st_inject, st_commit_bytes);
`else
  assign inj_p0_mask = '0;
  assign inj_p1_mask = '0;
`endif

`ifndef SYNTHESIS
  // The two copies of a block's group must arrive in consecutive cycles.
  always @(posedge clk) begin
    if (rst_n && !flush) begin
      for (int b = 0; b < NB; b++) begin
        if (cap_p1[b] && !db_vld[b])
          $error("zvt_ft: second copy of block %0d with no first copy", b);
        if (cap_p0[b] && db_vld[b])
          $error("zvt_ft: first copy of block %0d overwrites one not yet compared", b);
      end
    end
  end
`endif

endmodule

`endif // VME_FT_ON
