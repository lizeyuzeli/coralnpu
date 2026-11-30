// zvt_ft: compare-and-commit unit in front of the zvt_mt write ports, plus
// the in-order check, rollback and trap control of VME FT stage 1
// (04-vme-ft-design.md §4.1 parts 2 and 4).
//
// Each group of a matmul is issued twice, back to back, so on every block's
// write ports the two copies of a group arrive on consecutive cycles. The
// first copy (byte enables, tile/subtile address, data, group, slot, the
// group's mul-stage OF/NV and each element's adder OF/NV) is held in dupBuf;
// the second copy is compared against it element by element (4 bytes).
//
// Several PE instructions can be in flight. Each one has a slot (2 bits,
// assigned in RS order by zvt_pe_array). Per slot this unit keeps what it
// needs to know when that instruction is fully checked: the groups each
// block will produce, taken at its g0p0 issue, and who it is (rob_tag, pc,
// tile, attempt number).
//
// In-order commit: only the oldest unchecked instruction (the head) may
// write the tile. Its matching, not-yet-done elements are written one cycle
// after the compare, from dupBuf, and marked done. The head is checked when
// every expected group of every block has compared equal. Timing makes the
// next instruction's first compare (block 0, g0) land no earlier than the
// head's last one, at the earliest in the same cycle; in that cycle the head
// passes and the next instruction's compare commits as the new head (the
// done mask is cleared and gets the new head's bits in the same update). A
// compare that belongs to neither is impossible by construction; if it
// happens anyway it is treated like a mismatch, so the work is redone.
//
// Rollback: a mismatch in the head (or in the new head on the handover
// cycle) stops issue. Once the array has drained, the RS view and the
// array's group/slot counters are rewound to the head, which is reissued with
// its done mask kept, and everything younger is redone from scratch (younger
// instructions never commit, so they have nothing to keep). The
// VME_FT_RETRY_MAX-th consecutive failure of the same head (04 §4.1 part 4,
// §5.2) is not rolled back: it pulses ft_err_o for the host status word
// (ft_cause) and issue stays stopped until reset, so the failed instruction
// is never redone and never reported twice. With the default 3, two failures
// roll back and the third is reported, so at most 3 attempts are issued.
// RETRY_MAX=0 (detect only) reports the first failure, like 1.
//
// Recovery starts at the head's first failing compare rather than waiting
// for its last one: nothing younger can have written the tile, and the
// head's elements that did not commit are simply redone.
//
// fflags: the mul-stage flags of a group count once any element of it
// commits, each element's adder flags count when that element commits. They
// are accumulated for the head and handed to the retire side when it passes.

