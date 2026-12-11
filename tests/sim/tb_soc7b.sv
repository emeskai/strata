// Self-checking testbench for examples/soc7b (Phase 7B). Hand-written, generic; drives the generated fabric.
// ORD: cpu (AXI4-Lite, OT 4) writes ctrl (100 MHz async leaf) and immediately rings db (fabric-clock leaf).
//      -DPER_TARGET: the doorbell lands first; default (ordering: strict): ctrl always lands first. Fence read.
// CLK: the synchronous 4:1 bridge leaf (rb) reads / writes. DFT: test_mode forces the gated clock on, bypasses reset sync.
`timescale 1ps/1ps
module tb_soc7b;
  logic clk_core = 0, rst_n_core = 0, clk_slow = 0, rst_n_slow = 0, clk_div4 = 0, rst_n_div4 = 0, pwr_on_pg = 1, test_mode = 0;
  always #500 clk_core = ~clk_core;
  always #2000 clk_div4 = ~clk_div4;
  always #5000 clk_slow = ~clk_slow;
  logic [31:0] cpu_awaddr = 0, cpu_araddr = 0, cpu_wdata = 0; logic [3:0] cpu_wstrb = 4'hf;
  logic cpu_awvalid = 0, cpu_wvalid = 0, cpu_bready = 1, cpu_arvalid = 0, cpu_rready = 1;
  wire cpu_awready, cpu_wready, cpu_bvalid, cpu_arready, cpu_rvalid; wire [1:0] cpu_bresp, cpu_rresp; wire [31:0] cpu_rdata;
  logic [31:0] dbg_paddr = 0, dbg_pwdata = 0; logic [3:0] dbg_pstrb = 4'hf; logic dbg_psel = 0, dbg_penable = 0, dbg_pwrite = 0;
  wire [31:0] dbg_prdata; wire dbg_pready, dbg_pslverr;
  wire wmem_mem_wr_en, wmem_mem_rd_en; wire [3:0] wmem_mem_addr; wire [63:0] wmem_mem_wdata, wmem_mem_wmask; logic [63:0] wmem_mem_rdata = 0; logic wmem_mem_rvalid = 0;
  soc7b_fabric dut (.*);
  integer ck [0:2]; integer er [0:2];
  initial for (int g = 0; g < 3; g++) begin ck[g] = 0; er[g] = 0; end
  task automatic check(input int g, input string what, input logic [63:0] got, input logic [63:0] exp);
    ck[g]++;
    if (got !== exp) begin er[g]++; $display("FAIL [%0d] %s: got %h exp %h @%0t", g, what, got, exp, $time); end
  endtask
  // leaf write landing times (APB access phase completes)
  time t_ctrl, t_db; integer n_ctrl = 0, n_db = 0;
  always @(posedge dut.ctrl_clk) if (dut.ctrl_psel && dut.ctrl_penable && dut.ctrl_pready && dut.ctrl_pwrite) begin t_ctrl = $time; n_ctrl++; end
  always @(posedge clk_core) if (dut.db_psel && dut.db_penable && dut.db_pready && dut.db_pwrite) begin t_db = $time; n_db++; end
  integer bcount = 0; always @(posedge clk_core) if (cpu_bvalid && cpu_bready) bcount++;
  task automatic aw(input [31:0] a, input [31:0] d);   // post one write (does not wait for bresp)
    @(posedge clk_core) #1 cpu_awaddr = a; cpu_wdata = d; cpu_awvalid = 1; cpu_wvalid = 1;
    forever begin @(negedge clk_core); if (cpu_awready) break; end
    @(posedge clk_core) #1 cpu_awvalid = 0; cpu_wvalid = 0;
  endtask
  task automatic rd(input [31:0] a, output [31:0] d, output [1:0] r);
    @(posedge clk_core) #1 cpu_araddr = a; cpu_arvalid = 1;
    forever begin @(negedge clk_core); if (cpu_arready) break; end
    @(posedge clk_core) #1 cpu_arvalid = 0;
    forever begin @(negedge clk_core); if (cpu_rvalid) break; end
    d = cpu_rdata; r = cpu_rresp;
  endtask
  task automatic wait_b(input int n); while (bcount < n) @(posedge clk_core); endtask
  logic [31:0] d; logic [1:0] r; integer b0, nc, nd; time tr0, tr1;
  initial begin
    repeat (4) @(posedge clk_slow);
    rst_n_core = 1; rst_n_slow = 1; rst_n_div4 = 1;
    repeat (4) @(posedge clk_slow);
    // ---- ORD: control write on the slow leaf, then the doorbell, back to back (both outstanding: OT 4)
    for (int k = 0; k < 4; k++) begin
      b0 = bcount; nc = n_ctrl; nd = n_db;
      aw(32'h1000 + 4 * k, 32'hC0DE0000 + k);
      aw(32'h2000, 32'hD00B0000 + k);
      wait_b(b0 + 2);
      check(0, "both writes landed", {n_ctrl - nc, n_db - nd}, {32'd1, 32'd1});
`ifdef PER_TARGET
      check(0, "per_target: doorbell lands before the slow control write", t_db < t_ctrl, 1);
