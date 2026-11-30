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

// Module-level fixture for RvvCore's FT cause latch (rvv_core_ft_cause,
// defined in RvvCore.sv): the two error pulses as flat ports, so cocotb can
// drive any order and any same-cycle collision.

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module rvv_core_ft_cause_wrapper (
  input  logic       clk,
  input  logic       rstn,
  input  logic       rvv_err,
  input  logic       vme_err,
  input  logic       vme_rspar,
  output logic [1:0] ft_cause
);
  rvv_core_ft_cause u_cause (
    .clk        (clk),
    .rstn       (rstn),
    .rvv_err_i  (rvv_err),
    .vme_err_i  (vme_err),
    .vme_rspar_i(vme_rspar),
    .ft_cause_o (ft_cause)
  );
endmodule
