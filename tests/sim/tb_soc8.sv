// Phase 8 stitched-fabric test: soc8 (examples/soc8/soc8.fab.yaml, or soc8_bus.fab.yaml with +define+SOC8_BUS).
// 6 leaf blocks behind 3 hierarchies; reads/writes every block, local DECERR holes at top level and inside
// sub-hierarchies, master-edge permission/view checks, pipelined multi-OT reads across hierarchies (in-order data),
// and 2-level vs 3-level hop latency.
`timescale 1ns/1ps
module tb_soc8;
  logic clk = 0, rstn = 0;
  always #0.5 clk = ~clk;
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0, rdata; logic [3:0] wstrb = 4'hf;
  logic awvalid = 0, awready, wvalid = 0, wready, bvalid, bready = 1, arvalid = 0, arready, rvalid, rready = 1;
  logic [1:0] bresp, rresp;
  logic [31:0] paddr = 0, pwdata = 0, prdata; logic [3:0] pstrb = 4'hf; logic psel = 0, penable = 0, pwrite = 0, pready, pslverr;
  soc8_fabric dut (.clk_core(clk), .rst_n_core(rstn),
    .cpu_awaddr(awaddr), .cpu_awvalid(awvalid), .cpu_awready(awready), .cpu_wdata(wdata), .cpu_wstrb(wstrb), .cpu_wvalid(wvalid), .cpu_wready(wready),
    .cpu_bresp(bresp), .cpu_bvalid(bvalid), .cpu_bready(bready), .cpu_araddr(araddr), .cpu_arvalid(arvalid), .cpu_arready(arready),
    .cpu_rdata(rdata), .cpu_rresp(rresp), .cpu_rvalid(rvalid), .cpu_rready(rready),
    .dbg_paddr(paddr), .dbg_psel(psel), .dbg_penable(penable), .dbg_pwrite(pwrite), .dbg_pwdata(pwdata), .dbg_pstrb(pstrb),
    .dbg_prdata(prdata), .dbg_pready(pready), .dbg_pslverr(pslverr));
  int cyc = 0, pass = 0, fail = 0;
  logic [33:0] rq [$]; int rt [$]; int at [$]; logic [1:0] bq [$];
  always @(posedge clk) begin
    cyc <= cyc + 1;
    if (rvalid && rready) begin rq.push_back({rresp, rdata}); rt.push_back(cyc); end
    if (arvalid && arready) at.push_back(cyc);
    if (bvalid && bready) bq.push_back(bresp);
  end
  task automatic chk(input bit c, input string m);
    if (c) pass++; else begin fail++; $display("FAIL %s", m); end
  endtask
  task automatic axw(input logic [31:0] a, input logic [31:0] d, output logic [1:0] r);
    @(negedge clk); awaddr = a; wdata = d; awvalid = 1; wvalid = 1; #0.1;
    while (!(awready && wready)) @(negedge clk);
    @(negedge clk); awvalid = 0; wvalid = 0;
    while (bq.size() == 0) @(negedge clk);
    r = bq.pop_front();
  endtask
  task automatic ar_issue(input logic [31:0] a);
    @(negedge clk); araddr = a; arvalid = 1; #0.1;
    while (!arready) @(negedge clk);
    @(negedge clk); arvalid = 0;
  endtask
  task automatic axr(input logic [31:0] a, output logic [31:0] d, output logic [1:0] r, output int lat);
    int t0;
    ar_issue(a);
    while (rq.size() == 0) @(negedge clk);
    {r, d} = rq.pop_front(); t0 = at.pop_front(); lat = rt.pop_front() - t0;
  endtask
  task automatic apb(input logic w, input logic [31:0] a, input logic [31:0] d, output logic [31:0] q, output logic err);
    @(negedge clk); psel = 1; pwrite = w; paddr = a; pwdata = d;
    @(negedge clk); penable = 1; #0.1;
    while (!pready) @(negedge clk);
    q = prdata; err = pslverr;
    @(negedge clk); psel = 0; penable = 0;
  endtask
  logic [31:0] A [6] = '{32'h00100000, 32'h00100100, 32'h00200000, 32'h00200100, 32'h00300000, 32'h00300100};
  string NM [6] = '{"ctrl_a", "dma_a", "ctrl_b", "dma_b", "ctrl_c", "dma_c"};
  logic [31:0] d, q; logic [1:0] r; logic e; int lat, la, lb, lc;
  initial begin
    repeat (4) @(negedge clk); rstn = 1; repeat (4) @(negedge clk);
    // 1. write + read back two registers of all 6 leaf blocks across the 3 hierarchies
    for (int i = 0; i < 6; i++) begin
      axw(A[i], 32'hC0DE0000 + i, r); chk(r == 2'b00, $sformatf("write %s", NM[i]));
      axw(A[i] + 4, 32'h5A5A0000 + 16 * i, r); chk(r == 2'b00, $sformatf("write %s+4", NM[i]));
    end
    for (int i = 0; i < 6; i++) begin
      axr(A[i], d, r, lat); chk(r == 2'b00 && d == 32'hC0DE0000 + i, $sformatf("read %s = %h", NM[i], d));
      axr(A[i] + 4, d, r, lat); chk(r == 2'b00 && d == 32'h5A5A0000 + 16 * i, $sformatf("read %s+4 = %h", NM[i], d));
      if (i == 0) la = lat; if (i == 2) lb = lat; if (i == 4) lc = lat;
    end
    // 2. local DECERR holes: top level (between hier_a and hier_b, above hier_c), inside hier_b, inside hier_c
    axr(32'h00150000, d, r, lat); chk(r == 2'b11, $sformatf("top hole read resp %b", r));
    axw(32'h00400000, 32'h1, r); chk(r == 2'b11, $sformatf("top hole write resp %b", r));
    axr(32'h00200800, d, r, lat);
`ifdef SOC8_BUS
    chk(r == 2'b10, $sformatf("hier_b hole over APB4 boundary -> pslverr -> SLVERR, got %b", r));
`else
    chk(r == 2'b11, $sformatf("hier_b hole resp %b", r));
`endif
    axr(32'h00305000, d, r, lat); chk(r == 2'b11, $sformatf("hier_c hole resp %b", r));
    axw(32'h0030F000, 32'h1, r); chk(r == 2'b11, $sformatf("hier_c hole write resp %b", r));
    axr(32'h00100010, d, r, lat); chk(r == 2'b10, $sformatf("leaf beyond NREGS -> SLVERR, got %b", r));
    // 3. master-edge permissions (dbg: ctrl_a RO, ctrl_c RW, nothing else in its view)
    apb(0, 32'h00100000, 0, q, e); chk(!e && q == 32'hC0DE0000, "dbg read ctrl_a (RO)");
    apb(1, 32'h00100000, 32'hBAD, q, e); chk(e, "dbg write ctrl_a (RO) -> SLVERR");
    apb(0, 32'h00100100, 0, q, e); chk(e, "dbg read dma_a (outside view) -> DECERR");
    apb(1, 32'h00300004, 32'hD00D, q, e); chk(!e, "dbg write ctrl_c");
    axr(32'h00300004, d, r, lat); chk(r == 2'b00 && d == 32'hD00D, "cpu sees dbg write to ctrl_c");
    axr(32'h00100000, d, r, lat); chk(d == 32'hC0DE0000, "ctrl_a unchanged after RO write");
    // 4. pipelined multi-OT reads across hierarchies: slow 3-level first, responses must return in issue order
    rq.delete(); rt.delete(); at.delete();
    ar_issue(A[4]); ar_issue(A[0]); ar_issue(A[5]); ar_issue(A[3]);
    while (rq.size() < 4) @(negedge clk);
    chk(rq[0] == {2'b00, 32'hC0DE0004} && rq[1] == {2'b00, 32'hC0DE0000} && rq[2] == {2'b00, 32'hC0DE0005} && rq[3] == {2'b00, 32'hC0DE0003},
        $sformatf("pipelined in-order %h %h %h %h", rq[0], rq[1], rq[2], rq[3]));
    chk(at[3] - at[0] <= 6, $sformatf("4 reads issued back-to-back (OT 4): %0d cycles", at[3] - at[0]));
    chk(rt[3] - at[0] < 4 * lc, $sformatf("pipelined total %0d < 4 x serial 3-level latency %0d", rt[3] - at[0], 4 * lc));
    rq.delete(); rt.delete(); at.delete();
    // 5. hop latency: 2-level (hier_a / hier_b) vs 3-level (hier_c -> hier_c_sub)
`ifndef SOC8_BUS
    chk(la == lb, "hier_a and hier_b paths have equal latency");
    chk(lc == la + 2, $sformatf("3-level path = 2-level + 2 cycles (1 req + 1 resp slice), got %0d vs %0d", lc, la));
`else
    chk(lb > la && lc > la, "boundary adapters add latency");
`endif
    $display("LAT ctrl_a=%0d ctrl_b=%0d ctrl_c=%0d", la, lb, lc);
    $display("%s %0d/%0d", fail == 0 ? "PASS" : "FAIL", pass, pass + fail);
    $finish;
  end
  initial begin #20000; $display("TIMEOUT"); $finish; end
endmodule