`ifdef VME_FT_ON

module zvt_ft #(
  // minimum drain cycles after a mismatch, on top of waiting for the array
  // and dupBuf to be empty
  parameter int DRAIN_MIN = 4
) (
  input  logic clk,
  input  logic rst_n,
  input  logic flush,

  // issue side (zvt_pe_array): one strobe per accepted g0p0
  input  logic                                              iss_g0_i,
  input  logic [1:0]                                        iss_slot_i,
  input  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0] iss_exp_i,
  input  logic [`ROB_TAG_WIDTH-1:0]                         iss_tag_i,
  input  logic [`PC_WIDTH-1:0]                              iss_pc_i,
  input  logic [$clog2(`NUM_MT)-1:0]                        iss_tile_i,
  input  logic                                              arr_busy_i,

  // write ports from the PE array, before the mux into zvt_mt
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        pe_wen_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      pe_mt_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] pe_sub_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      pe_data_i,
  input  logic [`NUM_BLK-1:0]                                             pe_pass_i,
  input  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0]                 pe_grp_i,
  input  logic [`NUM_BLK-1:0][1:0]                                        pe_slot_i,
  input  logic [`NUM_BLK-1:0][1:0]                                        pe_mulst_i,
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][3:0][1:0]                 pe_addst_i,

  // checked write towards zvt_mt (pe_sel_o: drive it this cycle)
  output logic                                                            pe_sel_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_wen_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_mt_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_sub_o,
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_data_o,

  // flags of checked instructions, towards the retire unit. Sticky in fcsr,
  // so they are OR-merged while waiting and nothing ever stalls for them.
  output logic    ft_fpexp_vld_o,
  output RVFEXP_t ft_fpexp_o,
  input  logic    ft_fpexp_rdy_i,

  // head fully checked this cycle: release its RS entries and retire it
  output logic                          ft_pass_o,
  output logic [`PC_WIDTH-1:0]          pass_pc_o,
  output logic [$clog2(`NUM_MT)-1:0]    pass_tile_o,

  // control
  output logic        stop_o,         // stop PE issue: draining or failed
  output logic        rollback_o,     // rewind RS view and array counters
  output logic [1:0]  head_slot_o,    // slot the array restarts from
  output logic        busy_o,         // unchecked PE work or a pending write
  output logic        ft_mismatch_o,  // a check failed this cycle
`ifdef VME_FT_RSPAR_ON
  // RS payload parity failed on the oldest RS entry (zvt_ft_rs par_trap).
  // Nothing older is unchecked, so this is the only error that can be due.
  input  logic                      rs_par_trap_i,
`endif
  // Uncorrectable error, one-cycle pulse. Not a trap: the host reads the
  // cause in the status word (RvvCore's ft_cause) and issue stays stopped
  // until reset. Cause of ft_err_o, valid with it: 1 = RS payload parity,
  // 0 = retries exhausted.
  output logic                      ft_err_o,
  output logic                      ft_err_rspar_o
);

  localparam int NB  = `NUM_BLK;
  localparam int NP  = `NUM_BLKPORT;
  localparam int NBY = `SUBTILE_SIZE;     // bytes (= enable bits) per port
  localparam int NE  = NBY / 4;           // 32-bit elements per port
  localparam int NG  = `PROCESS_DELAY;
  localparam int GW  = $clog2(`PROCESS_DELAY);
  localparam int CW  = $clog2(`PROCESS_DELAY+1);
  localparam int NS  = 4;                 // slots
  localparam int TW  = `ROB_TAG_WIDTH;
  localparam int MTW = $clog2(`NUM_MT);
  localparam int SBW = $clog2(`NUM_SUBTILE);
  localparam int RETRY_MAX = `VME_FT_RETRY_MAX;
  localparam int RW  = $clog2(RETRY_MAX + 2);

  // ------------------------------------------------------------------
  // per-slot record
  // ------------------------------------------------------------------
  logic [NS-1:0]                 s_act;    // issued in the current attempt, not yet passed
  logic [NS-1:0]                 s_known;  // issued at least once since it was allocated
  logic [NS-1:0][NB-1:0][CW-1:0] s_exp;
`ifndef SYNTHESIS
  // rob_tag of each slot, for the [VME_FT_*] trace only: nothing in the
  // commit, replay or report path reads it.
  logic [NS-1:0][TW-1:0]         s_tag;
`endif
  logic [NS-1:0][`PC_WIDTH-1:0]  s_pc;
  logic [NS-1:0][MTW-1:0]        s_tile;
  logic [NS-1:0][7:0]            s_att;    // attempt number, for the logs

  // head state
  logic [1:0]                    h;        // head slot
  logic [1:0]                    hn;       // h + 1
  logic [NB-1:0][NG-1:0][NP-1:0][NE-1:0] done;
  logic [NB-1:0][NG-1:0]         seen;     // groups of the head compared equal
  logic [1:0]                    hflags;   // {of, nv} of what the head committed
  logic [RW-1:0]                 retry_cnt;
  logic [31:0]                   pass_cnt; // checked instructions since reset/flush

  assign hn          = h + 2'd1;
  assign head_slot_o = h;

  typedef enum logic [1:0] {
    FT_IDLE   = 2'd0,
    FT_DRAIN  = 2'd1,
    FT_ROLLBACK = 2'd2,
    FT_FAILED = 2'd3     // out of retries or bad RS payload: issue stays stopped
  } ft_state_t;
  ft_state_t state;
  logic [7:0] drain_cnt;
  logic       idle;
  assign idle   = (state == FT_IDLE);
  assign stop_o = !idle;

  // fault injection masks (VME_FT_INJECT_ON), zero otherwise
  logic [NB-1:0][NP-1:0][NBY*8-1:0] inj_p0_mask, inj_p1_mask;
  // site dupbuf: a bit of the held copy (data, enables, subtile, tile)
  // flips while it sits in dupBuf, modelled as XOR at capture
  logic [NB-1:0][NP-1:0][NBY-1:0]                  inj_db_wen_mask;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_SUBTILE)-1:0] inj_db_sub_mask;
  logic [NB-1:0][NP-1:0][$clog2(`NUM_MT)-1:0]      inj_db_mt_mask;
  logic                             inj_done_fire;
  logic [NB-1:0][NG-1:0][NP-1:0][NE-1:0] inj_done_mask;
`ifdef VME_FT_INJECT_ON
  int unsigned inj_n, inj_persist, inj_blk, inj_bit, inj_cnt;
  int unsigned inj_insn, inj_att, inj_grp;
  string       inj_site;
  logic        s_p0, s_p1, s_db, s_dn, inj_grp_any;
`endif

  // ------------------------------------------------------------------
  // dupBuf: the first copy of each block's group, held one cycle
  // ------------------------------------------------------------------
  logic [NB-1:0]                         db_vld;
  logic [NB-1:0][NP-1:0][NBY-1:0]        db_wen;
  logic [NB-1:0][NP-1:0][MTW-1:0]        db_mt;
  logic [NB-1:0][NP-1:0][SBW-1:0]        db_sub;
  logic [NB-1:0][NP-1:0][NBY*8-1:0]      db_data;
  logic [NB-1:0][GW-1:0]                 db_grp;
  logic [NB-1:0][1:0]                    db_slot;
  logic [NB-1:0][1:0]                    db_mulst;
  logic [NB-1:0][NP-1:0][NE-1:0][1:0]    db_addst;

  logic [NB-1:0] cap_p0, cap_p1;
  always_comb begin
    for (int b = 0; b < NB; b++) begin
      cap_p0[b] = (|pe_wen_i[b]) && !pe_pass_i[b];
      cap_p1[b] = (|pe_wen_i[b]) &&  pe_pass_i[b];
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      db_vld <= '0;
    end else if (flush || rollback_o) begin
      db_vld <= '0;
    end else begin
      for (int b = 0; b < NB; b++) begin
        if (cap_p0[b]) begin
          db_vld[b]   <= 1'b1;
          db_wen[b]   <= pe_wen_i[b] ^ inj_db_wen_mask[b];
          db_mt[b]    <= pe_mt_i[b]  ^ inj_db_mt_mask[b];
          db_sub[b]   <= pe_sub_i[b] ^ inj_db_sub_mask[b];
          db_data[b]  <= pe_data_i[b] ^ inj_p0_mask[b];
          db_grp[b]   <= pe_grp_i[b];
          db_slot[b]  <= pe_slot_i[b];
          db_mulst[b] <= pe_mulst_i[b];
          db_addst[b] <= pe_addst_i[b];
        end else if (cap_p1[b]) begin
          db_vld[b]   <= 1'b0;
        end
      end
    end
  end

  // ------------------------------------------------------------------
  // compare
  // ------------------------------------------------------------------
  logic [NB-1:0][NP-1:0][NBY*8-1:0] cmp_data;
  assign cmp_data = pe_data_i ^ inj_p1_mask;

  logic [NB-1:0]                 meta_ok;   // group, slot, mul flags agree
  logic [NB-1:0][NP-1:0][NE-1:0] ev;        // element enabled in either copy
  logic [NB-1:0][NP-1:0][NE-1:0] em;        // element agrees completely
  always_comb begin
    for (int b = 0; b < NB; b++) begin
      meta_ok[b] = db_vld[b] && (db_grp[b] == pe_grp_i[b]) && (db_slot[b] == pe_slot_i[b])
                   && (db_mulst[b] == pe_mulst_i[b]);
      for (int p = 0; p < NP; p++) begin
        for (int e = 0; e < NE; e++) begin
          logic [3:0] en0, en1;
          logic       dm;
          en0 = db_wen[b][p][4*e +: 4];
          en1 = pe_wen_i[b][p][4*e +: 4];
          dm  = 1'b1;
          for (int k = 0; k < 4; k++)
            if (en0[k] && (db_data[b][p][(4*e+k)*8 +: 8] != cmp_data[b][p][(4*e+k)*8 +: 8]))
              dm = 1'b0;
          ev[b][p][e] = |(en0 | en1);
          em[b][p][e] = meta_ok[b] && (db_mt[b][p] == pe_mt_i[b][p]) && (db_sub[b][p] == pe_sub_i[b][p])
                        && (en0 == en1) && dm && (db_addst[b][p][e] == pe_addst_i[b][p][e]);
        end
      end
    end
  end

  // whose compare is it
  logic [NB-1:0] is_head, is_next;
  logic [NB-1:0][NP-1:0][NE-1:0] dmask;    // done bits that apply to this compare
  logic [NB-1:0] blk_bad;
  always_comb begin
    for (int b = 0; b < NB; b++) begin
      is_head[b] = cap_p1[b] && (pe_slot_i[b] == h)  && s_act[h];
      is_next[b] = cap_p1[b] && (pe_slot_i[b] == hn) && s_act[hn];
      // only the head has ever committed, so a new head has nothing done
      dmask[b]   = is_head[b] ? done[b][pe_grp_i[b]] : '0;
      blk_bad[b] = cap_p1[b] && (!meta_ok[b] || |(ev[b] & ~em[b] & ~dmask[b]));
    end
  end

  // head complete?
  logic [NB-1:0][NG-1:0] head_seen_now, next_seen_now;
  logic                  head_fail_now, complete, pass_now;
  logic [NB-1:0]         next_ok;
  logic                  next_fail_now, orphan_now, proto_err, fail_now;
  always_comb begin
    head_seen_now = '0;
    next_seen_now = '0;
    for (int b = 0; b < NB; b++) begin
      if (is_head[b] && !blk_bad[b]) head_seen_now[b][pe_grp_i[b]] = 1'b1;
      if (is_next[b] && !blk_bad[b]) next_seen_now[b][pe_grp_i[b]] = 1'b1;
    end
    head_fail_now = |(is_head & blk_bad);
    complete      = s_act[h];
    for (int b = 0; b < NB; b++)
      for (int g = 0; g < NG; g++)
        if ((g < int'(s_exp[h][b])) && !(seen[b][g] || head_seen_now[b][g]))
          complete = 1'b0;
    pass_now      = idle && complete && !head_fail_now;
    next_ok       = is_next & {NB{pass_now}};
    next_fail_now = pass_now && |(is_next & blk_bad);
    // The next instruction's first compare may share a cycle with the
    // head's last one; if the head fails there, that compare is squashed
    // with the rest. Anything else that is neither head nor handover is an
    // orphan: it can only come from a fault, and forces a rollback.
    orphan_now    = |(cap_p1 & ~is_head & ~is_next) ||
                    ((|is_next) && !pass_now && !head_fail_now);
    // a second copy with no first, or a first copy that was never compared
    proto_err     = |(cap_p0 & db_vld);
    fail_now      = idle && (head_fail_now || next_fail_now || orphan_now || proto_err);
  end
  // a pass on the flush cycle belongs to flushed work: it must not release,
  // retire or start a retire record
  assign ft_pass_o     = pass_now && !flush;
  assign ft_mismatch_o = fail_now;
  assign pass_pc_o     = s_pc[h];
  assign pass_tile_o   = s_tile[h];

  // ------------------------------------------------------------------
  // commit: matching, not-done elements of the head (or of the new head on
  // the handover cycle), written one cycle later from dupBuf
  // ------------------------------------------------------------------
  logic [NB-1:0][NP-1:0][NE-1:0] cm;
  logic [NB-1:0]                 cm_blk;
  logic [1:0]                    fl_head, fl_next;
  always_comb begin
    fl_head = '0;
    fl_next = '0;
    for (int b = 0; b < NB; b++) begin
      cm[b]     = (idle && (is_head[b] || next_ok[b]) && meta_ok[b]) ? (ev[b] & em[b] & ~dmask[b]) : '0;
      cm_blk[b] = |cm[b];
      for (int p = 0; p < NP; p++)
        for (int e = 0; e < NE; e++)
          if (cm[b][p][e]) begin
            if (is_head[b]) fl_head |= db_addst[b][p][e];
            else            fl_next |= db_addst[b][p][e];
          end
      if (cm_blk[b]) begin
        if (is_head[b]) fl_head |= db_mulst[b];
        else            fl_next |= db_mulst[b];
      end
    end
  end

  logic                         commit_vld;
  logic [NB-1:0]                cmq_blk;
  logic [NB-1:0][NP-1:0][NE-1:0] cmq;
  logic [NB-1:0][1:0]           cmq_slot;
  logic [NB-1:0][GW-1:0]        cmq_grp;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      commit_vld <= 1'b0;
      ft_wen_o   <= '0;
      cmq        <= '0;
      cmq_blk    <= '0;
    end else begin
      commit_vld <= (|cm_blk) && !flush;
      cmq        <= flush ? '0 : cm;
      cmq_blk    <= flush ? '0 : cm_blk;
      for (int b = 0; b < NB; b++)
        for (int p = 0; p < NP; p++)
          for (int e = 0; e < NE; e++)
            ft_wen_o[b][p][4*e +: 4] <= {4{cm[b][p][e] && !flush}};
      ft_mt_o    <= db_mt;
      ft_sub_o   <= db_sub;
      ft_data_o  <= db_data;
      cmq_slot   <= pe_slot_i;
      cmq_grp    <= pe_grp_i;
    end
  end
  assign pe_sel_o = commit_vld;

  // ------------------------------------------------------------------
  // fflags towards the retire side
  // ------------------------------------------------------------------
  RVFEXP_t fp_new, fp_acc;
  logic    fp_acc_vld;
  always_comb begin
    fp_new    = '0;
    fp_new.of = pass_now && (hflags[1] | fl_head[1]);
    fp_new.nv = pass_now && (hflags[0] | fl_head[0]);
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      fp_acc_vld <= 1'b0;
      fp_acc     <= '0;
    end else if (flush) begin
      fp_acc_vld <= 1'b0;
      fp_acc     <= '0;
    end else if (fp_acc_vld && ft_fpexp_rdy_i) begin
      fp_acc_vld <= |fp_new;
      fp_acc     <= fp_new;
    end else if (|fp_new) begin
      fp_acc_vld <= 1'b1;
      fp_acc     <= fp_acc | fp_new;
    end
  end
  assign ft_fpexp_vld_o = fp_acc_vld;
  assign ft_fpexp_o     = fp_acc;

  // ------------------------------------------------------------------
  // head state: done, seen, flags, head pointer
  // ------------------------------------------------------------------
  logic [NB-1:0][NG-1:0][NP-1:0][NE-1:0] done_nx;
  always_comb begin
    done_nx = done;
    for (int b = 0; b < NB; b++)
      if (is_head[b]) done_nx[b][pe_grp_i[b]] = done[b][pe_grp_i[b]] | cm[b];
    done_nx = done_nx ^ inj_done_mask;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      done     <= '0;
      seen     <= '0;
      hflags   <= '0;
      h        <= '0;
      pass_cnt <= '0;
    end else if (flush) begin
      done     <= '0;
      seen     <= '0;
      hflags   <= '0;
      h        <= '0;
      pass_cnt <= '0;
    end else if (rollback_o) begin
      // the head is reissued: its done mask and flags stay, it must compare
      // every group again
      seen     <= '0;
    end else if (pass_now) begin
      // handover: the new head starts with what it committed this cycle
      h        <= hn;
      pass_cnt <= pass_cnt + 1;
      hflags   <= fl_next;
      seen     <= next_seen_now;
      done     <= '0;
      for (int b = 0; b < NB; b++)
        if (next_ok[b]) done[b][pe_grp_i[b]] <= cm[b];
    end else begin
      hflags   <= hflags | fl_head;
      seen     <= seen | head_seen_now;
      done     <= done_nx;
    end
  end

  // per-slot record
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      s_act   <= '0;
      s_known <= '0;
      s_att   <= '0;
`ifndef SYNTHESIS
      s_tag   <= '0;
`endif
    end else if (flush) begin
      s_act   <= '0;
      s_known <= '0;
      s_att   <= '0;
`ifndef SYNTHESIS
      s_tag   <= '0;
`endif
    end else begin
      if (rollback_o) s_act <= '0;
      if (pass_now) begin
        s_act[h]   <= 1'b0;
        s_known[h] <= 1'b0;
      end
      if (iss_g0_i) begin
        s_act[iss_slot_i]   <= 1'b1;
        s_known[iss_slot_i] <= 1'b1;
        s_exp[iss_slot_i]   <= iss_exp_i;
`ifndef SYNTHESIS
        s_tag[iss_slot_i]   <= iss_tag_i;
`endif
        s_pc[iss_slot_i]    <= iss_pc_i;
        s_tile[iss_slot_i]  <= iss_tile_i;
        s_att[iss_slot_i]   <= s_known[iss_slot_i] ? s_att[iss_slot_i] + 8'd1 : 8'd0;
      end
    end
  end

  // ------------------------------------------------------------------
  // rollback / trap
  // ------------------------------------------------------------------
  // retry_cnt = rollbacks of this head so far; the failure being handled is
  // number retry_cnt+1, and the RETRY_MAX-th one traps
  logic retry_left;
  assign retry_left = (int'(retry_cnt) + 1 < RETRY_MAX);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state      <= FT_IDLE;
      drain_cnt  <= '0;
      retry_cnt  <= '0;
      rollback_o <= 1'b0;
      ft_err_o   <= 1'b0;
      ft_err_rspar_o <= 1'b0;
    end else if (flush) begin
      state      <= FT_IDLE;
      drain_cnt  <= '0;
      retry_cnt  <= '0;
      rollback_o <= 1'b0;
      ft_err_o   <= 1'b0;
    end else begin
      rollback_o <= 1'b0;
      ft_err_o   <= 1'b0;
    `ifdef VME_FT_RSPAR_ON
      if (rs_par_trap_i && (state != FT_FAILED)) begin
        state           <= FT_FAILED;
        ft_err_o        <= 1'b1;
        ft_err_rspar_o  <= 1'b1;
      end else
    `endif
      case (state)
        FT_IDLE: begin
          if (pass_now) retry_cnt <= '0;   // the new head starts its own count
          if (fail_now) begin
            state     <= FT_DRAIN;
            drain_cnt <= '0;
          end
        end
        FT_DRAIN: begin
          if (drain_cnt != 8'hff) drain_cnt <= drain_cnt + 8'd1;
          // a first copy whose second was never issued may still sit in
          // dupBuf; the rollback clears it
          if ((int'(drain_cnt) >= DRAIN_MIN) && !arr_busy_i && !commit_vld) begin
            if (retry_left) begin
              state      <= FT_ROLLBACK;
              rollback_o <= 1'b1;
            end else begin
              state           <= FT_FAILED;
              ft_err_o        <= 1'b1;
              ft_err_rspar_o  <= 1'b0;
            end
          end
        end
        FT_ROLLBACK: begin
          retry_cnt <= retry_cnt + 1'b1;
          state     <= FT_IDLE;
        end
        default: ;  // FT_FAILED: issue stays stopped until reset
      endcase
    end
  end

  assign busy_o = (|s_act) || !idle || commit_vld || (|db_vld);

  // ------------------------------------------------------------------
  // fault injection (simulation only)
  // ------------------------------------------------------------------
`ifdef VME_FT_INJECT_ON
  // Sites: p0 (first copy entering dupBuf), p1 (second copy at the compare),
  // dupbuf (a held dupBuf field), done (a done bit of the head). Selection:
  //   +VME_FT_INJ_SITE=p0|p1|dupbuf|done   (bskew: zvt_pe_array, rs_mid: RS)
  //   +VME_FT_INJ_BLK=<b>                  block (default 0)
  //   +VME_FT_INJ_BIT=<i>                  bit: p0/p1 data bit of the block's
  //                                        ports; dupbuf: 0..511 data,
  //                                        512..575 wen, 576..591 sub,
  //                                        592..607 mt (4 ports each);
  //                                        done: element (port*4+elem)
  // done (targeted mode only): on the target's group-0 compare, flip the
  // done bit of (block, INJ_GRP, element) so a later group skips it.
  // Counting mode (as before):
  //   +VME_FT_INJ_N=<n>                    n-th eligible write ...
  //   +VME_FT_INJ_PERSIST=1                ... and every later one
  // Targeted mode, for directed rollback / retry / trap tests:
  //   +VME_FT_INJ_INSN=<k>                 k-th PE instruction (1-based) ...
  //   +VME_FT_INJ_GRP=<g>                  ... its group g only (default any)
  //   +VME_FT_INJ_ATT=<m>                  first eligible write of each of its
  //                                        first m attempts (m >= RETRY_MAX
  //                                        exhausts the retries)
  // A write is eligible when it is the chosen copy of the chosen block and
  // the chosen bit's byte is enabled, so every fire is observable.
  localparam int BW = NP*NBY*8;
  initial begin
    if (!$value$plusargs("VME_FT_INJ_N=%d", inj_n))             inj_n       = 0;
    if (!$value$plusargs("VME_FT_INJ_PERSIST=%d", inj_persist)) inj_persist = 0;
    if (!$value$plusargs("VME_FT_INJ_BLK=%d", inj_blk))         inj_blk     = 0;
    if (!$value$plusargs("VME_FT_INJ_BIT=%d", inj_bit))         inj_bit     = 0;
    if (!$value$plusargs("VME_FT_INJ_INSN=%d", inj_insn))       inj_insn    = 0;
    if (!$value$plusargs("VME_FT_INJ_ATT=%d", inj_att))         inj_att     = 1;
    inj_grp_any = !$value$plusargs("VME_FT_INJ_GRP=%d", inj_grp);
    if (!$value$plusargs("VME_FT_INJ_SITE=%s", inj_site))       inj_site    = "p0";
    s_p0 = (inj_site == "p0");
    s_p1 = (inj_site == "p1");
    s_db = (inj_site == "dupbuf");
    s_dn = (inj_site == "done");
    if (inj_blk >= NB)
      $error("zvt_ft: +VME_FT_INJ_BLK=%0d out of range", inj_blk);
  end

  // target slot in targeted mode: instruction k is the head when k-1 have passed
  logic       tgt_vld;
  logic [1:0] tgt_slot;
  always_comb begin
    int d;
    d        = int'(inj_insn) - 1 - int'(pass_cnt);
    tgt_vld  = (inj_insn != 0) && (d >= 0) && (d < NS);
    tgt_slot = h + 2'(d);
  end
  logic [7:0] inj_fired_att;
  logic       inj_fired_any;

  logic inj_elig, inj_fire;
  always_comb begin
    int unsigned port, pbit;
    logic        copy_ok, en_ok, tgt_ok;
    port    = (inj_bit % BW) / (NBY*8);
    pbit    = (inj_bit % BW) % (NBY*8);
    copy_ok = (s_p0 || s_db) ? cap_p0[inj_blk] : (s_p1 || s_dn) ? cap_p1[inj_blk] : 1'b0;
    if (s_dn)                       en_ok = 1'b1;
    else if (s_db && inj_bit >= BW) en_ok = 1'b1;
    else                            en_ok = pe_wen_i[inj_blk][port][pbit/8];
    if (inj_insn != 0)
      tgt_ok = tgt_vld && (pe_slot_i[inj_blk] == tgt_slot) && s_act[tgt_slot]
               && (s_dn ? (pe_grp_i[inj_blk] == '0) && (tgt_slot == h)
                        : (inj_grp_any || (pe_grp_i[inj_blk] == GW'(inj_grp))))
               && (int'(s_att[tgt_slot]) < int'(inj_att))
               && !(inj_fired_any && (inj_fired_att == s_att[tgt_slot]));
    else
      tgt_ok = (inj_n != 0);
    inj_elig = copy_ok && en_ok && tgt_ok && !flush && (s_p0 || s_p1 || s_db || s_dn);
    if (inj_insn != 0)
      inj_fire = inj_elig;
    else
      inj_fire = inj_elig && ((inj_persist != 0) ? (inj_cnt + 1 >= inj_n) : (inj_cnt + 1 == inj_n));

    inj_p0_mask     = '0;
    inj_p1_mask     = '0;
    inj_db_wen_mask = '0;
    inj_db_sub_mask = '0;
    inj_db_mt_mask  = '0;
    inj_done_fire   = inj_fire && s_dn;
    inj_done_mask   = '0;
    if (inj_fire && s_p0) inj_p0_mask[inj_blk][port][pbit] = 1'b1;
    if (inj_fire && s_db) begin
      int unsigned ib;
      ib = inj_bit;
      if (ib < BW) inj_p0_mask[inj_blk][port][pbit] = 1'b1;
      else if (ib < BW + NP*NBY) begin
        ib = ib - BW;
        inj_db_wen_mask[inj_blk][ib/NBY][ib%NBY] = 1'b1;
      end else if (ib < BW + NP*NBY + NP*SBW) begin
        ib = ib - BW - NP*NBY;
        inj_db_sub_mask[inj_blk][ib/SBW][ib%SBW] = 1'b1;
      end else begin
        ib = (ib - BW - NP*NBY - NP*SBW) % (NP*MTW);
        inj_db_mt_mask[inj_blk][ib/MTW][ib%MTW] = 1'b1;
      end
    end
    if (inj_fire && s_p1) inj_p1_mask[inj_blk][port][pbit] = 1'b1;
    if (inj_fire && s_dn)
      inj_done_mask[inj_blk][inj_grp_any ? 0 : inj_grp][(inj_bit/NE)%NP][inj_bit%NE] = 1'b1;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      inj_cnt       <= 0;
      inj_fired_any <= 1'b0;
      inj_fired_att <= '0;
    end else begin
      if (inj_elig) inj_cnt <= inj_cnt + 1;
      if (inj_fire && (inj_insn != 0)) begin
        inj_fired_any <= 1'b1;
        inj_fired_att <= s_att[tgt_slot];
      end
      if (pass_now && tgt_vld && (tgt_slot == h)) inj_fired_any <= 1'b0;
    end
  end
`else
  assign inj_p0_mask     = '0;
  assign inj_p1_mask     = '0;
  assign inj_db_wen_mask = '0;
  assign inj_db_sub_mask = '0;
  assign inj_db_mt_mask  = '0;
  assign inj_done_fire = 1'b0;
  assign inj_done_mask = '0;
`endif

  // ------------------------------------------------------------------
  // observability (simulation only): [VME_FT_*] lines on stdout and, with
  // +VME_FT_TRACE=<file>, the same lines appended to that file
  // ------------------------------------------------------------------
`ifndef SYNTHESIS
  int          tr_fd;
  longint      cyc;
  initial begin
    string path;
    tr_fd = 0;
    if ($value$plusargs("VME_FT_TRACE=%s", path)) tr_fd = $fopen(path, "a");
    // compiled configuration, so a bench can check what it runs against
    tr($sformatf("[VME_FT_CFG] 0 retry_max=%0d raw_gap=%0d", RETRY_MAX, `VME_FT_RAW_GAP));
  end
  function automatic void tr(string line);
    $display("%s", line);
    if (tr_fd != 0) begin
      $fdisplay(tr_fd, "%s", line);
      $fflush(tr_fd);
    end
  endfunction
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) cyc <= 0; else cyc <= cyc + 1;
  // which source the trap pulse of this cycle came from
  logic trap_rspar_q;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) trap_rspar_q <= 1'b0;
  `ifdef VME_FT_RSPAR_ON
    else trap_rspar_q <= !flush && rs_par_trap_i && (state != FT_FAILED);
  `else
    else trap_rspar_q <= 1'b0;
  `endif

  always_ff @(posedge clk) begin
    if (rst_n && flush && (busy_o || pass_cnt != 0))
      tr($sformatf("[VME_FT_FLUSH] %0t cyc=%0d state=%0d active_slots=%b", $time, cyc, state, s_act));
    if (rst_n && !flush) begin
      if (iss_g0_i)
        tr($sformatf("[VME_FT_ISSUE] %0t cyc=%0d tag=%0d slot=%0d att=%0d pc=0x%0h tile=%0d exp=%0d,%0d,%0d,%0d",
                     $time, cyc, iss_tag_i, iss_slot_i,
                     s_known[iss_slot_i] ? s_att[iss_slot_i] + 1 : 0, iss_pc_i, iss_tile_i,
                     iss_exp_i[0], iss_exp_i[1], iss_exp_i[2], iss_exp_i[3]));
      for (int b = 0; b < NB; b++)
        if (cap_p1[b] && blk_bad[b] && idle)
          for (int p = 0; p < NP; p++)
            for (int e = 0; e < NE; e++)
              if (!meta_ok[b] || (ev[b][p][e] && !em[b][p][e] && !dmask[b][p][e]))
                tr($sformatf("[VME_FT_MISMATCH] %0t cyc=%0d tag=%0d slot=%0d att=%0d blk=%0d grp=%0d port=%0d elem=%0d meta_ok=%0d db=0x%08h pe=0x%08h",
                             $time, cyc, s_tag[pe_slot_i[b]], pe_slot_i[b], s_att[pe_slot_i[b]], b, pe_grp_i[b], p, e,
                             meta_ok[b], db_data[b][p][32*e +: 32], cmp_data[b][p][32*e +: 32]));
      if (orphan_now && idle)
        tr($sformatf("[VME_FT_ORPHAN] %0t cyc=%0d head_slot=%0d slots=%b", $time, cyc, h, s_act));
      if (proto_err && idle)
        tr($sformatf("[VME_FT_PROTO] %0t cyc=%0d first copy with dupBuf still held, blocks=%b",
                     $time, cyc, cap_p0 & db_vld));
      if (pass_now)
        tr($sformatf("[VME_FT_PASS] %0t cyc=%0d tag=%0d slot=%0d att=%0d pc=0x%0h handover_blocks=%b",
                     $time, cyc, s_tag[h], h, s_att[h], s_pc[h], next_ok));
      if (fail_now)
        tr($sformatf("[VME_FT_DRAIN] %0t cyc=%0d head_tag=%0d head_slot=%0d head_att=%0d retry=%0d cause=%s",
                     $time, cyc, s_tag[pass_now ? hn : h], pass_now ? hn : h, s_att[pass_now ? hn : h], retry_cnt,
                     (head_fail_now || next_fail_now) ? "mismatch" : orphan_now ? "orphan" : "protocol"));
      if (rollback_o)
        tr($sformatf("[VME_FT_ROLLBACK] %0t cyc=%0d head_tag=%0d head_slot=%0d retry=%0d squashed_slots=%b",
                     $time, cyc, s_tag[h], h, retry_cnt, s_act & ~(NS'(1) << h)));
      if (ft_err_o)
        tr($sformatf("[VME_FT_TRAP] %0t cyc=%0d tag=%0d retry=%0d cause=%s", $time, cyc, s_tag[h], retry_cnt,
                     trap_rspar_q ? "rspar" : "retry"));
      // the actual checked write into zvt_mt, attributed to its instruction
      if (commit_vld)
        for (int b = 0; b < NB; b++)
          for (int p = 0; p < NP; p++)
            for (int e = 0; e < NE; e++)
              if (cmq[b][p][e])
                tr($sformatf("[VME_FT_COMMIT] %0t cyc=%0d tag=%0d att=%0d slot=%0d blk=%0d grp=%0d port=%0d elem=%0d mt=%0d sub=%0d data=0x%08h",
                             $time, cyc, s_tag[cmq_slot[b]], s_att[cmq_slot[b]], cmq_slot[b], b, cmq_grp[b], p, e,
                             ft_mt_o[b][p], ft_sub_o[b][p], ft_data_o[b][p][32*e +: 32]));
    end
  end

`ifdef VME_FT_INJECT_ON
  longint unsigned st_cmp, st_mismatch, st_inject, st_commit_bytes, st_rollback, st_trap;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      st_cmp <= 0; st_mismatch <= 0; st_inject <= 0; st_commit_bytes <= 0;
      st_rollback <= 0; st_trap <= 0;
    end else begin
      st_cmp          <= st_cmp + $countones(cap_p1);
      st_mismatch     <= st_mismatch + 64'(fail_now);
      st_inject       <= st_inject + 64'(inj_fire);
      st_commit_bytes <= st_commit_bytes + 4*$countones(cm);
      st_rollback     <= st_rollback + 64'(rollback_o);
      st_trap         <= st_trap + 64'(ft_err_o);
    end
  end
  always_ff @(posedge clk)
    if (rst_n && inj_fire)
      tr($sformatf("[VME_FT] %0t cyc=%0d inject site=%s blk=%0d bit=%0d grp=%0d slot=%0d tag=%0d att=%0d",
                   $time, cyc, inj_site, inj_blk, inj_bit, pe_grp_i[inj_blk], pe_slot_i[inj_blk],
                   s_tag[pe_slot_i[inj_blk]], s_att[pe_slot_i[inj_blk]]));
  final
    $display("[VME_FT] stats: compares=%0d mismatch=%0d inject=%0d commit_bytes=%0d rollback=%0d trap=%0d",
             st_cmp, st_mismatch, st_inject, st_commit_bytes, st_rollback, st_trap);
`endif

  // checks
  always @(posedge clk) begin
    if (rst_n && !flush && idle) begin
      if (orphan_now)
        $error("zvt_ft: compare for a slot that is neither the head nor the handover");
      if (pass_now && !(|(s_act)))
        $error("zvt_ft: pass with no active slot");
    end
    if (rst_n && iss_g0_i && s_act[iss_slot_i] && !flush)
      $error("zvt_ft: slot %0d issued again while active", iss_slot_i);
  end
`endif

endmodule

`endif // VME_FT_ON
