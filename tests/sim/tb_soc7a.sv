// Self-checking testbench for examples/soc7a (Phase 7A). Hand-written, generic; drives the generated fabric.
// Four groups, each with its own check counter (printed at the end):
//   SEC  widened bundle (64-bit AxADDR aperture, AxPROT, AxID echo), secure / privileged blocks, on_deny
//        slverr / raz_wi / decerr, runtime lock-until-reset firewall
//   TO   per-leaf timeouts: external region that accepts and never answers, a synchronous and an asynchronous APB
//        leaf with pready stuck low; SLVERR, late-response drain, no deadlock, fault capture + fault_irq
//   ATOM shadow-commit register bank (all hw outputs change on one edge) and 100-bit memory entry atomicity vs the HW port
//   BC   pe[0..3] broadcast / multicast window (mask, OR-ed response, write-only), anti-starvation through the fabric
`timescale 1ps/1ps
module tb_soc7a;
  logic clk_core = 0, rst_n_core = 0, clk_slow = 0, rst_n_slow = 0;
  always #500 clk_core = ~clk_core;
  always #2000 clk_slow = ~clk_slow;
  integer cyc = 0; always @(posedge clk_core) cyc++;
  integer ck [0:3]; integer er [0:3];
  initial for (int g = 0; g < 4; g++) begin ck[g] = 0; er[g] = 0; end
  task automatic check(input int g, input string what, input logic [127:0] got, input logic [127:0] exp);
    ck[g]++;
    if (got !== exp) begin er[g]++; $display("FAIL [%0d] %s: got %h exp %h @%0t", g, what, got, exp, $time); end
  endtask
`define AXI_PORTS(M) \
  logic [63:0] M``_awaddr = 0, M``_araddr = 0; logic [31:0] M``_wdata = 0; logic [3:0] M``_wstrb = 4'hf; \
  logic [2:0] M``_awprot = 3'b001, M``_arprot = 3'b001; logic [3:0] M``_awid = 0, M``_arid = 0; logic [1:0] M``_awuser = 0, M``_aruser = 0; \
  logic M``_awvalid = 0, M``_wvalid = 0, M``_bready = 0, M``_arvalid = 0, M``_rready = 0; \
  wire M``_awready, M``_wready, M``_bvalid, M``_arready, M``_rvalid; wire [1:0] M``_bresp, M``_rresp; wire [31:0] M``_rdata; wire [3:0] M``_bid, M``_rid;
