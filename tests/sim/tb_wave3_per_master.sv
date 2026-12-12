// Wave 3: flat core per-master response return. cpu reads a stalled external region; dbg reads a fast CSR block at the
// same time and must not wait behind cpu (no cross-master head-of-line blocking). Then the stall ends and cpu completes.
`timescale 1ns/1ps
module tb_wave3_per_master;
  logic clk = 0, rstn = 0;
  always #1 clk = ~clk;
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0, rdata; logic [3:0] wstrb = 4'hf;
  logic awvalid = 0, awready, wvalid = 0, wready, bvalid, bready = 1, arvalid = 0, arready, rvalid, rready = 1;
  logic [1:0] bresp, rresp;
  logic [31:0] paddr = 0, pwdata = 0, prdata; logic [3:0] pstrb = 4'hf; logic psel = 0, penable = 0, pwrite = 0, pready, pslverr;
  logic xq_v, xq_r, xq_w, xs_v, xs_r, xs_e; logic [31:0] xq_a, xq_d, xs_d; logic [3:0] xq_s;
  logic stall = 1; logic pend = 0; logic [31:0] pend_a;
  w3pm_fabric dut (.clk_core(clk), .rst_n_core(rstn),
    .cpu_awaddr(awaddr), .cpu_awvalid(awvalid), .cpu_awready(awready), .cpu_wdata(wdata), .cpu_wstrb(wstrb), .cpu_wvalid(wvalid), .cpu_wready(wready),
    .cpu_bresp(bresp), .cpu_bvalid(bvalid), .cpu_bready(bready), .cpu_araddr(araddr), .cpu_arvalid(arvalid), .cpu_arready(arready),
    .cpu_rdata(rdata), .cpu_rresp(rresp), .cpu_rvalid(rvalid), .cpu_rready(rready),
    .dbg_paddr(paddr), .dbg_psel(psel), .dbg_penable(penable), .dbg_pwrite(pwrite), .dbg_pwdata(pwdata), .dbg_pstrb(pstrb),
    .dbg_prdata(prdata), .dbg_pready(pready), .dbg_pslverr(pslverr),
    .slowx_ext_req_valid(xq_v), .slowx_ext_req_ready(xq_r), .slowx_ext_req_write(xq_w), .slowx_ext_req_addr(xq_a), .slowx_ext_req_wdata(xq_d),
    .slowx_ext_req_wstrb(xq_s), .slowx_ext_resp_valid(xs_v), .slowx_ext_resp_ready(xs_r), .slowx_ext_resp_rdata(xs_d), .slowx_ext_resp_err(xs_e));
  // external responder: one request at a time; answers {0x5100, addr} only when 'stall' is low
  assign xq_r = !pend;
  assign xs_v = pend && !stall; assign xs_d = 32'h5100_0000 | pend_a; assign xs_e = 1'b0;
  always @(posedge clk) begin
    if (xq_v && xq_r) begin pend <= 1; pend_a <= xq_a; end
    else if (xs_v && xs_r) pend <= 0;
  end
  int cyc = 0, pass = 0, fail = 0, rv_n = 0;
  always @(posedge clk) begin cyc <= cyc + 1; if (rvalid && rready) rv_n <= rv_n + 1; end
  task automatic chk(input bit c, input string m);
    if (c) pass++; else begin fail++; $display("FAIL %s", m); end
  endtask
  task automatic apb(input logic w, input logic [31:0] a, input logic [31:0] d, output logic [31:0] q, output logic err);
    @(negedge clk); psel = 1; pwrite = w; paddr = a; pwdata = d;
    @(negedge clk); penable = 1; #0.1;
    while (!pready) @(negedge clk);
    q = prdata; err = pslverr;
    @(negedge clk); psel = 0; penable = 0;
  endtask
  logic [31:0] q; logic e; int t0, dc, c0;
  initial begin
    repeat (5) @(posedge clk); rstn = 1; repeat (3) @(posedge clk);
    apb(1, 32'h8, 32'hDB60_0008, q, e); chk(!e, "dbg write regs");
    // cpu read of the stalled region (left pending)
    @(negedge clk); araddr = 32'h10010; arvalid = 1; #0.1;
    while (!arready) @(negedge clk);
    @(negedge clk); arvalid = 0; c0 = cyc;
    repeat (3) @(negedge clk);
    for (int k = 0; k < 4; k++) begin
      t0 = cyc; apb(0, 32'h8, 0, q, e); dc = cyc - t0;
      chk(!e && q == 32'hDB60_0008, $sformatf("dbg read %0d of regs while cpu waits (%h)", k, q));
      chk(dc < 10, $sformatf("dbg read %0d done in %0d cycles while cpu is stalled", k, dc));
    end
    chk(rv_n == 0, "cpu still waiting on the stalled region");
    $display("FLAT_DBG_WHILE_STALLED dbg_cycles=%0d", dc);
    stall = 0;
    while (!(rvalid && rready)) @(negedge clk);
    chk(rresp == 2'b00 && rdata == 32'h5100_0010, $sformatf("cpu read of slowx completes after the stall (%h)", rdata));
    // dbg also reaches slowx (shared target owner FIFO) and cpu then reads regs
    apb(0, 32'h10020, 0, q, e); chk(!e && q == 32'h5100_0020, $sformatf("dbg reads slowx (%h)", q));
    $display("%s: %0d checks", fail == 0 ? "PASS" : "FAIL", pass + fail);
    $finish;
  end
  initial begin #100000; $display("TIMEOUT FAIL"); $finish; end
endmodule
