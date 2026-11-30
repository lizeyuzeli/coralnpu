`ifndef HDL_VERILOG_RVV_DESIGN_RVV_SVH
`include "rvv_backend.svh"
`endif
`ifdef ASSERT_ON
`include "rvv_backend_sva.svh"
`endif 

module zvt (
  clk,
  rst_n,
  uopVld,
  uop,
  uopRdy,
  res_vme2rvv_vld,
  res_vme2rvv,
  res_vme2rvv_rdy,
  uop_vme2lsu_vld,
  uop_vme2lsu,
  uop_vme2lsu_rdy,
  uop_lsu2vme_vld,
  uop_lsu2vme,
  uop_lsu2vme_rdy,
  fpexpVld,
  fpexp,
  fpexpRdy,
  vmeRtVld,
  vmeRt,
  vmeRtRdy,
`ifdef VME_FT_ON
  ftRel,
  ftRollback,
  vmeFtTrap,
  vmeFtTrapTag,
  vmeFtTrapRspar,
`ifdef VME_FT_RSPAR_ON
  ftRsWide,
  ftRsParErr,
  ftRsParBlk,
  ftRsParTrap,
  ftRsParTag,
`endif
`ifdef VME_FT_INJECT_ON
  ftG0Strobe,
`endif
`endif
  flush,
  zvtBusy
);

// interface signals
  input  logic                    clk;
  input  logic                    rst_n;
  // uops
  input  logic    [`ZVT_LMUL-1:0] uopVld;
  input  ZVT_RS_t [`ZVT_LMUL-1:0] uop;
  output logic    [`ZVT_LMUL-1:0] uopRdy;
  // VME2RVV
  output logic                    res_vme2rvv_vld;
  output PU2ROB_t                 res_vme2rvv;
  input  logic                    res_vme2rvv_rdy;
  // VME2LSU
  output logic                    uop_vme2lsu_vld;
  output UOP_VME2LSU_t            uop_vme2lsu;
  input  logic                    uop_vme2lsu_rdy;
  // LSU2VME
  input  logic                    uop_lsu2vme_vld;
  input  UOP_LSU2VME_t            uop_lsu2vme;
  output logic                    uop_lsu2vme_rdy;
  // VME retire information
  output logic                    vmeRtVld;
  output VMERT_t                  vmeRt;
  input  logic                    vmeRtRdy;
  // floating-point status
  output logic                    fpexpVld;
  output RVFEXP_t                 fpexp;
  input  logic                    fpexpRdy;
`ifdef VME_FT_ON
  // to the dedicated RS (05 / 04 §4.1 part 3): the oldest PE instruction
  // passed its check (free its entries), or rewind the issue view
  output logic                      ftRel;
  output logic                      ftRollback;
  // retries exhausted: one-cycle pulse with the failing instruction's rob_tag
  output logic                      vmeFtTrap;
  output logic [`ROB_TAG_WIDTH-1:0] vmeFtTrapTag;
  // with vmeFtTrap: 1 = RS payload parity, 0 = retries exhausted
  output logic                      vmeFtTrapRspar;
`ifdef VME_FT_RSPAR_ON
  // RS payload parity (zvt_ft_rs, 04 §4.2 part 2). uopVld already has the
  // block applied (the RS's issue_go); the rest is for the trap and logs.
  //   ftRsWide    lane 0's instruction reads all lanes: the PE decode below,
  //               the same as zvt_ctrl's isPe, on the data alone (not on
  //               uopVld, which the RS derives from this)
  //   ftRsParTrap the failing entry is the oldest: trap with ftRsParTag
  output logic                      ftRsWide;
  input  logic [`ZVT_LMUL-1:0]      ftRsParErr;
  input  logic                      ftRsParBlk;
  input  logic                      ftRsParTrap;
  input  logic [`ROB_TAG_WIDTH-1:0] ftRsParTag;
`endif
`ifdef VME_FT_INJECT_ON
  output logic                      ftG0Strobe;   // g0p0 accepted (RS injection)
`endif
`endif
  // control&status  
  input  logic                    flush;
  output logic                    zvtBusy;

// -------------- code start --------------------
  // VME2LSU
  logic                 vmelsuVld;
  UOP_VME2LSU_t         vmelsu;
  logic                 vmelsuRdy;
  logic                 vmelsuAfull;
  logic                 vmelsuAempty;
  // LSU2VME
  logic                 vmelsuresVld;
  UOP_LSU2VME_t         vmelsures;
  logic                 vmelsuresRdy;
  logic                 vmelsuresAfull;
  logic                 vmelsuresAempty;
  // PE array
  logic [`ZVT_LMUL-1:0] peCmdVld;
  logic [`ZVT_LMUL-1:0] peCmdRdy;
  logic                 peBusy;  
`ifdef TB_SUPPORT
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                               peReadPc;
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0]                               peWritePc;
`endif
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       peReadMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  peReadSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]         peWriteEn;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       peWriteMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  peWriteSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       peWriteData;  
  // MT
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       readMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  readSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       readData;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]         writeEn;  
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]       writeMtIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0]  writeSubIdx;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]       writeData;  
  // Retire Info
  logic                 rtCmdVld;
  VME_RTCMD_t           rtCmd;
  logic                 rtCmdRdy;
  logic                 miscRtVld;
  logic [`NUM_BLK-1:0]  peRtVld;
  logic                 miscRtVldD1;
  logic [`NUM_BLK-1:0]  blkRtVld;
