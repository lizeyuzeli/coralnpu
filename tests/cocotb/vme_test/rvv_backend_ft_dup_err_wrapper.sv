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

// Module-level fixture for rvv_backend_ft's retry-exhaustion path: dispatch
// into the ALU RS, result ports and the per-entry FT state as flat ports, so
// cocotb can make two different ROB entries reach the retry limit on the same
// cycle.
//
// Flat interface (all packed, one 4-bit field per dispatch slot / result
// port, `ROB_DEPTH_WIDTH` each):
//   dp_*    dispatch: alloc into the ALU RS, rob_entry + rob_tag
//   res_*   result arbiter ports: rob_entry, w_data, w_valid
// The other unit classes are held idle; the ALU RS is always ready.
//
// dbg_* is read-only state of the instance under test:
//   vld / pend / retry per ROB entry (pend/retry little-endian: entry 0 in
//   the low bits), and dbg_rw, the width of one entry's pend/retry field.

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module rvv_backend_ft_dup_err_wrapper (
    input  logic                                    clk,
    input  logic                                    rst_n,
    input  logic                                    flush,
  // dispatch -> RS
    input  logic [`NUM_DP_UOP-1:0]                  dp_valid,
    input  logic [`NUM_DP_UOP*`ROB_DEPTH_WIDTH-1:0] dp_entry,
    input  logic [`NUM_DP_UOP*`ROB_TAG_WIDTH-1:0]   dp_tag,
  // result arbiter
    input  logic [`NUM_SMPORT-1:0]                  res_valid,
    input  logic [`NUM_SMPORT*`ROB_DEPTH_WIDTH-1:0] res_entry,
    input  logic [`NUM_SMPORT-1:0]                  res_wvalid,
    input  logic [`NUM_SMPORT*`VLEN-1:0]            res_wdata,
  // observable behaviour
    output logic [`NUM_DP_UOP-1:0]                  rs_valid_ft2alu,
    output logic [`NUM_SMPORT-1:0]                  res_valid_ft2rob,
    output logic                                    err_valid_o,
  // observable state
    output logic [`ROB_DEPTH-1:0]                   dbg_vld,
    output logic [63:0]                             dbg_pend,
    output logic [63:0]                             dbg_retry,
    output logic [7:0]                              dbg_rw
);

  DP2ROB_t        [`NUM_DP_UOP-1:0] uop_dp2rob;
  ALU_RS_t        [`NUM_DP_UOP-1:0] rs_dp2alu;
  MUL_RS_t        [`NUM_DP_UOP-1:0] rs_dp2mul;
  DIV_RS_t        [`NUM_DP_UOP-1:0] rs_dp2div;
`ifdef ZVE32F_ON
  FALU_RS_t       [`NUM_DP_UOP-1:0] rs_dp2falu;
`endif
  logic [`NUM_DP_UOP-1:0] rs_valid_dp2alu_t, rs_ready_alu2dp;
  logic [`NUM_DP_UOP-1:0] rs_valid_dp2mul, rs_ready_mul2dp;
  logic [`NUM_DP_UOP-1:0] rs_valid_dp2div, rs_ready_div2dp;
`ifdef ZVE32F_ON
  logic [`NUM_DP_UOP-1:0] rs_valid_dp2falu, rs_ready_falu2dp;
`endif

  PU2ROB_t        [`NUM_SMPORT-1:0] res_arb2ft;
  logic           [`NUM_SMPORT-1:0] res_valid_arb2ft;

  always_comb begin
    uop_dp2rob      = '0;
    rs_dp2alu       = '0;
    rs_dp2mul       = '0;
    rs_dp2div       = '0;
    rs_valid_dp2mul = '0;
    rs_valid_dp2div = '0;
    rs_ready_alu2dp = '1;
    rs_ready_mul2dp = '1;
    rs_ready_div2dp = '1;
`ifdef ZVE32F_ON
    rs_dp2falu       = '0;
    rs_valid_dp2falu = '0;
    rs_ready_falu2dp = '1;
`endif
    res_arb2ft = '0;
    for (int i = 0; i < `NUM_DP_UOP; i++) begin
      rs_valid_dp2alu_t[i]        = dp_valid[i];
      rs_dp2alu[i].rob_entry      = dp_entry[i*`ROB_DEPTH_WIDTH +: `ROB_DEPTH_WIDTH];
      rs_dp2alu[i].is_cmp         = 1'b0;
      uop_dp2rob[i].rob_tag       = dp_tag[i*`ROB_TAG_WIDTH +: `ROB_TAG_WIDTH];
      uop_dp2rob[i].res_updating_end = 1'b0;
    end
    for (int j = 0; j < `NUM_SMPORT; j++) begin
      res_valid_arb2ft[j]   = res_valid[j];
      res_arb2ft[j].rob_entry = res_entry[j*`ROB_DEPTH_WIDTH +: `ROB_DEPTH_WIDTH];
      res_arb2ft[j].w_data  = res_wdata[j*`VLEN +: `VLEN];
      res_arb2ft[j].w_valid = res_wvalid[j];
      res_arb2ft[j].vsaturate = '0;
`ifdef ZVE32F_ON
      res_arb2ft[j].fpexp   = '0;
`endif
    end
  end

  rvv_backend_ft u_ft (
    .clk               (clk),
    .rst_n             (rst_n),
    .flush             (flush),
    .rob_rptr          ('0),
    .uop_valid_dp2rob  (dp_valid),
    .uop_dp2rob        (uop_dp2rob),
    .rs_valid_dp2alu   (rs_valid_dp2alu_t),
    .rs_dp2alu         (rs_dp2alu),
    .rs_ready_alu2dp   (rs_ready_alu2dp),
    .rs_valid_dp2mul   (rs_valid_dp2mul),
    .rs_dp2mul         (rs_dp2mul),
    .rs_ready_mul2dp   (rs_ready_mul2dp),
    .rs_valid_dp2div   (rs_valid_dp2div),
    .rs_dp2div         (rs_dp2div),
    .rs_ready_div2dp   (rs_ready_div2dp),
`ifdef ZVE32F_ON
    .rs_valid_dp2falu  (rs_valid_dp2falu),
    .rs_dp2falu        (rs_dp2falu),
    .rs_ready_falu2dp  (rs_ready_falu2dp),
`endif
    .rs_valid_ft2alu   (rs_valid_ft2alu),
    .rs_ft2alu         (),
    .rs_valid_ft2mul   (),
    .rs_ft2mul         (),
    .rs_valid_ft2div   (),
    .rs_ft2div         (),
`ifdef ZVE32F_ON
    .rs_valid_ft2falu  (),
    .rs_ft2falu        (),
`endif
    .res_valid_arb2ft  (res_valid_arb2ft),
    .res_arb2ft        (res_arb2ft),
    .res_valid_ft2rob  (res_valid_ft2rob),
    .res_ft2rob        (),
    .err_valid_o       (err_valid_o)
  );

  assign dbg_vld   = u_ft.vld;
  assign dbg_pend  = u_ft.pend;
  assign dbg_retry = u_ft.retry;
  assign dbg_rw    = 8'($bits(u_ft.retry[0]));

endmodule
