// Copyright 2025 Google LLC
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

`ifdef RVV_FT_ON
  `define RVVCORE_FT_TRAP_MERGE
`elsif VME_FT_ON
  `define RVVCORE_FT_TRAP_MERGE
`endif

module RvvCore #(parameter N = 4,
                 parameter CMD_BUFFER_MAX_CAPACITY = 16,
                 type RegDataT=logic [31:0],
                 type VRegDataT=logic [127:0],
                 type RegAddrT=logic [4:0],
                 type MaskT=logic [15:0]
                 )
(
  input clk,
  input rstn,

  input logic [`VSTART_WIDTH-1:0] vstart,
  input logic vstart_valid,
  input logic [1:0] vxrm,
  input logic vxsat,
  input logic [2:0] frm,
  input logic flush,
  input logic lsu_vl_update_valid,
  input logic [`VL_WIDTH-1:0] lsu_vl_update_data,

  // Instruction input.
  input logic [N-1:0] inst_valid,
  input RVVInstruction [N-1:0] inst_data,
  output logic [N-1:0] inst_ready,

  // Register file input
  input logic [(2*N)-1:0] reg_read_valid,
  input RegDataT [(2*N)-1:0] reg_read_data,

  // Floating point register file input
  input RegDataT [N-1:0] freg_read_data,

  // Scalar Regfile writeback for configuration functions.
  output logic [N-1:0] reg_write_valid,
  output RegAddrT [N-1:0] reg_write_addr,
  output RegDataT [N-1:0] reg_write_data,

  // Scalar Regfile writeback for non-configuration functions.
  output logic async_rd_valid,
  output RegAddrT async_rd_addr,
  output RegDataT async_rd_data,
  input logic async_rd_ready,

  // Floating Point Regfile writeback.
  output logic async_frd_valid,
  output RegAddrT async_frd_addr,
  output RegDataT async_frd_data,
  input logic async_frd_ready,

  // RVV to LSU
  output  logic     [`NUM_LSU-1:0] uop_lsu_valid_rvv2lsu,
  output  logic     [`NUM_LSU-1:0] uop_lsu_idx_valid_rvv2lsu,
  output  RegAddrT  [`NUM_LSU-1:0] uop_lsu_idx_addr_rvv2lsu,
  output  VRegDataT [`NUM_LSU-1:0] uop_lsu_idx_data_rvv2lsu,
  output  logic     [`NUM_LSU-1:0] uop_lsu_vregfile_valid_rvv2lsu,
  output  RegAddrT  [`NUM_LSU-1:0] uop_lsu_vregfile_addr_rvv2lsu,
  output  VRegDataT [`NUM_LSU-1:0] uop_lsu_vregfile_data_rvv2lsu,
  output  logic     [`NUM_LSU-1:0] uop_lsu_v0_valid_rvv2lsu,
  output  MaskT     [`NUM_LSU-1:0] uop_lsu_v0_data_rvv2lsu,
  input   logic     [`NUM_LSU-1:0] uop_lsu_ready_lsu2rvv,

  // LSU to RVV
  input  logic     [`NUM_LSU-1:0] uop_lsu_valid_lsu2rvv,
  input  RegAddrT  [`NUM_LSU-1:0] uop_lsu_addr_lsu2rvv,
  input  VRegDataT [`NUM_LSU-1:0] uop_lsu_wdata_lsu2rvv,
  input  logic     [`NUM_LSU-1:0] uop_lsu_last_lsu2rvv,
  input  logic     [`NUM_LSU-1:0][$clog2(`VLENB):0] uop_lsu_ff_tail_index_lsu2rvv,
  output logic     [`NUM_LSU-1:0] uop_lsu_ready_rvv2lsu,

  // Vector CSR writeback
  output vcsr_valid,
  output RVVConfigState vector_csr,
  input vcsr_ready,

  // Config state
  output config_state_valid,
  output RVVConfigState config_state,

  // VME configuration writeback per lane
  output logic [N-1:0] vme_mtype_valid_o,
  output RegDataT [N-1:0] vme_mtype_data_o,
  output logic [N-1:0][`ROB_TAG_WIDTH-1:0] vme_mtype_tag_o,

  // Idle
  output logic rvv_idle,
  output logic [$clog2(2*N + 1)-1:0] queue_capacity,

  // Writeback from reorder buffer and decode stage
  output ROB2RT_t [`NUM_RT_UOP+`NUM_DE_INST-1:0] rd_rob2rt_o,
  output logic    [`NUM_RT_UOP+`NUM_DE_INST-1:0] rd_valid_rob2rt_o,

  // Trap output
  output logic trap_valid_o,
  output RVVInstruction trap_data_o,

  // First uncorrectable FT error since reset, for the host status word:
  // 0 none, 1 RVV retries exhausted, 2 VME retries exhausted, 3 VME RS
  // payload parity. Held until the core is reset.
  output logic [1:0] ft_cause_o,

  // VXSAT update from backend (fixes C3 bug: previously dead-end wires)
  output logic                            wr_vxsat_valid_o,
  output logic    [`VCSR_VXSAT_WIDTH-1:0] wr_vxsat_o,

  // Floating point fflags update from backend
  output logic                            wr_fflags_valid_o,
  output logic    [4:0]                   wr_fflags_o
`ifdef ZVT_ON
  ,
  // VME to LSU (store data)
  output logic uop_vme2lsu_valid,
  output VRegDataT uop_vme2lsu_data,
  input logic uop_vme2lsu_ready,

  // LSU to VME (load data)
  input logic uop_lsu2vme_valid,
  input VRegDataT uop_lsu2vme_data,
  output logic uop_lsu2vme_ready,

  // VME retirement
  output logic vmeRtVld_o,
  output VMERT_t vmeRt_o,
  input  logic vmeRtRdy_i
`endif
);
`ifdef RVVCORE_FT_TRAP_MERGE
  // Frontend traps and backend FT traps (RVV FT, VME FT) share the trap
  // output; see rvv_core_ft_trap_arb below for the order rules.
  logic          fe_trap_valid;
  RVVInstruction fe_trap_data;
  logic          ft_trap_valid;
  RVVInstruction ft_trap_data;
  logic                      vme_trap_valid;
  logic [`ROB_TAG_WIDTH-1:0] vme_trap_tag;
  logic                      vme_trap_rspar;
  logic [1:0]                trap_src;
  logic [1:0]                trap_cause;
