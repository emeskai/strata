// Self-checking testbench for examples/soc5 (Phase 5A). Hand-written, generic; drives the generated fabric.
// External registers (0-wait + multi-cycle, async periph clock), external region (stalls, power isolation),
// 100-bit coalescing memory window, REG-2..6 + side effects, composite pe[0..3] array, Discovery ID ROM.
`timescale 1ps/1ps
`ifndef IDH_LO
`define IDH_LO 32'h0
`define IDH_HI 32'h0
`endif
module tb_soc5;
  logic clk_core = 0, clk_periph = 0, rst_n_core = 0, rst_n_periph = 0, pwr_on_pd_ext = 1;
  always #250 clk_core = ~clk_core;
  initial begin #137; forever #1000 clk_periph = ~clk_periph; end
  integer errors = 0, checks = 0;
  logic [31:0] host_awaddr = 0, host_wdata = 0, host_araddr = 0; logic [3:0] host_wstrb = 4'hf;
  logic host_awvalid = 0, host_wvalid = 0, host_bready = 0, host_arvalid = 0, host_rready = 0;
  wire host_awready, host_wready, host_bvalid, host_arready, host_rvalid; wire [1:0] host_bresp, host_rresp; wire [31:0] host_rdata;
  logic [31:0] mcu_paddr = 0, mcu_pwdata = 0; logic [3:0] mcu_pstrb = 4'hf; logic mcu_psel = 0, mcu_penable = 0, mcu_pwrite = 0;
  wire [31:0] mcu_prdata; wire mcu_pready, mcu_pslverr;
  // regs hw side
  logic regs_STATUS_IRQ_hw_we = 0; logic [3:0] regs_STATUS_IRQ_hw_wdata = 0;
  logic regs_EVT_COUNT_hw_we = 0; logic [7:0] regs_EVT_COUNT_hw_wdata = 0;
  wire [7:0] regs_CFG_GAIN_q; wire regs_CFG_GAIN_swmod; wire [3:0] regs_CFG_SET_q;
  wire [7:0] regs_HWREG_V_q; logic regs_HWREG_V_hw_we = 0; logic [7:0] regs_HWREG_V_hw_wdata = 0;
  wire [63:0] regs_TS64_q; logic regs_TS64_hw_we = 0; logic [63:0] regs_TS64_hw_wdata = 0;
  wire regs_DB_db_pulse; wire [31:0] regs_DB_db_data;
  // external registers
  wire xregs_EXT0_ext_wr_en, xregs_EXT0_ext_rd_en, xregs_EXT1_ext_wr_en, xregs_EXT1_ext_rd_en;
  wire [31:0] xregs_EXT0_ext_wr_data, xregs_EXT1_ext_wr_data; wire [3:0] xregs_EXT0_ext_wr_strb, xregs_EXT1_ext_wr_strb;
  logic [31:0] xregs_EXT0_ext_rd_data, xregs_EXT1_ext_rd_data; logic xregs_EXT0_ext_rd_valid, xregs_EXT1_ext_rd_valid = 0;
  logic xregs_EXT0_ext_ready, xregs_EXT1_ext_ready = 0;
  // external region
  wire xreg_region_ext_req_valid, xreg_region_ext_req_write, xreg_region_ext_resp_ready; wire [31:0] xreg_region_ext_req_addr, xreg_region_ext_req_wdata;
  wire [3:0] xreg_region_ext_req_wstrb; logic xreg_region_ext_req_ready = 0, xreg_region_ext_resp_valid = 0, xreg_region_ext_resp_err = 0;
  logic [31:0] xreg_region_ext_resp_rdata = 0;
  // memories
  wire wmem_mem_wr_en, wmem_mem_rd_en; wire [3:0] wmem_mem_addr; wire [99:0] wmem_mem_wdata, wmem_mem_wmask; logic [99:0] wmem_mem_rdata; logic wmem_mem_rvalid = 0;
  wire pe0_ctrl_GO_db_pulse; wire [31:0] pe0_ctrl_GO_db_data; wire pe0_mem_mem_wr_en, pe0_mem_mem_rd_en; wire [2:0] pe0_mem_mem_addr; wire [71:0] pe0_mem_mem_wdata, pe0_mem_mem_wmask; logic [71:0] pe0_mem_mem_rdata; logic pe0_mem_mem_rvalid = 0;
  logic [71:0] pesram0 [0:7]; integer pew0 = 0, per0 = 0, pego0 = 0;
  always @(posedge clk_core) begin pe0_mem_mem_rvalid <= 0; if (pe0_ctrl_GO_db_pulse) pego0++;
    if (pe0_mem_mem_wr_en) begin pew0++; for (int b = 0; b < 72; b++) if (pe0_mem_mem_wmask[b]) pesram0[pe0_mem_mem_addr][b] <= pe0_mem_mem_wdata[b]; end
    if (pe0_mem_mem_rd_en) begin per0++; pe0_mem_mem_rdata <= pesram0[pe0_mem_mem_addr]; pe0_mem_mem_rvalid <= 1; end end
  wire pe1_ctrl_GO_db_pulse; wire [31:0] pe1_ctrl_GO_db_data; wire pe1_mem_mem_wr_en, pe1_mem_mem_rd_en; wire [2:0] pe1_mem_mem_addr; wire [71:0] pe1_mem_mem_wdata, pe1_mem_mem_wmask; logic [71:0] pe1_mem_mem_rdata; logic pe1_mem_mem_rvalid = 0;
  logic [71:0] pesram1 [0:7]; integer pew1 = 0, per1 = 0, pego1 = 0;
  always @(posedge clk_core) begin pe1_mem_mem_rvalid <= 0; if (pe1_ctrl_GO_db_pulse) pego1++;
    if (pe1_mem_mem_wr_en) begin pew1++; for (int b = 0; b < 72; b++) if (pe1_mem_mem_wmask[b]) pesram1[pe1_mem_mem_addr][b] <= pe1_mem_mem_wdata[b]; end
    if (pe1_mem_mem_rd_en) begin per1++; pe1_mem_mem_rdata <= pesram1[pe1_mem_mem_addr]; pe1_mem_mem_rvalid <= 1; end end
  wire pe2_ctrl_GO_db_pulse; wire [31:0] pe2_ctrl_GO_db_data; wire pe2_mem_mem_wr_en, pe2_mem_mem_rd_en; wire [2:0] pe2_mem_mem_addr; wire [71:0] pe2_mem_mem_wdata, pe2_mem_mem_wmask; logic [71:0] pe2_mem_mem_rdata; logic pe2_mem_mem_rvalid = 0;
  logic [71:0] pesram2 [0:7]; integer pew2 = 0, per2 = 0, pego2 = 0;
  always @(posedge clk_core) begin pe2_mem_mem_rvalid <= 0; if (pe2_ctrl_GO_db_pulse) pego2++;
    if (pe2_mem_mem_wr_en) begin pew2++; for (int b = 0; b < 72; b++) if (pe2_mem_mem_wmask[b]) pesram2[pe2_mem_mem_addr][b] <= pe2_mem_mem_wdata[b]; end
    if (pe2_mem_mem_rd_en) begin per2++; pe2_mem_mem_rdata <= pesram2[pe2_mem_mem_addr]; pe2_mem_mem_rvalid <= 1; end end
  wire pe3_ctrl_GO_db_pulse; wire [31:0] pe3_ctrl_GO_db_data; wire pe3_mem_mem_wr_en, pe3_mem_mem_rd_en; wire [2:0] pe3_mem_mem_addr; wire [71:0] pe3_mem_mem_wdata, pe3_mem_mem_wmask; logic [71:0] pe3_mem_mem_rdata; logic pe3_mem_mem_rvalid = 0;
  logic [71:0] pesram3 [0:7]; integer pew3 = 0, per3 = 0, pego3 = 0;
  always @(posedge clk_core) begin pe3_mem_mem_rvalid <= 0; if (pe3_ctrl_GO_db_pulse) pego3++;
    if (pe3_mem_mem_wr_en) begin pew3++; for (int b = 0; b < 72; b++) if (pe3_mem_mem_wmask[b]) pesram3[pe3_mem_mem_addr][b] <= pe3_mem_mem_wdata[b]; end
    if (pe3_mem_mem_rd_en) begin per3++; pe3_mem_mem_rdata <= pesram3[pe3_mem_mem_addr]; pe3_mem_mem_rvalid <= 1; end end
  soc5_fabric dut (.*);
  task automatic check(input string what, input logic [127:0] got, input logic [127:0] exp);
    checks++;
    if (got !== exp) begin errors++; $display("FAIL %s: got %h exp %h @%0t", what, got, exp, $time); end
  endtask
  task automatic host_wr(input [31:0] a, input [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 host_awaddr = a; host_wdata = d; host_awvalid = 1; host_wvalid = 1; host_bready = 1;
    forever begin @(negedge clk_core); if (host_awready) break; end @(posedge clk_core) #1 host_awvalid = 0; host_wvalid = 0;
    forever begin @(negedge clk_core); if (host_bvalid) break; end r = host_bresp; @(posedge clk_core) #1 host_bready = 0;
  endtask
  task automatic host_rd(input [31:0] a, output [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 host_araddr = a; host_arvalid = 1; host_rready = 1;
    forever begin @(negedge clk_core); if (host_arready) break; end @(posedge clk_core) #1 host_arvalid = 0;
    forever begin @(negedge clk_core); if (host_rvalid) break; end d = host_rdata; r = host_rresp; @(posedge clk_core) #1 host_rready = 0;
  endtask
  task automatic mcu(input logic w, input [31:0] a, input [31:0] d, output [31:0] q, output logic e);
    @(posedge clk_core) #1 mcu_paddr = a; mcu_pwrite = w; mcu_pwdata = d; mcu_psel = 1; mcu_penable = 0;
    @(posedge clk_core) #1 mcu_penable = 1;
    forever begin @(negedge clk_core); if (mcu_pready) break; end q = mcu_prdata; e = mcu_pslverr;
    @(posedge clk_core) #1 mcu_psel = 0; mcu_penable = 0;
  endtask
  // ---- monitors / models
  integer db_cnt = 0, db_run = 0, db_max = 0, swmod_cnt = 0; logic seen12 = 0; logic [31:0] db_last = 0;
  always @(posedge clk_core) begin
    if (regs_DB_db_pulse) begin db_cnt++; db_run++; db_last = regs_DB_db_data; if (db_run > db_max) db_max = db_run; end else db_run = 0;
    if (regs_CFG_GAIN_swmod) swmod_cnt++;
    if (regs_HWREG_V_q == 8'h12) seen12 = 1;
  end
  // EXT0: 0-wait (ready and read data in the same cycle); EXT1: multi-cycle (accept after 3 cycles, data 4 cycles later)
  logic [31:0] ext0 = 0, ext1 = 0; integer e0w = 0, e0r = 0, e1w = 0, e1r = 0, e1stall = 0, e1wait = 0, e1rd = -1;
  assign xregs_EXT0_ext_ready = 1'b1; assign xregs_EXT0_ext_rd_valid = 1'b1; assign xregs_EXT0_ext_rd_data = ext0;
  always @(posedge clk_periph) begin
    if (xregs_EXT0_ext_wr_en) begin ext0 <= xregs_EXT0_ext_wr_data; e0w++; end
    if (xregs_EXT0_ext_rd_en) e0r++;
    xregs_EXT1_ext_ready <= 0; xregs_EXT1_ext_rd_valid <= 0;
    if ((xregs_EXT1_ext_wr_en || xregs_EXT1_ext_rd_en) && !xregs_EXT1_ext_ready) begin
      e1wait++; if (e1wait == 3) begin xregs_EXT1_ext_ready <= 1; e1wait = 0; end else e1stall++;
    end
    if (xregs_EXT1_ext_wr_en && xregs_EXT1_ext_ready) begin ext1 <= xregs_EXT1_ext_wr_data; e1w++; end
    if (xregs_EXT1_ext_rd_en && xregs_EXT1_ext_ready) begin e1r++; e1rd = 4; end
    if (e1rd > 0) begin e1rd--; if (e1rd == 0) begin xregs_EXT1_ext_rd_valid <= 1; xregs_EXT1_ext_rd_data <= ext1; e1rd = -1; end end
  end
  // external region: request ready every other cycle, responses 5 cycles later (in order)
  logic [31:0] rmem [0:1023]; logic [32:0] rq [$]; logic [32:0] rh; integer rcnt = 0, rstall = 0, rdel = 0;
  always @(posedge clk_core) begin
    xreg_region_ext_req_ready <= ~xreg_region_ext_req_ready;
    if (xreg_region_ext_req_valid && !xreg_region_ext_req_ready) rstall++;
    if (xreg_region_ext_req_valid && xreg_region_ext_req_ready) begin
      rcnt++;
      if (xreg_region_ext_req_write) rmem[xreg_region_ext_req_addr[11:2]] <= xreg_region_ext_req_wdata;
      rq.push_back({xreg_region_ext_req_addr[11:2] == 10'h3ff, xreg_region_ext_req_write ? 32'd0 : rmem[xreg_region_ext_req_addr[11:2]]});
    end
    if (xreg_region_ext_resp_valid && xreg_region_ext_resp_ready) begin xreg_region_ext_resp_valid <= 0; void'(rq.pop_front()); rdel = 0; end
    else if (!xreg_region_ext_resp_valid && rq.size() > 0) begin rdel++; if (rdel >= 5) begin
      rh = rq[0]; xreg_region_ext_resp_valid <= 1; xreg_region_ext_resp_rdata <= rh[31:0]; xreg_region_ext_resp_err <= rh[32]; end end
  end
  // 100-bit SRAM
  logic [99:0] wsram [0:15]; integer ww = 0, wr = 0, wstall = 0;
  always @(posedge clk_core) begin
    wmem_mem_rvalid <= 0;
    if (wmem_mem_wr_en) begin ww++; for (int b = 0; b < 100; b++) if (wmem_mem_wmask[b]) wsram[wmem_mem_addr][b] <= wmem_mem_wdata[b]; end
    if (wmem_mem_rd_en) begin wr++; wmem_mem_rdata <= wsram[wmem_mem_addr]; wmem_mem_rvalid <= 1; end
    if (dut.u_mem_wmem.req_valid && !dut.u_mem_wmem.req_ready && dut.u_mem_wmem.req_data[68]) wstall++;
  end
  logic [31:0] q; logic [1:0] r; logic e; logic [99:0] pay; logic [71:0] p72; integer n0, n1, s0;
  initial begin #400000000; $display("FAIL: HANG watchdog"); $fatal(1); end
  initial begin
    for (int i = 0; i < 16; i++) wsram[i] = '0;
    for (int i = 0; i < 1024; i++) rmem[i] = '0;
    for (int i = 0; i < 8; i++) begin pesram0[i] = '0; pesram1[i] = '0; pesram2[i] = '0; pesram3[i] = '0; end
    repeat (4) @(posedge clk_core); rst_n_core = 1; rst_n_periph = 1;
    repeat (10) @(posedge clk_periph);
    // ---- R1 lock_by + enum field
    host_wr(32'h0, 32'h10, r); host_rd(32'h0, q, r); check("CTRL MODE=run", q, 32'h10);
    host_wr(32'h0, 32'h21, r); host_rd(32'h0, q, r); check("CTRL lock+mode same write", q, 32'h21);
    host_wr(32'h0, 32'h31, r); host_rd(32'h0, q, r); check("lock_by: MODE write ignored while LOCK=1", q, 32'h21);
    host_wr(32'h0, 32'h10, r); host_rd(32'h0, q, r); check("unlock (MODE still locked this write)", q, 32'h20);
    host_wr(32'h0, 32'h10, r); host_rd(32'h0, q, r); check("MODE writable after unlock", q, 32'h10);
    // ---- R2 write-once
    host_wr(32'h4, 32'hAAAA, r); host_wr(32'h4, 32'h5555, r); host_rd(32'h4, q, r); check("write_once sticks", q, 32'hAAAA);
    // ---- R3 w1c + hw_wins
    @(posedge clk_core) #1 regs_STATUS_IRQ_hw_we = 1; regs_STATUS_IRQ_hw_wdata = 4'hF; @(posedge clk_core) #1 regs_STATUS_IRQ_hw_we = 0;
    host_rd(32'h8, q, r); check("hw set IRQ", q, 32'hF);
    host_wr(32'h8, 32'h5, r); host_rd(32'h8, q, r); check("w1c clears written 1s", q, 32'hA);
    regs_STATUS_IRQ_hw_we = 1; regs_STATUS_IRQ_hw_wdata = 4'hA;
    host_wr(32'h8, 32'hA, r); regs_STATUS_IRQ_hw_we = 0; host_rd(32'h8, q, r); check("hw_wins over simultaneous w1c", q, 32'hA);
    host_wr(32'h8, 32'hA, r); host_rd(32'h8, q, r); check("w1c after hw released", q, 32'h0);
    // ---- R4 rclr
    @(posedge clk_core) #1 regs_EVT_COUNT_hw_we = 1; regs_EVT_COUNT_hw_wdata = 8'h33; @(posedge clk_core) #1 regs_EVT_COUNT_hw_we = 0;
    host_rd(32'hc, q, r); check("rclr first read", q, 32'h33); host_rd(32'hc, q, r); check("rclr second read 0", q, 32'h0);
    // ---- R5 swmod + w1s + hw outputs
    host_wr(32'h10, 32'h5A, r); check("swmod pulses", swmod_cnt, 1); check("GAIN q", regs_CFG_GAIN_q, 8'h5A);
    host_wr(32'h10, 32'h15A, r); host_wr(32'h10, 32'h25A, r); host_rd(32'h10, q, r); check("w1s accumulates", q, 32'h35A); check("SET q", regs_CFG_SET_q, 4'h3);
    // ---- R6 sw_wins
    regs_HWREG_V_hw_we = 1; regs_HWREG_V_hw_wdata = 8'h77; repeat (2) @(posedge clk_core);
    host_wr(32'h14, 32'h12, r); check("sw_wins: sw value visible on q while hw_we held", seen12, 1);
    host_rd(32'h14, q, r); check("hw overwrites after", q, 32'h77); regs_HWREG_V_hw_we = 0;
    // ---- R7 64-bit atomic
    @(posedge clk_core) #1 regs_TS64_hw_we = 1; regs_TS64_hw_wdata = 64'h1111_1111_2222_2222; @(posedge clk_core) #1 regs_TS64_hw_we = 0;
    host_rd(32'h18, q, r); check("TS64 LO", q, 32'h2222_2222);
    @(posedge clk_core) #1 regs_TS64_hw_we = 1; regs_TS64_hw_wdata = 64'h3333_3333_4444_4444; @(posedge clk_core) #1 regs_TS64_hw_we = 0;
    host_rd(32'h1c, q, r); check("TS64 HI from shadow (atomic read)", q, 32'h1111_1111);
    host_wr(32'h18, 32'hAAAA_0000, r); check("TS64 LO write staged only", regs_TS64_q, 64'h3333_3333_4444_4444);
    host_wr(32'h1c, 32'h0000_BBBB, r); check("TS64 HI write commits 64 bits", regs_TS64_q, 64'h0000_BBBB_AAAA_0000);
    // ---- R8 doorbell
    host_wr(32'h20, 32'hD00D, r); repeat (2) @(posedge clk_core);
    check("doorbell 1 pulse", db_cnt, 1); check("doorbell pulse width 1 cycle", db_max, 1); check("doorbell data", db_last, 32'hD00D);
    host_rd(32'h20, q, r); check("doorbell reads 0", q, 0);
    $display("T1 regs done");
    // ---- external registers (async periph clock)
    host_rd(32'h1000, q, r); check("xregs LOCAL reset", q, 32'h1234);
    host_wr(32'h1004, 32'hE0E0, r); check("EXT0 0-wait write resp", r, 0); host_rd(32'h1004, q, r); check("EXT0 read", q, 32'hE0E0);
    host_wr(32'h1008, 32'hE1E1, r); check("EXT1 multi-cycle write resp", r, 0); host_rd(32'h1008, q, r); check("EXT1 multi-cycle read", q, 32'hE1E1);
    host_wr(32'h1008, 32'h0F0F, r); host_rd(32'h1008, q, r); check("EXT1 second write/read", q, 32'h0F0F);
    check("EXT0 wr handshakes", e0w, 1); check("EXT0 rd handshakes", e0r, 1); check("EXT1 wr handshakes", e1w, 2); check("EXT1 rd handshakes", e1r, 2);
    check("EXT1 stalled cycles seen", e1stall >= 8, 1);
    $display("T2 external regs done e0w=%0d e0r=%0d e1w=%0d e1r=%0d e1stall=%0d", e0w, e0r, e1w, e1r, e1stall);
    // ---- external region
    host_wr(32'h2010, 32'hCAFE_0001, r); check("region write resp", r, 0); host_rd(32'h2010, q, r); check("region read", q, 32'hCAFE_0001);
    host_rd(32'h2FFC, q, r); check("region ext_resp_err -> SLVERR", r, 2);
    pwr_on_pd_ext = 0; repeat (4) @(posedge clk_core);
    host_rd(32'h2010, q, r); check("region powered off -> SLVERR", r, 2);
    pwr_on_pd_ext = 1; repeat (8) @(posedge clk_core);
    host_rd(32'h2010, q, r); check("region after power-on", r, 0); check("region data retained in external", q, 32'hCAFE_0001);
    check("region stall cycles seen", rstall > 0, 1);
    $display("T3 external region done reqs=%0d stalls=%0d", rcnt, rstall);
    // ---- 100-bit memory window, stride 16 B
    pay = {4'h9, 32'hCAFE_F00D, 32'h1234_5678, 32'h89AB_CDEF};
    n0 = ww; s0 = wstall;
    for (int k = 0; k < 4; k++) host_wr(32'h4000 + 3 * 16 + 4 * k, 32'(pay >> (32 * k)), r);
    check("M: 4 sub-word writes -> exactly 1 wide SRAM write", ww - n0, 1);
    check("M: exact 100-bit payload at entry 3", wsram[3], pay); check("M: entry 2/4 untouched", wsram[2] | wsram[4], 0);
    check("M: zero coalescer write stalls", wstall - s0, 0);
    n1 = wr;
    for (int k = 0; k < 4; k++) begin host_rd(32'h4000 + 3 * 16 + 4 * k, q, r); check("M: read sub-word", q, k == 3 ? 32'h9 : 32'(pay >> (32 * k))); end
    check("M: 4 sub-word reads -> exactly 1 wide SRAM read", wr - n1, 1);
    host_rd(32'h4000 + 5 * 16 + 12, q, r); check("M: bits above width_bits read 0", q, 0);
    n0 = ww; host_wr(32'h4000 + 7 * 16 + 4, 32'h5555_AAAA, r); check("M: partial write held in staging", ww - n0, 0);
    host_wr(32'h4000 + 2 * 16 + 0, 32'h42, r); check("M: entry switch flushes partial entry", wsram[7][63:32], 32'h5555_AAAA);
    check("M: flush wrote only dirty bits", {wsram[7][99:64], wsram[7][31:0]}, 0);
    mcu(1'b0, 32'h4000 + 3 * 16 + 8, 0, q, e); check("M: mcu (APB) reads coalesced data", q, 32'hCAFE_F00D);
    $display("T4 memory done ww=%0d wr=%0d wstall=%0d", ww, wr, wstall);
    // ---- composite pe[0..3]: base(pe[i].sub) = 0x10000 + i*0x200 + sub_offset
    for (int i = 0; i < 4; i++) begin host_rd(32'h10000 + i * 32'h200, q, r); check("pe[i].ctrl.CFG reset", q, 32'h5); end
    for (int i = 0; i < 4; i++) host_wr(32'h10000 + i * 32'h200, 32'h100 + i, r);
    for (int i = 0; i < 4; i++) begin host_rd(32'h10000 + i * 32'h200, q, r); check("pe[i].ctrl.CFG", q, 32'h100 + i); end
    for (int i = 0; i < 4; i++) host_wr(32'h10004 + i * 32'h200, 32'h1, r);
    check("pe GO doorbells", {pego0, pego1, pego2, pego3}, {32'd1, 32'd1, 32'd1, 32'd1});
    for (int i = 0; i < 4; i++) for (int k = 0; k < 3; k++) host_wr(32'h10100 + i * 32'h200 + 5 * 16 + 4 * k, 32'hA0 + 16 * i + k, r);
    check("pe mem: 3 sub-words -> 1 wide write per PE", {pew0, pew1, pew2, pew3}, {32'd1, 32'd1, 32'd1, 32'd1});
    check("pe0 mem payload", pesram0[5], {8'hA2, 32'hA1, 32'hA0}); check("pe3 mem payload", pesram3[5], {8'hD2, 32'hD1, 32'hD0});
    host_rd(32'h10100 + 2 * 32'h200 + 5 * 16 + 4, q, r); check("pe2 mem read", q, 32'hC1);
    $display("T5 composite pe done");
    // ---- ID ROM
    host_rd(32'hF000, q, r); check("IDROM MAGIC", q, 32'h4643_4944);
    host_rd(32'hF004, q, r); check("IDROM SCHEMA", q, 32'h0005_0001);
    host_rd(32'hF008, q, r); check("IDROM HASH_LO", q, `IDH_LO);
    host_rd(32'hF00C, q, r); check("IDROM HASH_HI", q, `IDH_HI);
    host_rd(32'hF014, q, r); check("IDROM TILE_MASK", q, 32'hF);
    host_rd(32'hF018, q, r); check("IDROM MAP_REVISION", q, 32'd3);
    host_wr(32'hF018, 32'h99, r); host_rd(32'hF018, q, r); check("IDROM read-only", q, 32'd3);
    mcu(1'b0, 32'hF000, 0, q, e); check("IDROM visible to mcu", q, 32'h4643_4944);
    $display("T6 id rom done");
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d of %0d checks", errors, checks);
    $finish;
  end
endmodule