`ifdef RVVI_ON
  MISC_RTINFO_t              miscRtInfo;
  PE_RTINFO_t [`NUM_BLK-1:0] peRtInfo;
`endif
`ifdef VME_FT_ON
  // FT: retire information comes from the check, not from the array
  logic [`NUM_BLK-1:0]  peRtVldSrc;
`ifdef RVVI_ON
  PE_RTINFO_t [`NUM_BLK-1:0] peRtInfoSrc;
`endif
  logic                 ftBusy;       // unchecked PE work in zvt_ft
  logic                 ftRtPushEn;   // this PE issue is the first one of its instruction
  logic                 ft_pass;
  logic                 ft_stop, ft_rollback;
  logic [1:0]           ft_head_slot;
  logic                 peFtIssG0;
  logic [1:0]           peFtIssSlot;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0] peFtIssExp;
  logic [`ROB_TAG_WIDTH-1:0]                         peFtIssTag;
  logic [`PC_WIDTH-1:0]                              peFtIssPc;
  logic [$clog2(`NUM_MT)-1:0]                        peFtIssTile;
  logic                                              peFtArrBusy;
  logic [`NUM_BLK-1:0]                                             peFtPass;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0]                 peFtGrp;
  logic [`NUM_BLK-1:0][1:0]                                        peFtSlot;
  logic [`NUM_BLK-1:0][1:0]                                        peFtMulSt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][3:0][1:0]                 peFtAddSt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_cmt_wen;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_cmt_mt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_cmt_sub;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_cmt_data;
  logic                                                            ft_pe_sel;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_mt_wen;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_mt_mt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_mt_sub;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_mt_data;
  logic [`ROB_TAG_WIDTH-1:0]                                       ft_pass_tag;
  logic [`PC_WIDTH-1:0]                                            ft_pass_pc;
  logic [$clog2(`NUM_MT)-1:0]                                      ft_pass_tile;
  logic                                                            ft_mismatch;
  logic                                                            ft_unit_busy;
`else
  logic [`NUM_BLK-1:0]  peRtVldSrc;
`ifdef RVVI_ON
  PE_RTINFO_t [`NUM_BLK-1:0] peRtInfoSrc;
`endif
  assign peRtVldSrc  = peRtVld;
`ifdef RVVI_ON
  assign peRtInfoSrc = peRtInfo;
`endif
`endif

  // Controller
  zvt_ctrl zvtCtrl (
    .clk              (clk),
    .rst_n            (rst_n),
  `ifdef VME_FT_ON
    .flush            (flush),
    .ftRtPushEn       (ftRtPushEn),
  `endif
    .uopVld           (uopVld),
    .uop              (uop),
    .uopRdy           (uopRdy),
    .resVme2rvvVld    (res_vme2rvv_vld),
    .resVme2rvv       (res_vme2rvv),
    .resVme2rvvRdy    (res_vme2rvv_rdy),
    .vmelsuVld        (vmelsuVld),
    .vmelsu           (vmelsu),
    .vmelsuRdy        (vmelsuRdy),
    .vmelsuresVld     (vmelsuresVld),
    .vmelsures        (vmelsures),
    .vmelsuresRdy     (vmelsuresRdy),
    .peCmdVld         (peCmdVld),
    .peCmdRdy         (peCmdRdy),
  `ifdef VME_FT_ON
    // misc ops wait until every PE instruction is checked and retired into
    // the queues (04 §4.1 part 5); then the tile ports are theirs
    .peBusy           (peBusy || (|blkRtVld) || ftBusy),
  `else
    .peBusy           (peBusy || (|blkRtVld)),
  `endif
    .peReadMtIdx      (peReadMtIdx),
    .peReadSubIdx     (peReadSubIdx),
  `ifdef TB_SUPPORT
    .peReadPc         (peReadPc),
    .peWritePc        (peWritePc),
  `endif
    .peWriteEn        (peWriteEn),  
    .peWriteMtIdx     (peWriteMtIdx),
    .peWriteSubIdx    (peWriteSubIdx),
    .peWriteData      (peWriteData),  
    .readMtIdx        (readMtIdx),
    .readSubIdx       (readSubIdx),
    .readData         (readData),
    .writeEn          (writeEn), 
    .writeMtIdx       (writeMtIdx),
    .writeSubIdx      (writeSubIdx),
    .writeData        (writeData),
    .rtCmdVld         (rtCmdVld),
    .rtCmd            (rtCmd),
    .rtCmdRdy         (rtCmdRdy),
    .miscRtVld        (miscRtVld)
  `ifdef RVVI_ON
    ,.miscRtInfo      (miscRtInfo)
  `endif
  );

  // LSU
  assign vmelsuRdy       = ~vmelsuAfull;
  assign uop_vme2lsu_vld = ~vmelsuAempty;
  assign uop_lsu2vme_rdy = ~vmelsuresAfull;
  assign vmelsuresVld    = ~vmelsuresAempty;

  multi_fifo #(
    .T            (UOP_VME2LSU_t),
    .M            (1),
    .N            (1),
    .DEPTH        (2),
    .ASYNC_RSTN   (1'b1)
  ) u_vmelsu_rs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (vmelsuVld & vmelsuRdy),
    .pushRdy      (),
    .datain       (vmelsu),
    .pop          (uop_vme2lsu_vld & uop_vme2lsu_rdy),
    .dataout      (uop_vme2lsu),
    .full         (),
    .almost_full  (vmelsuAfull),
    .empty        (),
    .almost_empty (vmelsuAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  multi_fifo #(
    .T            (UOP_LSU2VME_t),
    .M            (1),
    .N            (1),
    .DEPTH        (2),
    .ASYNC_RSTN   (1'b1)
  ) u_vmelsures_rs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (uop_lsu2vme_vld & uop_lsu2vme_rdy),
    .pushRdy      (),
    .datain       (uop_lsu2vme),
    .pop          (vmelsuresVld & vmelsuresRdy),
    .dataout      (vmelsures),
    .full         (),
    .almost_full  (vmelsuresAfull),
    .empty        (),
    .almost_empty (vmelsuresAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  // pe array
  zvt_pe_array zvtPeArray (
    .clk          (clk),
    .rst_n        (rst_n),
    .peCmdVld     (peCmdVld),
    .peCmd        (uop),
    .peCmdRdy     (peCmdRdy),
    .readMtIdx    (peReadMtIdx),
    .readSubIdx   (peReadSubIdx),
    .readData     (readData),
  `ifdef TB_SUPPORT
    .readPc       (peReadPc),
    .writePc      (peWritePc),
  `endif
    .writeEn      (peWriteEn),  
    .writeMtIdx   (peWriteMtIdx),
    .writeSubIdx  (peWriteSubIdx),
    .writeData    (peWriteData),
  `ifdef VME_FT_ON
    // flags are reported by zvt_ft at the check
    .fpexpVld     (),
    .fpexp        (),
    .fpexpRdy     (1'b1),
    .ftPass       (peFtPass),
    .ftGrp        (peFtGrp),
    .ftSlot       (peFtSlot),
    .ftMulSt      (peFtMulSt),
    .ftAddSt      (peFtAddSt),
    .ftIssG0      (peFtIssG0),
    .ftIssSlot    (peFtIssSlot),
    .ftIssExp     (peFtIssExp),
    .ftIssTag     (peFtIssTag),
    .ftIssPc      (peFtIssPc),
    .ftIssTile    (peFtIssTile),
    .ftArrBusy    (peFtArrBusy),
    .ftStop       (ft_stop),
    .ftRollback   (ft_rollback),
    .ftHeadSlot   (ft_head_slot),
  `else
    .fpexpVld     (fpexpVld),
    .fpexp        (fpexp),
    .fpexpRdy     (fpexpRdy),
  `endif
    .peRtVld      (peRtVld),
  `ifdef RVVI_ON
    .peRtInfo     (peRtInfo),
  `endif
    .flush        (flush),
    .busy         (peBusy)
  );

// Retire Cmd
  logic         vmeRtCmdVld;
  logic         vmeRtCmdVldD1;
  VME_RTCMD_t   vmeRtCmd;
  VME_RTCMD_t   vmeRtCmdD1;
  logic         vmeRtCmdPop;
  logic         rtCmdAempty;

  // cmd queue
  multi_fifo #(
    .T            (VME_RTCMD_t),
    .M            (1),
    .N            (1),
    .DEPTH        (8),       
    .ASYNC_RSTN   (1'b1)
  ) rtCmdRs (
    .clk          (clk),
    .rst_n        (rst_n),
    .push         (rtCmdVld),
    .datain       (rtCmd),
    .pushRdy      (rtCmdRdy),
    .pop          (vmeRtCmdPop),   
    .dataout      (vmeRtCmd),
    .full         (),
    .almost_full  (),
    .empty        (),
    .almost_empty (rtCmdAempty),
    .fifo_data    (),
    .wptr         (),
    .rptr         (),
    .entry_count  (),
    .clear        (flush)
  );

  assign vmeRtCmdVld = ~rtCmdAempty;

`ifdef VME_FT_ON
  // FT retire: every entry of rtCmd is paired, in order, with one entry of
  // each mtInfo FIFO, and a PE instruction's mtInfo is pushed only when it
  // passes its check (failed attempts push nothing, so nothing has to be
  // cleared on rollback). An instruction retires when its command is at the
  // head and its four records are there; both are popped on the handshake.
  // No pulse has to meet anything, so backpressure on vmeRtRdy only delays.
  assign vmeRtCmdPop   = vmeRtVld && vmeRtRdy;
  assign vmeRtCmdVldD1 = vmeRtCmdVld;
  assign vmeRtCmdD1    = vmeRtCmd;
`else
  always_comb begin
    if(vmeRtCmdVld) 
      vmeRtCmdPop = vmeRtCmd.isPe ? blkRtVld[3] : miscRtVldD1;
    else 
      vmeRtCmdPop = 'b0;
  end
  
  // delay 1 cycle for retiring.
  dff                     regVmeRtCmdVldD1 (.q(vmeRtCmdVldD1), .d(vmeRtCmdPop), .clk(clk), .rst_n(rst_n));
  edff #(.T(VME_RTCMD_t)) regVmeRtCmdD1    (.q(vmeRtCmdD1), .d(vmeRtCmd), .e(vmeRtCmdPop), .clk(clk), .rst_n(rst_n));
`endif

  // register rt valid
`ifdef VME_FT_ON
  // FT: the valid chain is cleared by flush. The mtInfo FIFOs are cleared
  // only on the flush cycle, so a record already on its way (a PE pass or a
  // misc retire one to three cycles earlier) would otherwise land after the
  // flush, pair with the next instruction's rtCmd entry and retire it before
  // its own check.
  logic ftMiscRtVldQ, ftBlk0RtVldQ, ftBlk1RtVldQ, ftBlk3RtVldQ;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      ftMiscRtVldQ <= 1'b0;
      ftBlk0RtVldQ <= 1'b0;
      ftBlk1RtVldQ <= 1'b0;
      ftBlk3RtVldQ <= 1'b0;
    end else if (flush) begin
      ftMiscRtVldQ <= 1'b0;
      ftBlk0RtVldQ <= 1'b0;
      ftBlk1RtVldQ <= 1'b0;
      ftBlk3RtVldQ <= 1'b0;
    end else begin
      ftMiscRtVldQ <= miscRtVld;
      ftBlk0RtVldQ <= peRtVldSrc[0];
      ftBlk1RtVldQ <= ftBlk0RtVldQ;
      ftBlk3RtVldQ <= ftBlk1RtVldQ;
    end
  end
  assign miscRtVldD1 = ftMiscRtVldQ;
  assign blkRtVld[0] = ftBlk0RtVldQ;
  assign blkRtVld[1] = ftBlk1RtVldQ;
  assign blkRtVld[3] = ftBlk3RtVldQ;
`else
  dff regMiscRtVld (.q(miscRtVldD1), .clk(clk), .rst_n(rst_n), .d(miscRtVld));
  dff regBlk0RtVld (.q(blkRtVld[0]), .clk(clk), .rst_n(rst_n), .d(peRtVldSrc[0]));
  dff regBlk1RtVld (.q(blkRtVld[1]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[0]));
  dff regBlk3RtVld (.q(blkRtVld[3]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[1]));
`endif

  assign blkRtVld[2] = blkRtVld[1];

`ifdef RVVI_ON
  // Block pc
  logic [`PC_WIDTH-1:0]               miscRtInfoPcD1;
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0] pcBlkD1;

  dff #(.WIDTH(`PC_WIDTH)) regMiscRtInfoPc (.q(miscRtInfoPcD1), .clk(clk), .rst_n(rst_n), .d(miscRtInfo.uop_pc));

  for(genvar i=0; i<`NUM_BLK; i++) begin
      dff #(.WIDTH(`PC_WIDTH)) regBlk0Pc (.q(pcBlkD1[i]), .clk(clk), .rst_n(rst_n), .d(peRtInfoSrc[i].uop_pc));
  end

  // Block fp exception
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlk;
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlkD1;
  always_comb begin
      for(int i=0; i<`NUM_BLK; i++) begin
          statusBlk[i]    = '0;
          if(blkRtVld[i]) begin
              statusBlk[i].OF = peRtInfoSrc[i].status.OF;
              statusBlk[i].NV = peRtInfoSrc[i].status.NV;
          end else begin
              statusBlk[i].OF = statusBlkD1[i].OF | peRtInfoSrc[i].status.OF;
              statusBlk[i].NV = statusBlkD1[i].NV | peRtInfoSrc[i].status.NV;
          end
      end
  end

  for(genvar i=0; i<`NUM_BLK; i++) begin
      dff #(.WIDTH(5)) regBlk0Status (.q(statusBlkD1[i]), .clk(clk), .rst_n(rst_n), .d(statusBlk[i]));
  end

  // Mt idx info
  logic [$clog2(`NUM_MT)-1:0] miscRtMtIdxD1;
  logic [$clog2(`NUM_MT)-1:0] blk0RtMtIdx, blk1RtMtIdx, blk2RtMtIdx, blk3RtMtIdx;

  dff #(.WIDTH($clog2(`NUM_MT))) regMiscRtMtIdx (.q(miscRtMtIdxD1 ), .clk(clk), .rst_n(rst_n), .d(miscRtInfo.mtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk0RtMtIdx (.q(blk0RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(peRtInfoSrc[0].mtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk1RtMtIdx (.q(blk1RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(blk0RtMtIdx));
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk3RtMtIdx (.q(blk3RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(blk1RtMtIdx));

  assign blk2RtMtIdx = blk1RtMtIdx;

  // MT accessing
  logic [`NUM_BLK-1:0][3:0][$clog2(`NUM_MT)-1:0]                          rvviMtIdx;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0]                           rvviSubVld;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0][$clog2(`NUM_SUBTILE)-1:0] rvviSubIdx;
  logic [`NUM_BLK-1:0][3:0][`NUM_SUBTILE/2-1:0][`SUBTILE_SIZE*8-1:0]      rvviMtData;
  
  localparam BLKID0 = 0;
  localparam BLKID1 = 1;
  localparam BLKID2 = 2;
  localparam BLKID3 = 3;

  always_comb begin
    rvviMtIdx  = 'x;
    rvviSubVld = 'b0;
    rvviSubIdx = 'x;

    if(miscRtVldD1) begin
      case(vmeRtCmd.eew_mt)
        EEW8: begin
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 

          for(int i=0;i<`TE/8;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][0][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID3][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
            end
          end 
        end
        EEW16: begin
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID0][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][1] = miscRtMtIdxD1 + 'd1; 

          for(int i=0;i<`TE/8;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][1][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID2][1][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + j;
              rvviSubIdx[BLKID3][0][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
              rvviSubIdx[BLKID3][1][i*`TE/8+j] = i*`TE/4 + `TE*`TE/32 + `TE/8 + j;
            end
          end        
        end
        default: begin // EEW32
          rvviMtIdx[BLKID0][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID0][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID0][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID0][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID1][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID1][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID1][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID1][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID2][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID2][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID2][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID2][3] = miscRtMtIdxD1 + 'd3; 
          rvviMtIdx[BLKID3][0] = miscRtMtIdxD1; 
          rvviMtIdx[BLKID3][1] = miscRtMtIdxD1 + 'd1; 
          rvviMtIdx[BLKID3][2] = miscRtMtIdxD1 + 'd2; 
          rvviMtIdx[BLKID3][3] = miscRtMtIdxD1 + 'd3; 

          for(int i=0;i<`TE/4;i++) begin
            for(int j=0;j<`TE/8;j++) begin
              rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][2][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID2][3][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][2][i*`TE/8+j] = 1'b1;
              rvviSubVld[BLKID3][3][i*`TE/8+j] = 1'b1;

              rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID2][2][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID2][3][i*`TE/8+j] = i*`TE/4 + j;
              rvviSubIdx[BLKID3][2][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
              rvviSubIdx[BLKID3][3][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            end
          end
        end
      endcase
    end
    else begin
      if(blkRtVld[0]) begin
        // default: EEW32
        rvviMtIdx[BLKID0][0] = blk0RtMtIdx; 
        rvviMtIdx[BLKID0][1] = blk0RtMtIdx + 'd1; 
        rvviMtIdx[BLKID0][2] = blk0RtMtIdx + 'd2; 
        rvviMtIdx[BLKID0][3] = blk0RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID0][0][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID0][1][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID0][0][i*`TE/8+j] = i*`TE/4 + j;
            rvviSubIdx[BLKID0][1][i*`TE/8+j] = i*`TE/4 + j;
          end
        end
      end

      if(blkRtVld[1] || blkRtVld[2]) begin
        // default: EEW32
        rvviMtIdx[BLKID1][0] = blk1RtMtIdx; 
        rvviMtIdx[BLKID1][1] = blk1RtMtIdx + 'd1; 
        rvviMtIdx[BLKID1][2] = blk1RtMtIdx + 'd2; 
        rvviMtIdx[BLKID1][3] = blk1RtMtIdx + 'd3; 
        rvviMtIdx[BLKID2][0] = blk1RtMtIdx; 
        rvviMtIdx[BLKID2][1] = blk1RtMtIdx + 'd1; 
        rvviMtIdx[BLKID2][2] = blk1RtMtIdx + 'd2; 
        rvviMtIdx[BLKID2][3] = blk1RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID1][0][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID1][1][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID2][2][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID2][3][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID1][0][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID1][1][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID2][2][i*`TE/8+j] = i*`TE/4 + j;
            rvviSubIdx[BLKID2][3][i*`TE/8+j] = i*`TE/4 + j;
          end
        end
      end

      if(blkRtVld[3]) begin
        // default: EEW32
        rvviMtIdx[BLKID3][0] = blk3RtMtIdx; 
        rvviMtIdx[BLKID3][1] = blk3RtMtIdx + 'd1; 
        rvviMtIdx[BLKID3][2] = blk3RtMtIdx + 'd2; 
        rvviMtIdx[BLKID3][3] = blk3RtMtIdx + 'd3; 

        for(int i=0;i<`TE/4;i++) begin
          for(int j=0;j<`TE/8;j++) begin
            rvviSubVld[BLKID3][2][i*`TE/8+j] = 1'b1;
            rvviSubVld[BLKID3][3][i*`TE/8+j] = 1'b1;

            rvviSubIdx[BLKID3][2][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
            rvviSubIdx[BLKID3][3][i*`TE/8+j] = i*`TE/4 + `TE/8 + j;
          end
        end
      end
    end
  end