`ifndef RVV_FT_ON
  assign ft_trap_valid = 1'b0;
  assign ft_trap_data  = '0;
`endif
`ifndef VME_FT_ON
  assign vme_trap_valid = 1'b0;
  assign vme_trap_tag   = '0;
  assign vme_trap_rspar = 1'b0;
`endif
  rvv_core_ft_trap_arb u_ft_trap_arb (
    .clk          (clk),
    .rstn         (rstn),
    .flush        (flush),
    .fe_valid_i   (fe_trap_valid),
    .fe_data_i    (fe_trap_data),
    .rvv_valid_i  (ft_trap_valid),
    .rvv_data_i   (ft_trap_data),
    .vme_valid_i  (vme_trap_valid),
    .vme_tag_i    (vme_trap_tag),
    .vme_rspar_i  (vme_trap_rspar),
    .trap_valid_o (trap_valid_o),
    .trap_data_o  (trap_data_o),
    .src_o        (trap_src),
    .cause_o      (trap_cause),
    .ft_cause_o   (ft_cause_o)
  );
`ifndef SYNTHESIS
`ifdef VME_FT_ON
  int vme_l1_fd;
  initial begin
    string path;
    vme_l1_fd = 0;
    if ($value$plusargs("VME_FT_TRACE=%s", path)) vme_l1_fd = $fopen(path, "a");
  end
  always_ff @(posedge clk) begin
    if (rstn && trap_valid_o) begin
      string src, line;
      case (trap_src)
        2'd2:    src = "rvv_ft";
        2'd3:    src = "vme_ft";
        default: src = "frontend";
      endcase
      line = $sformatf("[VME_FT_L1_TRAP] %0t trap_valid_o=1 rob_tag=%0d opcode=%0d bits=0x%07h source=%s cause=%0d",
                       $time, trap_data_o.rob_tag, trap_data_o.opcode, trap_data_o.bits, src, trap_cause);
      $display("%s", line);
      if (vme_l1_fd != 0) begin
        $fdisplay(vme_l1_fd, "%s", line);
        $fflush(vme_l1_fd);
      end
    end
  end
