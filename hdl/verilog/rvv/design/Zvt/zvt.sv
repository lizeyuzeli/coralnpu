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
  ftInFlight,
  ftRollback,
  vmeFtTrap,
  vmeFtTrapTag,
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
  // oldest instruction fully checked -> release RS entry
  output logic                    ftRel;
  // PE instruction in flight (issued but not yet released) -> block new PE issue
  output logic                    ftInFlight;
  // rollback pulse to RS (M4)
  output logic                    ftRollback;
  // trap: retry exhausted (M4)
  output logic                      vmeFtTrap;
  output logic [`ROB_TAG_WIDTH-1:0] vmeFtTrapTag;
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
`ifdef VME_FT_ON
  // M3: count issued but not yet released PE instructions (RS acting as ROB)
  logic [$clog2(`ZVT_LMUL+1)-1:0] pe_inflight_cnt;
`endif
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

  // Controller
  zvt_ctrl zvtCtrl (
    .clk              (clk),
    .rst_n            (rst_n),
  `ifdef VME_FT_ON
    .ftInFlight       (ftInFlight),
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
    // M3: peBusy reflects RS occupancy and current issue to prevent misc
    // instructions from popping while PE instructions are in flight or issuing.
    .peBusy           (peBusy || (pe_inflight_cnt > 0) || (&uopRdy)),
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

`ifdef VME_FT_ON
  // M4: Avoid duplicate push on rollback/retry. PE instruction stays in rtCmd
  // during retry, so we gate push if rtCmd queue already has a PE instruction.
  logic rtCmdVld_gated;

  // Allow PE push only if rtCmd queue is empty or head is not PE (first issue).
  // On retry, vmeRtCmd.isPe is true, so we don't push again.
  assign rtCmdVld_gated = rtCmdVld && (!rtCmd.isPe || !vmeRtCmdVld || !vmeRtCmd.isPe);
`endif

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
    .fpexpVld     (fpexpVld),
    .fpexp        (fpexp),
  `ifdef VME_FT_ON
    .ftPass       (peFtPass),
    .ftGrp        (peFtGrp),
    .ftSlot       (peFtSlot),
    .ftFpexp      (peFtFpexp),
    .ftExpGrp     (peFtExpGrp),
  `endif
    .fpexpRdy     (fpexpRdy),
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
  `ifdef VME_FT_ON
    // M4: Gate PE push to avoid duplicate on retry (04 §4.1 ③)
    .push         (rtCmdVld_gated),
  `else
    .push         (rtCmdVld),
  `endif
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

  always_comb begin
    if(vmeRtCmdVld)
    `ifdef VME_FT_ON
      // M3: PE instruction retires when the oldest instruction passes its check
      vmeRtCmdPop = vmeRtCmd.isPe ? ft_pass : miscRtVldD1;
    `else
      vmeRtCmdPop = vmeRtCmd.isPe ? blkRtVld[3] : miscRtVldD1;
    `endif
    else
      vmeRtCmdPop = 'b0;
  end

`ifdef VME_FT_ON
`ifndef SYNTHESIS
  // Debug: track retire/release signals and queue state for M3 debugging
  always_ff @(posedge clk) begin
    if (rst_n) begin
      // Log rtCmd push (all instructions entering retire queue)
      // M4: Use rtCmdVld_gated to show actual push events
      if (rtCmdVld_gated && rtCmdRdy) begin
        $display("[VME_RT_PUSH] %0t PC=0x%0h isPe=%b rob_tag=%0d",
                 $time, rtCmd.inst_pc, rtCmd.isPe, rtCmd.rob_tag);
      end

      // Log retire attempts with detailed state
      if (vmeRtCmdVld && vmeRtCmd.isPe) begin
        $display("[VME_FT_DBG] %0t PC=0x%0h ftPass=%b ftRel=%b vmeRtCmdPop=%b pe_inflight_cnt=%0d rob_tag=%0d",
                 $time, vmeRtCmd.inst_pc, ft_pass, ftRel, vmeRtCmdPop, pe_inflight_cnt, vmeRtCmd.rob_tag);
      end

      // Log mtInfo FIFO push events (when PE results arrive)
      for (int i = 0; i < `NUM_BLK; i++) begin
        if (mtInfo[i].Vld && mtInfoRdy[i]) begin
          $display("[VME_MTINFO_PUSH] %0t blk=%0d PC=0x%0h",
                   $time, i, mtInfo[i].inst_pc);
        end
      end

      // Log retirement command and mtInfo readiness state (when cmd valid)
      if (vmeRtCmdVldD1) begin
        $display("[VME_RT_STATE] %0t vmeRtCmdVldD1=1 PC=0x%0h tag=%0d mtVld=%b%b%b%b vmeRtVld=%b vmeRtRdy=%b",
                 $time, vmeRtCmdD1.inst_pc, vmeRtCmdD1.rob_tag,
                 mtRtInfoVld[3], mtRtInfoVld[2], mtRtInfoVld[1], mtRtInfoVld[0],
                 vmeRtVld, vmeRtRdy);
        // Show queue head PC for each valid FIFO
        for (int i = 0; i < `NUM_BLK; i++) begin
          if (mtRtInfoVld[i]) begin
            $display("[VME_RT_STATE]   blk=%0d head_PC=0x%0h", i, mtRtInfo[i].inst_pc);
          end
        end
      end

      // Log actual retirement handshake (the definitive retirement event)
      if (vmeRtVld && vmeRtRdy) begin
        $display("[VME_RT_HANDSHAKE] %0t PC=0x%0h rob_tag=%0d isStore=%b RETIRED",
                 $time, vmeRt.inst_pc, vmeRt.rob_tag, vmeRt.isStore);
      end
    end
  end
`endif
`endif

  // delay 1 cycle for retiring.
`ifdef VME_FT_ON
  // M3: Hold retire command valid until handshake completes (wait for all 4 mtInfo FIFOs)
  // Fix: command pulse must not expire before all block info arrives
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush)
      vmeRtCmdVldD1 <= 1'b0;
    else if (vmeRtCmdPop)
      vmeRtCmdVldD1 <= 1'b1;  // Set when command pops
    else if (vmeRtVld && vmeRtRdy)
      vmeRtCmdVldD1 <= 1'b0;  // Clear after handshake completes
  end

  // Keep command data until handshake completes
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush)
      vmeRtCmdD1 <= '0;
    else if (vmeRtCmdPop)
      vmeRtCmdD1 <= vmeRtCmd;  // Latch and hold until handshake
  end

`ifndef SYNTHESIS
  // Retirement boundary check: prevent vmeRtCmdPop from overwriting pending command
  // This check is always active in FT simulation to verify correctness
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      // Error: new pop while old command still pending (handshake not completing)
      if (vmeRtCmdVldD1 && !(vmeRtVld && vmeRtRdy) && vmeRtCmdPop) begin
        $error("[VME_RT_BOUNDARY_VIOLATION] %0t: vmeRtCmdPop=1 while vmeRtCmdVldD1=1 but handshake not ready (vmeRtVld=%b vmeRtRdy=%b mtVld=%b%b%b%b). Old cmd PC=0x%0h tag=%0d will be overwritten!",
               $time, vmeRtVld, vmeRtRdy, mtRtInfoVld[3], mtRtInfoVld[2], mtRtInfoVld[1], mtRtInfoVld[0],
               vmeRtCmdD1.inst_pc, vmeRtCmdD1.rob_tag);
      end
      // OK: new pop on same cycle as handshake completes
      if (vmeRtCmdVldD1 && vmeRtVld && vmeRtRdy && vmeRtCmdPop) begin
        $display("[VME_RT_BOUNDARY_OK] %0t: vmeRtCmdPop=1 on handshake cycle. Old cmd PC=0x%0h tag=%0d completing, new cmd accepted.",
                 $time, vmeRtCmdD1.inst_pc, vmeRtCmdD1.rob_tag);
      end
      // Diagnostic: report when boundary check logic is active
      if (vmeRtCmdPop) begin
        $display("[VME_RT_BOUNDARY_CHECK] %0t: Checking vmeRtCmdPop. vmeRtCmdVldD1=%b vmeRtVld=%b vmeRtRdy=%b",
                 $time, vmeRtCmdVldD1, vmeRtVld, vmeRtRdy);
      end
    end
  end
`endif

`else
  // Original behavior: simple 1-cycle delay
  dff                     regVmeRtCmdVldD1 (.q(vmeRtCmdVldD1), .d(vmeRtCmdPop), .clk(clk), .rst_n(rst_n));
  edff #(.T(VME_RTCMD_t)) regVmeRtCmdD1    (.q(vmeRtCmdD1), .d(vmeRtCmd), .e(vmeRtCmdPop), .clk(clk), .rst_n(rst_n));
`endif

  // register rt valid
  dff regMiscRtVld (.q(miscRtVldD1), .clk(clk), .rst_n(rst_n), .d(miscRtVld));
  dff regBlk0RtVld (.q(blkRtVld[0]), .clk(clk), .rst_n(rst_n), .d(peRtVld[0]));
  dff regBlk1RtVld (.q(blkRtVld[1]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[0]));
  dff regBlk3RtVld (.q(blkRtVld[3]), .clk(clk), .rst_n(rst_n), .d(blkRtVld[1]));

  assign blkRtVld[2] = blkRtVld[1];

`ifdef RVVI_ON
  // Block pc
  logic [`PC_WIDTH-1:0]               miscRtInfoPcD1;
  logic [`NUM_BLK-1:0][`PC_WIDTH-1:0] pcBlkD1;

  dff #(.WIDTH(`PC_WIDTH)) regMiscRtInfoPc (.q(miscRtInfoPcD1), .clk(clk), .rst_n(rst_n), .d(miscRtInfo.uop_pc));

  for(genvar i=0; i<`NUM_BLK; i++) begin
      dff #(.WIDTH(`PC_WIDTH)) regBlk0Pc (.q(pcBlkD1[i]), .clk(clk), .rst_n(rst_n), .d(peRtInfo[i].uop_pc));
  end

  // Block fp exception
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlk;
  fpnew_pkg::status_t [`NUM_BLK-1:0] statusBlkD1;
  always_comb begin
      for(int i=0; i<`NUM_BLK; i++) begin
          statusBlk[i]    = '0;
          if(blkRtVld[i]) begin
              statusBlk[i].OF = peRtInfo[i].status.OF;
              statusBlk[i].NV = peRtInfo[i].status.NV;
          end else begin
              statusBlk[i].OF = statusBlkD1[i].OF | peRtInfo[i].status.OF;
              statusBlk[i].NV = statusBlkD1[i].NV | peRtInfo[i].status.NV;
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
  dff #(.WIDTH($clog2(`NUM_MT))) regBlk0RtMtIdx (.q(blk0RtMtIdx   ), .clk(clk), .rst_n(rst_n), .d(peRtInfo[0].mtIdx));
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
  // Compare-and-commit in front of the tile write ports (05 M2).
  // pe_sel picks the delayed, checked write; misc writes pass straight
  // through. The third source (rewrite, VME_FT_WCHK_ON) is added in stage 2.
  logic                                                            ft_pe_sel;
  logic                                                            ft_pass;
  logic [`NUM_BLK-1:0]                                             peFtPass;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY)-1:0]                 peFtGrp;
  logic [`NUM_BLK-1:0][1:0]                                        peFtSlot;
  RVFEXP_t [`NUM_BLK-1:0]                                          peFtFpexp;
  logic [`NUM_BLK-1:0][$clog2(`PROCESS_DELAY+1)-1:0]               peFtExpGrp;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_cmt_wen;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_cmt_mt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_cmt_sub;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_cmt_data;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE-1:0]        ft_mt_wen;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_MT)-1:0]      ft_mt_mt;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][$clog2(`NUM_SUBTILE)-1:0] ft_mt_sub;
  logic [`NUM_BLK-1:0][`NUM_BLKPORT-1:0][`SUBTILE_SIZE*8-1:0]      ft_mt_data;

  // M4: rollback state machine signals
  logic ft_mismatch, ft_trap;
  logic ft_rollback;  // pulse to clear done mask and RS offset

  zvt_ft u_zvt_ft (
    .clk          (clk),
    .rst_n        (rst_n),
    .flush        (flush),
    .pe_wen_i     (peWriteEn),
    .pe_mt_i      (peWriteMtIdx),
    .pe_sub_i     (peWriteSubIdx),
    .pe_data_i    (peWriteData),
    .pe_pass_i    (peFtPass),
    .pe_grp_i     (peFtGrp),
    .pe_slot_i    (peFtSlot),
    .pe_fpexp_i   (peFtFpexp),
    .pe_exp_grp_i (peFtExpGrp),
    .ft_fpexp_vld_o(fpexpVld),
    .ft_fpexp_o   (fpexp),
    .ft_fpexp_rdy_i(fpexpRdy),
    .ft_pass_o    (ft_pass),
    .pe_sel_o     (ft_pe_sel),
    .ft_wen_o     (ft_cmt_wen),
    .ft_mt_o      (ft_cmt_mt),
    .ft_sub_o     (ft_cmt_sub),
    .ft_data_o    (ft_cmt_data),
    .ft_mismatch_o(ft_mismatch),
    .rollback_i   (ft_rollback),
    .ft_trap_o    (ft_trap),
    .ft_trap_tag_o(vmeFtTrapTag),
    .rob_tag_i    (vmeRtCmd.rob_tag)
  );

  assign ftRel = ft_pass && (pe_inflight_cnt > 0);
  assign ftInFlight = pe_inflight_cnt > 0;
  assign ftRollback = ft_rollback;  // from state machine to rvv_backend -> RS

  // M4: Rollback state machine (04 §4.1 part 4)
  // On mismatch: stop issue -> drain PE pipeline (~10 cycles) -> wait for pending
  // retire -> rollback pulse -> retry. On trap: wait for flush.
  typedef enum logic [1:0] {
    FT_IDLE     = 2'b00,  // normal operation
    FT_DRAIN    = 2'b01,  // draining PE pipeline after mismatch
    FT_ROLLBACK = 2'b10,  // rollback pulse (1 cycle)
    FT_TRAP     = 2'b11   // trap, wait for flush
  } ft_state_t;

  ft_state_t ft_state;
  logic [3:0] drain_cnt;  // count drain cycles (max 15, need ~10)

  assign vmeFtTrap = (ft_state == FT_TRAP);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush) begin
      ft_state     <= FT_IDLE;
      drain_cnt    <= '0;
      ft_rollback  <= 1'b0;
    end else begin
      ft_rollback <= 1'b0;  // default: pulse only in ROLLBACK state
      case (ft_state)
        FT_IDLE: begin
          if (ft_trap) begin
            ft_state <= FT_TRAP;
          end else if (ft_mismatch) begin
            ft_state  <= FT_DRAIN;
            drain_cnt <= '0;
          end
        end
        FT_DRAIN: begin
          drain_cnt <= drain_cnt + 1'b1;
          // Wait for PE pipeline drain AND any pending retire to complete
          if (drain_cnt >= 4'd10 && !pe_pending_retire) begin
            ft_state <= FT_ROLLBACK;
          end
        end
        FT_ROLLBACK: begin
          ft_rollback <= 1'b1;  // pulse to zvt_ft and RS
          ft_state    <= FT_IDLE;
        end
        FT_TRAP: begin
          // wait for flush (handled by !rst_n || flush above)
        end
      endcase
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      if (ft_mismatch && ft_state == FT_IDLE)
        $display("[VME_FT_ROLLBACK] %0t MISMATCH detected, entering DRAIN", $time);
      if (ft_state == FT_ROLLBACK)
        $display("[VME_FT_ROLLBACK] %0t ROLLBACK pulse, returning to IDLE", $time);
      if (ft_trap && ft_state == FT_IDLE)
        $display("[VME_FT_TRAP] %0t TRAP rob_tag=%0d", $time, vmeFtTrapTag);
      // M4: Log mtInfo clear on rollback
      if (mtInfo_clear && ft_rollback)
        $display("[VME_FT_MTINFO_CLEAR] %0t Clearing mtInfo FIFOs on rollback (pe_pending_retire=%b)", $time, pe_pending_retire);

      // Log pending retire waits in DRAIN
      if (ft_state == FT_DRAIN && drain_cnt >= 4'd10 && pe_pending_retire)
        $display("[VME_FT_DRAIN_WAIT] %0t Waiting for pending retire before rollback", $time);

      // Assertion: mtInfo clear 时不应有 pending retire
      if (mtInfo_clear && ft_rollback && pe_pending_retire)
        $error("[VME_FT_ASSERT] %0t mtInfo clear with pending retire, may lose older records", $time);
    end
  end
`endif

  // Write-port mux. The array's raw write is never committed as-is: it goes
  // through zvt_ft and comes back one cycle later as the checked write
  // (ft_pe_sel). While the array is driving a raw write, the tile ports are
  // held quiet so the two copies do not land before they are compared. When
  // the array is idle, misc writes (vtle, vtzero, vtmv.t.v, loads) pass
  // straight through, which is what zvt_ctrl is driving on writeEn then.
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
`endif

  // res info queue of each block
  MT_INFO_t [`NUM_BLK-1:0] mtInfo;
  logic     [`NUM_BLK-1:0] mtInfoRdy;
  logic     [`NUM_BLK-1:0] mtRtInfoVld;
  MT_INFO_t [`NUM_BLK-1:0] mtRtInfo;
  logic     [`NUM_BLK-1:0] mtInfoAempty;

