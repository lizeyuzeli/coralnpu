// Unit test for zvt_ft_rs (05-vme-implementation.md M1).
//
// Random push / iss / rel / misc_pop / rollback / clear, checked against a
// queue reference model every cycle. The payload is a plain 64-bit vector:
// the RS is type-parameterized and never looks inside T, so ZVT_RS_t itself
// is exercised by the vme_test runs, not here.
//
// With VME_FT_RSPAR_ON and VME_FT_INJECT_ON (05 M7) the same random run also
// drives random rob_tags, the consumer's wide flag and storage faults: a
// payload bit flipped as an entry is written (inj_push), and payload,
// parity or tag-copy bits flipped in a stored entry (inj_flip, at a view
// lane or relative to rptr). Each model entry carries its flips, so the
// check covers that the parity follows its entry through compaction, wrap,
// the offset, rollback and clear: issue_data, par_err per lane, par_blk,
// par_trap, par_tag and issue_go every cycle. iss and misc_pop are never
// driven while the view is blocked (that is the consumer's contract).
// +inj_pct=<n> (default 2): percent of cycles with one flip; 0 checks that a
// fault-free run never reports a parity error.
//
// Defines: TB_DEPTH (default 12), TB_CYCLES (default 200000).
// Plusarg: +seed=<n>.

`ifndef TB_DEPTH
  `define TB_DEPTH 12
`endif
`ifndef TB_CYCLES
  `define TB_CYCLES 200000
`endif

module zvt_ft_rs_tb;

  localparam DEPTH = `TB_DEPTH;
  localparam N     = 4;
  localparam M     = 3;
  typedef logic [63:0] payload_t;

  logic               clk = 1'b0;
  logic               rst_n;
  logic [M-1:0]       push;
  logic [M-1:0]       pushRdy;
  payload_t [M-1:0]   datain;
  logic [M-1:0]       almost_full;
  logic [N-1:0]       issue_vld;
  payload_t [N-1:0]   issue_data;
  logic               iss, rel, misc_pop, rollback, clear;
`ifdef VME_FT_RSPAR_ON
  localparam TW   = 4;
  localparam NPAR = 2;   // 64-bit payload
  logic [M-1:0][TW-1:0] datain_tag;
  logic                 wide;
  logic [N-1:0]         issue_go, par_err;
  logic                 par_blk, par_trap;
  logic [TW-1:0]        par_tag;
`endif
`ifdef VME_FT_INJECT_ON
  logic [M-1:0]         inj_push;
  logic                 inj_flip, inj_head;
  logic [$clog2(DEPTH)-1:0] inj_lane;
  payload_t             inj_mask;
  logic [1:0]           inj_pmask;
  logic [3:0]           inj_tmask;
`endif

  zvt_ft_rs #(.T(payload_t), .M(M), .N(N), .DEPTH(DEPTH)) dut (.*);

  always #5 clk = ~clk;

  // --- reference model ------------------------------------------------
  payload_t q[$];
  int       off;
`ifdef VME_FT_RSPAR_ON
  // per entry, kept in step with q: its tag, and the flips applied to the
  // stored payload, parity bits and tag copy
  logic [TW-1:0] qt[$];
  payload_t      qm[$];
  logic [1:0]    qp[$];
  logic [TW-1:0] qtm[$];
  int n_inj_push, n_inj_flip, n_blk, n_trap, n_err_young;
  int unsigned inj_pct;

  function automatic logic ent_bad(int k);
    logic [1:0] syn;
    syn[0] = (^qm[k][31:0])  ^ qp[k][0];
    syn[1] = (^qm[k][63:32]) ^ qp[k][1];
    return |syn;
  endfunction
  function automatic logic [N-1:0] exp_err();
    logic [N-1:0] e;
    for (int i = 0; i < N; i++) e[i] = (q.size() > off + i) && ent_bad(off + i);
    return e;
  endfunction
  function automatic logic exp_blk();
    logic [N-1:0] e;
    e = exp_err();
    return e[0] || (wide && (|e[N-1:1]));
  endfunction
`endif

  // statistics, to show every operation was actually exercised
  int n_push, n_iss, n_rel, n_iss_rel, n_misc, n_rb, n_clr, n_full, n_wrap;
  int max_off;

  int cyc;
  int errors;

  task automatic fail(string msg);
    errors++;
    $display("[zvt_ft_rs_tb] ERROR cycle %0d: %s (size=%0d off=%0d)",
             cyc, msg, q.size(), off);
    if (errors >= 10) $fatal(1, "[zvt_ft_rs_tb] too many errors");
  endtask

  task automatic check_outputs();
    int c;
    for (int i = 0; i < M; i++)
      if (almost_full[i] !== ((q.size() + i) >= DEPTH))
        fail($sformatf("almost_full[%0d]=%b", i, almost_full[i]));
    c = q.size();
    for (int k = 0; k < M; k++) begin
      if (pushRdy[k] !== (c < DEPTH))
        fail($sformatf("pushRdy[%0d]=%b", k, pushRdy[k]));
      if (push[k]) c++;
    end
    for (int i = 0; i < N; i++) begin
      if (issue_vld[i] !== (q.size() > off + i))
        fail($sformatf("issue_vld[%0d]=%b", i, issue_vld[i]));
`ifdef VME_FT_RSPAR_ON
      else if (issue_vld[i] && issue_data[i] !== (q[off + i] ^ qm[off + i]))
        fail($sformatf("issue_data[%0d]=%h exp %h", i, issue_data[i], q[off + i] ^ qm[off + i]));