`endif

  zvt_mt zvtMt(
    .clk            (clk),
    .rst_n          (rst_n),
    .readMtIdx      (readMtIdx),
    .readSubIdx     (readSubIdx),
    .readData       (readData),
  `ifdef RVVI_ON
    .rvviMtIdx      (rvviMtIdx),
    .rvviSubIdx     (rvviSubIdx),
    .rvviReadData   (rvviMtData),
  `endif 
`ifdef VME_FT_ON
    .writeEn        (ft_mt_wen),
    .writeMtIdx     (ft_mt_mt),
    .writeSubIdx    (ft_mt_sub),
    .writeData      (ft_mt_data)
`else
    .writeEn        (writeEn), 
    .writeMtIdx     (writeMtIdx),
    .writeSubIdx    (writeSubIdx),
    .writeData      (writeData) 
`endif
  );

`ifdef VME_FT_ON
  // Compare-and-commit, in-order check, rollback and trap (04 §4.1 parts 2
  // and 4). The array's raw writes never reach the tile; only zvt_ft's
  // checked, delayed write does.
  zvt_ft u_zvt_ft (
    .clk            (clk),
    .rst_n          (rst_n),
    .flush          (flush),
    .iss_g0_i       (peFtIssG0),
    .iss_slot_i     (peFtIssSlot),
    .iss_exp_i      (peFtIssExp),
    .iss_tag_i      (peFtIssTag),
    .iss_pc_i       (peFtIssPc),
    .iss_tile_i     (peFtIssTile),
    .arr_busy_i     (peFtArrBusy),
    .pe_wen_i       (peWriteEn),
    .pe_mt_i        (peWriteMtIdx),
    .pe_sub_i       (peWriteSubIdx),
    .pe_data_i      (peWriteData),
    .pe_pass_i      (peFtPass),
    .pe_grp_i       (peFtGrp),
    .pe_slot_i      (peFtSlot),
    .pe_mulst_i     (peFtMulSt),
    .pe_addst_i     (peFtAddSt),
    .pe_sel_o       (ft_pe_sel),
    .ft_wen_o       (ft_cmt_wen),
    .ft_mt_o        (ft_cmt_mt),
    .ft_sub_o       (ft_cmt_sub),
    .ft_data_o      (ft_cmt_data),
    .ft_fpexp_vld_o (fpexpVld),
    .ft_fpexp_o     (fpexp),
    .ft_fpexp_rdy_i (fpexpRdy),
    .ft_pass_o      (ft_pass),
    .pass_tag_o     (ft_pass_tag),
    .pass_pc_o      (ft_pass_pc),
    .pass_tile_o    (ft_pass_tile),
    .stop_o         (ft_stop),
    .rollback_o     (ft_rollback),
    .head_slot_o    (ft_head_slot),
    .busy_o         (ft_unit_busy),
    .ft_mismatch_o  (ft_mismatch),
  `ifdef VME_FT_RSPAR_ON
    .rs_par_trap_i  (ftRsParTrap),
    .rs_par_tag_i   (ftRsParTag),
  `endif
    .ft_trap_o      (vmeFtTrap),
    .ft_trap_tag_o  (vmeFtTrapTag),
    .ft_trap_rspar_o(vmeFtTrapRspar)
  );

`ifdef VME_FT_RSPAR_ON
  assign ftRsWide = !uop[0].is_lsu && (uop[0].uop_funct3 == OPIVV || uop[0].uop_funct3 == OPFVV);