`ifdef VME_FT_ON
  // M4: Clear mtInfo FIFOs on rollback to discard failed attempt's records
  // Track pending retires: ft_pass but not yet retired
  logic mtInfo_clear;
  logic pe_pending_retire;  // PE instruction passed but awaiting retire handshake

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush)
      pe_pending_retire <= 1'b0;
    else begin
      // Set on ft_pass, clear on actual retire handshake (uses vmeRtCmdD1, not queue head)
      // Handle same-cycle: old retire + new ft_pass
      case ({ft_pass, vmeRtVld && vmeRtRdy && vmeRtCmdD1.isPe})
        2'b00: pe_pending_retire <= pe_pending_retire;  // no change
        2'b01: pe_pending_retire <= 1'b0;                // retire only
        2'b10: pe_pending_retire <= 1'b1;                // ft_pass only
        2'b11: pe_pending_retire <= 1'b1;                // both: new pending
      endcase
    end
  end

  // Only clear mtInfo after pending retire completes (safe with backpressure)
  assign mtInfo_clear = flush || (ft_rollback && !pe_pending_retire);
`endif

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
    `ifdef VME_FT_ON
      // M4: Clear on rollback to discard failed attempt's mtInfo (04 §4.1 ③)
      .clear        (mtInfo_clear)
    `else
      .clear        (flush)
    `endif
    );

    assign mtRtInfoVld[i] = ~mtInfoAempty[i];
  `ifdef ASSERT_ON
    `rvv_forbid(mtInfo[i].Vld && !mtInfoRdy[i])
    else $error("Push mtInfoRs[%d] when it is full.\n", i);
  `endif
  end

  // all info is ready
  assign vmeRtVld = vmeRtCmdVldD1 && (&mtRtInfoVld);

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