`endif
`endif
`else
  assign ft_cause_o = 2'd0;
`endif
  logic [N-1:0] frontend_cmd_valid;
  RVVCmd [N-1:0] frontend_cmd_data;
  logic [$clog2(2*N + 1)-1:0] queue_capacity_internal;
  RvvFrontEnd#(.N(N), .RegDataT(RegDataT), .RegAddrT(RegAddrT)) frontend(
      .clk(clk),
      .rstn(rstn),
      .vstart_i(vstart),
      .vstart_valid_i(vstart_valid),
      .vxrm_i(vxrm),
      .vxsat_i(vxsat),
      .frm_i(frm),
      .flush_i(flush),
      .lsu_vl_update_valid_i(lsu_vl_update_valid),
      .lsu_vl_update_data_i(lsu_vl_update_data),
      .inst_valid_i(inst_valid),
      .inst_data_i(inst_data),
      .inst_ready_o(inst_ready),
      .reg_read_valid_i(reg_read_valid),
      .reg_read_data_i(reg_read_data),
      .freg_read_data_i(freg_read_data),
      .reg_write_valid_o(reg_write_valid),
      .reg_write_addr_o(reg_write_addr),
      .reg_write_data_o(reg_write_data),
      .cmd_valid_o(frontend_cmd_valid),
      .cmd_data_o(frontend_cmd_data),
      .queue_capacity_i(queue_capacity_internal),
      .queue_capacity_o(queue_capacity),
`ifdef RVVCORE_FT_TRAP_MERGE
      .trap_valid_o(fe_trap_valid),
      .trap_data_o(fe_trap_data),
`else
      .trap_valid_o(trap_valid_o),
      .trap_data_o(trap_data_o),
`endif
      .config_state_valid(config_state_valid),
      .config_state(config_state),
      .vme_mtype_valid_o(vme_mtype_valid_o),
      .vme_mtype_data_o(vme_mtype_data_o),
      .vme_mtype_tag_o(vme_mtype_tag_o)
  );

  // Backpressure from backend fifo
  logic   [$clog2(`CQ_DEPTH):0] remaining_count_cq2rvs;
  // Back-pressure frontend
  always_comb begin
    if (remaining_count_cq2rvs > 2*N) begin
      queue_capacity_internal = 2*N;
    end else begin
      queue_capacity_internal = remaining_count_cq2rvs;
    end
  end

  // Back-end ============================================================

  // LSU Tie-offs
  // RVV send LSU uop to RVS
    UOP_RVV2LSU_t     [`NUM_LSU-1:0]          uop_lsu_rvv2lsu;
    always_comb begin
      for (int i = 0; i < `NUM_LSU; i++) begin
        uop_lsu_idx_valid_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vidx_valid;
        uop_lsu_idx_addr_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vidx_addr;
        uop_lsu_idx_data_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vidx_data;
        uop_lsu_vregfile_valid_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vregfile_read_valid;
        uop_lsu_vregfile_addr_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vregfile_read_addr;
        uop_lsu_vregfile_data_rvv2lsu[i] = uop_lsu_rvv2lsu[i].vregfile_read_data;
        uop_lsu_v0_valid_rvv2lsu[i] = uop_lsu_rvv2lsu[i].v0_valid;
        uop_lsu_v0_data_rvv2lsu[i] = uop_lsu_rvv2lsu[i].v0_data;
      end
    end

  // LSU feedback to RVV
    UOP_LSU2RVV_t     [`NUM_LSU-1:0]          uop_lsu_lsu2rvv;
    always_comb begin
      for (int i = 0; i < `NUM_LSU; i++) begin
        uop_lsu_lsu2rvv[i].vregfile_write_valid = (
            uop_lsu_valid_lsu2rvv[i] && !uop_lsu_last_lsu2rvv[i]);
        uop_lsu_lsu2rvv[i].vregfile_write_addr = uop_lsu_addr_lsu2rvv[i];
        uop_lsu_lsu2rvv[i].vregfile_write_data = uop_lsu_wdata_lsu2rvv[i];
        uop_lsu_lsu2rvv[i].ff_tail_index = uop_lsu_ff_tail_index_lsu2rvv[i];
        uop_lsu_lsu2rvv[i].lsu_vstore_last = (
            uop_lsu_valid_lsu2rvv[i] && uop_lsu_last_lsu2rvv[i]);
        `ifdef TB_SUPPORT
              uop_lsu_lsu2rvv[i].uop_pc = 0;
              uop_lsu_lsu2rvv[i].uop_index = 0;
        `endif
      end
    end

  // Scalar regfile write-back tie-offs
  // TODO(derekjchow): Properly arbitrate write-back tie-offs by extending
  // interface. For time being, only accept from slot 0.
  logic    [`NUM_RT_UOP-1:0] rt_xrf_valid_rvv2rvs;
  RT2RVS_t [`NUM_RT_UOP-1:0] rt_rvs_rvv2rvs;
  logic    [`NUM_RT_UOP-1:0] rt_rvs_ready_rvs2rvv;

  always_comb begin
    rt_rvs_ready_rvs2rvv[0] = async_rd_ready;
    async_rd_valid = rt_xrf_valid_rvv2rvs[0];
    async_rd_addr = rt_rvs_rvv2rvs[0].rt_index;
    async_rd_data = rt_rvs_rvv2rvs[0].rt_data;
    for (int i = 1; i < `NUM_RT_UOP; i++) begin
      rt_rvs_ready_rvs2rvv[i] = 0;
    end
  end

  // Floating point regfile write-back
  // TODO(derekjchow): Properly arbitrate write-back tie-offs by extending
  // interface. For time being, only accept from slot 0.
  logic [`NUM_RT_UOP-1:0]                           rvv2rvs_frd_valid;
`ifdef TB_SUPPORT
  logic [`NUM_RT_UOP-1:0][`PC_WIDTH-1:0]            rvv2rvs_frd_pc;
`endif
  logic [`NUM_RT_UOP-1:0][`ROB_TAG_WIDTH-1:0]       rvv2rvs_frd_rob_tag;
  logic [`NUM_RT_UOP-1:0][`REGFILE_INDEX_WIDTH-1:0] rvv2rvs_frd_addr;
  logic [`NUM_RT_UOP-1:0][`XLEN-1:0]                rvv2rvs_frd_data;
  logic [`NUM_RT_UOP-1:0]                           rvv2rvs_frd_ready;
  always_comb begin
    rvv2rvs_frd_ready[0] = async_frd_ready;
    for (int i = 1; i < `NUM_RT_UOP; i++) begin
      rvv2rvs_frd_ready[i] = 0;
    end
  end
  assign async_frd_valid = rvv2rvs_frd_valid[0];
  assign async_frd_addr = rvv2rvs_frd_addr[0];
  assign async_frd_data = rvv2rvs_frd_data[0];

  // Backpressure
  logic wr_vxsat_ready;
  always_comb begin
    // TODO(derekjchow): Actually accept
    wr_vxsat_ready = 1;
  end

  // CSR Update, unused for now
  logic                            wr_vxsat_valid;
  logic    [`VCSR_VXSAT_WIDTH-1:0] wr_vxsat;

  // Floating point CSR Update, unused for now
  logic    rt2fcsr_write_valid;
  RVFEXP_t rt2fcsr_write_data;
  logic    fcsr2rt_write_ready;
  always_comb begin
    // TODO(derekjchow): Actually accept and use
    fcsr2rt_write_ready = 1;
  end

  // Trap handling
  logic  trap_valid_rvs2rvv;
  logic  trap_ready_rvv2rvs;
  assign trap_valid_rvs2rvv = flush;

  // Tie-off unused VME interfaces
