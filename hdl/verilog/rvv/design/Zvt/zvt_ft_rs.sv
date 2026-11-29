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
// Payload parity (VME_FT_RSPAR_ON, 04 §4.2 part 2, 05 M7):
//   - Every accepted uop gets one even-parity bit per 32 bits of T (the last
//     group takes the remaining bits), generated here from datain as it is
//     written, and stored with the entry, so it follows the entry through
//     push compaction, pointer wrap, the issue offset and every replay.
//   - Every cycle the lanes the consumer would read are checked: lane 0
//     always (it is the next entry to be read, whatever it decodes to), and
//     lanes 1..N-1 too when the consumer says lane 0's instruction reads all
//     N lanes (wide, from the consumer's own decode of lane 0; only trusted
//     when lane 0 itself is intact, otherwise lane 0 already fails). Visible
//     entries the next read does not use (younger instructions next to a
//     one-lane misc op) are not checked yet; they are when their turn comes.
//   - A failure raises par_blk: the consumer must not take anything from the
//     view this cycle (issue_go is issue_vld with par_blk applied), so the
//     corrupted payload is never accepted. Older PE instructions are already
//     fully issued and keep checking, committing and retiring.
//   - par_trap = par_blk while the failing entry is the oldest in the RS
//     (off == 0): nothing issued and unchecked is older, so it may trap now.
//     A younger one waits until the older ones pass, or until a rollback
//     takes the view back to them.
//   - par_tag is the rob_tag of the entry at the view head, from a separate
//     copy (datain_tag) written at push. Parity only detects, so a flip in
//     the payload's rob_tag field could not be undone; under a single fault
//     the copy is intact whenever the payload fails. The copy itself is not
//     checked: when it is the one flipped, the payload is intact, nothing
//     traps, and the copy is never used.

`ifdef VME_FT_ON

module zvt_ft_rs #(
  parameter type T = logic [7:0],
  parameter M      = 3,     // push slots per cycle
  parameter N      = 4,     // issue view width (ZVT_LMUL)
  parameter DEPTH  = 12,
  parameter TW     = 4      // rob_tag width (copy kept with VME_FT_RSPAR_ON)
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
`ifdef VME_FT_RSPAR_ON
  ,
  input  logic [M-1:0][TW-1:0] datain_tag,  // rob_tag of each push slot
  input  logic                 wide,        // lane 0's instruction reads all N lanes
  output logic [N-1:0]         issue_go,    // issue_vld, all 0 while par_blk
  output logic [N-1:0]         par_err,     // visible lanes failing parity
  output logic                 par_blk,     // the next read would use a failing lane
  output logic                 par_trap,    // par_blk on the oldest entry: trap now
  output logic [TW-1:0]        par_tag      // rob_tag of the entry at the view head
`endif
`ifdef VME_FT_INJECT_ON
  ,
  // Simulation fault injection, applied to what is stored, never to what
  // the parity is generated from (so a flip is a storage fault):
  //   inj_push[k]  the entry written from push slot k stores datain ^ inj_mask
  //                (04 §4.3 site rs: the payload goes bad right after it is
  //                written, before the first issue)
  //   inj_flip     XOR inj_mask (payload), inj_pmask (parity bits, RSPAR) and
  //                inj_tmask (rob_tag copy, RSPAR) into the stored entry at
  //                view lane inj_lane, or at rptr + inj_lane when inj_head
  //                (site rs_mid: lane 0 right after g0p0). The entry stays
  //                corrupted, so a replay reads the same bad payload.
  input  logic [M-1:0]         inj_push,
  input  logic                 inj_flip,
  input  logic                 inj_head,
  input  logic [$clog2(DEPTH)-1:0] inj_lane,
  input  T                     inj_mask,
  input  logic [($bits(T)+31)/32-1:0] inj_pmask,
  input  logic [TW-1:0]        inj_tmask
