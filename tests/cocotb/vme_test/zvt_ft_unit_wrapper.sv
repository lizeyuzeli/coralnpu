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

// VME FT module-level fixture: the dedicated RS (zvt_ft_rs) feeding zvt,
// wired as in rvv_backend, so issue, release, rollback and replay run on
// the real RS. The testbench controls what full-core programs cannot:
// when trap_flush arrives (flush) and the retire handshake (vmeRtRdy).
//
// cmd_go (one cycle, while cmd_rdy) pushes one int8 vtmmu into the RS: 4
// uops, 3 in the first cycle and 1 in the second, like dispatch. uop k
// carries A row k = cmd_a + k (bytewise) in vs2 and B row k = cmd_b + k in
// vs1, tm = cmd_tm, tn = cmd_tn, tk = 4, tile = cmd_tile, rob_tag = cmd_tag.
// cmd_kind = 1 pushes a vtzero of cmd_tile instead (one uop, a misc read).
// cmd_sparse pushes the vtmmu as uops 0,1 on slots 1,2, then 2,3 on slots
// 0,2, so the RS compacts non-adjacent slots.
//
// RS fault injection (VME_FT_INJECT_ON), applied by zvt_ft_rs to what it
// stores (the parity, with VME_FT_RSPAR_ON, is generated from the uop as
// pushed): cmd_inj_uop = k+1 stores uop k of this command with bit inj_bit
// of field inj_field flipped (0: none). inj_now flips the stored entry at view
// lane inj_lane (or rptr + inj_lane with inj_head): inj_tgt 0 the payload
// field, 1 parity bit inj_bit, 2 bit inj_bit of the rob_tag copy.

