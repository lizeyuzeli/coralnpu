// Unit test for zvt_ft_rs (05-vme-implementation.md M1).
//
// Random push / iss / rel / misc_pop / rollback / clear, checked against a
// queue reference model every cycle. The payload is a plain 64-bit vector:
// the RS is type-parameterized and never looks inside T, so ZVT_RS_t itself
// is exercised by the vme_test runs, not here.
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

  zvt_ft_rs #(.T(payload_t), .M(M), .N(N), .DEPTH(DEPTH)) dut (.*);

  always #5 clk = ~clk;

  // --- reference model ------------------------------------------------
  payload_t q[$];
  int       off;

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
      else if (issue_vld[i] && issue_data[i] !== q[off + i])
        fail($sformatf("issue_data[%0d]=%h exp %h", i, issue_data[i], q[off + i]));
    end
  endtask

  task automatic update_model();
    if (clear) begin
      q.delete();
      off = 0;
      n_clr++;
      return;
    end
    for (int k = 0; k < M; k++)
      if (push[k]) begin q.push_back(datain[k]); n_push++; end
    if (misc_pop) begin
      void'(q.pop_front());
      n_misc++;
    end
    if (rel) begin
      repeat (N) void'(q.pop_front());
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

    r = $urandom_range(0, 999);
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
      end
    end

    if (off > 0 && $urandom_range(0, 99) < 4) begin
      rollback = 1;
    end else if (off == 0 && q.size() > 0 && $urandom_range(0, 99) < 20) begin
      misc_pop = 1;
    end else begin
      if (q.size() >= off + N && $urandom_range(0, 99) < 50) iss = 1;
      if (off >= N && $urandom_range(0, 99) < 40) rel = 1;
    end
  endtask

  initial begin
    int unsigned seed;
    if (!$value$plusargs("seed=%d", seed)) seed = 1;
    void'($urandom(seed));
    $display("[zvt_ft_rs_tb] DEPTH=%0d N=%0d M=%0d cycles=%0d seed=%0d",
             DEPTH, N, M, `TB_CYCLES, seed);

    {push, iss, rel, misc_pop, rollback, clear} = '0;
    datain = '0;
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
    if (errors == 0) $display("[zvt_ft_rs_tb] PASS");
    else             $display("[zvt_ft_rs_tb] FAIL (%0d errors)", errors);
    $finish;
  end

endmodule
