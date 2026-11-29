// VME fault tolerance: macro defaults and legality checks.
//
// Included from rvv_backend.sv only when one of the VME_FT_* switches is
// defined, so with none of them defined the upstream RTL is unchanged.
// Nothing in the upstream svh files is modified.
//
// Macros (see 04-vme-ft-design.md §4.3):
//   VME_FT_ON          master switch, stage 1. Requires ZVT_ON.
//   VME_FT_RETRY_MAX   consecutive failures before a trap, default 3.
//   VME_FT_RS_DEPTH    dedicated RS depth, default 12. Must be a multiple of
//                      ZVT_LMUL, >= 8 and <= 16 (checked in zvt_ft_rs; the
//                      2-bit slot tag covers at most 4 PE ops in flight).
//   VME_FT_RAW_GAP     same-tile g0p0 issue gap, default 6 (7 with WCHK_ON).
//   VME_FT_INJECT_ON   simulation fault injection, stage 1.
//   VME_FT_WCHK_ON     commit write check, stage 2.
//   VME_FT_RSPAR_ON    RS payload parity, stage 2.
//
// An illegal combination leaves an undefined identifier at file scope, so
// compilation stops with that identifier in the error message.

`ifndef HDL_VERILOG_RVV_INC_RVV_BACKEND_VME_FT_SVH
`define HDL_VERILOG_RVV_INC_RVV_BACKEND_VME_FT_SVH

`ifdef VME_FT_ON
  `ifndef VME_FT_RETRY_MAX
    `define VME_FT_RETRY_MAX 3
  `endif
  `ifndef VME_FT_RS_DEPTH
    `define VME_FT_RS_DEPTH 12
  `endif
  // Minimum cycles between the g0p0 issues of two matmuls on the same
  // accumulator tile (04 §4.1 part 4): the checked write lands 2 cycles
  // later than the original design's, so 4 becomes 6 (7 with WCHK_ON).
  `ifndef VME_FT_RAW_GAP
    `ifdef VME_FT_WCHK_ON
      `define VME_FT_RAW_GAP 7
    `else
      `define VME_FT_RAW_GAP 6
    `endif
  `endif
  `ifndef ZVT_ON
    VME_FT_ON_requires_ZVT_ON
  `endif
`endif

`ifdef VME_FT_INJECT_ON
  `ifndef VME_FT_ON
    VME_FT_INJECT_ON_requires_VME_FT_ON
  `endif
`endif

`ifdef VME_FT_WCHK_ON
  `ifndef VME_FT_ON
    VME_FT_WCHK_ON_requires_VME_FT_ON
  `endif
  `ifdef FPGA_XILINX
    VME_FT_WCHK_ON_not_supported_with_FPGA_XILINX
  `endif
`endif

`ifdef VME_FT_RSPAR_ON
  `ifndef VME_FT_ON
    VME_FT_RSPAR_ON_requires_VME_FT_ON
  `endif
`endif

`endif // HDL_VERILOG_RVV_INC_RVV_BACKEND_VME_FT_SVH
