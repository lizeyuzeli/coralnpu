`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif

// TODO: tail process.

module zvt_pe_array (
  clk,
  rst_n,
  peCmdVld,
  peCmd,
  peCmdRdy,
  readMtIdx,
  readSubIdx,
  readData,
`ifdef TB_SUPPORT
  readPc,
  writePc,
`endif
  writeEn,  
  writeMtIdx,
  writeSubIdx,
  writeData,
  fpexpVld,
  fpexp,
`ifdef VME_FT_ON
  ftPass,
  ftGrp,
  ftSlot,
  ftMulSt,
  ftAddSt,
  ftIssG0,
  ftIssSlot,
  ftIssExp,
  ftIssTag,
  ftIssPc,
  ftIssTile,
  ftArrBusy,
  ftStop,
  ftRollback,
  ftHeadSlot,
`endif
  fpexpRdy,
  peRtVld,
`ifdef RVVI_ON
  peRtInfo,
`endif
  flush,
  busy
);
  parameter MULBULKPIPENUM = 32'd3;
  parameter ADDERPIPENUM   = 32'd3;

// interface signals
  input  logic                              clk;
  input  logic                              rst_n;
  // Command
  input  logic    [`ZVT_LMUL-1:0]           peCmdVld;
  input  ZVT_RS_t [`ZVT_LMUL-1:0]           peCmd;
  output logic    [`ZVT_LMUL-1:0]           peCmdRdy;
  // MT accessing
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      readMtIdx;
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] readSubIdx;
  input  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      readData;  
`ifdef TB_SUPPORT
  output logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                              readPc;
  output logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                              writePc;
`endif
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        writeEn;  
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      writeMtIdx;
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] writeSubIdx;
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      writeData;  
  // floating-point status
  output logic                              fpexpVld;
  output RVFEXP_t                           fpexp;