`else
      else if (issue_vld[i] && issue_data[i] !== q[off + i])
        fail($sformatf("issue_data[%0d]=%h exp %h", i, issue_data[i], q[off + i]));
`endif
    end
`ifdef VME_FT_RSPAR_ON
    begin
      logic [N-1:0] e;
      logic         b;
      e = exp_err();
      b = exp_blk();
      if (par_err !== e) fail($sformatf("par_err=%b exp %b", par_err, e));
      if (par_blk !== b) fail($sformatf("par_blk=%b exp %b", par_blk, b));
      if (par_trap !== (b && off == 0)) fail($sformatf("par_trap=%b", par_trap));
      if (issue_go !== (issue_vld & {N{!b}})) fail($sformatf("issue_go=%b", issue_go));
      if (q.size() > off && par_tag !== (qt[off] ^ qtm[off]))
        fail($sformatf("par_tag=%0d exp %0d", par_tag, qt[off] ^ qtm[off]));
      if (b) n_blk++;
      if (par_trap) n_trap++;
      if (!b && (|e)) n_err_young++;
    end
`endif
  endtask

  task automatic update_model();
    if (clear) begin
      q.delete();
`ifdef VME_FT_RSPAR_ON
      qt.delete(); qm.delete(); qp.delete(); qtm.delete();
`endif
      off = 0;
      n_clr++;
      return;
    end
`ifdef VME_FT_RSPAR_ON
    // a stored-entry flip lands at the same edge as this cycle's updates and
    // addresses the entry by the pre-update pointers
    if (inj_flip) begin
      int k;
      k = (inj_head ? 0 : off) + int'(inj_lane);
      if (q.size() > k) begin
        qm[k]  ^= inj_mask;
        qp[k]  ^= inj_pmask;
        qtm[k] ^= inj_tmask;
        n_inj_flip++;
      end
    end
`endif
    for (int k = 0; k < M; k++)
      if (push[k]) begin
        q.push_back(datain[k]); n_push++;
`ifdef VME_FT_RSPAR_ON
        qt.push_back(datain_tag[k]);
        qm.push_back(inj_push[k] ? inj_mask : '0);
        qp.push_back('0);
        qtm.push_back('0);
        if (inj_push[k]) n_inj_push++;
`endif
      end
    if (misc_pop) begin
      void'(q.pop_front());
`ifdef VME_FT_RSPAR_ON
      void'(qt.pop_front()); void'(qm.pop_front()); void'(qp.pop_front()); void'(qtm.pop_front());
`endif
      n_misc++;
    end
    if (rel) begin
      repeat (N) begin
        void'(q.pop_front());
`ifdef VME_FT_RSPAR_ON
        void'(qt.pop_front()); void'(qm.pop_front()); void'(qp.pop_front()); void'(qtm.pop_front());
`endif
      end
      off -= N;
      n_rel++;
    end
    if (iss) begin
      off += N;
      n_iss++;
    end
    if (iss && rel) n_iss_rel++;
    if (rollback) begin
      off = 0;
      n_rb++;
    end
    if (q.size() == DEPTH) n_full++;
    if (off > max_off) max_off = off;
  endtask

  // --- stimulus ----------------------------------------------------------
  // Only legal combinations are driven:
  //   pushes never exceed the free entries; misc_pop only at off == 0 and
  //   never with iss/rel; iss only with N visible entries; rel only with
  //   off >= N; rollback excludes iss and rel.
  task automatic drive();
    int r, free_e, npush, slot;
    push = '0; datain = '0;
    iss = 0; rel = 0; misc_pop = 0; rollback = 0; clear = 0;
`ifdef VME_FT_RSPAR_ON
    datain_tag = '0;
    wide = $urandom_range(0, 1);
`endif
`ifdef VME_FT_INJECT_ON
    inj_push = '0; inj_flip = 0; inj_head = 0; inj_lane = '0;
    inj_mask = '0; inj_pmask = '0; inj_tmask = '0;
`endif

    r = $urandom_range(0, 999);
