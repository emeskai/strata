// Self-checking testbench for examples/soc7c (Phase 7C soft reset). Hand-written, generic; drives the generated fabric.
// SR: soft reset drains an in-flight (stalled external) write before warm_rst_n, holds new requests, clears normal fields,
//     keeps warm_sticky fields; cold reset clears everything; DFT test_mode bypasses the warm reset.
// MEM: SECDED memory behind a 2-cycle macro model: RW, injected SBE corrected + counted + sbe_irq, injected DBE -> SLVERR +
//      dbe_irq, partial-strobe write -> SLVERR, MEM_PWR deep sleep / shut down / light sleep pins with access gating.
// DP:  smem (1RW), dmem (1R1W), qmem (2RW), all with a HW port: SW reads + HW writes at the same time (concurrent SRAM cycles,
//      phase length), data integrity, same-entry hazards (HW write vs SW read: no stale data; SW write vs HW read: whole entries).
`timescale 1ps/1ps
module tb_soc7c;
  logic clk_core = 0, rst_n_core = 0, test_mode = 0;
  always #500 clk_core = ~clk_core;
  logic [31:0] cpu_awaddr = 0, cpu_araddr = 0, cpu_wdata = 0; logic [3:0] cpu_wstrb = 4'hf;
  logic cpu_awvalid = 0, cpu_wvalid = 0, cpu_bready = 1, cpu_arvalid = 0, cpu_rready = 1;
  wire cpu_awready, cpu_wready, cpu_bvalid, cpu_arready, cpu_rvalid; wire [1:0] cpu_bresp, cpu_rresp; wire [31:0] cpu_rdata;
  wire sr_EXT_ext_wr_en, sr_EXT_ext_rd_en; wire [31:0] sr_EXT_ext_wr_data; wire [3:0] sr_EXT_ext_wr_strb;
  logic [31:0] sr_EXT_ext_rd_data = 32'h0; logic sr_EXT_ext_rd_valid = 1, sr_EXT_ext_ready = 1;
  wire emem_mem_wr_en, emem_mem_rd_en, emem_sbe_irq, emem_dbe_irq, emem_mem_ls, emem_mem_dslp, emem_mem_sd; wire [3:0] emem_mem_addr;
  wire [77:0] emem_mem_wdata, emem_mem_wmask; logic [77:0] emem_mem_rdata;
  // 2-cycle SRAM macro model (16 x 78 bits: 64 data + 2 x 7 check bits), bit-masked writes
  logic [77:0] sram [0:15]; logic [77:0] q1, q2; integer illegal = 0, n_rd = 0;
  initial for (int i = 0; i < 16; i++) sram[i] = '0;
  always @(posedge clk_core) begin
    if (emem_mem_wr_en) sram[emem_mem_addr] <= (sram[emem_mem_addr] & ~emem_mem_wmask) | (emem_mem_wdata & emem_mem_wmask);
    if (emem_mem_rd_en) begin q1 <= sram[emem_mem_addr]; n_rd++; end
    q2 <= q1;
    if ((emem_mem_wr_en || emem_mem_rd_en) && (emem_mem_ls || emem_mem_dslp || emem_mem_sd)) illegal++;
  end
  assign emem_mem_rdata = q2;
wire smem_mem_wr_en, smem_mem_rd_en; wire [3:0] smem_mem_addr; wire [63:0] smem_mem_wdata, smem_mem_wmask; wire [63:0] smem_mem_rdata; wire smem_mem_rvalid;
  logic [63:0] smem_sram [0:15]; logic [63:0] smem_q; logic smem_rv = 0;
  always @(posedge clk_core) begin
    if (smem_mem_wr_en) smem_sram[smem_mem_addr] <= (smem_sram[smem_mem_addr] & ~smem_mem_wmask) | (smem_mem_wdata & smem_mem_wmask);
    if (smem_mem_rd_en) smem_q <= smem_sram[smem_mem_addr];
    smem_rv <= smem_mem_rd_en;
  end
  assign smem_mem_rdata = smem_q; assign smem_mem_rvalid = smem_rv;
  wire smem_conc = 1'b0;   // single port: never two accesses in one cycle
  logic smem_hw_req_valid = 0, smem_hw_req_write = 0, smem_hw_resp_ready = 1; logic [3:0] smem_hw_req_addr = 0; logic [63:0] smem_hw_req_wdata = 0; logic [7:0] smem_hw_req_wstrb = 8'hff;
  wire smem_hw_req_ready, smem_hw_resp_valid; wire [63:0] smem_hw_resp_rdata;
  integer smem_cc = 0; always @(posedge clk_core) if (smem_conc) smem_cc++;
  task automatic smem_hw_wr(input [3:0] a, input [63:0] d);
    @(posedge clk_core) #1 smem_hw_req_valid = 1; smem_hw_req_write = 1; smem_hw_req_addr = a; smem_hw_req_wdata = d;
    forever begin @(negedge clk_core); if (smem_hw_req_ready) break; end
    @(posedge clk_core) #1 smem_hw_req_valid = 0;
  endtask
  task automatic smem_hw_wr_stream(input [3:0] a0, input int n, input int na, input [31:0] v0);   // back-to-back HW writes
    @(posedge clk_core) #1 smem_hw_req_valid = 1; smem_hw_req_write = 1;
    for (int i = 0; i < n; i++) begin
      smem_hw_req_addr = 4'(a0 + (i % na)); smem_hw_req_wdata = {~(v0 + i), v0 + i};
      forever begin @(negedge clk_core); if (smem_hw_req_ready) break; end
      @(posedge clk_core) #1;
    end
    smem_hw_req_valid = 0;
  endtask
  task automatic smem_hw_rd(input [3:0] a, output [63:0] d);
    @(posedge clk_core) #1 smem_hw_req_valid = 1; smem_hw_req_write = 0; smem_hw_req_addr = a;
    forever begin @(negedge clk_core); if (smem_hw_req_ready) break; end
    @(posedge clk_core) #1 smem_hw_req_valid = 0;
    forever begin @(negedge clk_core); if (smem_hw_resp_valid) break; end
    d = smem_hw_resp_rdata; @(posedge clk_core);
  endtask

wire dmem_mem_wr_en, dmem_mem_rd_en; wire [3:0] dmem_mem_wr_addr, dmem_mem_rd_addr; wire [63:0] dmem_mem_wdata, dmem_mem_wmask, dmem_mem_rdata;
  logic [63:0] dmem_sram [0:15]; logic [63:0] dmem_q;
  always @(posedge clk_core) begin
    if (dmem_mem_wr_en) dmem_sram[dmem_mem_wr_addr] <= (dmem_sram[dmem_mem_wr_addr] & ~dmem_mem_wmask) | (dmem_mem_wdata & dmem_mem_wmask);
    if (dmem_mem_rd_en) dmem_q <= dmem_sram[dmem_mem_rd_addr];   // read-before-write model: a same-cycle same-address read would see old data
  end
  assign dmem_mem_rdata = dmem_q;
  wire dmem_conc = dmem_mem_wr_en && dmem_mem_rd_en;
  integer dmem_haz = 0; always @(posedge clk_core) if (dmem_mem_wr_en && dmem_mem_rd_en && dmem_mem_wr_addr == dmem_mem_rd_addr) dmem_haz++;
  logic dmem_hw_req_valid = 0, dmem_hw_req_write = 0, dmem_hw_resp_ready = 1; logic [3:0] dmem_hw_req_addr = 0; logic [63:0] dmem_hw_req_wdata = 0; logic [7:0] dmem_hw_req_wstrb = 8'hff;
  wire dmem_hw_req_ready, dmem_hw_resp_valid; wire [63:0] dmem_hw_resp_rdata;
  integer dmem_cc = 0; always @(posedge clk_core) if (dmem_conc) dmem_cc++;
  task automatic dmem_hw_wr(input [3:0] a, input [63:0] d);
    @(posedge clk_core) #1 dmem_hw_req_valid = 1; dmem_hw_req_write = 1; dmem_hw_req_addr = a; dmem_hw_req_wdata = d;
    forever begin @(negedge clk_core); if (dmem_hw_req_ready) break; end
    @(posedge clk_core) #1 dmem_hw_req_valid = 0;
  endtask
  task automatic dmem_hw_wr_stream(input [3:0] a0, input int n, input int na, input [31:0] v0);   // back-to-back HW writes
    @(posedge clk_core) #1 dmem_hw_req_valid = 1; dmem_hw_req_write = 1;
    for (int i = 0; i < n; i++) begin
      dmem_hw_req_addr = 4'(a0 + (i % na)); dmem_hw_req_wdata = {~(v0 + i), v0 + i};
      forever begin @(negedge clk_core); if (dmem_hw_req_ready) break; end
      @(posedge clk_core) #1;
    end
    dmem_hw_req_valid = 0;
  endtask
  task automatic dmem_hw_rd(input [3:0] a, output [63:0] d);
    @(posedge clk_core) #1 dmem_hw_req_valid = 1; dmem_hw_req_write = 0; dmem_hw_req_addr = a;
    forever begin @(negedge clk_core); if (dmem_hw_req_ready) break; end
    @(posedge clk_core) #1 dmem_hw_req_valid = 0;
    forever begin @(negedge clk_core); if (dmem_hw_resp_valid) break; end
    d = dmem_hw_resp_rdata; @(posedge clk_core);
  endtask

wire qmem_mem_a_wr_en, qmem_mem_a_rd_en, qmem_mem_b_wr_en, qmem_mem_b_rd_en; wire [3:0] qmem_mem_a_addr, qmem_mem_b_addr; wire [63:0] qmem_mem_a_wdata, qmem_mem_a_wmask, qmem_mem_a_rdata, qmem_mem_b_wdata, qmem_mem_b_wmask, qmem_mem_b_rdata;
  logic [63:0] qmem_sram [0:15]; logic [63:0] qmem_qa, qmem_qb;
  always @(posedge clk_core) begin
    if (qmem_mem_a_wr_en) qmem_sram[qmem_mem_a_addr] <= (qmem_sram[qmem_mem_a_addr] & ~qmem_mem_a_wmask) | (qmem_mem_a_wdata & qmem_mem_a_wmask);
    if (qmem_mem_b_wr_en) qmem_sram[qmem_mem_b_addr] <= (qmem_sram[qmem_mem_b_addr] & ~qmem_mem_b_wmask) | (qmem_mem_b_wdata & qmem_mem_b_wmask);
    if (qmem_mem_a_rd_en) qmem_qa <= qmem_sram[qmem_mem_a_addr];
    if (qmem_mem_b_rd_en) qmem_qb <= qmem_sram[qmem_mem_b_addr];
  end
  assign qmem_mem_a_rdata = qmem_qa; assign qmem_mem_b_rdata = qmem_qb;
  wire qmem_conc = (qmem_mem_a_wr_en || qmem_mem_a_rd_en) && (qmem_mem_b_wr_en || qmem_mem_b_rd_en);
  integer qmem_haz = 0; always @(posedge clk_core) if ((qmem_mem_a_wr_en || qmem_mem_a_rd_en) && (qmem_mem_b_wr_en || qmem_mem_b_rd_en) && qmem_mem_a_addr == qmem_mem_b_addr && (qmem_mem_a_wr_en || qmem_mem_b_wr_en)) qmem_haz++;
  logic qmem_hw_req_valid = 0, qmem_hw_req_write = 0, qmem_hw_resp_ready = 1; logic [3:0] qmem_hw_req_addr = 0; logic [63:0] qmem_hw_req_wdata = 0; logic [7:0] qmem_hw_req_wstrb = 8'hff;
  wire qmem_hw_req_ready, qmem_hw_resp_valid; wire [63:0] qmem_hw_resp_rdata;
  integer qmem_cc = 0; always @(posedge clk_core) if (qmem_conc) qmem_cc++;
  task automatic qmem_hw_wr(input [3:0] a, input [63:0] d);
    @(posedge clk_core) #1 qmem_hw_req_valid = 1; qmem_hw_req_write = 1; qmem_hw_req_addr = a; qmem_hw_req_wdata = d;
    forever begin @(negedge clk_core); if (qmem_hw_req_ready) break; end
    @(posedge clk_core) #1 qmem_hw_req_valid = 0;
  endtask
  task automatic qmem_hw_wr_stream(input [3:0] a0, input int n, input int na, input [31:0] v0);   // back-to-back HW writes
    @(posedge clk_core) #1 qmem_hw_req_valid = 1; qmem_hw_req_write = 1;
    for (int i = 0; i < n; i++) begin
      qmem_hw_req_addr = 4'(a0 + (i % na)); qmem_hw_req_wdata = {~(v0 + i), v0 + i};
      forever begin @(negedge clk_core); if (qmem_hw_req_ready) break; end
      @(posedge clk_core) #1;
    end
    qmem_hw_req_valid = 0;
  endtask
  task automatic qmem_hw_rd(input [3:0] a, output [63:0] d);
    @(posedge clk_core) #1 qmem_hw_req_valid = 1; qmem_hw_req_write = 0; qmem_hw_req_addr = a;
    forever begin @(negedge clk_core); if (qmem_hw_req_ready) break; end
    @(posedge clk_core) #1 qmem_hw_req_valid = 0;
    forever begin @(negedge clk_core); if (qmem_hw_resp_valid) break; end
    d = qmem_hw_resp_rdata; @(posedge clk_core);
  endtask
  soc7c_fabric dut (.*);
  integer ck = 0, er = 0;
  task automatic check(input string what, input logic [63:0] got, input logic [63:0] exp);
    ck++;
    if (got !== exp) begin er++; $display("FAIL %s: got %h exp %h @%0t", what, got, exp, $time); end
  endtask
  integer bcount = 0, berr = 0; always @(posedge clk_core) if (cpu_bvalid && cpu_bready) begin bcount++; if (cpu_bresp != 0) berr++; end
  // safety monitor: warm reset never asserts while the block has a transaction in flight
  integer viol = 0; always @(posedge clk_core) if (rst_n_core && !dut.sr_wrst_n && dut.u_srst_sr.pend != 0) viol++;
  time t_req, t_wrst, t_extdone; logic wr_prev = 1;
  always @(posedge clk_core) begin
    if (dut.soft_rst_REQ_db_pulse) t_req = $time;
    if (wr_prev && !dut.sr_wrst_n) t_wrst = $time;
    wr_prev <= dut.sr_wrst_n;
    if (sr_EXT_ext_wr_en && sr_EXT_ext_ready) t_extdone = $time;
  end
  task automatic aw(input [31:0] a, input [31:0] d);
    @(posedge clk_core) #1 cpu_awaddr = a; cpu_wdata = d; cpu_awvalid = 1; cpu_wvalid = 1;
    forever begin @(negedge clk_core); if (cpu_awready) break; end
    @(posedge clk_core) #1 cpu_awvalid = 0; cpu_wvalid = 0;
  endtask
  task automatic wr(input [31:0] a, input [31:0] d);
    int b0; b0 = bcount; aw(a, d);
    while (bcount == b0) @(posedge clk_core);
  endtask
  task automatic wrr(input [31:0] a, input [31:0] d, output [1:0] r);   // write, return bresp
    @(posedge clk_core) #1 cpu_awaddr = a; cpu_wdata = d; cpu_awvalid = 1; cpu_wvalid = 1;
    forever begin @(negedge clk_core); if (cpu_awready) break; end
    @(posedge clk_core) #1 cpu_awvalid = 0; cpu_wvalid = 0;
    forever begin @(negedge clk_core); if (cpu_bvalid) break; end
    r = cpu_bresp;
  endtask
  task automatic rd(input [31:0] a, output [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 cpu_araddr = a; cpu_arvalid = 1;
    forever begin @(negedge clk_core); if (cpu_arready) break; end
    @(posedge clk_core) #1 cpu_arvalid = 0;
    forever begin @(negedge clk_core); if (cpu_rvalid) break; end
    d = cpu_rdata; r = cpu_rresp;
  endtask
  localparam [31:0] CFG = 32'h1000, STK = 32'h1004, EXT = 32'h1008, REQ = 32'he000, STS = 32'he004;
  task automatic wait_done();
    logic [31:0] d; logic [1:0] r; int n; n = 0;
    do begin rd(STS, d, r); n++; end while (!d[16] && n < 200);
    check("STATUS.DONE", d[16], 1'b1);
    check("STATUS.BUSY clear", d[0], 1'b0);
  endtask
  logic [31:0] d; logic [1:0] r; int b0; int drain_cyc, ext_hold;
  initial begin
    repeat (5) @(posedge clk_core); rst_n_core = 1; repeat (5) @(posedge clk_core);
    // 1. program, plain soft reset
    wr(CFG, 32'hBEEF_1234); wr(STK, 32'hCAFE_F00D);
    rd(CFG, d, r); check("CFG written", d, 32'hBEEF_1234);
    wr(REQ, 32'h1); wait_done();
    rd(CFG, d, r); check("soft reset: MODE cleared to reset, KEEP (warm_sticky) kept", d, 32'hBEEF_0003);
    rd(STK, d, r); check("soft reset: STICKY register kept", d, 32'hCAFE_F00D);
    check("rresp OK", r, 2'b00);
    // 2. drain: an external write stalls in the block; the request must wait for it; a write issued during drain is held
    wr(CFG, 32'h0000_5555);
    sr_EXT_ext_ready = 0; ext_hold = 40;
    b0 = bcount;
    aw(EXT, 32'h1111_1111);          // in flight (ext_ready low)
    aw(REQ, 32'h1);                  // soft reset request while it is in flight
    aw(CFG, 32'h0000_7777);          // arrives during drain: held, lands after the warm reset
    repeat (ext_hold) @(posedge clk_core);
    check("warm_rst_n still high while the EXT write is in flight", dut.sr_wrst_n, 1'b1);
    check("controller in DRAIN", dut.u_srst_sr.st, 2'd1);
    #1 sr_EXT_ext_ready = 1;
    while (bcount < b0 + 3) @(posedge clk_core);
    repeat (5) @(posedge clk_core);
    check("3 bresps, all OKAY", berr, 0);
    check("warm reset after the in-flight write completed", t_wrst > t_extdone, 1'b1);
    drain_cyc = dut.u_srst_sr.drain_cycles;
    $display("SR drain: request->warm_rst_n %0d cycles (controller DRAIN %0d cycles, EXT stalled %0d cycles)", (t_wrst - t_req) / 1000, drain_cyc, ext_hold);
    check("drain covered the stall", drain_cyc >= ext_hold - 5, 1'b1);
    rd(CFG, d, r); check("write held during drain landed after reset (MODE=7777, KEEP=0)", d, 32'h0000_7777);
    rd(STK, d, r); check("STICKY kept across drained reset", d, 32'hCAFE_F00D);
    rd(STS, d, r); check("DONE", d[16], 1'b1);
    // 3. DFT: test_mode bypasses the warm reset
    wr(CFG, 32'hAAAA_BBBB);
    test_mode = 1; wr(REQ, 32'h1); wait_done();
    rd(CFG, d, r); check("test_mode: warm reset bypassed", d, 32'hAAAA_BBBB);
    test_mode = 0;
    // 4. cold reset clears everything
    rst_n_core = 0; repeat (3) @(posedge clk_core); rst_n_core = 1; repeat (5) @(posedge clk_core);
    rd(CFG, d, r); check("cold reset: CFG to reset", d, 32'h0000_0003);
    rd(STK, d, r); check("cold reset: STICKY to reset", d, 32'h0);
    check("no warm reset with a transaction in flight", viol, 0);
    $display("SR checks=%0d errors=%0d", ck, er);
    mem_test();
    dp_test();
    $finish;
  end
  logic [31:0] rbuf [0:63]; integer rcnt = 0, rb0 = 0; logic [1:0] rrsp [0:63];
  always @(posedge clk_core) if (cpu_rvalid && cpu_rready) begin rbuf[rcnt % 64] <= cpu_rdata; rrsp[rcnt % 64] <= cpu_rresp; rcnt <= rcnt + 1; end
  task automatic rd_burst(input [31:0] b, input int n);   // n back-to-back 32-bit reads (OT 4), results in rbuf[0..n-1]
    int r0; r0 = rcnt;
    @(posedge clk_core) #1 cpu_arvalid = 1;
    for (int i = 0; i < n; i++) begin
      cpu_araddr = b + 4 * i;
      forever begin @(negedge clk_core); if (cpu_arready) break; end
      @(posedge clk_core) #1;
    end
    cpu_arvalid = 0;
    while (rcnt < r0 + n) @(posedge clk_core);
    rb0 = r0;
  endtask
  localparam [31:0] M = 32'h10000, INJ = 32'h10084, CNT = 32'h10088, EST = 32'h1008c, PWR = 32'h10090;
  integer mck = 0, mer = 0;
  task automatic mcheck(input string what, input logic [63:0] got, input logic [63:0] exp);
    mck++;
    if (got !== exp) begin mer++; $display("FAIL MEM %s: got %h exp %h @%0t", what, got, exp, $time); end
  endtask
  task automatic mem_test();
    logic [31:0] d; logic [1:0] r; int ls_seen, n0;
    // normal RW
    wrr(M + 0, 32'h1111_0000, r); wrr(M + 4, 32'h2222_0000, r); mcheck("write OKAY", r, 0);
    rd(M + 0, d, r); mcheck("RW lo", d, 32'h1111_0000); mcheck("rresp OK", r, 0);
    rd(M + 4, d, r); mcheck("RW hi", d, 32'h2222_0000);
    mcheck("check bits stored above the data", sram[0][77:64] != 0, 1'b1);
    // injected single-bit error: corrected, counted, sbe_irq
    wrr(INJ, 32'h1, r); rd(INJ, d, r); mcheck("ECC_INJ armed", d, 32'h1);
    wrr(M + 8, 32'hA5A5_0001, r); wrr(M + 12, 32'h5A5A_0002, r);
    rd(INJ, d, r); mcheck("ECC_INJ one-shot", d, 32'h0);
    mcheck("macro holds a corrupted bit", sram[1][0], 1'b0);
    rd(M + 8, d, r); mcheck("SBE corrected lo", d, 32'hA5A5_0001); mcheck("SBE rresp OK", r, 0);
    rd(M + 12, d, r); mcheck("SBE corrected hi", d, 32'h5A5A_0002);
    rd(CNT, d, r); mcheck("SBE_COUNT = 1", d, 32'h1);
    mcheck("sbe_irq", emem_sbe_irq, 1'b1); mcheck("no dbe_irq", emem_dbe_irq, 1'b0);
    rd(EST, d, r); mcheck("ECC_STATUS SBE", d, 32'h1);
    wrr(EST, 32'h1, r); repeat (2) @(posedge clk_core); mcheck("ECC_STATUS W1C clears sbe_irq", emem_sbe_irq, 1'b0);
    wrr(CNT, 32'h0, r); rd(CNT, d, r); mcheck("SBE_COUNT cleared by write", d, 32'h0);
    // injected double-bit error: SLVERR + dbe_irq
    wrr(INJ, 32'h2, r); wrr(M + 16, 32'hDEAD_0003, r); wrr(M + 20, 32'hBEEF_0004, r);
    rd(M + 16, d, r); mcheck("DBE -> SLVERR", r, 2'b10);
    rd(M + 20, d, r); mcheck("DBE entry stays SLVERR on hit", r, 2'b10);
    mcheck("dbe_irq", emem_dbe_irq, 1'b1);
    rd(EST, d, r); mcheck("ECC_STATUS DBE", d[1], 1'b1);
    rd(CNT, d, r); mcheck("DBE not counted as SBE", d, 32'h0);
    wrr(EST, 32'h3, r);
    // rewrite repairs it
    wrr(M + 16, 32'hDEAD_0005, r); wrr(M + 20, 32'hBEEF_0006, r);
    rd(M + 16, d, r); mcheck("rewrite repairs DBE", {r, d}, {2'b00, 32'hDEAD_0005});
    // partial-strobe write on an ECC memory -> SLVERR, nothing written
    cpu_wstrb = 4'h3; wrr(M + 24, 32'hFFFF_FFFF, r); cpu_wstrb = 4'hf;
    mcheck("partial write -> SLVERR", r, 2'b10);
    // deep sleep / shut down: pins, array SLVERR, CSRs still work
    wrr(M + 24, 32'h3333_0000, r); wrr(M + 28, 32'h4444_0000, r);
    wrr(PWR, 32'h2, r); repeat (4) @(posedge clk_core);
    mcheck("mem_dslp", {emem_mem_sd, emem_mem_dslp, emem_mem_ls}, 3'b010);
    rd(M + 0, d, r); mcheck("DSLP: array read SLVERR", r, 2'b10);
    wrr(M + 0, 32'h9, r); mcheck("DSLP: array write SLVERR", r, 2'b10);
    rd(PWR, d, r); mcheck("DSLP: MEM_PWR readable", {r, d}, {2'b00, 32'h2});
    wrr(PWR, 32'h3, r); repeat (4) @(posedge clk_core);
    mcheck("mem_sd", {emem_mem_sd, emem_mem_dslp, emem_mem_ls}, 3'b100);
    wrr(PWR, 32'h0, r); repeat (4) @(posedge clk_core);
    mcheck("on: pins low", {emem_mem_sd, emem_mem_dslp, emem_mem_ls}, 3'b000);
    rd(M + 24, d, r); mcheck("on again: read after wake (model keeps data)", {r, d}, {2'b00, 32'h3333_0000});
    // light sleep: automatic when idle, transparent wake on access
    wrr(PWR, 32'h1, r); repeat (20) @(posedge clk_core);
    mcheck("LS asserted when idle", emem_mem_ls, 1'b1);
    n0 = n_rd; ls_seen = 0;
    fork
      begin rd(M + 8, d, r); end
      begin repeat (40) begin @(posedge clk_core); if (!emem_mem_ls) ls_seen = 1; end end
    join
    mcheck("LS: read woke the macro and returned data", {r, d}, {2'b00, 32'hA5A5_0001});
    mcheck("LS: SRAM was really read", n_rd > n0, 1'b1);
    mcheck("LS: pin dropped for the access", ls_seen, 1);
    repeat (20) @(posedge clk_core);
    mcheck("LS re-asserted when idle", emem_mem_ls, 1'b1);
    wrr(PWR, 32'h0, r);
    mcheck("no SRAM access while any sleep pin is high", illegal, 0);
    $display("MEM checks=%0d errors=%0d", mck, mer);
  endtask
  integer dck = 0, der = 0;
  task automatic dcheck(input string what, input logic [63:0] got, input logic [63:0] exp);
    dck++;
    if (got !== exp) begin der++; $display("FAIL DP %s: got %h exp %h @%0t", what, got, exp, $time); end
  endtask
  task automatic smem_test(output int cyc, output int conc);
    logic [63:0] q; logic [31:0] d; logic [1:0] r; int t0, c0, bad, ok_old, ok_new; logic [31:0] lo; logic [31:0] seen [0:7];
    for (int e = 0; e < 16; e++) smem_hw_wr(4'(e), {~(32'hA000 + e), 32'hA000 + e});
    repeat (5) @(posedge clk_core);
    t0 = $time / 1000; c0 = smem_cc;
    fork
      smem_hw_wr_stream(4'd8, 64, 8, 32'hB000);
      rd_burst(32'h20000, 16);
    join
    cyc = $time / 1000 - t0; conc = smem_cc - c0;
    bad = 0;
    for (int i = 0; i < 16; i++) if (rbuf[(rb0 + i) % 64] !== ((i % 2) ? 32'(~(32'hA000 + i / 2)) : 32'(32'hA000 + i / 2)) || rrsp[(rb0 + i) % 64] != 0) bad++;
    dcheck("smem: SW reads during HW writes: 0 corrupted words", bad, 0);
    bad = 0;
    for (int j = 0; j < 8; j++) begin smem_hw_rd(4'(8 + j), q); if (q !== {~(32'(32'hB000 + 56 + j)), 32'(32'hB000 + 56 + j)}) bad++; end
    dcheck("smem: HW read-back of the last HW writes", bad, 0);
    // hazard 1: HW keeps writing entry 5 while SW reads it: every value is a real write, the last read is the newest value
    bad = 0;
    fork
      smem_hw_wr_stream(4'd5, 32, 1, 32'hC000);
      for (int k = 0; k < 8; k++) begin rd(32'h20000 + 40, d, r); if (!(d == 32'hA005 || (d >= 32'hC000 && d < 32'hC020))) bad++; end
    join
    dcheck("smem: hazard SW read vs HW write: only written values", bad, 0);
    rd(32'h20000 + 40, d, r); dcheck("smem: no stale data after HW write burst (lo)", d, 32'hC01F);
    rd(32'h20000 + 44, d, r); dcheck("smem: no stale data after HW write burst (hi)", d, 32'(~32'hC01F));
    // hazard 2: SW rewrites entry 6 while HW reads it: HW only ever sees whole entries (old or new)
    bad = 0; ok_old = 0; ok_new = 0;
    fork
      begin wr(32'h20000 + 48, 32'hD006); wr(32'h20000 + 52, ~32'hD006); end
      for (int k = 0; k < 12; k++) begin smem_hw_rd(4'd6, q);
        if (q === {~32'hA006, 32'hA006}) ok_old++; else if (q === {~32'hD006, 32'hD006}) ok_new++; else bad++; end
    join
    smem_hw_rd(4'd6, q);
    dcheck("smem: hazard SW write vs HW read: whole entries only", bad, 0);
    dcheck("smem: HW sees the SW write afterwards", q, {~32'hD006, 32'hD006});
  endtask
  task automatic dmem_test(output int cyc, output int conc);
    logic [63:0] q; logic [31:0] d; logic [1:0] r; int t0, c0, bad, ok_old, ok_new; logic [31:0] lo; logic [31:0] seen [0:7];
    for (int e = 0; e < 16; e++) dmem_hw_wr(4'(e), {~(32'hA000 + e), 32'hA000 + e});
    repeat (5) @(posedge clk_core);
    t0 = $time / 1000; c0 = dmem_cc;
    fork
      dmem_hw_wr_stream(4'd8, 64, 8, 32'hB000);
      rd_burst(32'h30000, 16);
    join
    cyc = $time / 1000 - t0; conc = dmem_cc - c0;
    bad = 0;
    for (int i = 0; i < 16; i++) if (rbuf[(rb0 + i) % 64] !== ((i % 2) ? 32'(~(32'hA000 + i / 2)) : 32'(32'hA000 + i / 2)) || rrsp[(rb0 + i) % 64] != 0) bad++;
    dcheck("dmem: SW reads during HW writes: 0 corrupted words", bad, 0);
    bad = 0;
    for (int j = 0; j < 8; j++) begin dmem_hw_rd(4'(8 + j), q); if (q !== {~(32'(32'hB000 + 56 + j)), 32'(32'hB000 + 56 + j)}) bad++; end
    dcheck("dmem: HW read-back of the last HW writes", bad, 0);
    // hazard 1: HW keeps writing entry 5 while SW reads it: every value is a real write, the last read is the newest value
    bad = 0;
    fork
      dmem_hw_wr_stream(4'd5, 32, 1, 32'hC000);
      for (int k = 0; k < 8; k++) begin rd(32'h30000 + 40, d, r); if (!(d == 32'hA005 || (d >= 32'hC000 && d < 32'hC020))) bad++; end
    join
    dcheck("dmem: hazard SW read vs HW write: only written values", bad, 0);
    rd(32'h30000 + 40, d, r); dcheck("dmem: no stale data after HW write burst (lo)", d, 32'hC01F);
    rd(32'h30000 + 44, d, r); dcheck("dmem: no stale data after HW write burst (hi)", d, 32'(~32'hC01F));
    // hazard 2: SW rewrites entry 6 while HW reads it: HW only ever sees whole entries (old or new)
    bad = 0; ok_old = 0; ok_new = 0;
    fork
      begin wr(32'h30000 + 48, 32'hD006); wr(32'h30000 + 52, ~32'hD006); end
      for (int k = 0; k < 12; k++) begin dmem_hw_rd(4'd6, q);
        if (q === {~32'hA006, 32'hA006}) ok_old++; else if (q === {~32'hD006, 32'hD006}) ok_new++; else bad++; end
    join
    dmem_hw_rd(4'd6, q);
    dcheck("dmem: hazard SW write vs HW read: whole entries only", bad, 0);
    dcheck("dmem: HW sees the SW write afterwards", q, {~32'hD006, 32'hD006});
  endtask
  task automatic qmem_test(output int cyc, output int conc);
    logic [63:0] q; logic [31:0] d; logic [1:0] r; int t0, c0, bad, ok_old, ok_new; logic [31:0] lo; logic [31:0] seen [0:7];
    for (int e = 0; e < 16; e++) qmem_hw_wr(4'(e), {~(32'hA000 + e), 32'hA000 + e});
    repeat (5) @(posedge clk_core);
    t0 = $time / 1000; c0 = qmem_cc;
    fork
      qmem_hw_wr_stream(4'd8, 64, 8, 32'hB000);
      rd_burst(32'h40000, 16);
    join
    cyc = $time / 1000 - t0; conc = qmem_cc - c0;
    bad = 0;
    for (int i = 0; i < 16; i++) if (rbuf[(rb0 + i) % 64] !== ((i % 2) ? 32'(~(32'hA000 + i / 2)) : 32'(32'hA000 + i / 2)) || rrsp[(rb0 + i) % 64] != 0) bad++;
    dcheck("qmem: SW reads during HW writes: 0 corrupted words", bad, 0);
    bad = 0;
    for (int j = 0; j < 8; j++) begin qmem_hw_rd(4'(8 + j), q); if (q !== {~(32'(32'hB000 + 56 + j)), 32'(32'hB000 + 56 + j)}) bad++; end
    dcheck("qmem: HW read-back of the last HW writes", bad, 0);
    // hazard 1: HW keeps writing entry 5 while SW reads it: every value is a real write, the last read is the newest value
    bad = 0;
    fork
      qmem_hw_wr_stream(4'd5, 32, 1, 32'hC000);
      for (int k = 0; k < 8; k++) begin rd(32'h40000 + 40, d, r); if (!(d == 32'hA005 || (d >= 32'hC000 && d < 32'hC020))) bad++; end
    join
    dcheck("qmem: hazard SW read vs HW write: only written values", bad, 0);
    rd(32'h40000 + 40, d, r); dcheck("qmem: no stale data after HW write burst (lo)", d, 32'hC01F);
    rd(32'h40000 + 44, d, r); dcheck("qmem: no stale data after HW write burst (hi)", d, 32'(~32'hC01F));
    // hazard 2: SW rewrites entry 6 while HW reads it: HW only ever sees whole entries (old or new)
    bad = 0; ok_old = 0; ok_new = 0;
    fork
      begin wr(32'h40000 + 48, 32'hD006); wr(32'h40000 + 52, ~32'hD006); end
      for (int k = 0; k < 12; k++) begin qmem_hw_rd(4'd6, q);
        if (q === {~32'hA006, 32'hA006}) ok_old++; else if (q === {~32'hD006, 32'hD006}) ok_new++; else bad++; end
    join
    qmem_hw_rd(4'd6, q);
    dcheck("qmem: hazard SW write vs HW read: whole entries only", bad, 0);
    dcheck("qmem: HW sees the SW write afterwards", q, {~32'hD006, 32'hD006});
  endtask
  task automatic dp_test();
    int c1, k1, c2, k2, c3, k3;
    smem_test(c1, k1); dmem_test(c2, k2); qmem_test(c3, k3);
    $display("DP phase (16 SW reads || 64 HW writes): 1RW %0d cycles, %0d dual-issue cycles; 1R1W %0d cycles, %0d dual-issue cycles; 2RW %0d cycles, %0d dual-issue cycles", c1, k1, c2, k2, c3, k3);
    dcheck("1R1W dual-issues", k2 > 0, 1'b1); dcheck("2RW dual-issues", k3 > 0, 1'b1);
    dcheck("1R1W faster than 1RW", c2 < c1, 1'b1); dcheck("2RW faster than 1RW", c3 < c1, 1'b1);
    dcheck("no same-entry read/write on the two 1R1W ports", dmem_haz, 0);
    dcheck("no same-entry conflict on the two 2RW ports", qmem_haz, 0);
    $display("DP checks=%0d errors=%0d", dck, der);
  endtask
  initial begin #20000000; $display("TIMEOUT"); $display("SR checks=%0d errors=%0d", ck, er + 1); $finish; end
endmodule
