// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Read/write check of hdl/verilog/Sram.v under USE_TSMC12_FT on the real
// TSMC SRAM simulation models, with the models' test-pin checks on (no
// TSMC_NO_TESTPINS_DEFAULT_VALUE_CHECK). One Sram per supported depth
// (128 -> low rows of the 512 macro, 512, 2048, 4096); for each: first and
// last address, every address bit alone, partial byte writes, and
// read-after-write of neighbours. A reference array per instance.

`timescale 1ns / 1ps

module sram_check_tb;
  localparam int ND = 4;
  localparam int DEPTH[ND] = '{128, 512, 2048, 4096};

  logic clock = 0;
  always #0.5 clock = ~clock;  // 1 GHz

  int errors = 0;
  int checks = 0;
  logic [ND-1:0] done = '0;

  for (genvar g = 0; g < ND; g++) begin : gen_d
    localparam int N = DEPTH[g];
    localparam int AW = $clog2(N);
    logic          enable = 0, write = 0;
    logic [AW-1:0] addr = '0;
    logic [127:0]  wdata = '0;
    logic [15:0]   wmask = '0;
    logic [127:0]  rdata;
    logic          rvalid;
    logic [127:0]  ref_mem [N];

    Sram #(.NUM_ENTRIES(N)) dut (
      .clock(clock), .enable(enable), .write(write), .addr(addr),
      .wdata(wdata), .wmask(wmask), .rdata(rdata), .rvalid(rvalid)
    );

    function automatic logic [127:0] pattern(int a, int salt);
      logic [127:0] v;
      for (int w = 0; w < 4; w++) v[32*w+:32] = 32'h9E3779B9 * (a + 1) ^ (salt << 8) ^ (w << 28);
      return v;
    endfunction

    task automatic wr(int a, logic [127:0] d, logic [15:0] m);
      @(negedge clock);
      enable = 1; write = 1; addr = AW'(a); wdata = d; wmask = m;
      @(negedge clock);
      enable = 0; write = 0;
      for (int b = 0; b < 16; b++) if (m[b]) ref_mem[a][8*b+:8] = d[8*b+:8];
    endtask

    task automatic rd(int a, string what);
      @(negedge clock);
      enable = 1; write = 0; addr = AW'(a);
      @(negedge clock);
      enable = 0;
      checks++;
      if (!rvalid || rdata !== ref_mem[a]) begin
        errors++;
        $display("ERROR depth=%0d %s addr=%0d rvalid=%b got=%h exp=%h", N, what, a, rvalid,
                 rdata, ref_mem[a]);
      end
    endtask

    initial begin
      int addrs[$];
      #3;
      // the macros power up with unknown contents: write everything checked
      addrs.push_back(0);
      addrs.push_back(N - 1);
      for (int b = 0; b < AW; b++) addrs.push_back(1 << b);
      for (int b = 0; b < AW; b++) addrs.push_back((N - 1) ^ (1 << b));
      foreach (addrs[i]) wr(addrs[i], pattern(addrs[i], 1), 16'hFFFF);
      foreach (addrs[i]) rd(addrs[i], "full write");
      // partial byte writes on first and last address: even bytes, then
      // the top byte only; the other bytes must keep the earlier data
      wr(0, pattern(0, 2), 16'h5555);
      wr(N - 1, pattern(N - 1, 3), 16'h8000);
      rd(0, "even bytes");
      rd(N - 1, "top byte");
      // neighbours of the last address untouched by it
      rd(N - 2, "neighbour");
      rd(1, "neighbour");
      $display("depth=%0d %m: %0d addresses checked", N, addrs.size());
      done[g] = 1'b1;
    end
  end

  initial begin
    #200000;
    $display("ERROR timeout");
    $finish;
  end

  final begin
    $display("SRAM_CHECK %s: %0d reads, %0d errors", (errors == 0 && checks > 0) ? "PASS" : "FAIL",
             checks, errors);
  end

  initial begin
    wait (&done);
    #5 $finish;
  end
endmodule