`else
      check(0, "strict: control write lands before the doorbell", t_ctrl < t_db, 1);
`endif
      rd(32'h1000 + 4 * k, d, r); check(0, "ctrl readback", {r, d}, {2'b00, 32'hC0DE0000 + k});
    end
    // fence: posted write to ctrl, then a fence read; when the fence returns the write has landed
    b0 = bcount; nc = n_ctrl;
    aw(32'h100c, 32'hFE11CE00);
    rd(32'hF000, d, r);
    check(0, "fence magic", {r, d}, {2'b00, 32'h46454E43});
    check(0, "fence: earlier write landed before the fence returned", n_ctrl - nc, 1);
    check(0, "fence: write response already returned", bcount - b0, 1);
    // ---- CLK: synchronous 4:1 bridge leaf
    for (int k = 0; k < 2; k++) begin
      b0 = bcount; aw(32'h3000 + 4 * k, 32'hAB000000 + k); wait_b(b0 + 1);
    end
    for (int k = 0; k < 2; k++) begin
      tr0 = $time; rd(32'h3000 + 4 * k, d, r); tr1 = $time;
      check(1, "ratio bridge readback", {r, d}, {2'b00, 32'hAB000000 + k});
      $display("CLK rb read latency %0d core cycles", (tr1 - tr0) / 1000);
    end
    tr0 = $time; rd(32'h1000, d, r); tr1 = $time;
    $display("CLK ctrl (async 3FF, 100 MHz) read latency %0d core cycles", (tr1 - tr0) / 1000);
    // ---- DFT: test_mode forces the clock gate open and takes resets straight from the pins
    pwr_on_pg = 0; repeat (8) @(posedge clk_core);
    check(2, "gated clock stopped when the domain is off", dut.gb_clk, 0);
    test_mode = 1; #1;
    check(2, "test_mode: reset sync bypassed (gb)", dut.gb_crst_n, 0);
    @(negedge clk_core); #1 check(2, "test_mode: ICG transparent (low phase)", dut.gb_clk, 0);
    @(posedge clk_core); #1 check(2, "test_mode: ICG forced on", dut.gb_clk, 1);
    rst_n_slow = 0; #1 check(2, "test_mode: async reset follows the pin immediately", dut.ctrl_trst_n, 0);
    rst_n_slow = 1; #1 check(2, "test_mode: async release follows the pin immediately", dut.ctrl_trst_n, 1);
    test_mode = 0; pwr_on_pg = 1; repeat (8) @(posedge clk_slow);
    rd(32'h4000, d, r); check(2, "normal mode after test: gated block reachable", r, 2'b00);
    $display("ORD checks=%0d errors=%0d", ck[0], er[0]);
    $display("CLK checks=%0d errors=%0d", ck[1], er[1]);
    $display("DFT checks=%0d errors=%0d", ck[2], er[2]);
    $finish;
  end
  initial begin #20000000 $display("TIMEOUT"); $finish; end
endmodule