`ifdef VME_FT_ON
  // M3: track in-flight PE instructions (issued but not yet released from RS)
  logic pe_iss;
  assign pe_iss = (&uopRdy) && !ftInFlight;  // actual issue, not just ready

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n || flush) begin
      pe_inflight_cnt <= 0;
    end else if (ft_rollback) begin
      // M4: on rollback, clear count so instruction can re-issue
      pe_inflight_cnt <= 0;
    end else begin
      // Increment on issue, decrement on release (ft_pass)
      // Guard ft_pass with pe_inflight_cnt check to prevent spurious decrements
      pe_inflight_cnt <= pe_inflight_cnt + (pe_iss ? `ZVT_LMUL : 0)
                                          - ((ft_pass && (pe_inflight_cnt > 0)) ? `ZVT_LMUL : 0);
    end
  end
`endif

  // busy
`ifdef VME_FT_ON
  // ftRel already assigned at line 619: ft_pass && (pe_inflight_cnt > 0)
  // DO NOT reassign here - processing_pe is a single flag and breaks when multiple
  // PE instructions are in flight. See 05-vme-implementation.md M3 debug notes.
  assign zvtBusy = peBusy || (pe_inflight_cnt > 0) || !vmelsuAempty || !vmelsuresAempty || !rtCmdAempty;
`else
  assign zvtBusy = peBusy || !vmelsuAempty || !vmelsuresAempty || !rtCmdAempty;
`endif

endmodule
