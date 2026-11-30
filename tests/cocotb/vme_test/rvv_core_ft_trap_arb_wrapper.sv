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

// Module-level fixture for RvvCore's FT trap merge (rvv_core_ft_trap_arb,
// defined in RvvCore.sv): the three trap sources as flat ports, so cocotb
// can drive any order and any same-cycle collision.

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module rvv_core_ft_trap_arb_wrapper (
  input  logic                      clk,
  input  logic                      rstn,
  input  logic                      flush,
  input  logic                      fe_valid,
  input  logic [`ROB_TAG_WIDTH-1:0] fe_tag,
  input  logic                      rvv_valid,
  input  logic [`ROB_TAG_WIDTH-1:0] rvv_tag,
  input  logic                      vme_valid,
  input  logic [`ROB_TAG_WIDTH-1:0] vme_tag,
  input  logic                      vme_rspar,
  output logic                      trap_valid,
  output logic [`ROB_TAG_WIDTH-1:0] trap_tag,
  output logic [1:0]                trap_opcode,
  output logic [24:0]               trap_bits,
  output logic [1:0]                trap_src,
  output logic [1:0]                trap_cause,
  output logic [1:0]                ft_cause
);
  RVVInstruction fe_d, rvv_d, out_d;
  always_comb begin
    fe_d         = '0;
    fe_d.rob_tag = fe_tag;
    fe_d.opcode  = RVV;
    fe_d.bits    = 25'h1;
    rvv_d        = '0;
    rvv_d.rob_tag = rvv_tag;
    rvv_d.opcode = LOAD;
    rvv_d.bits   = '1;
  end

  rvv_core_ft_trap_arb u_arb (
    .clk         (clk),
    .rstn        (rstn),
    .flush       (flush),
    .fe_valid_i  (fe_valid),
    .fe_data_i   (fe_d),
    .rvv_valid_i (rvv_valid),
    .rvv_data_i  (rvv_d),
    .vme_valid_i (vme_valid),
    .vme_tag_i   (vme_tag),
    .vme_rspar_i (vme_rspar),
    .trap_valid_o(trap_valid),
    .trap_data_o (out_d),
    .src_o       (trap_src),
    .cause_o     (trap_cause),
    .ft_cause_o  (ft_cause)
  );
  assign trap_tag    = out_d.rob_tag;
  assign trap_opcode = out_d.opcode;
  assign trap_bits   = out_d.bits;
endmodule
