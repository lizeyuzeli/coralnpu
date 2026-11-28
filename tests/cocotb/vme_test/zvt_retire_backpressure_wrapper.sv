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

// Test-only wrapper for zvt module with controllable vmeRtRdy signal

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module zvt_retire_backpressure_wrapper (
  input  logic clk,
  input  logic rst_n,

  // Control from testbench
  input  logic                    start_uop,
  input  logic                    start_second_uop,
  output logic                    uop_done,
  output logic                    uop_done_second,

  // VME retire interface - sampled for monitoring
  output logic                    vmeRtVld_sampled,
  output logic [`ROB_TAG_WIDTH-1:0] vmeRt_rob_tag_sampled,
  output logic                    vmeRt_isStore_sampled,
  output logic [3:0]              vmeRt_mtIdxVld_sampled,
  output logic [3:0]              mtRtInfoVld_sampled,

  // FT and mtInfo control signals for reference model
  output logic [3:0]              mtInfo_push_sampled,
  output logic [3:0]              mtInfo_pushRdy_sampled,
  output logic [3:0]              mtInfo_pop_sampled,
  output logic                    mtInfo_clear_sampled,
  output logic                    ft_mismatch_sampled,

  // Control signal from Cocotb (changed on negedge)
  input  logic                    vmeRtRdy_ctrl,

  // Debug outputs
  output logic    [`ZVT_LMUL-1:0] uopVld_out,
  output logic    [`ZVT_LMUL-1:0] uopRdy_out,

`ifdef VME_FT_ON
  // FT signals for observation
  output logic                    ftRollback_out,
  output logic                    ftRel_out,
  output logic                    ftInFlight_out,
  output logic                    vmeFtTrap_out,
  output logic [`ROB_TAG_WIDTH-1:0] vmeFtTrapTag_out,
`endif

  input  logic                    flush
);

  // UOP interface signals
  logic    [`ZVT_LMUL-1:0] uopVld;
  ZVT_RS_t [`ZVT_LMUL-1:0] uop;
  logic    [`ZVT_LMUL-1:0] uopRdy;

  assign uopVld_out = uopVld;
  assign uopRdy_out = uopRdy;

  // Internal signals for zvt retire interface
  logic vmeRtVld_internal;
  VMERT_t vmeRt_internal;

  // Sample retire interface and control signals on rising edge
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      vmeRtVld_sampled <= 1'b0;
      vmeRt_rob_tag_sampled <= '0;
      vmeRt_isStore_sampled <= 1'b0;
      vmeRt_mtIdxVld_sampled <= '0;
      mtRtInfoVld_sampled <= '0;
      mtInfo_push_sampled <= '0;
      mtInfo_pop_sampled <= '0;
      mtInfo_clear_sampled <= 1'b0;
      ft_mismatch_sampled <= 1'b0;
    end else begin
      vmeRtVld_sampled <= vmeRtVld_internal;
      vmeRt_rob_tag_sampled <= vmeRt_internal.rob_tag;
      vmeRt_isStore_sampled <= vmeRt_internal.isStore;
      vmeRt_mtIdxVld_sampled <= vmeRt_internal.mtIdxVld;

      // Access internal signals from zvt instance via hierarchical reference
      mtRtInfoVld_sampled <= zvt_inst.mtRtInfoVld;

      // Sample mtInfo FIFO control signals for reference model
      // push: each block independent (mtInfo[i].Vld)
      mtInfo_push_sampled[0] <= zvt_inst.mtInfo[0].Vld;
      mtInfo_push_sampled[1] <= zvt_inst.mtInfo[1].Vld;
      mtInfo_push_sampled[2] <= zvt_inst.mtInfo[2].Vld;
      mtInfo_push_sampled[3] <= zvt_inst.mtInfo[3].Vld;

      // pushRdy: each block independent (mtInfoRdy[i])
      mtInfo_pushRdy_sampled[0] <= zvt_inst.mtInfoRdy[0];
      mtInfo_pushRdy_sampled[1] <= zvt_inst.mtInfoRdy[1];
      mtInfo_pushRdy_sampled[2] <= zvt_inst.mtInfoRdy[2];
      mtInfo_pushRdy_sampled[3] <= zvt_inst.mtInfoRdy[3];

      // pop: shared for all blocks (vmeRtVld & vmeRtRdy)
      // When handshake occurs, all 4 blocks pop simultaneously
      mtInfo_pop_sampled <= {4{vmeRtVld_internal & vmeRtRdy_ctrl}};

      // clear: shared scalar signal
      mtInfo_clear_sampled <= zvt_inst.mtInfo_clear;

      // ft_mismatch: mismatch detection signal
      ft_mismatch_sampled <= zvt_inst.ft_mismatch;
    end
  end

  // Tie off unused inputs to zvt
  logic res_vme2rvv_vld;
  PU2ROB_t res_vme2rvv;
  logic res_vme2rvv_rdy;
  logic uop_vme2lsu_vld;
  UOP_VME2LSU_t uop_vme2lsu;
  logic uop_vme2lsu_rdy;
  logic uop_lsu2vme_vld;
  UOP_LSU2VME_t uop_lsu2vme;
  logic uop_lsu2vme_rdy;
  logic fpexpVld;
  RVFEXP_t fpexp;
  logic fpexpRdy;
  logic zvtBusy;

  assign res_vme2rvv_rdy = 1'b1;
  assign uop_vme2lsu_rdy = 1'b1;
  assign uop_lsu2vme_vld = 1'b0;
  assign uop_lsu2vme = '0;
  assign fpexpRdy = 1'b1;

`ifdef VME_FT_ON
  logic ftRel;
  logic ftInFlight;
  logic ftRollback_internal;
  logic vmeFtTrap;
  logic [`ROB_TAG_WIDTH-1:0] vmeFtTrapTag;

  // Connect internal signals to outputs
  assign ftRollback_out = ftRollback_internal;
  assign ftRel_out = ftRel;
  assign ftInFlight_out = ftInFlight;
  assign vmeFtTrap_out = vmeFtTrap;
  assign vmeFtTrapTag_out = vmeFtTrapTag;
`endif

  // UOP driver instance
  zvt_uop_driver uop_driver (
    .clk(clk),
    .rst_n(rst_n),
    .start(start_uop),
    .start_second(start_second_uop),
    .done(uop_done),
    .done_second(uop_done_second),
    .uopVld(uopVld),
    .uop(uop),
    .uopRdy(uopRdy)
  );

  // Instantiate the real zvt module
  zvt zvt_inst (
    .clk(clk),
    .rst_n(rst_n),
    .uopVld(uopVld),
    .uop(uop),
    .uopRdy(uopRdy),
    .res_vme2rvv_vld(res_vme2rvv_vld),
    .res_vme2rvv(res_vme2rvv),
    .res_vme2rvv_rdy(res_vme2rvv_rdy),
    .uop_vme2lsu_vld(uop_vme2lsu_vld),
    .uop_vme2lsu(uop_vme2lsu),
    .uop_vme2lsu_rdy(uop_vme2lsu_rdy),
    .uop_lsu2vme_vld(uop_lsu2vme_vld),
    .uop_lsu2vme(uop_lsu2vme),
    .uop_lsu2vme_rdy(uop_lsu2vme_rdy),
    .fpexpVld(fpexpVld),
    .fpexp(fpexp),
    .fpexpRdy(fpexpRdy),
    .vmeRtVld(vmeRtVld_internal),
    .vmeRt(vmeRt_internal),
    .vmeRtRdy(vmeRtRdy_ctrl),
`ifdef VME_FT_ON
    .ftRel(ftRel),
    .ftInFlight(ftInFlight),
    .ftRollback(ftRollback_internal),
    .vmeFtTrap(vmeFtTrap),
    .vmeFtTrapTag(vmeFtTrapTag),
`endif
    .flush(flush),
    .zvtBusy(zvtBusy)
  );

endmodule