`ifdef ZVT_ON
  logic                 uop_vme2lsu_vld;
  UOP_VME2LSU_t         uop_vme2lsu;
  logic                 uop_vme2lsu_rdy;
  logic                 uop_lsu2vme_vld;
  UOP_LSU2VME_t         uop_lsu2vme;
  logic                 uop_lsu2vme_rdy;

  assign uop_vme2lsu_valid = uop_vme2lsu_vld;
  assign uop_vme2lsu_data  = uop_vme2lsu.r_data;
  assign uop_vme2lsu_rdy   = uop_vme2lsu_ready;

  assign uop_lsu2vme_vld    = uop_lsu2vme_valid;
  assign uop_lsu2vme.w_data = uop_lsu2vme_data;
`ifdef TB_SUPPORT
  assign uop_lsu2vme.uop_pc    = 0;
  assign uop_lsu2vme.uop_index = 0;
`endif
  assign uop_lsu2vme_ready = uop_lsu2vme_rdy;
`endif

  logic   [`ISSUE_LANE-1:0] insts_ready_cq2rvs;
  logic rvv_backend_idle;
  assign rvv_idle = rvv_backend_idle && (frontend_cmd_valid == 0);
  rvv_backend backend(
      .clk(clk),
      .rst_n(rstn),
      .insts_valid_rvs2cq(frontend_cmd_valid),
      .insts_rvs2cq(frontend_cmd_data),
      .insts_ready_cq2rvs(insts_ready_cq2rvs),
      .remaining_count_cq2rvs(remaining_count_cq2rvs),

      .uop_lsu_valid_rvv2lsu(uop_lsu_valid_rvv2lsu),
      .uop_lsu_rvv2lsu(uop_lsu_rvv2lsu),
      .uop_lsu_ready_lsu2rvv(uop_lsu_ready_lsu2rvv),

      .uop_lsu_valid_lsu2rvv(uop_lsu_valid_lsu2rvv),
      .uop_lsu_lsu2rvv(uop_lsu_lsu2rvv),
      .uop_lsu_ready_rvv2lsu(uop_lsu_ready_rvv2lsu),

      .rt_rvs_rvv2rvs(rt_rvs_rvv2rvs),
      .rt_xrf_valid_rvv2rvs(rt_xrf_valid_rvv2rvs),
      .rt_rvs_ready_rvs2rvv(rt_rvs_ready_rvs2rvv),

`ifdef ZVE32F_ON
      .async_frd_valid(rvv2rvs_frd_valid),
`ifdef TB_SUPPORT
      .async_frd_pc(rvv2rvs_frd_pc),
`endif
      .async_frd_rob_tag(rvv2rvs_frd_rob_tag),
      .async_frd_addr(rvv2rvs_frd_addr),
      .async_frd_data(rvv2rvs_frd_data),
      .async_frd_ready(rvv2rvs_frd_ready),
`endif

      .wr_vxsat_valid(wr_vxsat_valid),
      .wr_vxsat(wr_vxsat),
      .wr_vxsat_ready(wr_vxsat_ready),

`ifdef ZVE32F_ON
      .rt2fcsr_write_valid(rt2fcsr_write_valid),
      .rt2fcsr_write_data(rt2fcsr_write_data),
      .fcsr2rt_write_ready(fcsr2rt_write_ready),
`endif
      .trap_valid_rvs2rvv(trap_valid_rvs2rvv),
      .trap_ready_rvv2rvs(trap_ready_rvv2rvs),
      .vcsr_valid(vcsr_valid),
      .vector_csr(vector_csr),
      .vcsr_ready(vcsr_ready),
      .rd_valid_rob2rt_o(rd_valid_rob2rt_o),
`ifdef RVV_FT_ON
      .ft_trap_valid_o(ft_trap_valid),
      .ft_trap_data_o(ft_trap_data),
`endif
`ifdef VME_FT_ON
      .vme_ft_trap_valid_o(vme_trap_valid),
      .vme_ft_trap_rob_tag_o(vme_trap_tag),
      .vme_ft_trap_rspar_o(vme_trap_rspar),
`endif
      .rvv_idle(rvv_backend_idle),
      .rd_rob2rt_o(rd_rob2rt_o)
`ifdef ZVT_ON
      ,.uop_vme2lsu_vld(uop_vme2lsu_vld),
      .uop_vme2lsu(uop_vme2lsu),
      .uop_vme2lsu_rdy(uop_vme2lsu_rdy),
      .uop_lsu2vme_vld(uop_lsu2vme_vld),
      .uop_lsu2vme(uop_lsu2vme),
      .uop_lsu2vme_rdy(uop_lsu2vme_rdy),
      .vme_lsuflush_vld(1'b0),
      .vme_lsuflush_rdy(),
      .vmeRtVld(vmeRtVld_o),
      .vmeRt(vmeRt_o),
      .vmeRtRdy(vmeRtRdy_i)
`endif
  );

  // Connect vxsat signals to outputs (fixes C3 bug)
  assign wr_vxsat_valid_o = wr_vxsat_valid;
  assign wr_vxsat_o = wr_vxsat;

  // Connect fflags signals to outputs
`ifdef ZVE32F_ON
  assign wr_fflags_valid_o = rt2fcsr_write_valid;
  assign wr_fflags_o = rt2fcsr_write_data;
`else
  assign wr_fflags_valid_o = 1'b0;
  assign wr_fflags_o = 5'b0;
`endif

endmodule

`ifdef RVVCORE_FT_TRAP_MERGE
// Trap merge for RvvCore.trap_valid_o (04 §5.4): frontend traps, RVV FT
// traps and VME FT traps share one output, one report per source per flush.
//
// Ages: anything in the backends (RVV, VME) is older than anything still in
// the frontend, so a backend trap wins over a frontend trap on the same
// cycle (the frontend one belongs to a younger instruction that the older
// trap flushes). RVV FT wins over VME FT on the same cycle (04 §5.4).
//
// The VME trap is a one-cycle pulse from zvt_ft, which then waits for the
// flush. A pulse that loses to an RVV FT trap is kept pending and sent on
// the next cycle without one. Nothing else may suppress it: in particular a
// trap that was already sent for another (younger) instruction must not,
// because the RetirementBuffer takes traps in program order, so the younger
// trap waits for the VME instruction, which never retires without its own
// trap. A VME trap is sent at most once until the next flush; a pulse on
// the flush cycle belongs to flushed work and is dropped.
//
// cause_o is the FT cause of the trap sent this cycle (0 for a frontend
// trap or none): 1 RVV FT, 2 VME retries exhausted, 3 VME RS parity. A
// deferred VME trap keeps its own cause with its tag. ft_cause_o holds the
// first nonzero cause_o for the host status word; a later trap or a flush
// does not change it, only reset clears it.
module rvv_core_ft_trap_arb (
  input  logic                      clk,
  input  logic                      rstn,
  input  logic                      flush,
  input  logic                      fe_valid_i,
  input  RVVInstruction             fe_data_i,
  input  logic                      rvv_valid_i,
  input  RVVInstruction             rvv_data_i,
  input  logic                      vme_valid_i,
  input  logic [`ROB_TAG_WIDTH-1:0] vme_tag_i,
  input  logic                      vme_rspar_i,   // with vme_valid_i: 1 = RS parity
  output logic                      trap_valid_o,
  output RVVInstruction             trap_data_o,
  output logic [1:0]                src_o,         // 0 none, 1 frontend, 2 rvv_ft, 3 vme_ft
  output logic [1:0]                cause_o,       // 0 none/frontend, 1 rvv, 2 vme retry, 3 vme rspar
  output logic [1:0]                ft_cause_o     // first nonzero cause_o since reset
);
  logic                      vme_pend;   // pulse seen, not yet sent
  logic [`ROB_TAG_WIDTH-1:0] vme_pend_tag;
  logic                      vme_pend_rspar;
  logic                      vme_rspar;
  logic                      vme_sent;   // sent since the last flush
  logic                      vme_req, vme_go;
  logic [`ROB_TAG_WIDTH-1:0] vme_tag;
  RVVInstruction             vme_data;

  assign vme_req = (vme_valid_i || vme_pend) && !vme_sent && !flush;
  assign vme_go  = vme_req && !rvv_valid_i;
  assign vme_tag   = vme_pend ? vme_pend_tag   : vme_tag_i;
  assign vme_rspar = vme_pend ? vme_pend_rspar : vme_rspar_i;

  always_ff @(posedge clk or negedge rstn) begin
    if (!rstn) begin
      vme_pend       <= 1'b0;
      vme_pend_tag   <= '0;
      vme_pend_rspar <= 1'b0;
      vme_sent       <= 1'b0;
    end else if (flush) begin
      vme_pend     <= 1'b0;
      vme_sent     <= 1'b0;
    end else begin
      vme_pend       <= vme_req && !vme_go;
      vme_pend_tag   <= vme_tag;
      vme_pend_rspar <= vme_rspar;
      vme_sent       <= vme_sent || vme_go;
    end
  end

  // VME sentinel: opcode STORE with all bits set, mtval = 0xFFFF_FFA7
  // (RVV FT uses LOAD, 0xFFFF_FF87), so the host can tell the source.
  always_comb begin
    vme_data         = '0;
    vme_data.rob_tag = vme_tag;
    vme_data.pc      = '0;
    vme_data.opcode  = STORE;
    vme_data.bits    = '1;
  end

  assign trap_valid_o = rvv_valid_i | vme_go | fe_valid_i;
  assign trap_data_o  = rvv_valid_i ? rvv_data_i :
                        vme_go      ? vme_data   : fe_data_i;
  assign src_o        = rvv_valid_i ? 2'd2 : vme_go ? 2'd3 : fe_valid_i ? 2'd1 : 2'd0;
  assign cause_o      = rvv_valid_i ? 2'd1 :
                        vme_go      ? (vme_rspar ? 2'd3 : 2'd2) : 2'd0;

  logic [1:0] ft_cause_q;
  always_ff @(posedge clk or negedge rstn) begin
    if (!rstn)                    ft_cause_q <= 2'd0;
    else if (ft_cause_q == 2'd0)  ft_cause_q <= cause_o;
  end
  assign ft_cause_o = ft_cause_q;
endmodule
`endif

`ifdef RVVCORE_FT_TRAP_MERGE
`undef RVVCORE_FT_TRAP_MERGE
`endif
