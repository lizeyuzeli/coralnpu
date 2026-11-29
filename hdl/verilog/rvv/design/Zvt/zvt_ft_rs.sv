// zvt_ft_rs: reservation station for the VME, used under VME_FT_ON in place
// of the multi_fifo instance u_zvt_rs (04-vme-ft-design.md §4.1 part 3).
//
// Write side: same as multi_fifo with CHAOS_PUSH. M unordered push slots are
// compacted into consecutive entries; pushRdy and almost_full have the same
// meaning, so dispatch (rs_ready_zvt2dp = ~almost_full) does not change.
//
// Read side: an issue view of N entries at rptr + off instead of the head.
//   iss      PE instruction issued: off += N, entries stay.
//   rel      oldest PE instruction passed its check: free N entries,
//            off -= N. iss and rel in the same cycle leave off unchanged.
//   misc_pop misc instruction: free 1 entry. Only legal while off == 0.
//   rollback off = 0, so the unreleased instructions are issued again.
//   clear    trap flush: drop everything.
//
// DEPTH need not be a power of two; pointers wrap modulo DEPTH. That is why
// this is a new module and the shared multi_fifo is left untouched.
//
// Stage 2 parity (VME_FT_RSPAR_ON) is added by widening T at the instance.

`ifdef VME_FT_ON

module zvt_ft_rs #(
  parameter type T = logic [7:0],
  parameter M      = 3,     // push slots per cycle
  parameter N      = 4,     // issue view width (ZVT_LMUL)
  parameter DEPTH  = 12
) (
  input  logic          clk,
  input  logic          rst_n,
  // write side
  input  logic [M-1:0]  push,
  output logic [M-1:0]  pushRdy,
  input  T     [M-1:0]  datain,
  output logic [M-1:0]  almost_full,  // [0]: full, [i]: free entries <= i
  // issue view
  output logic [N-1:0]  issue_vld,    // [i]: entry_count > off + i
  output T     [N-1:0]  issue_data,
  // control
  input  logic          iss,
  input  logic          rel,
  input  logic          misc_pop,
  input  logic          rollback,
  input  logic          clear
`ifdef VME_FT_INJECT_ON
  ,
  // Simulation fault injection (04 §4.3 site rs_mid): XOR inj_mask into the
  // stored entry at view index 0. The entry stays corrupted, so the replay
  // reads the same bad payload (the SDC the stage-2 parity is meant to catch).
  input  logic          inj_flip,
  input  T              inj_mask
`endif
);

  if ((DEPTH < 8) || (DEPTH > 4*N) || ((DEPTH % N) != 0)) begin : g_depth_check
    $error("zvt_ft_rs: DEPTH (%0d) must be a multiple of N (%0d), >= 8 and <= 4*N", DEPTH, N);
  end

  localparam PTR_W = $clog2(DEPTH);
  localparam CNT_W = $clog2(DEPTH + 1);

  T                 mem [DEPTH];
  logic [PTR_W-1:0] wptr, rptr;
  logic [CNT_W-1:0] off, entry_count;

  // Index arithmetic is done in int and reduced modulo DEPTH, so it does
  // not depend on DEPTH being a power of two.
  function automatic logic [PTR_W-1:0] wrap(int x);
    return PTR_W'(x % DEPTH);
  endfunction

  // --- push compaction ---------------------------------------------
  logic [M-1:0] push_seq;
  T     [M-1:0] datain_seq;
  int           push_count;

  always_comb begin
    push_seq   = '0;
    datain_seq = '0;
    pushRdy    = '0;
    push_count = 0;
    for (int k = 0; k < M; k++) begin
      // multi_fifo: pushRdy[k] = !almost_full[pushes before slot k]
      pushRdy[k] = (int'(entry_count) + push_count) < DEPTH;
      if (push[k]) begin
        push_seq[push_count]   = 1'b1;
        datain_seq[push_count] = datain[k];
        push_count++;
      end
    end
  end

  always_comb begin
    almost_full[0] = (int'(entry_count) == DEPTH);
    for (int i = 1; i < M; i++)
      almost_full[i] = (int'(entry_count) + i) >= DEPTH;
  end

  // --- issue view ----------------------------------------------------
  always_comb begin
    for (int i = 0; i < N; i++) begin
      issue_vld[i]  = int'(entry_count) > (int'(off) + i);
      issue_data[i] = mem[wrap(int'(rptr) + int'(off) + i)];
    end
  end

  // --- state update --------------------------------------------------
  int pop_count;
  int off_next;

  assign pop_count = misc_pop ? 1 : (rel ? N : 0);
  assign off_next  = rollback ? 0
                              : int'(off) + (iss ? N : 0) - (rel ? N : 0);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      wptr        <= '0;
      rptr        <= '0;
      off         <= '0;
      entry_count <= '0;
      for (int j = 0; j < DEPTH; j++) mem[j] <= '0;
    end else if (clear) begin
      wptr        <= '0;
      rptr        <= '0;
      off         <= '0;
      entry_count <= '0;
    end else begin
      for (int j = 0; j < M; j++)
        if (push_seq[j]) mem[wrap(int'(wptr) + j)] <= datain_seq[j];
`ifdef VME_FT_INJECT_ON
      if (inj_flip && (entry_count > off))
        mem[wrap(int'(rptr) + int'(off))] <= mem[wrap(int'(rptr) + int'(off))] ^ inj_mask;
`endif
      wptr        <= wrap(int'(wptr) + push_count);
      rptr        <= wrap(int'(rptr) + pop_count);
      off         <= CNT_W'(off_next);
      entry_count <= CNT_W'(int'(entry_count) + push_count - pop_count);
    end
  end

`ifndef SYNTHESIS
  // These are guaranteed by the caller (pass-through wiring in stage 1, FT
  // control later). A failure points at the caller.
  always @(posedge clk) begin
    if (rst_n && !clear) begin
      if (misc_pop && (off != 0 || iss || rel))
        $error("zvt_ft_rs: misc_pop with PE instructions in flight");
      if (misc_pop && entry_count == 0)
        $error("zvt_ft_rs: misc_pop on an empty RS");
      if (iss && (int'(entry_count) < int'(off) + N))
        $error("zvt_ft_rs: iss without N visible entries");
      if (rel && !rollback && (int'(off) + (iss ? N : 0) < N))
        $error("zvt_ft_rs: rel with nothing issued");
      if ((int'(entry_count) + push_count - pop_count) > DEPTH)
        $error("zvt_ft_rs: push into a full RS");
      if ((push & ~pushRdy) != '0)
        $error("zvt_ft_rs: push on a slot that is not ready");
      if (rollback && (iss || rel || misc_pop))
        $error("zvt_ft_rs: rollback together with iss/rel/misc_pop");
    end
  end
`endif

endmodule

`endif // VME_FT_ON