`define AXI_TASKS(M) \
  task automatic M``_wr(input [63:0] a, input [31:0] d, input [2:0] p, output [1:0] r); \
    @(posedge clk_core) #1 M``_awaddr = a; M``_wdata = d; M``_awprot = p; M``_awid = M``_awid + 1; M``_awvalid = 1; M``_wvalid = 1; M``_bready = 1; \
    forever begin @(negedge clk_core); if (M``_awready) break; end @(posedge clk_core) #1 M``_awvalid = 0; M``_wvalid = 0; \
    forever begin @(negedge clk_core); if (M``_bvalid) break; end r = M``_bresp; \
    check(0, "bid echoes awid", M``_bid, M``_awid); @(posedge clk_core) #1 M``_bready = 0; \
  endtask \
  task automatic M``_rd(input [63:0] a, input [2:0] p, output [31:0] d, output [1:0] r); \
    @(posedge clk_core) #1 M``_araddr = a; M``_arprot = p; M``_arid = M``_arid + 3; M``_arvalid = 1; M``_rready = 1; \
    forever begin @(negedge clk_core); if (M``_arready) break; end @(posedge clk_core) #1 M``_arvalid = 0; \
    forever begin @(negedge clk_core); if (M``_rvalid) break; end d = M``_rdata; r = M``_rresp; \
    check(0, "rid echoes arid", M``_rid, M``_arid); @(posedge clk_core) #1 M``_rready = 0; \
  endtask
  `AXI_PORTS(cpu)
  `AXI_PORTS(dma)
  logic [31:0] dbg_paddr = 0, dbg_pwdata = 0; logic [3:0] dbg_pstrb = 4'hf; logic dbg_psel = 0, dbg_penable = 0, dbg_pwrite = 0;
  wire [31:0] dbg_prdata; wire dbg_pready, dbg_pslverr;
  // external region slave: answers after accepting (rdata = addr ^ E000_0000); ext_hold delays the answer
  wire ext_ext_req_valid, ext_ext_req_write, ext_ext_resp_ready; wire [31:0] ext_ext_req_addr, ext_ext_req_wdata; wire [3:0] ext_ext_req_wstrb;
  logic ext_ext_req_ready = 1, ext_ext_resp_valid = 0, ext_ext_resp_err = 0; logic [31:0] ext_ext_resp_rdata = 0;
  integer ext_hold = 0; logic [31:0] ext_q [$];
  always @(posedge clk_core) begin
    if (ext_ext_req_valid && ext_ext_req_ready) ext_q.push_back(ext_ext_req_addr ^ 32'hE000_0000)   /* region-relative offset */;
    if (ext_ext_resp_valid && ext_ext_resp_ready) begin ext_ext_resp_valid <= 0; void'(ext_q.pop_front()); end
    else if (!ext_ext_resp_valid && ext_q.size() > 0 && ext_hold == 0) begin ext_ext_resp_valid <= 1; ext_ext_resp_rdata <= ext_q[0]; end
  end
  wire [15:0] cfg_GAIN_VALUE_q, cfg_OFFSET_VALUE_q; wire [3:0] cfg_MODE_VALUE_q;
  wire wmem_mem_wr_en, wmem_mem_rd_en; wire [2:0] wmem_mem_addr; wire [99:0] wmem_mem_wdata, wmem_mem_wmask; logic [99:0] wmem_mem_rdata; logic wmem_mem_rvalid = 0;
  logic wmem_hw_req_valid = 0, wmem_hw_req_write = 0, wmem_hw_resp_ready = 1; logic [2:0] wmem_hw_req_addr = 0; logic [99:0] wmem_hw_req_wdata = 0;
  logic [12:0] wmem_hw_req_wstrb = '1; wire wmem_hw_req_ready, wmem_hw_resp_valid; wire [99:0] wmem_hw_resp_rdata;
  logic [99:0] wsram [0:7]; integer collisions = 0;
  always @(posedge clk_core) begin
    wmem_mem_rvalid <= 0;
    if (wmem_mem_wr_en && wmem_mem_rd_en) collisions++;
    if (wmem_mem_wr_en) for (int b = 0; b < 100; b++) if (wmem_mem_wmask[b]) wsram[wmem_mem_addr][b] <= wmem_mem_wdata[b];
    if (wmem_mem_rd_en) begin wmem_mem_rdata <= wsram[wmem_mem_addr]; wmem_mem_rvalid <= 1; end
  end
  wire fault_irq, fault_valid, fault_write; wire [7:0] fault_master; wire [31:0] fault_addr;
  integer irqs = 0; always @(posedge clk_core) if (fault_irq) irqs++;
  soc7a_fabric dut (.*);
  `AXI_TASKS(cpu)
  `AXI_TASKS(dma)
  task automatic dbg(input logic w, input [31:0] a, input [31:0] d, output [31:0] q, output logic e);
    @(posedge clk_core) #1 dbg_paddr = a; dbg_pwrite = w; dbg_pwdata = d; dbg_psel = 1; dbg_penable = 0;
    @(posedge clk_core) #1 dbg_penable = 1;
    forever begin @(negedge clk_core); if (dbg_pready) break; end q = dbg_prdata; e = dbg_pslverr;
    @(posedge clk_core) #1 dbg_psel = 0; dbg_penable = 0;
  endtask
  task automatic hw(input logic w, input [2:0] a, input [99:0] d, output [99:0] q);
    @(posedge clk_core) #1 wmem_hw_req_valid = 1; wmem_hw_req_write = w; wmem_hw_req_addr = a; wmem_hw_req_wdata = d;
    forever begin @(negedge clk_core); if (wmem_hw_req_ready) break; end @(posedge clk_core) #1 wmem_hw_req_valid = 0;
    if (!w) begin forever begin @(negedge clk_core); if (wmem_hw_resp_valid) break; end q = wmem_hw_resp_rdata; end
  endtask
  // shadow-commit monitor: cycle of the last change of each live output
  logic [15:0] pg, po; logic [3:0] pm; integer cg = -1, co = -1, cm = -1;
  always @(posedge clk_core) begin
    if (cfg_GAIN_VALUE_q !== pg) cg = cyc; if (cfg_OFFSET_VALUE_q !== po) co = cyc; if (cfg_MODE_VALUE_q !== pm) cm = cyc;
    pg <= cfg_GAIN_VALUE_q; po <= cfg_OFFSET_VALUE_q; pm <= cfg_MODE_VALUE_q;
  end
  localparam logic [2:0] SP = 3'b001, NSP = 3'b011, SU = 3'b000;   // secure+priv, non-secure+priv, secure+unpriv
  localparam logic [63:0] PE = 64'h1_0000, PST = 64'h300, BC = 64'h2_0000, MASKA = 64'h2_0400;
  logic [31:0] q; logic [1:0] r, r2; logic e; logic [99:0] hq, O, N; integer t0, lat, maxlat;
  initial begin #400000000; $display("FAIL: HANG watchdog"); $fatal(1); end
  task automatic do_reset;
    @(posedge clk_core) #1 rst_n_core = 0; rst_n_slow = 0; repeat (4) @(posedge clk_slow); #1 rst_n_core = 1; rst_n_slow = 1; repeat (8) @(posedge clk_slow);
  endtask
  initial begin
    for (int i = 0; i < 8; i++) wsram[i] = '0;
    do_reset();
    // ======================= SEC ====================================================================================
    cpu_wr(64'h0004, 32'h1234_5678, SP, r); check(0, "cpu ctrl write OKAY", r, 0);
    cpu_rd(64'h0004, SP, q, r); check(0, "cpu ctrl read back", {r, q}, {2'b00, 32'h1234_5678});
    cpu_wr(64'h1000, 32'h5EC0_0001, SP, r); check(0, "secure cpu writes keys", r, 0);
    cpu_rd(64'h1000, SP, q, r); check(0, "secure cpu reads keys", {r, q}, {2'b00, 32'h5EC0_0001});
    cpu_rd(64'h1000, NSP, q, r); check(0, "non-secure read of keys -> SLVERR", {r, q}, {2'b10, 32'h0});
    cpu_wr(64'h1000, 32'hBAD, NSP, r); check(0, "non-secure write of keys -> SLVERR", r, 2'b10);
    cpu_rd(64'h1000, SP, q, r); check(0, "keys unchanged after denied write", q, 32'h5EC0_0001);
    cpu_wr(64'h2000, 32'hBAD, SU, r); check(0, "unprivileged write of priv -> SLVERR", r, 2'b10);
    cpu_rd(64'h2000, SU, q, r); check(0, "unprivileged read of priv -> SLVERR", r, 2'b10);
    cpu_wr(64'h2000, 32'h9001, SP, r); check(0, "privileged write of priv OKAY", r, 0);
    cpu_rd(64'h2000, SP, q, r); check(0, "privileged read of priv", {r, q}, {2'b00, 32'h9001});
    cpu_rd(64'h9000, SP, q, r); check(0, "cpu hole -> DECERR", r, 2'b11);
    cpu_rd(64'h1_0000_0004, SP, q, r); check(0, "cpu outside its 4 GiB aperture -> DECERR", r, 2'b11);
    cpu_wr(64'hFFFF_0000_0004, 32'hBAD, SP, r); check(0, "cpu write outside aperture -> DECERR", r, 2'b11);
    cpu_rd(64'h0004, SP, q, r); check(0, "ctrl unchanged by out-of-aperture write", q, 32'h1234_5678);
    dma_rd(64'h1000, NSP, q, r); check(0, "raz_wi: non-secure read of keys -> OKAY + 0", {r, q}, {2'b00, 32'h0});
    dma_wr(64'h1000, 32'hBAD, NSP, r); check(0, "raz_wi: non-secure write of keys -> OKAY", r, 2'b00);
    cpu_rd(64'h1000, SP, q, r); check(0, "raz_wi write was dropped", q, 32'h5EC0_0001);
    dma_rd(64'h1000, SP, q, r); check(0, "secure dma reads keys", {r, q}, {2'b00, 32'h5EC0_0001});
    dma_rd(64'h9000, SP, q, r); check(0, "raz_wi: hole read -> OKAY + 0", {r, q}, {2'b00, 32'h0});
    dma_rd(64'h2000, SP, q, r); check(0, "raz_wi: block outside the view -> OKAY + 0", {r, q}, {2'b00, 32'h0});
    dma_wr(64'h2000, 32'hBAD, SP, r); check(0, "raz_wi: write outside the view -> OKAY", r, 2'b00);
    cpu_rd(64'h2000, SP, q, r); check(0, "priv unchanged by dropped write", q, 32'h9001);
    dma_rd(64'h7_0000_0004, SP, q, r); check(0, "raz_wi: outside aperture -> OKAY + 0", {r, q}, {2'b00, 32'h0});
    dbg(0, 32'h0004, 0, q, e); check(0, "dbg reads ctrl", {e, q}, {1'b0, 32'h1234_5678});
    dbg(0, 32'h1000, 0, q, e); check(0, "non-secure dbg read of keys -> error", e, 1);
    dbg(1, 32'h6000, 32'h77, q, e); check(0, "unprivileged dbg write of cfg -> error", e, 1);
    cpu_rd(64'h6000, SP, q, r); check(0, "cfg.GAIN unchanged", q, 32'h10);
    cpu_wr(64'h5100, 32'hF00D, SP, r); check(0, "fuse write before lock", r, 0);
    cpu_wr(64'h7000, 32'h2, NSP, r); check(0, "non-secure WLOCK write -> SLVERR (fail closed)", r, 2'b10);
    cpu_wr(64'h7004, 32'h3, SU, r); check(0, "unprivileged RLOCK write -> SLVERR", r, 2'b10);
    cpu_rd(64'h7000, NSP, q, r); check(0, "non-secure WLOCK read -> SLVERR", {r, q}, {2'b10, 32'h0});
    cpu_rd(64'h7000, SP, q, r); check(0, "denied writes set no lock bits", {r, q}, {2'b00, 32'h0});
    cpu_wr(64'h5100, 32'hF00D, SP, r); check(0, "secure fuse write still allowed after denied lock", r, 0);
    cpu_wr(64'h7000, 32'h2, SP, r); check(0, "lock fuse writes (WLOCK bit 1)", r, 0);
    cpu_wr(64'h5100, 32'hBEEF, SP, r); check(0, "locked fuse write -> SLVERR", r, 2'b10);
    dma_wr(64'h5100, 32'hBEEF, SP, r); check(0, "locked fuse write via raz_wi master -> OKAY (dropped)", r, 2'b00);
    cpu_rd(64'h5100, SP, q, r); check(0, "fuse still readable and unchanged", {r, q}, {2'b00, 32'hF00D});
    cpu_wr(64'h7000, 32'h0, SP, r); cpu_rd(64'h7000, SP, q, r); check(0, "WLOCK cannot be cleared by software", q, 32'h2);
    cpu_wr(64'h7004, 32'h1, SP, r); cpu_rd(64'h1000, SP, q, r); check(0, "RLOCK keys: secure read now denied", r, 2'b10);
    cpu_wr(64'h1000, 32'h5EC0_0002, SP, r); check(0, "keys writes still allowed (only RLOCK)", r, 0);
    cpu_rd(64'h7008, SP, q, r); check(0, "firewall INFO = 2 lockable blocks", q, 32'h2);
    do_reset();
    cpu_wr(64'h5100, 32'hBEEF, SP, r); check(0, "after reset the fuse lock is gone", r, 0);
    cpu_rd(64'h5100, SP, q, r); check(0, "fuse writable again", q, 32'hBEEF);
    cpu_rd(64'h1000, SP, q, r); check(0, "keys readable again after reset", r, 2'b00);
    // ======================= TO =====================================================================================
    cpu_rd(64'h3010, SP, q, r); check(1, "ext answers normally", {r, q}, {2'b00, 32'hE000_0010});
    check(1, "no fault yet", {fault_valid, irqs[7:0]}, 9'd0);
    ext_hold = 1;
    t0 = cyc; cpu_rd(64'h3020, SP, q, r); lat = cyc - t0;
    check(1, "hung external region -> SLVERR, rdata 0", {r, q}, {2'b10, 32'h0});
    check(1, "timeout answered within 32 + path cycles", lat <= 32 + 30, 1);
    check(1, "fault latched {valid, master cpu, read, addr}", {fault_valid, fault_master, fault_write, fault_addr}, {1'b1, 8'd0, 1'b0, 32'h0000_3020});
    repeat (2) @(posedge clk_core); check(1, "fault_irq pulsed once", irqs, 1);
    repeat (20) @(posedge clk_core); ext_hold = 0;
    repeat (10) @(posedge clk_core);
    cpu_rd(64'h3030, SP, q, r); check(1, "after the late response: next ext read gets its own data", {r, q}, {2'b00, 32'hE000_0030});
    dma_wr(64'h3040, 32'h1, SP, r); check(1, "ext write after recovery", r, 2'b00);
    cpu_rd(64'h7100, SP, q, r); check(1, "FAULT STATUS: VALID, master 0, read", {r, q}, {2'b00, 32'h0000_0001});
    cpu_rd(64'h7104, SP, q, r); check(1, "FAULT ADDR", q, 32'h0000_3020);
    cpu_rd(64'h7108, SP, q, r); check(1, "FAULT COUNT", q, 32'd1);
    force dut.ctrl_pready = 1'b0;
    fork
      begin cpu_rd(64'h0004, SP, q, r); check(1, "stalled ctrl read -> SLVERR", r, 2'b10); end
      begin repeat (3) @(posedge clk_core); dma_rd(64'h0008, SP, q, r2); check(1, "second master queued on the stalled leaf -> SLVERR", r2, 2'b10); end
    join
    check(1, "first fault kept", {fault_master, fault_addr}, {8'd0, 32'h0000_3020});
    cpu_rd(64'h7100, SP, q, r); check(1, "STATUS VALID + OVERFLOW", q[1:0], 2'b11);
    release dut.ctrl_pready;
    repeat (10) @(posedge clk_core);
    cpu_rd(64'h0004, SP, q, r); check(1, "ctrl recovered: correct data, no shifted response", {r, q}, {2'b00, 32'h0});
    cpu_wr(64'h0004, 32'hCAFE, SP, r); dma_rd(64'h0004, SP, q, r2); check(1, "ctrl write + read by another master", {r, r2, q}, {4'b0, 32'hCAFE});
    cpu_wr(64'h7100, 32'h3, SP, r); cpu_rd(64'h7100, SP, q, r); check(1, "W1C clears VALID + OVERFLOW", q[1:0], 2'b00);
    force dut.ctrl_pready = 1'b0;
    fork
      begin cpu_rd(64'h0004, SP, q, r); check(1, "stalled ctrl read #2 -> SLVERR", r, 2'b10); end
      begin repeat (4) @(posedge clk_core); dma_rd(64'h1000, SP, q, r2); check(1, "keys read behind the stalled leaf completes OKAY", {r2, q}, {2'b00, 32'h0}); end
    join
    release dut.ctrl_pready;
    cpu_wr(64'h7100, 32'h3, SP, r); check(1, "clear fault before the async-leaf test", fault_valid, 0);
    cpu_wr(64'h5008, 32'h51, SP, r); check(1, "slowdev write", r, 0);
    force dut.slowdev_pready = 1'b0;
    cpu_rd(64'h5008, SP, q, r); check(1, "stalled async leaf -> SLVERR", r, 2'b10);
    check(1, "fault: async leaf address", {fault_valid, fault_addr}, {1'b1, 32'h0000_5008});
    release dut.slowdev_pready; repeat (40) @(posedge clk_core);
    cpu_rd(64'h5008, SP, q, r); check(1, "async leaf recovered", {r, q}, {2'b00, 32'h51});
    dbg(0, 32'h7100, 0, q, e); check(1, "non-secure dbg read of fault STATUS -> error (fail closed)", {e, q}, {1'b1, 32'h0});
    dbg(0, 32'h7104, 0, q, e); check(1, "non-secure dbg cannot read the faulting address", {e, q}, {1'b1, 32'h0});
    cpu_rd(64'h7104, NSP, q, r); check(1, "non-secure cpu read of fault ADDR -> SLVERR, no address", {r, q}, {2'b10, 32'h0});
    cpu_rd(64'h7104, SU, q, r); check(1, "unprivileged cpu read of fault ADDR -> SLVERR", {r, q}, {2'b10, 32'h0});
    cpu_rd(64'h7104, SP, q, r); check(1, "secure privileged cpu reads fault ADDR", {r, q}, {2'b00, 32'h0000_5008});
    check(1, "fault_irq pulses = faults", irqs, 5);
    // ======================= ATOM ===================================================================================
    check(2, "live outputs at reset", {cfg_GAIN_VALUE_q, cfg_OFFSET_VALUE_q, cfg_MODE_VALUE_q}, {16'h10, 16'h20, 4'h3});
    cpu_wr(64'h6000, 32'h111, SP, r); check(2, "live GAIN unchanged after shadow write", cfg_GAIN_VALUE_q, 16'h10);
    cpu_wr(64'h6004, 32'h222, SP, r); check(2, "live OFFSET unchanged", cfg_OFFSET_VALUE_q, 16'h20);
    cpu_wr(64'h6008, 32'h5, SP, r); check(2, "live MODE unchanged", cfg_MODE_VALUE_q, 4'h3);
    check(2, "no live output moved before commit", {cfg_GAIN_VALUE_q, cfg_OFFSET_VALUE_q, cfg_MODE_VALUE_q}, {16'h10, 16'h20, 4'h3});
    cpu_rd(64'h6000, SP, q, r); check(2, "software reads the shadow value", q, 32'h111);
    cpu_wr(64'h600C, 32'h0, SP, r); check(2, "commit write of 0 does nothing", cfg_GAIN_VALUE_q, 16'h10);
    cpu_wr(64'h600C, 32'h1, SP, r);
    check(2, "commit: all three live outputs updated", {cfg_GAIN_VALUE_q, cfg_OFFSET_VALUE_q, cfg_MODE_VALUE_q}, {16'h111, 16'h222, 4'h5});
    check(2, "commit: on the exact same clock edge", {cg == co, co == cm}, 2'b11);
    O = {4'h1, 32'h0D0D_0002, 32'h0D0D_0001, 32'h0D0D_0000}; N = {4'h9, 32'hAEAE_0002, 32'hAEAE_0001, 32'hAEAE_0000};
    for (int k = 0; k < 4; k++) cpu_wr(64'h8000 + 16 + 4 * k, (k == 3) ? {28'd0, O[99:96]} : O[32 * k +: 32], SP, r);
    hw(0, 3'd1, 0, hq); check(2, "HW sees the old committed entry", hq, O);
    for (int k = 0; k < 3; k++) begin
      cpu_wr(64'h8000 + 16 + 4 * k, N[32 * k +: 32], SP, r);
      hw(0, 3'd1, 0, hq); check(2, "HW never sees a torn entry while SW writes", hq, O);
    end
    cpu_wr(64'h8000 + 16 + 12, {28'd0, N[99:96]}, SP, r);
    hw(0, 3'd1, 0, hq); check(2, "last word commits: HW sees the complete new entry", hq, N);
    check(2, "no SRAM port collision", collisions, 0);
    // ======================= BC =====================================================================================
    cpu_wr(BC + 4, 32'hAB, SP, r); check(3, "broadcast write TUNE -> one OKAY", r, 0);
    for (int k = 0; k < 4; k++) begin cpu_rd(PE + PST * k + 4, SP, q, r); check(3, "pe[k].TUNE written by broadcast", {r, q}, {2'b00, 32'hAB}); end
    cpu_rd(BC + 4, SP, q, r); check(3, "broadcast window is write-only -> SLVERR", r, 2'b10);
    cpu_rd(MASKA, SP, q, r); check(3, "mask resets to all 4 PEs", {r, q}, {2'b00, 32'hF});
    cpu_wr(MASKA, 32'h5, SP, r); check(3, "set mask 4'b0101", r, 0);
    cpu_wr(BC + 4, 32'hCD, SP, r); check(3, "multicast write OKAY", r, 0);
    for (int k = 0; k < 4; k++) begin cpu_rd(PE + PST * k + 4, SP, q, r); check(3, "mask 0101: only pe0 and pe2 updated", q, (k % 2 == 0) ? 32'hCD : 32'hAB); end
    dma_wr(BC + 0, 32'h77, SP, r); check(3, "dma broadcast (own mask, all PEs)", r, 0);
    for (int k = 0; k < 4; k++) begin cpu_rd(PE + PST * k, SP, q, r); check(3, "pe[k].CFG from dma broadcast", q, 32'h77); end
    cpu_wr(BC + 64'h100, 32'h99, SP, r); check(3, "broadcast into the second sub-block (stat)", r, 0);
    for (int k = 0; k < 4; k++) begin cpu_rd(PE + PST * k + 64'h100, SP, q, r); check(3, "pe[k].stat.REG0 (mask 0101)", q, (k % 2 == 0) ? 32'h99 : 32'h0); end
    cpu_wr(BC + 64'h200, 32'h1, SP, r); check(3, "broadcast into a hole of every instance -> OR-ed DECERR", r, 2'b11);
    cpu_wr(MASKA, 32'h0, SP, r); cpu_wr(BC + 4, 32'hEE, SP, r); check(3, "empty mask: OKAY, nothing written", r, 0);
    cpu_rd(PE + 4, SP, q, r); check(3, "pe0.TUNE untouched by the empty-mask write", q, 32'hCD);
    cpu_rd(MASKA + 4, SP, q, r); check(3, "MASK_HI absent for 4 PEs -> SLVERR", r, 2'b10);
    dbg(1, 32'h2_0004, 32'h1, q, e); check(3, "dbg sees no broadcast window -> error", e, 1);
    @(posedge clk_core) #1 wmem_hw_req_valid = 1; wmem_hw_req_write = 1; wmem_hw_req_addr = 3'd5; wmem_hw_req_wdata = {100{1'b1}};
    maxlat = 0;
    for (int k = 0; k < 6; k++) begin
      t0 = cyc; cpu_rd(64'h8000 + 32 + 4 * (k % 4), SP, q, r); lat = cyc - t0; if (lat > maxlat) maxlat = lat;
      check(3, "SW read completes under 100% HW write traffic", r, 0);
    end
    @(posedge clk_core) #1 wmem_hw_req_valid = 0;
    check(3, "SW latency under HW flood bounded by max_stall_cycles (+ path)", maxlat <= 40, 1);
    $display("SOC7A latency_under_hw_flood=%0d cycles", maxlat);
    $display("SOC7A SEC checks=%0d errors=%0d", ck[0], er[0]);
    $display("SOC7A TO checks=%0d errors=%0d", ck[1], er[1]);
    $display("SOC7A ATOM checks=%0d errors=%0d", ck[2], er[2]);
    $display("SOC7A BC checks=%0d errors=%0d", ck[3], er[3]);
    if (er[0] + er[1] + er[2] + er[3] == 0) $display("PASS: %0d checks", ck[0] + ck[1] + ck[2] + ck[3]);
    else $display("FAIL: %0d errors", er[0] + er[1] + er[2] + er[3]);
    $finish;
  end
endmodule