`ifdef VME_FT_RSPAR_ON
    // a trap clears everything soon after, as the trap flush would
    if (off == 0 && exp_blk() && $urandom_range(0, 99) < 30) r = 0;
`endif
    if (r < 5) begin
      clear = 1;
      return;
    end

    free_e = DEPTH - q.size();
    // bias pushes so the RS spends time both near full and near empty
    if (free_e > 0 && $urandom_range(0, 99) < ((cyc / 2000) % 2 ? 80 : 45)) begin
      npush = $urandom_range(1, (free_e < M) ? free_e : M);
      for (int k = 0; k < npush; k++) begin
        slot = $urandom_range(0, M - 1);
        while (push[slot]) slot = (slot + 1) % M;
        push[slot]   = 1;
        datain[slot] = {$urandom(), $urandom()};
`ifdef VME_FT_RSPAR_ON
        datain_tag[slot] = $urandom_range(0, 15);
`endif
      end
    end
`ifdef VME_FT_INJECT_ON
    // one fault in inj_pct % of the cycles: a single bit of the payload, a
    // parity bit or a tag-copy bit
    if ($urandom_range(0, 99) < inj_pct) begin
      int kind;
      kind = $urandom_range(0, 9);
      inj_mask = payload_t'(1) << $urandom_range(0, 63);
      if (kind < 3 && push != '0) begin
        do slot = $urandom_range(0, M - 1); while (!push[slot]);
        inj_push[slot] = 1'b1;
      end else begin
        inj_mask = '0;
        case (kind % 3)
          0: inj_mask  = payload_t'(1) << $urandom_range(0, 63);
          1: inj_pmask = 2'(1) << $urandom_range(0, 1);
          2: inj_tmask = 4'(1) << $urandom_range(0, 3);
        endcase
        inj_flip = 1'b1;
        inj_head = $urandom_range(0, 1);
        inj_lane = inj_head ? $urandom_range(0, DEPTH - 1) : $urandom_range(0, N - 1);
      end
    end
`endif

    if (off > 0 && $urandom_range(0, 99) < 4) begin
      rollback = 1;
    end else if (off == 0 && q.size() > 0 && $urandom_range(0, 99) < 20) begin
      misc_pop = 1;
    end else begin
      if (q.size() >= off + N && $urandom_range(0, 99) < 50) iss = 1;
      if (off >= N && $urandom_range(0, 99) < 40) rel = 1;
    end
`ifdef VME_FT_RSPAR_ON
    // the consumer takes nothing from a blocked view (parity as of now; a
    // flip driven this cycle lands at the edge, like in the real RS)
    if (exp_blk()) begin
      iss = 0;
      misc_pop = 0;
    end
`endif
  endtask

  initial begin
    int unsigned seed;
    if (!$value$plusargs("seed=%d", seed)) seed = 1;
    void'($urandom(seed));
`ifdef VME_FT_RSPAR_ON
    if (!$value$plusargs("inj_pct=%d", inj_pct)) inj_pct = 2;
`endif
    $display("[zvt_ft_rs_tb] DEPTH=%0d N=%0d M=%0d cycles=%0d seed=%0d",
             DEPTH, N, M, `TB_CYCLES, seed);

    {push, iss, rel, misc_pop, rollback, clear} = '0;
    datain = '0;
`ifdef VME_FT_RSPAR_ON
    datain_tag = '0; wide = 0;
`endif
`ifdef VME_FT_INJECT_ON
    inj_push = '0; inj_flip = 0; inj_head = 0; inj_lane = '0;
    inj_mask = '0; inj_pmask = '0; inj_tmask = '0;
`endif
    rst_n = 0;
    repeat (3) @(posedge clk);
    @(negedge clk);
    rst_n = 1;

    for (cyc = 0; cyc < `TB_CYCLES; cyc++) begin
      @(negedge clk);
      drive();
      #1;
      check_outputs();
      update_model();
      if (dut.wptr < dut.rptr) n_wrap++;
    end

    $display("[zvt_ft_rs_tb] stats push=%0d iss=%0d rel=%0d iss+rel=%0d misc=%0d rollback=%0d clear=%0d full_cycles=%0d wrapped_cycles=%0d max_off=%0d",
             n_push, n_iss, n_rel, n_iss_rel, n_misc, n_rb, n_clr, n_full, n_wrap, max_off);
`ifdef VME_FT_RSPAR_ON
    $display("[zvt_ft_rs_tb] rspar inj_pct=%0d inj_push=%0d inj_flip=%0d blocked_cycles=%0d trap_cycles=%0d unread_bad_lane_cycles=%0d",
             inj_pct, n_inj_push, n_inj_flip, n_blk, n_trap, n_err_young);
`endif
    if (errors == 0) $display("[zvt_ft_rs_tb] PASS");
    else             $display("[zvt_ft_rs_tb] FAIL (%0d errors)", errors);
    $finish;
  end

endmodule