`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

module zvt_ft_unit_wrapper (
  input  logic                      clk,
  input  logic                      rst_n,
  input  logic                      flush,
  input  logic                      vmeRtRdy_i,
  input  logic                      hold_i,        // keep the RS view empty

  input  logic                      cmd_go,
  output logic                      cmd_rdy,
  input  logic [`ROB_TAG_WIDTH-1:0] cmd_tag,
  input  logic [3:0]                cmd_tile,
  input  logic [4:0]                cmd_tm,
  input  logic [4:0]                cmd_tn,
  input  logic [7:0]                cmd_a,
  input  logic [7:0]                cmd_b,
  input  logic                      cmd_kind,      // 0 vtmmu, 1 vtzero
  input  logic                      cmd_sparse,
  input  logic [2:0]                cmd_inj_uop,
  input  logic [2:0]                inj_field,     // 0 vs2 1 vs1 2 tag 3 funct3 4 first 5 last 6 is_lsu
  input  logic [9:0]                inj_bit,
  input  logic                      inj_now,
  input  logic                      inj_head,
  input  logic [3:0]                inj_lane,
  input  logic [1:0]                inj_tgt,

  // observation (sampled on the rising edge)
  output logic                      rt_vld_o,      // retire handshake this cycle
  output logic [`ROB_TAG_WIDTH-1:0] rt_tag_o,
  output logic                      rt_is_pe_o,
  output logic [1:0]                ft_state_o,
  output logic                      ft_pass_o,
  output logic                      ft_rollback_o,
  output logic                      ft_trap_o,
  output logic [`ROB_TAG_WIDTH-1:0] ft_trap_tag_o,
  output logic                      ft_trap_rspar_o,
  output logic [4:0]                rs_count_o,
  output logic [4:0]                rs_off_o,
  output logic [3:0]                rtq_count_o,
  output logic [3:0]                mtinfo_count_o,
  output logic                      mt_wr_o,       // any write into zvt_mt
  output logic                      zvt_busy_o,
  output logic [3:0]                rs_rptr_o,     // combinational
  output logic [3:0]                rs_wptr_o,
  output logic [3:0]                par_err_o,     // RSPAR, combinational
  output logic                      par_blk_o,
  output logic                      par_trap_o,
  output logic [`ROB_TAG_WIDTH-1:0] par_tag_o,

  // zvt_ft's pass this cycle (combinational, before any flush gating), so
  // the bench can place a flush on the pass cycle itself
  output logic                      pass_now_o,

  // per-cycle snapshot of the retire side, taken at the rising edge that
  // ends cycle snap_cyc_o (zvt_ft's own cycle counter, as in the trace):
  // the real occupancy of rtCmdRs and of each mtInfoRs during that cycle,
  // the pushes into them, the retire handshake, and the pass/flush inputs
  output logic [31:0]               snap_cyc_o,
  output logic                      snap_flush_o,
  output logic                      snap_pass_o,       // ft_pass as zvt sees it
  output logic                      snap_pass_raw_o,   // zvt_ft pass_now, before flush gating
  output logic [3:0]                snap_blkrt_o,      // blkRtVld[3:0]
  output logic [3:0]                snap_mti_push_o,   // mtInfo[i].Vld
  output logic [3:0][3:0]           snap_mti_cnt_o,    // mtInfoRs[i].entry_count
  output logic                      snap_rtq_push_o,
  output logic [3:0]                snap_rtq_cnt_o,    // rtCmdRs.entry_count
  output logic                      snap_hs_o,         // vmeRtVld && vmeRtRdy
  output logic [`ROB_TAG_WIDTH-1:0] snap_hs_tag_o
);

  localparam int M = `NUM_DP_UOP;
  localparam int N = `ZVT_LMUL;

  // --- uop generator -------------------------------------------------
  logic [1:0]                phase;   // 0 idle, 1 first push, 2 second push
  logic [`ROB_TAG_WIDTH-1:0] g_tag;
  logic [3:0]                g_tile;
  logic [4:0]                g_tm, g_tn;
  logic [7:0]                g_a, g_b;
  logic                      g_kind, g_sparse;
  logic [2:0]                g_inj;
  logic [M-1:0]              push, push_inj;
  ZVT_RS_t [M-1:0]           pdata;
  logic [M-1:0]              rs_afull;

  function automatic ZVT_RS_t mk_uop(int k);
    ZVT_RS_t u;
    u = '0;
`ifdef TB_SUPPORT
    u.uop_pc = 32'h1000 + 32'(g_tag) * 4;
`endif
    u.rob_tag         = g_tag;
    u.rob_entry       = '0;
    u.uop_funct6      = 6'h3C;
    u.uop_funct3      = OPIVV;
    u.is_lsu          = 1'b0;
    u.mtwiden         = 2'd3;
    u.tm              = g_tm;
    u.vl              = g_tn;
    u.tk              = 3'd4;
    u.sew             = SEW8;
    u.eew_mt          = EEW8;
    u.rndMode         = fpnew_pkg::RNE;
    u.dst_index       = {g_tile, 1'b0};
    u.first_uop_valid = (k == 0);
    u.last_uop_valid  = (k == N-1);
    u.uop_index       = k[$clog2(`EMUL_MAX)-1:0];
    for (int i = 0; i < `VLENB; i++) begin
      u.vs2_data[i*8 +: 8] = g_a + 8'(k) + 8'(i);
      u.vs1_data[i*8 +: 8] = g_b + 8'(k) + 8'(2*i);
    end
    return u;
  endfunction

  function automatic ZVT_RS_t mk_zero();
    ZVT_RS_t u;
    u = '0;
`ifdef TB_SUPPORT
    u.uop_pc = 32'h2000 + 32'(g_tag) * 4;
`endif
    u.rob_tag         = g_tag;
    u.uop_funct6      = VWRXUNARY0;
    u.uop_funct3      = OPMVX;
    u.vs2             = VTZERO;
    u.is_lsu          = 1'b0;
    u.tm              = g_tm;
    u.vl              = g_tn;
    u.sew             = SEW32;
    u.eew_mt          = EEW32;
    u.dst_index       = {g_tile, 1'b0};
    u.first_uop_valid = 1'b1;
    u.last_uop_valid  = 1'b1;
    return u;
  endfunction

  ZVT_RS_t inj_mask;
  always_comb begin
    inj_mask = '0;
    if (inj_tgt == 2'd0)
      case (inj_field)
        3'd1: inj_mask.vs1_data[inj_bit % `VLEN] = 1'b1;
        3'd2: inj_mask.rob_tag[inj_bit % `ROB_TAG_WIDTH] = 1'b1;
        3'd3: inj_mask.uop_funct3[inj_bit % `FUNCT3_WIDTH] = 1'b1;
        3'd4: inj_mask.first_uop_valid = 1'b1;
        3'd5: inj_mask.last_uop_valid = 1'b1;
        3'd6: inj_mask.is_lsu = 1'b1;
        default: inj_mask.vs2_data[inj_bit % `VLEN] = 1'b1;
      endcase
  end

  assign cmd_rdy = (phase == 2'd0) && !rs_afull[M-1];
  logic go1, go2;   // this cycle's push of phase 1 / 2 happens
  assign go1 = (phase == 2'd1) && (g_kind ? !rs_afull[0] : g_sparse ? !rs_afull[1] : !rs_afull[M-1]);
  assign go2 = (phase == 2'd2) && (g_sparse ? !rs_afull[1] : !rs_afull[0]);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      phase <= 2'd0;
    end else if (flush) begin
      phase <= 2'd0;
    end else begin
      case (phase)
        2'd0: if (cmd_go && cmd_rdy) begin
          phase <= 2'd1;
          g_tag <= cmd_tag; g_tile <= cmd_tile; g_tm <= cmd_tm; g_tn <= cmd_tn;
          g_a <= cmd_a; g_b <= cmd_b;
          g_kind <= cmd_kind; g_sparse <= cmd_sparse; g_inj <= cmd_inj_uop;
        end
        2'd1: if (go1) phase <= g_kind ? 2'd0 : 2'd2;
        2'd2: if (go2) phase <= 2'd0;
        default: phase <= 2'd0;
      endcase
    end
  end
  always_comb begin
    push     = '0;
    push_inj = '0;
    pdata    = '0;
    if (go1 && g_kind) begin
      push[0] = 1'b1; pdata[0] = mk_zero(); push_inj[0] = (g_inj == 3'd1);
    end else if (go1 && g_sparse) begin
      push[1] = 1'b1; pdata[1] = mk_uop(0); push_inj[1] = (g_inj == 3'd1);
      push[2] = 1'b1; pdata[2] = mk_uop(1); push_inj[2] = (g_inj == 3'd2);
    end else if (go1) begin
      for (int k = 0; k < M; k++) begin
        push[k]  = 1'b1;
        pdata[k] = mk_uop(k);
        push_inj[k] = (int'(g_inj) == k + 1);
      end
    end else if (go2 && g_sparse) begin
      push[0] = 1'b1; pdata[0] = mk_uop(2); push_inj[0] = (g_inj == 3'd3);
      push[2] = 1'b1; pdata[2] = mk_uop(3); push_inj[2] = (g_inj == 3'd4);
    end else if (go2) begin
      push[0]  = 1'b1;
      pdata[0] = mk_uop(N-1);
      push_inj[0] = (int'(g_inj) == N);
    end
  end

  // --- RS and zvt, wired like rvv_backend -------------------------------
  logic    [N-1:0] uop_vld, uop_rdy, rs_vld, rs_go;
  ZVT_RS_t [N-1:0] uop;
  logic            rel, rollback, pe_pop;
  assign pe_pop = &uop_rdy;
  localparam int NPAR = ($bits(ZVT_RS_t) + 31) / 32;
`ifdef VME_FT_RSPAR_ON
  logic                      rs_wide, rs_par_blk, rs_par_trap;
  logic [N-1:0]              rs_par_err;
  logic [`ROB_TAG_WIDTH-1:0] rs_par_tag;
  logic [M-1:0][`ROB_TAG_WIDTH-1:0] ptag;
  for (genvar k = 0; k < M; k++) begin : g_ptag
    assign ptag[k] = pdata[k].rob_tag;
  end
  assign uop_vld = hold_i ? '0 : rs_go;
`else
  assign uop_vld = hold_i ? '0 : rs_vld;
`endif

  zvt_ft_rs #(.T(ZVT_RS_t), .M(M), .N(N), .DEPTH(`VME_FT_RS_DEPTH), .TW(`ROB_TAG_WIDTH)) u_rs (
    .clk(clk), .rst_n(rst_n),
    .push(push), .pushRdy(), .datain(pdata), .almost_full(rs_afull),
    .issue_vld(rs_vld), .issue_data(uop),
    .iss(pe_pop), .rel(rel), .misc_pop(uop_rdy[0] & !pe_pop),
    .rollback(rollback), .clear(flush)
`ifdef VME_FT_RSPAR_ON
    , .datain_tag(ptag), .wide(rs_wide), .issue_go(rs_go), .par_err(rs_par_err),
    .par_blk(rs_par_blk), .par_trap(rs_par_trap), .par_tag(rs_par_tag)
`endif
`ifdef VME_FT_INJECT_ON
    , .inj_push(push_inj), .inj_flip(inj_now), .inj_head(inj_head),
    .inj_lane($clog2(`VME_FT_RS_DEPTH)'(inj_lane)), .inj_mask(inj_mask),
    .inj_pmask((inj_tgt == 2'd1) ? (NPAR'(1) << (inj_bit % NPAR)) : NPAR'(0)),
    .inj_tmask((inj_tgt == 2'd2) ? (`ROB_TAG_WIDTH'(1) << (inj_bit % `ROB_TAG_WIDTH)) : `ROB_TAG_WIDTH'(0))
`endif
  );
  assign rs_rptr_o = 4'(u_rs.rptr);
  assign rs_wptr_o = 4'(u_rs.wptr);
`ifdef VME_FT_RSPAR_ON
  assign par_err_o  = 4'(rs_par_err);
  assign par_blk_o  = rs_par_blk;
  assign par_trap_o = rs_par_trap;
  assign par_tag_o  = rs_par_tag;
`else
  assign par_err_o  = '0;
  assign par_blk_o  = 1'b0;
  assign par_trap_o = 1'b0;
  assign par_tag_o  = '0;
`endif

  logic         res_vld;
  PU2ROB_t      res;
  logic         l2v_vld;
  UOP_VME2LSU_t v2l;
  logic         v2l_vld;
  logic         fpexp_vld;
  RVFEXP_t      fpexp;
  logic         rt_vld;
  VMERT_t       rt;
  logic         trap;
  logic [`ROB_TAG_WIDTH-1:0] trap_tag;
  logic         trap_rspar;
  logic         busy;

  zvt zvt_inst (
    .clk(clk), .rst_n(rst_n),
    .uopVld(uop_vld), .uop(uop), .uopRdy(uop_rdy),
    .res_vme2rvv_vld(res_vld), .res_vme2rvv(res), .res_vme2rvv_rdy(1'b1),
    .uop_vme2lsu_vld(v2l_vld), .uop_vme2lsu(v2l), .uop_vme2lsu_rdy(1'b1),
    .uop_lsu2vme_vld(1'b0), .uop_lsu2vme('0), .uop_lsu2vme_rdy(l2v_vld),
    .fpexpVld(fpexp_vld), .fpexp(fpexp), .fpexpRdy(1'b1),
    .vmeRtVld(rt_vld), .vmeRt(rt), .vmeRtRdy(vmeRtRdy_i),
    .ftRel(rel), .ftRollback(rollback),
    .vmeFtTrap(trap), .vmeFtTrapTag(trap_tag), .vmeFtTrapRspar(trap_rspar),
`ifdef VME_FT_RSPAR_ON
    .ftRsWide(rs_wide), .ftRsParErr(rs_par_err), .ftRsParBlk(rs_par_blk),
    .ftRsParTrap(rs_par_trap), .ftRsParTag(rs_par_tag),
`endif
`ifdef VME_FT_INJECT_ON
    .ftG0Strobe(),
`endif
    .flush(flush), .zvtBusy(busy)
  );

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rt_vld_o <= 1'b0; ft_pass_o <= 1'b0; ft_rollback_o <= 1'b0; ft_trap_o <= 1'b0;
      mt_wr_o <= 1'b0;
    end else begin
      rt_vld_o       <= rt_vld && vmeRtRdy_i;
      rt_tag_o       <= rt.rob_tag;
      rt_is_pe_o     <= zvt_inst.vmeRtCmd.isPe;
      ft_state_o     <= zvt_inst.u_zvt_ft.state;
      ft_pass_o      <= zvt_inst.u_zvt_ft.ft_pass_o;
      ft_rollback_o  <= rollback;
      ft_trap_o      <= trap;
      ft_trap_tag_o  <= trap_tag;
      ft_trap_rspar_o <= trap_rspar;
      rs_count_o     <= 5'(u_rs.entry_count);
      rs_off_o       <= 5'(u_rs.off);
      mt_wr_o        <= |zvt_inst.ft_mt_wen;
      zvt_busy_o     <= busy;
    end
  end
  // queue occupancy: the real entry counts of rtCmdRs and mtInfoRs
  assign rtq_count_o    = 4'(zvt_inst.rtCmdRs.entry_count);
  assign mtinfo_count_o = 4'(zvt_inst.store_mt_info[0].mtInfoRs.entry_count);

  assign pass_now_o = zvt_inst.u_zvt_ft.pass_now;
  logic [3:0][3:0] mti_cnt;
  assign mti_cnt[0] = 4'(zvt_inst.store_mt_info[0].mtInfoRs.entry_count);
  assign mti_cnt[1] = 4'(zvt_inst.store_mt_info[1].mtInfoRs.entry_count);
  assign mti_cnt[2] = 4'(zvt_inst.store_mt_info[2].mtInfoRs.entry_count);
  assign mti_cnt[3] = 4'(zvt_inst.store_mt_info[3].mtInfoRs.entry_count);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      snap_cyc_o <= '0; snap_flush_o <= 1'b0; snap_pass_o <= 1'b0; snap_blkrt_o <= '0;
      snap_pass_raw_o <= 1'b0;
      snap_mti_push_o <= '0; snap_mti_cnt_o <= '0; snap_rtq_push_o <= 1'b0;
      snap_rtq_cnt_o <= '0; snap_hs_o <= 1'b0; snap_hs_tag_o <= '0;
    end else begin
      snap_cyc_o      <= 32'(zvt_inst.u_zvt_ft.cyc);
      snap_flush_o    <= flush;
      snap_pass_o     <= zvt_inst.ft_pass;
      snap_pass_raw_o <= zvt_inst.u_zvt_ft.pass_now;
      snap_blkrt_o    <= zvt_inst.blkRtVld;
      for (int i = 0; i < 4; i++) snap_mti_push_o[i] <= zvt_inst.mtInfo[i].Vld;
      snap_mti_cnt_o  <= mti_cnt;
      snap_rtq_push_o <= zvt_inst.rtCmdVld && zvt_inst.rtCmdRdy;
      snap_rtq_cnt_o  <= 4'(zvt_inst.rtCmdRs.entry_count);
      snap_hs_o       <= rt_vld && vmeRtRdy_i;
      snap_hs_tag_o   <= rt.rob_tag;
    end
  end

endmodule