`ifdef VME_FT_ON
  output logic [`NUM_BLK-1:0]                             ftPass;
  output logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0] ftGrp;
  output logic [`NUM_BLK-1:0][1:0]                        ftSlot;
  // per block {of, nv} of the write on its ports this cycle: the group's mul
  // stage, and each element's adder (not reduced across blocks: blocks 0..3
  // write on different cycles)
  output logic [`NUM_BLK-1:0][1:0]                        ftMulSt;
  output logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][3:0][1:0] ftAddSt;
  // one strobe per accepted g0p0, with what zvt_ft keeps per slot: the slot,
  // the groups each block will produce, and who the instruction is
  output logic                                            ftIssG0;
  output logic [1:0]                                      ftIssSlot;
  output logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0] ftIssExp;
  output logic [`ROB_TAG_WIDTH-1:0]                       ftIssTag;
  output logic [`PC_WIDTH-1:0]                            ftIssPc;
  output logic [$clog2(`NUM_MT)-1:0]                      ftIssTile;
  // anything still in the array (skew registers or block pipelines)
  output logic                                            ftArrBusy;
  // from zvt_ft: stop issuing (draining or trapped); rollback rewinds the
  // group counter and reloads the slot counter with the oldest slot
  input  logic                                            ftStop;
  input  logic                                            ftRollback;
  input  logic [1:0]                                      ftHeadSlot;
`endif
  input  logic                              fpexpRdy;
  // retiring informaiton
  output logic [`NUM_BLK-1:0]               peRtVld;
`ifdef RVVI_ON
  output PE_RTINFO_t [`NUM_BLK-1:0]         peRtInfo;
`endif
  // control&status  
  input  logic                              flush;
  output logic                              busy;

// -------------- code start --------------------
  // source operands
  logic [`TE-1:0]                    tailTm, tailTmTmp;
  logic [`TE-1:0]                    tailTn, tailTnTmp;
  logic [`TE/2-1:0][`WORD_WIDTH-1:0] vaGroupLo, vaGroupHi;
  logic [`TE/2-1:0][3:0]             vaMaskLo, vaMaskHi;  
  logic [`TE/2-1:0][`WORD_WIDTH-1:0] vbGroupLo, vbGroupHi;
  logic [`TE/2-1:0][3:0]             vbMaskLo, vbMaskHi; 

  barrel_shifter #(.DATA_WIDTH(`TE)) 
    tm_tail (.din((`TE)'('1)), .shift_amount(peCmd[0].tm[$clog2(`TE)-1:0]), .shift_mode(2'b00), .dout(tailTmTmp));
  barrel_shifter #(.DATA_WIDTH(`TE)) 
    tn_tail (.din((`TE)'('1)), .shift_amount(peCmd[0].vl[$clog2(`TE)-1:0]), .shift_mode(2'b00), .dout(tailTnTmp));

  assign tailTm = {`TE{!peCmd[0].tm[$clog2(`TE)]}} & tailTmTmp;
  assign tailTn = {`TE{!peCmd[0].vl[$clog2(`TE)]}} & tailTnTmp;

  always_comb begin
    for(int i=0; i<`TE/2; i++) begin
      vaMaskLo[i] = {4{!tailTm[i]}};
      vbMaskLo[i] = {4{!tailTn[i]}};
      vaMaskHi[i] = {4{!tailTm[i+`TE/2]}};
      vbMaskHi[i] = {4{!tailTn[i+`TE/2]}};

      case(peCmd[0].sew)
        SEW16: begin
          if(peCmd[0].tk==3'd1) begin
            vaMaskLo[i] = {2'b0, {2{!tailTm[i]}}};
            vbMaskLo[i] = {2'b0, {2{!tailTn[i]}}};
            vaMaskHi[i] = {2'b0, {2{!tailTm[i+`TE/2]}}};
            vbMaskHi[i] = {2'b0, {2{!tailTn[i+`TE/2]}}};
          end
        end
        SEW8: begin
          if(peCmd[0].tk==3'd1) begin
            vaMaskLo[i] = {3'b0, {!tailTm[i]}};
            vbMaskLo[i] = {3'b0, {!tailTn[i]}};
            vaMaskHi[i] = {3'b0, {!tailTm[i+`TE/2]}};
            vbMaskHi[i] = {3'b0, {!tailTn[i+`TE/2]}};
          end
          else if(peCmd[0].tk==3'd2) begin
            vaMaskLo[i] = {2'b0, {2{!tailTm[i]}}};
            vbMaskLo[i] = {2'b0, {2{!tailTn[i]}}};
            vaMaskHi[i] = {2'b0, {2{!tailTm[i+`TE/2]}}};
            vbMaskHi[i] = {2'b0, {2{!tailTn[i+`TE/2]}}};
          end
          else if(peCmd[0].tk==3'd3) begin
            vaMaskLo[i] = {1'b0, {3{!tailTm[i]}}};
            vbMaskLo[i] = {1'b0, {3{!tailTn[i]}}};
            vaMaskHi[i] = {1'b0, {3{!tailTm[i+`TE/2]}}};
            vbMaskHi[i] = {1'b0, {3{!tailTn[i+`TE/2]}}};
          end
        end
      endcase
    end
  end

  always_comb begin
    case(peCmd[0].sew)
      SEW8: begin
        for(int i=0; i<`TE/2; i++) begin
          vaGroupLo[i] = {peCmd[3].vs2_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[2].vs2_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[1].vs2_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[0].vs2_data[i*`BYTE_WIDTH+:`BYTE_WIDTH]};
          vbGroupLo[i] = {peCmd[3].vs1_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[2].vs1_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[1].vs1_data[i*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[0].vs1_data[i*`BYTE_WIDTH+:`BYTE_WIDTH]};

          vaGroupHi[i] = {peCmd[3].vs2_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[2].vs2_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[1].vs2_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[0].vs2_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH]};
          vbGroupHi[i] = {peCmd[3].vs1_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[2].vs1_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[1].vs1_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH],
                          peCmd[0].vs1_data[(i+`TE/2)*`BYTE_WIDTH+:`BYTE_WIDTH]};
        end
      end
      SEW16: begin
        for(int i=0; i<`TE/2; i++) begin
          vaGroupLo[i] = {peCmd[2].vs2_data[i*`HWORD_WIDTH+:`HWORD_WIDTH],
                          peCmd[0].vs2_data[i*`HWORD_WIDTH+:`HWORD_WIDTH]};
          vbGroupLo[i] = {peCmd[2].vs1_data[i*`HWORD_WIDTH+:`HWORD_WIDTH],
                          peCmd[0].vs1_data[i*`HWORD_WIDTH+:`HWORD_WIDTH]};

          vaGroupHi[i] = {peCmd[3].vs2_data[i*`HWORD_WIDTH+:`HWORD_WIDTH],
                          peCmd[1].vs2_data[i*`HWORD_WIDTH+:`HWORD_WIDTH]};
          vbGroupHi[i] = {peCmd[3].vs1_data[i*`HWORD_WIDTH+:`HWORD_WIDTH],
                          peCmd[1].vs1_data[i*`HWORD_WIDTH+:`HWORD_WIDTH]};            
        end         
      end
      // SEW32
      default: begin    
        vaGroupHi = {peCmd[3].vs2_data,
                     peCmd[2].vs2_data};
        vaGroupLo = {peCmd[1].vs2_data,
                     peCmd[0].vs2_data};

        vbGroupHi = {peCmd[3].vs1_data,
                     peCmd[2].vs1_data};
        vbGroupLo = {peCmd[1].vs1_data,
                     peCmd[0].vs1_data};
      end
    endcase
  end
  
  // control logic
  logic        [`NUM_BLK-1:0][ADDERPIPENUM:1] mulbulkTagOutVld;
  MULBULKTAG_t [`NUM_BLK-1:0][ADDERPIPENUM:1] mulbulkTagOut;
  logic                                       hitRaw; 
  logic                                       canStart;
  logic [$clog2(`TE):0]                       tmsub1, tnsub1;
  logic [$clog2(`PROCESS_DELAY)-1:0]          cnt, cntMax00, cntMax10;
  logic                                       cntEn, cntCr;
`ifdef VME_FT_ON
  logic                                       pass;   // 0 = first copy, 1 = second
`endif
  logic                                       vaHiActive, vbHiActive;
  logic                                       pipeLaEn, pipeHa0En, pipeHa1En, pipeLbEn, pipeHb0En, pipeHb1En;
  logic                                       pipeLaVld, pipeHa0Vld, pipeHa1Vld, pipeLbVld, pipeHb0Vld, pipeHb1Vld;
  // information
  PEVAINFO_t                                  vaInfoLo, vaInfoHi, vaInfoLoD1, vaInfoHiD1, vaInfoHiD2;
  PEVBINFO_t                                  vbInfoLo, vbInfoHi, vbInfoLoD1, vbInfoHiD1, vbInfoHiD2;
  logic     [`NUM_BLK-1:0]                    blkCmdVld;
  BLKCMD_t  [`NUM_BLK-1:0]                    blkCmd;
  logic     [`NUM_BLK-1:0]                    blkCmdRdy;

  // check RAW
`ifdef VME_FT_ON
  // The checked write lands two cycles later than the original one, so a
  // matmul on the same accumulator (the 4 MTs dst_index[4:3] selects) may
  // issue its g0p0 only VME_FT_RAW_GAP cycles after the previous one. The
  // last RAW_GAP-1 g0p0 issues are kept; the original look into the mulbulk
  // stages would let a second copy or an n<=2 neighbour through too early.
  localparam int RAWH = `VME_FT_RAW_GAP - 1;
  logic [RAWH-1:0]       rawHistVld;
  logic [RAWH-1:0][1:0]  rawHistTile;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rawHistVld  <= '0;
      rawHistTile <= '0;
    end else if (flush) begin
      rawHistVld  <= '0;
    end else begin
      rawHistVld  <= {rawHistVld[RAWH-2:0],  ftIssG0};
      rawHistTile <= {rawHistTile[RAWH-2:0], peCmd[0].dst_index[4:3]};
    end
  end
  always_comb begin
    hitRaw = 'b0;
    for (int i=0; i<RAWH; i++)
      hitRaw = hitRaw || (cnt == 'b0) && !pass && rawHistVld[i] &&
                         (rawHistTile[i] == peCmd[0].dst_index[4:3]);
  end
`else
  always_comb begin
    hitRaw = 'b0;
    for (int i=1;i<=ADDERPIPENUM;i++) begin
      hitRaw = hitRaw ||(cnt == 'b0) && 
                         mulbulkTagOutVld[0][i] &&
                        (mulbulkTagOut[0][i].readMtIdx == peCmd[0].dst_index[4:1]) &&
                        (mulbulkTagOut[0][i].readMtId == 'b0);
    end
  end
`endif

  // ready to start up. 
`ifdef VME_FT_ON
  assign canStart = &peCmdVld[3:0] && peCmd[0].first_uop_valid && peCmd[3].last_uop_valid & !hitRaw
                    && !ftStop && !flush;
  // The RS frees nothing on issue under FT; this only advances its view, and
  // only when block 0 really took the last second copy.
  assign peCmdRdy = {4{cntEn && cntCr}};
`else
  assign canStart = &peCmdVld[3:0] && peCmd[0].first_uop_valid && peCmd[3].last_uop_valid & !hitRaw;
  assign peCmdRdy = {4{canStart && cntCr}};
`endif

  // counter
`ifdef VME_FT_ON
  // cnt moves to the next group only after its second copy has issued.
  cdffr #(.T(logic [$clog2(`PROCESS_DELAY)-1:0]))
  counter (.q(cnt), .clk(clk), .rst_n(rst_n), .e(cntEn && pass), .c(cntEn && cntCr || ftRollback || flush), .d(cnt+($clog2(`PROCESS_DELAY))'('d1)));
`else
  cdffr #(.T(logic [$clog2(`PROCESS_DELAY)-1:0]))
  counter (.q(cnt), .clk(clk), .rst_n(rst_n), .e(cntEn), .c(cntCr), .d(cnt+($clog2(`PROCESS_DELAY))'('d1)));
`endif
  
  assign tmsub1   = peCmd[0].tm - 'd1;
  assign tnsub1   = peCmd[0].vl - 'd1;
  assign cntMax00 = tmsub1[$clog2(`TE)-1] ? ($clog2(`PROCESS_DELAY))'(`PROCESS_DELAY-1) : tmsub1[$clog2(`TE/2)-1:$clog2(`TE/2*`COMPRATIO)];
`ifdef VME_FT_ON
  // Interleaved duplication: each group is issued twice, back to back
  // (g0p0 g0p1 g1p0 ...). cnt advances on the second copy, pass flips
  // every cycle. 04-vme-ft-design.md §4.1 part 1.
  logic passNext;
  assign passNext = cntEn ? ~pass : pass;
  cdffr #(.T(logic)) regPass (.q(pass), .clk(clk), .rst_n(rst_n), .e(cntEn), .c(flush || ftRollback), .d(passNext));
  assign cntCr    = pass && (cnt == cntMax00);
  assign cntEn    = canStart && blkCmdRdy[0];
`else
  assign cntCr    = cnt == cntMax00;
  assign cntEn    = canStart && blkCmdRdy[0];
`endif

`ifdef VME_FT_ON
  // Slot counter (driven below with vaInfo); declared here because the issue
  // record reads it first.
  logic [1:0] ftSlotCnt, ftSlotNext;
  // Issue record for zvt_ft, taken when block 0 accepts g0p0.
  assign ftIssG0   = cntEn && (cnt == 'b0) && !pass;
  assign ftIssSlot = ftSlotCnt;
  assign ftIssTag  = peCmd[0].rob_tag;
  assign ftIssTile = peCmd[0].dst_index[4:1];
`ifdef TB_SUPPORT
  assign ftIssPc   = peCmd[0].uop_pc;
`else
  assign ftIssPc   = '0;
`endif
`endif

  // block 1
  assign vbHiActive = tnsub1[$clog2(`TE)-1];
  assign pipeLaEn   = canStart & vbHiActive;
  assign pipeHb0En  = canStart & vbHiActive;
  // block 2
  assign vaHiActive = tmsub1[$clog2(`TE)-1];
  assign cntMax10   = tmsub1[$clog2(`TE/2)-1:$clog2(`TE/2*`COMPRATIO)];
  assign pipeHa0En  = canStart & vaHiActive & (cnt<=cntMax10);
  assign pipeLbEn   = canStart & vaHiActive;
  // block 3
  assign pipeHa1En  = pipeHa0Vld & pipeHb0Vld;
  assign pipeHb1En  = pipeHa0Vld & pipeHb0Vld;

`ifdef TB_SUPPORT
  assign vaInfoLo.uop_pc     = peCmd[0].uop_pc;
  assign vaInfoHi.uop_pc     = peCmd[0].uop_pc;
`endif 
  assign vaInfoLo.rndMode    = peCmd[0].rndMode;
  assign vaInfoHi.rndMode    = peCmd[0].rndMode;
  assign vaInfoLo.readMtIdx  = peCmd[0].dst_index[4:1];
  assign vaInfoHi.readMtIdx  = peCmd[0].dst_index[4:1];
  assign vaInfoLo.readMtId   = cnt;
  assign vaInfoHi.readMtId   = cnt;
  assign vaInfoLo.lastUopVld = cntCr;
  assign vaInfoHi.lastUopVld = cntCr;
`ifdef VME_FT_ON
  // Slot of the instruction being issued. One slot is enough for stage 1:
  // the next instruction cannot start until this one has popped (M3 moves
  // the pop to the check). The field is carried so the compare point can
  // tell instructions apart once that changes.
  // The slot counter follows the RS order: +1 per issued instruction, and on
  // rollback it restarts at the oldest unchecked one, which is reissued first.
  assign ftSlotNext = ftRollback      ? ftHeadSlot :
                      (cntEn && cntCr) ? ftSlotCnt + 2'd1 : ftSlotCnt;
  cdffr #(.T(logic[1:0])) regFtSlot (.q(ftSlotCnt), .clk(clk), .rst_n(rst_n), .e(1'b1), .c(flush), .d(ftSlotNext));
  assign vaInfoLo.ftPass = pass;
  assign vaInfoHi.ftPass = pass;
  assign vaInfoLo.ftSlot = ftSlotCnt;
  assign vaInfoHi.ftSlot = ftSlotCnt;
`endif

  always_comb begin
    vaInfoLo.op      = INTMUL;
    vaInfoHi.op      = INTMUL;
    vaInfoLo.opMod   = 'b0;
    vaInfoHi.opMod   = 'b0;
    vaInfoLo.fsrcFmt = fpnew_pkg::FP32;
    vaInfoHi.fsrcFmt = fpnew_pkg::FP32;
    vaInfoLo.isrcFmt = fpnew_pkg::INT32;
    vaInfoHi.isrcFmt = fpnew_pkg::INT32;
    vaInfoLo.fdstFmt = fpnew_pkg::FP32;
    vaInfoHi.fdstFmt = fpnew_pkg::FP32;
    vaInfoLo.idstFmt = fpnew_pkg::INT32;
    vaInfoHi.idstFmt = fpnew_pkg::INT32;

    case(peCmd[0].uop_funct3)
      OPIVV: begin
        vaInfoLo.op      = peCmd[0].dst_index[0] ? INTMUL : UINTMUL;
        vaInfoHi.op      = peCmd[0].dst_index[0] ? INTMUL : UINTMUL;
        vaInfoLo.opMod   = peCmd[0].altfmt;
        vaInfoHi.opMod   = peCmd[0].altfmt;
      `ifdef ZVTI16I32MM_ON
        vaInfoLo.isrcFmt = peCmd[0].sew==SEW16 ? fpnew_pkg::INT16 : fpnew_pkg::INT8;
        vaInfoHi.isrcFmt = peCmd[0].sew==SEW16 ? fpnew_pkg::INT16 : fpnew_pkg::INT8;
      `else
        vaInfoLo.isrcFmt = fpnew_pkg::INT8;
        vaInfoHi.isrcFmt = fpnew_pkg::INT8;
      `endif
        vaInfoLo.idstFmt = fpnew_pkg::INT32;
        vaInfoHi.idstFmt = fpnew_pkg::INT32;        
      end
      OPFVV: begin
        vaInfoLo.op      = FPMUL;
        vaInfoHi.op      = FPMUL;
      `ifdef ZVTBF16FMM_ON
        vaInfoLo.fsrcFmt = peCmd[0].sew==SEW16 ? fpnew_pkg::FP16ALT : fpnew_pkg::FP32;
        vaInfoHi.fsrcFmt = peCmd[0].sew==SEW16 ? fpnew_pkg::FP16ALT : fpnew_pkg::FP32;
      `else
        vaInfoLo.fsrcFmt = fpnew_pkg::FP32;
        vaInfoHi.fsrcFmt = fpnew_pkg::FP32;
      `endif
        vaInfoLo.fdstFmt = fpnew_pkg::FP32;
        vaInfoHi.fdstFmt = fpnew_pkg::FP32;
      end
    endcase
  end
  
  // M-direction stripmining: vaInfo.va only carries ROWS_PER_CNT = TE/2*COMPRATIO
  // rows per cycle. The pe_array advances cnt to walk through tm rows in
  // ROWS_PER_CNT-sized chunks; this mux picks the correct chunk of vaGroup{Lo,Hi}
  // for the current cnt. Without this slice, every cnt cycle re-multiplied
  // rows 0..ROWS_PER_CNT-1.
  localparam ROWS_PER_CNT = `TE/2*`COMPRATIO;
  always_comb begin
    for (int k = 0; k < ROWS_PER_CNT; k++) begin
      vaInfoLo.va[k]     = vaGroupLo[k + ROWS_PER_CNT * cnt];
      vaInfoLo.vaMask[k] = vaMaskLo[ k + ROWS_PER_CNT * cnt];
      vaInfoHi.va[k]     = vaGroupHi[k + ROWS_PER_CNT * cnt];
      vaInfoHi.vaMask[k] = vaMaskHi[ k + ROWS_PER_CNT * cnt];
    end
  end
  assign vbInfoLo.vb     = vbGroupLo;
  assign vbInfoLo.vbMask = vbMaskLo;
  assign vbInfoHi.vb     = vbGroupHi;
  assign vbInfoHi.vbMask = vbMaskHi;
  
  // systolic pipeline register
`ifdef VME_FT_ON
  // flush also empties the skew stage, so nothing half-issued reaches
  // blocks 1..3 after the flush (04 §4.1 part 5).
  dff regLaVld  (.q(pipeLaVld ), .clk(clk), .rst_n(rst_n), .d(pipeLaEn  && !flush));
  dff regHa0Vld (.q(pipeHa0Vld), .clk(clk), .rst_n(rst_n), .d(pipeHa0En && !flush));
  dff regHa1Vld (.q(pipeHa1Vld), .clk(clk), .rst_n(rst_n), .d(pipeHa1En && !flush));
  dff regLbVld  (.q(pipeLbVld ), .clk(clk), .rst_n(rst_n), .d(pipeLbEn  && !flush));
  dff regHb0Vld (.q(pipeHb0Vld), .clk(clk), .rst_n(rst_n), .d(pipeHb0En && !flush));
  dff regHb1Vld (.q(pipeHb1Vld), .clk(clk), .rst_n(rst_n), .d(pipeHb1En && !flush));
`else
  dff regLaVld  (.q(pipeLaVld ), .clk(clk), .rst_n(rst_n), .d(pipeLaEn));
  dff regHa0Vld (.q(pipeHa0Vld), .clk(clk), .rst_n(rst_n), .d(pipeHa0En));
  dff regHa1Vld (.q(pipeHa1Vld), .clk(clk), .rst_n(rst_n), .d(pipeHa1En));
  dff regLbVld  (.q(pipeLbVld ), .clk(clk), .rst_n(rst_n), .d(pipeLbEn));
  dff regHb0Vld (.q(pipeHb0Vld), .clk(clk), .rst_n(rst_n), .d(pipeHb0En));
  dff regHb1Vld (.q(pipeHb1Vld), .clk(clk), .rst_n(rst_n), .d(pipeHb1En));
`endif

  edff #(.T(PEVAINFO_t)) regLaData  (.q(vaInfoLoD1), .clk(clk), .rst_n(rst_n), .e(pipeLaEn ), .d(vaInfoLo));
  edff #(.T(PEVAINFO_t)) regHa0Data (.q(vaInfoHiD1), .clk(clk), .rst_n(rst_n), .e(pipeHa0En), .d(vaInfoHi));
  edff #(.T(PEVAINFO_t)) regHa1Data (.q(vaInfoHiD2), .clk(clk), .rst_n(rst_n), .e(pipeHa1En), .d(vaInfoHiD1));
`ifdef VME_FT_ON
  // Capture B on every issue. The original cnt==0/1 gating would feed block
  // 3's first copy the previous instruction's B, and it also removes the
  // common mode of both copies sharing one captured B.
  edff #(.T(PEVBINFO_t)) regLbData  (.q(vbInfoLoD1), .clk(clk), .rst_n(rst_n), .e(pipeLbEn ), .d(vbInfoLo));
  edff #(.T(PEVBINFO_t)) regHb0Data (.q(vbInfoHiD1), .clk(clk), .rst_n(rst_n), .e(pipeHb0En), .d(vbInfoHi));
  edff #(.T(PEVBINFO_t)) regHb1Data (.q(vbInfoHiD2), .clk(clk), .rst_n(rst_n), .e(pipeHb1En), .d(vbInfoHiD1));
`else
  edff #(.T(PEVBINFO_t)) regLbData  (.q(vbInfoLoD1), .clk(clk), .rst_n(rst_n), .e(pipeLbEn  && (cnt=='d0)), .d(vbInfoLo));
  edff #(.T(PEVBINFO_t)) regHb0Data (.q(vbInfoHiD1), .clk(clk), .rst_n(rst_n), .e(pipeHb0En && (cnt=='d0)), .d(vbInfoHi));
  edff #(.T(PEVBINFO_t)) regHb1Data (.q(vbInfoHiD2), .clk(clk), .rst_n(rst_n), .e(pipeHb1En && (cnt=='d1)), .d(vbInfoHiD1));
`endif

  // Block Command
  assign blkCmdVld[0] = canStart   && blkCmdRdy[0];
  assign blkCmdVld[1] = pipeLaVld  && pipeHb0Vld && blkCmdRdy[1];
  assign blkCmdVld[2] = pipeHa0Vld && pipeLbVld  && blkCmdRdy[2];
  assign blkCmdVld[3] = pipeHa1Vld && pipeHb1Vld && blkCmdRdy[3];

  assign blkCmd[0].vaInfo = vaInfoLo;
  assign blkCmd[0].vbInfo = vbInfoLo;
  assign blkCmd[1].vaInfo = vaInfoLoD1;
  assign blkCmd[2].vaInfo = vaInfoHiD1;
  assign blkCmd[3].vaInfo = vaInfoHiD2;
`ifdef VME_FT_INJECT_ON
  // Fault injection at the B skew registers (04 §4.3 site bskew): flip one
  // bit of what block 1 (regHb0Data), 2 (regLbData) or 3 (regHb1Data) reads
  // from its skew register on one accepted command. The register is captured
  // on every issue, so only one of the two copies sees the flip.
  //   +VME_FT_INJ_SITE=bskew +VME_FT_INJ_BLK=1..3 +VME_FT_INJ_N=<n>
  //   +VME_FT_INJ_BIT=<i>  bit of the B vector (vb), default 0
  //   +VME_FT_INJ_PERSIST=1  every command from the n-th on
  int unsigned bsk_n, bsk_blk, bsk_bit, bsk_persist, bsk_cnt;
  logic        bsk_on;
  initial begin
    string site;
    if (!$value$plusargs("VME_FT_INJ_SITE=%s", site)) site = "";
    bsk_on = (site == "bskew");
    if (!$value$plusargs("VME_FT_INJ_N=%d", bsk_n))             bsk_n       = 0;
    if (!$value$plusargs("VME_FT_INJ_BLK=%d", bsk_blk))         bsk_blk     = 1;
    if (!$value$plusargs("VME_FT_INJ_BIT=%d", bsk_bit))         bsk_bit     = 0;
    if (!$value$plusargs("VME_FT_INJ_PERSIST=%d", bsk_persist)) bsk_persist = 0;
    if (bsk_on && (bsk_blk < 1 || bsk_blk > 3))
      $error("zvt_pe_array: +VME_FT_INJ_BLK=%0d, bskew needs block 1..3", bsk_blk);
  end
  logic      bsk_elig, bsk_fire;
  PEVBINFO_t vbB1, vbB2, vbB3;
  always_comb begin
    bsk_elig = bsk_on && (bsk_n != 0) && !flush &&
               ((bsk_blk == 1) ? blkCmdVld[1] : (bsk_blk == 2) ? blkCmdVld[2] : blkCmdVld[3]);
    bsk_fire = bsk_elig && ((bsk_persist != 0) ? (bsk_cnt + 1 >= bsk_n) : (bsk_cnt + 1 == bsk_n));
    vbB1 = vbInfoHiD1;
    vbB2 = vbInfoLoD1;
    vbB3 = vbInfoHiD2;
    if (bsk_fire) begin
      if (bsk_blk == 1) vbB1.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH] = !vbB1.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH];
      if (bsk_blk == 2) vbB2.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH] = !vbB2.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH];
      if (bsk_blk == 3) vbB3.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH] = !vbB3.vb[bsk_bit/`WORD_WIDTH][bsk_bit%`WORD_WIDTH];
    end
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)        bsk_cnt <= 0;
    else if (bsk_elig) bsk_cnt <= bsk_cnt + 1;
  end
  int bsk_fd;
  initial begin
    string path;
    bsk_fd = 0;
    if ($value$plusargs("VME_FT_TRACE=%s", path)) bsk_fd = $fopen(path, "a");
  end
  always_ff @(posedge clk)
    if (rst_n && bsk_fire) begin
      string line;
      line = $sformatf("[VME_FT] %0t inject site=bskew blk=%0d bit=%0d grp=%0d slot=%0d pass=%0d", $time, bsk_blk, bsk_bit,
               (bsk_blk == 3) ? vaInfoHiD2.readMtId : (bsk_blk == 2) ? vaInfoHiD1.readMtId : vaInfoLoD1.readMtId,
               (bsk_blk == 3) ? vaInfoHiD2.ftSlot   : (bsk_blk == 2) ? vaInfoHiD1.ftSlot   : vaInfoLoD1.ftSlot,
               (bsk_blk == 3) ? vaInfoHiD2.ftPass   : (bsk_blk == 2) ? vaInfoHiD1.ftPass   : vaInfoLoD1.ftPass);
      $display("%s", line);
      if (bsk_fd != 0) begin $fdisplay(bsk_fd, "%s", line); $fflush(bsk_fd); end
    end
  assign blkCmd[1].vbInfo = vbB1;
  assign blkCmd[2].vbInfo = vbB2;
  assign blkCmd[3].vbInfo = vbB3;
`else
  assign blkCmd[1].vbInfo = vbInfoHiD1;
  assign blkCmd[2].vbInfo = vbInfoLoD1;
  assign blkCmd[3].vbInfo = vbInfoHiD2;
`endif
`ifdef VME_FT_ON
  // Expected groups per block, so zvt_ft can tell when the oldest instruction
  // is fully checked. block 0 always works; block 1 only when tn > TE/2;
  // blocks 2 and 3 only when tm > TE/2, and then for cntMax10+1 groups.
  localparam logic [$clog2(`PROCESS_DELAY+1)-1:0] FT_GRP_W = $clog2(`PROCESS_DELAY+1);

  // Taken by zvt_ft per slot on ftIssG0, from the instruction being issued.
  assign ftIssExp[0] = FT_GRP_W'(cntMax00) + FT_GRP_W'(1);
  assign ftIssExp[1] = vbHiActive ? FT_GRP_W'(cntMax00) + FT_GRP_W'(1) : '0;
  assign ftIssExp[2] = vaHiActive ? FT_GRP_W'(cntMax10) + FT_GRP_W'(1) : '0;
  assign ftIssExp[3] = (vaHiActive && vbHiActive) ? FT_GRP_W'(cntMax10) + FT_GRP_W'(1) : '0;
`endif

// pe block
  logic    [`NUM_BLK-1:0] fpexpBlkVld;
  RVFEXP_t [`NUM_BLK-1:0] fpexpBlk;
  logic    [`NUM_BLK-1:0] blkBusy;
`ifdef VME_FT_ON
  assign ftArrBusy = (|blkBusy) || pipeLaVld || pipeHa0Vld || pipeHa1Vld ||
                     pipeLbVld || pipeHb0Vld || pipeHb1Vld;
`endif

  for(genvar i=0; i<`NUM_BLK; i++) begin: peBlkID
    zvt_pe_block #(
      .MULBULKPIPENUM   (MULBULKPIPENUM),
      .ADDERPIPENUM     (ADDERPIPENUM),
      .BLKID            (2'(i))
    ) peBlock (
      .clk              (clk),
      .rst_n            (rst_n),
      .blkCmdVld        (blkCmdVld[i]),
      .blkCmd           (blkCmd[i]),
      .blkCmdRdy        (blkCmdRdy[i]),
      .mulbulkTagOutVld (mulbulkTagOutVld[i]),
      .mulbulkTagOut    (mulbulkTagOut[i]),
      .readMtIdx        (readMtIdx[i]),
      .readSubIdx       (readSubIdx[i]),
      .readData         (readData[i]),  
    `ifdef TB_SUPPORT
      .readPc           (readPc[i]),
      .writePc          (writePc[i]),
    `endif
      .writeEn          (writeEn[i]),  
      .writeMtIdx       (writeMtIdx[i]),
      .writeSubIdx      (writeSubIdx[i]),
      .writeData        (writeData[i]),  
      .fpexpVld         (fpexpBlkVld[i]),
      .fpexp            (fpexpBlk[i]),
    `ifdef VME_FT_ON
      .ftPass           (ftPass[i]),
      .ftGrp            (ftGrp[i]),
      .ftSlot           (ftSlot[i]),
      .ftMulSt          (ftMulSt[i]),
      .ftAddSt          (ftAddSt[i]),
    `endif
      .fpexpRdy         (fpexpRdy),
      .blkRtVld         (peRtVld[i]),
    `ifdef RVVI_ON
      .blkRtInfo        (peRtInfo[i]),
    `endif
      .flush            (flush),
      .busy             (blkBusy[i])
    );
  end

// floating-point exceptions.
  always_comb begin
    fpexpVld = |fpexpBlkVld;
    fpexp    = 'b0;

    for(int i=0; i<`NUM_BLK; i++) begin
      fpexp.of = fpexp.of | (fpexpBlkVld[i] && fpexpBlk[i].of);
      fpexp.nv = fpexp.nv | (fpexpBlkVld[i] && fpexpBlk[i].nv);
    end
  end

// busy
  assign busy = |blkBusy;

endmodule
