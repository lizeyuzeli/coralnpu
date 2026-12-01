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

// ClockGate.sv under USE_TSMC12_FT on the std-cell model: no gated edge
// with enable=te=0, every edge with enable=1 or te=1.

`timescale 1ns/1ps
module cg_tb;
  logic clk = 0, en = 0, te = 0; wire gclk;
  always #0.5 clk = ~clk;
  ClockGate dut(.clk_i(clk), .enable(en), .te(te), .clk_o(gclk));
  int n_off = 0, n_on = 0, n_te = 0;
  always @(posedge gclk) begin if (!en && !te) n_off++; else if (te && !en) n_te++; else n_on++; end
  initial begin
    #5.2 en = 0; #10; @(negedge clk) en = 1; #10; @(negedge clk) en = 0; te = 1; #10;
    @(negedge clk) te = 0; #10;
    $display("CG off=%0d on=%0d te=%0d %s", n_off, n_on, n_te,
             (n_off <= 1 && n_on >= 9 && n_te >= 9) ? "CG_PASS" : "CG_FAIL");
    $finish;
  end
endmodule