`endif
);

  if ((DEPTH < 8) || (DEPTH > 4*N) || ((DEPTH % N) != 0)) begin : g_depth_check
    $error("zvt_ft_rs: DEPTH (%0d) must be a multiple of N (%0d), >= 8 and <= 4*N", DEPTH, N);
  end

  localparam PTR_W = $clog2(DEPTH);
  localparam CNT_W = $clog2(DEPTH + 1);

  localparam W     = $bits(T);
  localparam NPAR  = (W + 31) / 32;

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
  logic [M-1:0][TW-1:0] tag_seq;
  logic [M-1:0] inj_seq;
  int           push_count;

  always_comb begin
    push_seq   = '0;
    datain_seq = '0;
    tag_seq    = '0;
    inj_seq    = '0;
    pushRdy    = '0;
    push_count = 0;
    for (int k = 0; k < M; k++) begin
      // multi_fifo: pushRdy[k] = !almost_full[pushes before slot k]
      pushRdy[k] = (int'(entry_count) + push_count) < DEPTH;
      if (push[k]) begin
        push_seq[push_count]   = 1'b1;
        datain_seq[push_count] = datain[k];
      `ifdef VME_FT_RSPAR_ON
        tag_seq[push_count]    = datain_tag[k];
      `endif
      `ifdef VME_FT_INJECT_ON
        inj_seq[push_count]    = inj_push[k];
      `endif
        push_count++;
      end
    end
  end

  // --- payload parity (VME_FT_RSPAR_ON) ----------------------------------
  // even parity per 32-bit group of T, the last group covers the tail
  function automatic logic [NPAR-1:0] gen_par(T d);
    logic [W-1:0]    b;
    logic [NPAR-1:0] p;
    b = W'(d);
    p = '0;
    for (int i = 0; i < W; i++) p[i / 32] ^= b[i];
    return p;
  endfunction

`ifdef VME_FT_RSPAR_ON
  logic [NPAR-1:0]  par_mem [DEPTH];
  logic [TW-1:0]    tag_mem [DEPTH];
  logic [N-1:0][NPAR-1:0] par_syn;   // per lane: groups that fail

  always_comb begin
    for (int i = 0; i < N; i++) begin
      par_syn[i] = gen_par(issue_data[i]) ^ par_mem[wrap(int'(rptr) + int'(off) + i)];
      par_err[i] = issue_vld[i] && (|par_syn[i]);
    end
    par_blk  = par_err[0] || (wide && (|par_err[N-1:1]));
    par_trap = par_blk && (off == '0);
    par_tag  = tag_mem[wrap(int'(rptr) + int'(off))];
    issue_go = issue_vld & {N{!par_blk}};
  end
`endif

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
`ifdef VME_FT_INJECT_ON
  logic [PTR_W-1:0] inj_idx;
  assign inj_idx = wrap(int'(rptr) + (inj_head ? 0 : int'(off)) + int'(inj_lane));
`endif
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
    `ifdef VME_FT_RSPAR_ON
      for (int j = 0; j < DEPTH; j++) par_mem[j] <= '0;   // parity of all-zero
      for (int j = 0; j < DEPTH; j++) tag_mem[j] <= '0;
    `endif
    end else if (clear) begin
      wptr        <= '0;
      rptr        <= '0;
      off         <= '0;
      entry_count <= '0;
    end else begin
      for (int j = 0; j < M; j++)
        if (push_seq[j]) begin
        `ifdef VME_FT_INJECT_ON
          mem[wrap(int'(wptr) + j)] <= datain_seq[j] ^ (inj_seq[j] ? inj_mask : T'('0));
        `else
          mem[wrap(int'(wptr) + j)] <= datain_seq[j];
        `endif
        `ifdef VME_FT_RSPAR_ON
          // from datain, the value the dispatcher handed over
          par_mem[wrap(int'(wptr) + j)] <= gen_par(datain_seq[j]);
          tag_mem[wrap(int'(wptr) + j)] <= tag_seq[j];
        `endif
        end
`ifdef VME_FT_INJECT_ON
      if (inj_flip && (int'(entry_count) > (inj_head ? 0 : int'(off)) + int'(inj_lane))) begin
        mem[inj_idx] <= mem[inj_idx] ^ inj_mask;
      `ifdef VME_FT_RSPAR_ON
        par_mem[inj_idx] <= par_mem[inj_idx] ^ inj_pmask;
        tag_mem[inj_idx] <= tag_mem[inj_idx] ^ inj_tmask;
      `endif
      end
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
    `ifdef VME_FT_RSPAR_ON
      // nothing is taken from a view that fails parity
      if (par_blk && (iss || misc_pop))
        $error("zvt_ft_rs: entry taken while its parity fails");
    `endif
    end
  end
`ifdef VME_FT_RSPAR_ON
  // compiled configuration, on stdout and in +VME_FT_TRACE=<file>
  initial begin
    string path, line;
    int    fd;
    line = $sformatf("[VME_FT_CFG] 0 rspar=1 payload_bits=%0d parity_groups=%0d tag_copy_bits=%0d depth=%0d",
                     W, NPAR, TW, DEPTH);
    $display("%s", line);
    if ($value$plusargs("VME_FT_TRACE=%s", path)) begin
      fd = $fopen(path, "a");
      if (fd != 0) begin
        $fdisplay(fd, "%s", line);
        $fclose(fd);
      end
    end
  end
`endif
`endif

endmodule

`endif // VME_FT_ON
