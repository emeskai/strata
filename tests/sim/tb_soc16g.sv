// Self-checking testbench for examples/soc16g (Phase 6): grouped 2 GHz core (3 fc_tnode levels), two-level
// decode with a composite pe[0..3] array at a non-power-of-two stride (0x300, reciprocal-multiply index),
// per-master permissions (SLVERR) and holes (DECERR), concurrent traffic from two AXI masters + APB, and the
// 100-bit memory window with its hardware port. Hand-written, generic; drives the generated fabric.
`timescale 1ps/1ps
module tb_soc16g;
  logic clk_core = 0, rst_n_core = 0;
  always #250 clk_core = ~clk_core;
  integer errors = 0, checks = 0;
  logic [31:0] host_awaddr = 0, host_wdata = 0, host_araddr = 0; logic [3:0] host_wstrb = 4'hf;
  logic host_awvalid = 0, host_wvalid = 0, host_bready = 0, host_arvalid = 0, host_rready = 0;
  wire host_awready, host_wready, host_bvalid, host_arready, host_rvalid; wire [1:0] host_bresp, host_rresp; wire [31:0] host_rdata;
  logic [31:0] dma_awaddr = 0, dma_wdata = 0, dma_araddr = 0; logic [3:0] dma_wstrb = 4'hf;
  logic dma_awvalid = 0, dma_wvalid = 0, dma_bready = 0, dma_arvalid = 0, dma_rready = 0;
  wire dma_awready, dma_wready, dma_bvalid, dma_arready, dma_rvalid; wire [1:0] dma_bresp, dma_rresp; wire [31:0] dma_rdata;
  logic [31:0] mcu_paddr = 0, mcu_pwdata = 0; logic [3:0] mcu_pstrb = 4'hf; logic mcu_psel = 0, mcu_penable = 0, mcu_pwrite = 0;
  wire [31:0] mcu_prdata; wire mcu_pready, mcu_pslverr;
  // wmem: 16 x 100b SRAM + HW port
  wire wmem_mem_wr_en, wmem_mem_rd_en; wire [3:0] wmem_mem_addr; wire [99:0] wmem_mem_wdata, wmem_mem_wmask; logic [99:0] wmem_mem_rdata; logic wmem_mem_rvalid = 0;
  logic wmem_hw_req_valid = 0, wmem_hw_req_write = 0, wmem_hw_resp_ready = 1; logic [3:0] wmem_hw_req_addr = 0; logic [99:0] wmem_hw_req_wdata = 0;
  logic [12:0] wmem_hw_req_wstrb = '1; wire wmem_hw_req_ready, wmem_hw_resp_valid; wire [99:0] wmem_hw_resp_rdata;
  logic [99:0] wsram [0:15]; integer collisions = 0;
  always @(posedge clk_core) begin
    wmem_mem_rvalid <= 0;
    if (wmem_mem_wr_en && wmem_mem_rd_en) collisions++;
    if (wmem_mem_wr_en) for (int b = 0; b < 100; b++) if (wmem_mem_wmask[b]) wsram[wmem_mem_addr][b] <= wmem_mem_wdata[b];
    if (wmem_mem_rd_en) begin wmem_mem_rdata <= wsram[wmem_mem_addr]; wmem_mem_rvalid <= 1; end
  end
  // pe[k].mem: 4 x 64b SRAMs
  wire pe0_mem_mem_wr_en, pe0_mem_mem_rd_en, pe1_mem_mem_wr_en, pe1_mem_mem_rd_en, pe2_mem_mem_wr_en, pe2_mem_mem_rd_en, pe3_mem_mem_wr_en, pe3_mem_mem_rd_en;
  wire [1:0] pe0_mem_mem_addr, pe1_mem_mem_addr, pe2_mem_mem_addr, pe3_mem_mem_addr;
  wire [63:0] pe0_mem_mem_wdata, pe0_mem_mem_wmask, pe1_mem_mem_wdata, pe1_mem_mem_wmask, pe2_mem_mem_wdata, pe2_mem_mem_wmask, pe3_mem_mem_wdata, pe3_mem_mem_wmask;
  logic [63:0] pe0_mem_mem_rdata, pe1_mem_mem_rdata, pe2_mem_mem_rdata, pe3_mem_mem_rdata;
  logic pe0_mem_mem_rvalid = 0, pe1_mem_mem_rvalid = 0, pe2_mem_mem_rvalid = 0, pe3_mem_mem_rvalid = 0;
  logic [63:0] ps [0:3][0:3];
`define PEMEM(K) always @(posedge clk_core) begin pe``K``_mem_mem_rvalid <= 0; \
    if (pe``K``_mem_mem_wr_en && pe``K``_mem_mem_rd_en) collisions++; \
    if (pe``K``_mem_mem_wr_en) for (int b = 0; b < 64; b++) if (pe``K``_mem_mem_wmask[b]) ps[K][pe``K``_mem_mem_addr][b] <= pe``K``_mem_mem_wdata[b]; \
    if (pe``K``_mem_mem_rd_en) begin pe``K``_mem_mem_rdata <= ps[K][pe``K``_mem_mem_addr]; pe``K``_mem_mem_rvalid <= 1; end end
  `PEMEM(0) `PEMEM(1) `PEMEM(2) `PEMEM(3)
  soc16g_fabric dut (.*);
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
  task automatic dma_wr(input [31:0] a, input [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 dma_awaddr = a; dma_wdata = d; dma_awvalid = 1; dma_wvalid = 1; dma_bready = 1;
    forever begin @(negedge clk_core); if (dma_awready) break; end @(posedge clk_core) #1 dma_awvalid = 0; dma_wvalid = 0;
    forever begin @(negedge clk_core); if (dma_bvalid) break; end r = dma_bresp; @(posedge clk_core) #1 dma_bready = 0;
  endtask
  task automatic dma_rd(input [31:0] a, output [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 dma_araddr = a; dma_arvalid = 1; dma_rready = 1;
    forever begin @(negedge clk_core); if (dma_arready) break; end @(posedge clk_core) #1 dma_arvalid = 0;
    forever begin @(negedge clk_core); if (dma_rvalid) break; end d = dma_rdata; r = dma_rresp; @(posedge clk_core) #1 dma_rready = 0;
  endtask
  task automatic mcu(input logic w, input [31:0] a, input [31:0] d, output [31:0] q, output logic e);
    @(posedge clk_core) #1 mcu_paddr = a; mcu_pwrite = w; mcu_pwdata = d; mcu_psel = 1; mcu_penable = 0;
    @(posedge clk_core) #1 mcu_penable = 1;
    forever begin @(negedge clk_core); if (mcu_pready) break; end q = mcu_prdata; e = mcu_pslverr;
    @(posedge clk_core) #1 mcu_psel = 0; mcu_penable = 0;
  endtask
  task automatic hw(input logic w, input [3:0] a, input [99:0] d, output [99:0] q);
    @(posedge clk_core) #1 wmem_hw_req_valid = 1; wmem_hw_req_write = w; wmem_hw_req_addr = a; wmem_hw_req_wdata = d;
    forever begin @(negedge clk_core); if (wmem_hw_req_ready) break; end @(posedge clk_core) #1 wmem_hw_req_valid = 0;
    if (!w) begin forever begin @(negedge clk_core); if (wmem_hw_resp_valid) break; end q = wmem_hw_resp_rdata; end
  endtask
  localparam logic [31:0] PE = 32'h1_0000, PST = 32'h300, PMEM = 32'h100;
  logic [31:0] q, q2; logic [1:0] r; logic e; logic [99:0] hq; integer okc = 0;
  initial begin #300000000; $display("FAIL: HANG watchdog"); $fatal(1); end
  initial begin
    for (int i = 0; i < 16; i++) wsram[i] = '0;
    for (int k = 0; k < 4; k++) for (int i = 0; i < 4; i++) ps[k][i] = '0;
    repeat (4) @(posedge clk_core); #1 rst_n_core = 1; repeat (4) @(posedge clk_core);
    // ---- G1 plain leaves, permissions and holes
    host_wr(32'h0000_0004, 32'h1111_2222, r); check("host ctrl write OKAY", r, 0);
    host_rd(32'h0000_0004, q, r); check("host ctrl read back", {r, q}, {2'b00, 32'h1111_2222});
    host_wr(32'h0000_2008, 32'h7, r); mcu(0, 32'h0000_2008, 0, q, e); check("mcu reads timer written by host", {e, q}, {1'b0, 32'h7});
    host_wr(32'h0000_3000, 32'hBAD, r); check("host write to RO secure -> SLVERR", r, 2'b10);
    mcu(1, 32'h0000_3000, 32'h5EC, q, e); check("mcu write secure OKAY", e, 0);
    host_rd(32'h0000_3000, q, r); check("host reads secure (RO view)", {r, q}, {2'b00, 32'h5EC});
    dma_wr(32'h0000_0004, 32'h0, r); check("dma write ctrl (not in view) -> DECERR", r, 2'b11);
    dma_rd(32'h0000_1000, q, r); check("dma read dmac (not in view) -> DECERR", r, 2'b11);
    host_rd(32'h0000_5000, q, r); check("host hole 0x5000 -> DECERR", r, 2'b11);
    host_rd(32'h0000_8400, q, r); check("host past tile[3] -> DECERR", r, 2'b11);
    mcu(0, 32'h0000_8000, 0, q, e); check("mcu tile (not in view) -> PSLVERR", e, 1);
    // ---- G2 uniform-stride family tile[0..3] (bit-slice index)
    for (int k = 0; k < 4; k++) begin host_wr(32'h8000 + 32'h100 * k + 4, 32'hA000 + k, r); check("host tile write", r, 0); end
    for (int k = 0; k < 4; k++) begin dma_rd(32'h8000 + 32'h100 * k + 4, q, r); check("dma reads tile[k] (array decode)", {r, q}, {2'b00, 32'hA000 + k}); end
    dma_wr(32'h8104, 32'h0, r); check("dma write to RO tile -> SLVERR", r, 2'b10);
    host_rd(32'h8104, q, r); check("tile[1] unchanged after SLVERR", q, 32'hA001);
    // ---- G3 composite pe[0..3] at stride 0x300 (reciprocal-multiply index + common sub-block decode)
    for (int k = 0; k < 4; k++) begin mcu(0, PE + PST * k + 4, 0, q, e); check("pe[k].ctrl.STAT reset via mcu", {e, q}, {1'b0, 32'hA0}); end
    for (int k = 0; k < 4; k++) begin host_wr(PE + PST * k, 32'hC0 + k, r); check("host pe[k].ctrl.CFG write", r, 0); end
    for (int k = 0; k < 4; k++) begin mcu(0, PE + PST * k, 0, q, e); check("mcu reads pe[k].ctrl.CFG (array index)", {e, q}, {1'b0, 32'hC0 + k}); end
    mcu(1, PE + PST * 2, 32'hDEAD, q, e); check("mcu write to RO pe -> PSLVERR", e, 1);
    dma_rd(PE + PST * 2, q, r); check("pe[2].CFG unchanged", {r, q}, {2'b00, 32'hC2});
    host_rd(PE + PST * 1 + 32'h200, q, r); check("host hole inside pe[1] stride (between sub-blocks) -> DECERR", r, 2'b11);
    host_rd(PE + PST * 4, q, r); check("host past pe[3] -> DECERR", r, 2'b11);
    for (int k = 0; k < 4; k++) begin   // 64-bit entry 1 of every pe[k].mem: lo + hi word (commit on last word)
      host_wr(PE + PST * k + PMEM + 8, 32'h1000_0000 * k + 32'h0BAD_F00D, r); check("host pe mem lo", r, 0);
      host_wr(PE + PST * k + PMEM + 12, 32'h0000_00E0 + k, r); check("host pe mem hi", r, 0);
    end
    repeat (20) @(posedge clk_core);
    for (int k = 0; k < 4; k++) check("pe[k] SRAM entry 1 (only pe k written)", ps[k][1], {32'h0000_00E0 + k, 32'h1000_0000 * k + 32'h0BAD_F00D});
    for (int k = 0; k < 4; k++) begin
      dma_rd(PE + PST * k + PMEM + 12, q, r); dma_rd(PE + PST * k + PMEM + 8, q2, r); check("dma reads pe[k].mem entry 1", {q, q2}, {32'h0000_00E0 + k, 32'h1000_0000 * k + 32'h0BAD_F00D});
    end
    // ---- G4 concurrency: host on tiles + dma on pe mems + mcu on pe ctrl, all at once; each checks its own data
    fork
      for (int i = 0; i < 24; i++) begin automatic logic [31:0] hq2; automatic logic [1:0] hr;
        host_wr(32'h8000 + 32'h100 * (i % 4) + 8, 32'h5000 + i, hr); host_rd(32'h8000 + 32'h100 * (i % 4) + 8, hq2, hr);
        checks++; if (hq2 === 32'h5000 + i && hr == 0) okc++; else begin errors++; $display("FAIL concurrent host i=%0d q=%h", i, hq2); end end
      for (int i = 0; i < 24; i++) begin automatic logic [31:0] dq, dq2; automatic logic [1:0] dr;
        dma_wr(PE + PST * (i % 4) + PMEM + 16, 32'h7000 + i, dr); dma_wr(PE + PST * (i % 4) + PMEM + 20, 32'h7100 + i, dr);
        dma_rd(PE + PST * (i % 4) + PMEM + 16, dq, dr); dma_rd(PE + PST * (i % 4) + PMEM + 20, dq2, dr);
        checks++; if ({dq2, dq} === {32'h7100 + i, 32'h7000 + i}) okc++; else begin errors++; $display("FAIL concurrent dma i=%0d %h %h", i, dq2, dq); end end
      for (int i = 0; i < 12; i++) begin automatic logic [31:0] mq; automatic logic me;
        mcu(0, PE + PST * (i % 4), 0, mq, me);
        checks++; if (mq === 32'hC0 + (i % 4) && !me) okc++; else begin errors++; $display("FAIL concurrent mcu i=%0d %h", i, mq); end end
    join
    // ---- G5 wmem: SW write -> HW read (Phase 7A default atomicity: HW sees whole entries only); HW write -> SW read
    // (HW write invalidates SW read cache)
    for (int w = 0; w < 3; w++) begin host_wr(32'h4000 + 16 * 3 + 4 * w, 32'h3300_0000 + w, r); check("host wmem write", r, 0); end
    hw(0, 4'd3, '0, hq); check("HW never sees the partly written entry (atomicity)", hq, '0);
    host_wr(32'h4000 + 16 * 3 + 12, 32'h4, r);
    hw(0, 4'd3, '0, hq); check("last word commits the whole entry for HW", hq, {4'h4, 32'h3300_0002, 32'h3300_0001, 32'h3300_0000});
    host_rd(32'h4000 + 16 * 5, q, r); check("SW read caches entry 5", {r, q}, {2'b00, 32'h0});
    hw(1, 4'd5, {4'h1, 32'hEEEE_0002, 32'hEEEE_0001, 32'hEEEE_0000}, hq);
    host_rd(32'h4000 + 16 * 5 + 4, q, r); check("SW read sees HW write (cache invalidated)", {r, q}, {2'b00, 32'hEEEE_0001});
    host_rd(32'h4000 + 16 * 5 + 12, q, r); check("SW read word 3 (bits 96..99)", q, 32'h1);
    check("no SRAM read/write collisions", collisions, 0);
    $display("SOC16G checks=%0d errors=%0d concurrent_ok=%0d", checks, errors, okc);
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d of %0d checks", errors, checks);
    $finish;
  end
endmodule
