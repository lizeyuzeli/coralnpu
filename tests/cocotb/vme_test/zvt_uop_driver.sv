// Copyright 2026 Google LLC
// Simple UOP driver for zvt backpressure test

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module zvt_uop_driver (
  input  logic clk,
  input  logic rst_n,
  input  logic start,       // Trigger first uop send
  input  logic start_second, // Trigger second uop send
  output logic done,        // First UOP accepted
  output logic done_second, // Second UOP accepted

  // UOP interface to zvt
  output logic    [`ZVT_LMUL-1:0] uopVld,
  output ZVT_RS_t [`ZVT_LMUL-1:0] uop,
  input  logic    [`ZVT_LMUL-1:0] uopRdy
);

  typedef enum logic [2:0] {
    IDLE,
    SENDING_FIRST,
    DONE_FIRST,
    SENDING_SECOND,
    DONE_SECOND
  } state_t;

  state_t state;
  logic [`ROB_TAG_WIDTH-1:0] current_tag;
  logic [31:0] current_pc;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state <= IDLE;
      uopVld <= '0;
      done <= 1'b0;
      done_second <= 1'b0;
    end else begin
      case (state)
        IDLE: begin
          if (start) begin
            state <= SENDING_FIRST;
            uopVld <= 4'b1111; // All 4 lanes valid
            done <= 1'b0;
            done_second <= 1'b0;
            current_tag <= 5;
            current_pc <= 32'h0000_0100;
          end
        end

        SENDING_FIRST: begin
          if ((&uopRdy) && (&uopVld)) begin
            // All lanes accepted
            state <= DONE_FIRST;
            uopVld <= '0;
            done <= 1'b1;
          end
        end

        DONE_FIRST: begin
          if (start_second) begin
            state <= SENDING_SECOND;
            uopVld <= 4'b1111;
            current_tag <= 7;
            current_pc <= 32'h0000_0200;
          end
        end

        SENDING_SECOND: begin
          if ((&uopRdy) && (&uopVld)) begin
            state <= DONE_SECOND;
            uopVld <= '0;
            done_second <= 1'b1;
          end
        end

        DONE_SECOND: begin
          // Stay here
        end
      endcase
    end
  end

  // Generate 4-lane vtmmu.tvv uop (lane 0 = first, lane 3 = last)
  always_comb begin
    for (int i = 0; i < `ZVT_LMUL; i++) begin
      uop[i] = '0; // Default all fields to 0

`ifdef TB_SUPPORT
      uop[i].uop_pc = current_pc;
`endif
      uop[i].rob_tag = current_tag;
      uop[i].rob_entry = current_tag; // Use same value
      uop[i].uop_funct6 = 6'h3C; // vtmmu.tvv
      uop[i].uop_funct3 = 3'h0;
      uop[i].vs2 = 5'd0; // v0
      uop[i].is_lsu = 1'b0;
      uop[i].is_store = 1'b0;
      uop[i].vstart = '0;
      uop[i].altfmt = 1'b0;
      uop[i].mtwiden = 2'd3; // TWIDEN=4 for int8
      uop[i].tm = 14'd4;
      uop[i].vl = 5'd4;
      uop[i].tk = 3'd2;
      uop[i].sew = SEW8;
      uop[i].eew_mt = EEW8;
      uop[i].rndMode = fpnew_pkg::RNE;
      uop[i].tss = '0;
      uop[i].vs1_data = 128'h02020202_02020202_02020202_02020202; // v8 filled with 2
      uop[i].vs2_data = 128'h01010101_01010101_01010101_01010101; // v0 filled with 1
      uop[i].dst_index = 5'd0; // mt0
      uop[i].first_uop_valid = (i == 0) ? 1'b1 : 1'b0; // Lane 0 is first
      uop[i].last_uop_valid = (i == 3) ? 1'b1 : 1'b0;  // Lane 3 is last
      uop[i].uop_index = i[$clog2(`EMUL_MAX)-1:0];
    end
  end

endmodule