`endif

  assign ftRel      = ft_pass;
  assign ftRollback = ft_rollback;
`ifdef VME_FT_INJECT_ON
  assign ftG0Strobe = peFtIssG0;
`endif

  // Write-port mux. A checked write wins; while the array drives a raw write
  // the ports stay quiet (it is never committed as is). Misc writes (vtle,
  // vtzero, vtmv.t.v) only happen when no PE work is left (ftBusy), so they
  // pass straight through then.
  always_comb begin
    if (ft_pe_sel) begin
      ft_mt_wen  = ft_cmt_wen;
      ft_mt_mt   = ft_cmt_mt;
      ft_mt_sub  = ft_cmt_sub;
      ft_mt_data = ft_cmt_data;
    end else if (|peWriteEn) begin
      ft_mt_wen  = '0;
      ft_mt_mt   = peWriteMtIdx;
      ft_mt_sub  = peWriteSubIdx;
      ft_mt_data = peWriteData;
    end else begin
      ft_mt_wen  = writeEn;
      ft_mt_mt   = writeMtIdx;
      ft_mt_sub  = writeSubIdx;
      ft_mt_data = writeData;
    end
  end

  // Retire information for a checked PE instruction, in the shape the
  // original chain expects from the array: block 0's at the pass, blocks 1/2
  // one cycle later, block 3 two cycles later.
  assign peRtVldSrc = {{(`NUM_BLK-1){1'b0}}, ft_pass};
`ifdef RVVI_ON
  PE_RTINFO_t ftRtInfo, ftRtInfoD1, ftRtInfoD2;
  always_comb begin
    ftRtInfo        = '0;
    ftRtInfo.uop_pc = ft_pass_pc;
    ftRtInfo.mtIdx  = ft_pass_tile;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      ftRtInfoD1 <= '0;
      ftRtInfoD2 <= '0;
    end else begin
      ftRtInfoD1 <= ftRtInfo;
      ftRtInfoD2 <= ftRtInfoD1;
    end
  end
  assign peRtInfoSrc[0] = ftRtInfo;
  assign peRtInfoSrc[1] = ftRtInfoD1;
  assign peRtInfoSrc[2] = ftRtInfoD1;
  assign peRtInfoSrc[3] = ftRtInfoD2;
`endif

  // Issue bookkeeping (RS as ROB, 04 §4.1 part 3). ftInflight counts PE
  // instructions issued in the current attempt and not yet checked: it is
  // the issue view's offset / ZVT_LMUL. ftRtAhead counts PE instructions
  // already in rtCmd and not yet checked. An issue whose position equals
  // ftRtAhead is the first issue of its instruction and pushes rtCmd; a
  // reissue after rollback sits below ftRtAhead and does not.
  logic [2:0] ftInflight, ftRtAhead;
  logic       ftIssDone;
  assign ftIssDone  = &(peCmdVld & peCmdRdy);
  assign ftRtPushEn = (ftInflight == ftRtAhead);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      ftInflight <= '0;
      ftRtAhead  <= '0;
    end else if (flush) begin
      ftInflight <= '0;
      ftRtAhead  <= '0;
    end else begin
      ftInflight <= ft_rollback ? '0 : ftInflight + 3'(ftIssDone) - 3'(ft_pass);
      ftRtAhead  <= ftRtAhead + 3'(ftIssDone && ftRtPushEn) - 3'(ft_pass);
    end
  end
  assign ftBusy = ft_unit_busy || (ftInflight != '0) || (ftRtAhead != '0);

`ifndef SYNTHESIS
  int     rt_fd;
  longint rt_cyc;
  initial begin
    string path;
    rt_fd = 0;
    if ($value$plusargs("VME_FT_TRACE=%s", path)) rt_fd = $fopen(path, "a");
  end
  function automatic void rt_tr(string line);
    $display("%s", line);
    if (rt_fd != 0) begin
      $fdisplay(rt_fd, "%s", line);
      $fflush(rt_fd);
    end
  endfunction
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) rt_cyc <= 0; else rt_cyc <= rt_cyc + 1;
`ifdef VME_FT_RSPAR_ON
  logic                 rspar_blk_q;
  logic [`ZVT_LMUL-1:0] rspar_err_q;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      rspar_blk_q <= 1'b0;
      rspar_err_q <= '0;
    end else begin
      rspar_blk_q <= ftRsParBlk && !flush;
      rspar_err_q <= ftRsParErr;
    end
`endif
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      if (rtCmdVld && rtCmdRdy)
        rt_tr($sformatf("[VME_RT_PUSH] %0t cyc=%0d PC=0x%0h isPe=%0d rob_tag=%0d",
                        $time, rt_cyc,
                      `ifdef TB_SUPPORT
                        rtCmd.inst_pc,
                      `else
                        0,
                      `endif
                        rtCmd.isPe, rtCmd.rob_tag));
      if (vmeRtVld && vmeRtRdy)
        rt_tr($sformatf("[VME_RT_HANDSHAKE] %0t cyc=%0d PC=0x%0h rob_tag=%0d isPe=%0d isStore=%0d RETIRED",
                        $time, rt_cyc,
                      `ifdef TB_SUPPORT
                        vmeRtCmd.inst_pc,
                      `else
                        0,
                      `endif
                        vmeRtCmd.rob_tag, vmeRtCmd.isPe, vmeRtCmd.isStore));
      if (ftIssDone && ft_stop)
        $error("zvt: PE issue while zvt_ft has stopped issue");
    `ifdef VME_FT_RSPAR_ON
      // One line when a parity failure starts (or changes) blocking the view,
      // and one each cycle it asks for the trap until zvt_ft has trapped.
      // read= is the read it stops: for a wide (PE) lane 0 the array's next
      // group/copy and attempt
      // (att=0 and g0p0 is the first issue), else the misc read of lane 0.
      if ((ftRsParBlk && !(rspar_blk_q && (ftRsParErr == rspar_err_q))) ||
          (ftRsParTrap && (u_zvt_ft.state != 2'd3)))
        rt_tr($sformatf("[VME_FT_RSPAR] %0t cyc=%0d lanes=%b wide=%0d off=%0d read=%s att=%0d lane0_tag=%0d tag_copy=%0d trap_req=%0d ft_state=%0d",
                        $time, u_zvt_ft.cyc, ftRsParErr, ftRsWide, 4*int'(ftInflight),
                        ftRsWide ? $sformatf("g%0dp%0d", zvtPeArray.cnt, zvtPeArray.pass) : "misc",
                        // g0p0 starts an attempt (the next one if the slot issued before);
                        // any other read belongs to the attempt in progress
                        ((zvtPeArray.cnt == 0) && !zvtPeArray.pass)
                          ? (u_zvt_ft.s_known[zvtPeArray.ftSlotCnt] ? int'(u_zvt_ft.s_att[zvtPeArray.ftSlotCnt]) + 1 : 0)
                          : int'(u_zvt_ft.s_att[zvtPeArray.ftSlotCnt]),
                        uop[0].rob_tag, ftRsParTag, ftRsParTrap, u_zvt_ft.state));
      if (ftRsParBlk && (|uopVld))
        $error("zvt: RS view presented while its parity fails");
    `endif
      if (ftInflight > 3'd4)
        $error("zvt: more than 4 PE instructions in flight");
    end
  end
`endif
`endif
  
  // res info queue of each block
  MT_INFO_t [`NUM_BLK-1:0] mtInfo;
  logic     [`NUM_BLK-1:0] mtInfoRdy;
  logic     [`NUM_BLK-1:0] mtRtInfoVld;  
  MT_INFO_t [`NUM_BLK-1:0] mtRtInfo;
  logic     [`NUM_BLK-1:0] mtInfoAempty;

  for (genvar i=0; i<`NUM_BLK; i++) begin
    assign mtInfo[i].Vld        = blkRtVld[i] || miscRtVldD1;

  `ifdef RVVI_ON
    assign mtInfo[i].inst_pc    = miscRtVldD1 ? miscRtInfoPcD1 : pcBlkD1[i];
    assign mtInfo[i].status     = statusBlkD1[i];
    assign mtInfo[i].rvviMtIdx  = rvviMtIdx[i];
    assign mtInfo[i].rvviSubVld = rvviSubVld[i];
    assign mtInfo[i].rvviSubIdx = rvviSubIdx[i];
    assign mtInfo[i].rvviData   = rvviMtData[i];
  `endif
  end

  for (genvar i=0; i<`NUM_BLK; i++) begin: store_mt_info
    multi_fifo #(
      .T            (MT_INFO_t),
      .M            (1),
      .N            (1),
      .DEPTH        (8),
      .ASYNC_RSTN   (1'b1)
    ) mtInfoRs (
      .clk          (clk),
      .rst_n        (rst_n),
      .push         (mtInfo[i].Vld),
      .datain       (mtInfo[i]),
      .pushRdy      (mtInfoRdy[i]),      
      .pop          (vmeRtVld&vmeRtRdy),  
      .dataout      (mtRtInfo[i]),
      .full         (),
      .almost_full  (),
      .empty        (),
      .almost_empty (mtInfoAempty[i]),
      .fifo_data    (),
      .wptr         (),
      .rptr         (),
      .entry_count  (),
      .clear        (flush)
    );

    assign mtRtInfoVld[i] = ~mtInfoAempty[i];
  `ifdef ASSERT_ON
    `rvv_forbid(mtInfo[i].Vld && !mtInfoRdy[i])
    else $error("Push mtInfoRs[%d] when it is full.\n", i);
  `endif
  end

  // all info is ready
`ifdef VME_FT_ON
  // nothing retires on the flush cycle: whatever is still here is younger
  // than the trap being taken
  assign vmeRtVld = vmeRtCmdVldD1 && (&mtRtInfoVld) && !flush;
`else
  assign vmeRtVld = vmeRtCmdVldD1 && (&mtRtInfoVld);
`endif

`ifdef TB_SUPPORT
  assign vmeRt.inst_pc = vmeRtCmdD1.inst_pc;
`endif
  assign vmeRt.rob_tag = vmeRtCmdD1.rob_tag;
  assign vmeRt.isStore = vmeRtCmdD1.isStore;
  // mt_index
  always_comb begin
    case(vmeRtCmdD1.eew_mt)
      EEW8: begin   
        vmeRt.mtIdxVld = vmeRtCmdD1.isStore ? 'b0 : 4'b0001;
      end
      EEW16: begin  
        if(vmeRtCmdD1.isStore)
          vmeRt.mtIdxVld = 'b0;
        else if(vmeRtCmdD1.isMv2Vme && !vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[1] ? 4'b0010 : 4'b0001;
        else 
          vmeRt.mtIdxVld = 4'b0011;
      end
      default: begin
        if(vmeRtCmdD1.isStore)
          vmeRt.mtIdxVld = 'b0;
        else if(vmeRtCmdD1.isMv2Vme && !vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[$clog2(`TE/2)] ? 4'b1100 : 4'b0011;
        else if(vmeRtCmdD1.isMv2Vme && vmeRtCmdD1.tssPattern)
          vmeRt.mtIdxVld = vmeRtCmdD1.tssIndex[1] ? 4'b1010 : 4'b0101;
        else
          vmeRt.mtIdxVld = 4'b1111;
      end
    endcase
  end

  assign vmeRt.mtIdx = vmeRtCmdD1.mtIdx;

`ifdef RVVI_ON
  // status
  always_comb begin
    vmeRt.status = 'b0;
    for(int i=0;i<`NUM_BLK;i++) begin
      vmeRt.status = vmeRt.status | mtRtInfo[i].status;
    end
  end

  // data remap
  always_comb begin
    vmeRt.mtData = 'x;
    
    for (int i=0;i<4;i++) begin: retire_each_mt
      for (int j=0;j<`NUM_BLK;j++) begin: retire_each_block
        for (int h=0;h<`NUM_SUBTILE/2;h++) begin: retire_block_each_port
          if(vmeRtVld && mtRtInfo[j].rvviSubVld[i][h]) begin
            vmeRt.mtData[i][mtRtInfo[j].rvviSubIdx[i][h]] = mtRtInfo[j].rvviData[i][h];
          end
        end
      end
    end
  end

  `ifdef ASSERT_ON
  for(genvar i=0;i<4;i++) begin
    for(genvar j=0;j<`NUM_SUBTILE;j++) begin
      `rvv_forbid(vmeRtVld && vmeRt.mtIdxVld[i] && ($isunknown(vmeRt.mtData[i][j])))
      else $error("Pc(0x%0h) retiring Mt[%0d][%0d] is undriven.\n", vmeRt.inst_pc, i, j);
    end
  end
  `endif
`endif // RVVI_ON

  // busy
`ifdef VME_FT_ON
  assign zvtBusy = peBusy || ftBusy || !vmelsuAempty || !vmelsuresAempty || !rtCmdAempty;
`else
  assign zvtBusy = peBusy || !vmelsuAempty || !vmelsuresAempty || !rtCmdAempty;
`endif

endmodule
