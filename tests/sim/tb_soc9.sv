// Phase 9 stitched-fabric test: soc9 (examples/soc9/soc9.fab.yaml).
// Partition-boundary CDC (one crossing for the whole 'sub' partition), partition-boundary power isolation,
// partition timeout with late-response drain, stamp-once tile[0..3] through 4 instances of ONE splitter module,
// MM-2 security (AxPROT) and ordering: strict through partitions:, dft test_mode tied low.
`timescale 1ns/1ps
module tb_soc9;
  logic clk = 0, sclk = 0, sclk_en = 1, rstn = 0, pwr = 1;
  always #0.5 clk = ~clk;
  always #2.5 if (sclk_en) sclk = ~sclk;
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0, rdata; logic [3:0] wstrb = 4'hf; logic [2:0] awprot = 3'b001, arprot = 3'b001;
  logic awvalid = 0, awready, wvalid = 0, wready, bvalid, bready = 1, arvalid = 0, arready, rvalid, rready = 1;
  logic [1:0] bresp, rresp;
  logic [31:0] paddr = 0, pwdata = 0, prdata; logic [3:0] pstrb = 4'hf; logic psel = 0, penable = 0, pwrite = 0, pready, pslverr;
  logic to_irq;
  soc9_fabric dut (.test_mode(1'b0), .clk_core(clk), .rst_n_core(rstn), .clk_slow(sclk), .rst_n_slow(rstn), .pwr_on_psub(pwr),
    .cpu_awaddr(awaddr), .cpu_awprot(awprot), .cpu_awvalid(awvalid), .cpu_awready(awready), .cpu_wdata(wdata), .cpu_wstrb(wstrb), .cpu_wvalid(wvalid), .cpu_wready(wready),
    .cpu_bresp(bresp), .cpu_bvalid(bvalid), .cpu_bready(bready), .cpu_araddr(araddr), .cpu_arprot(arprot), .cpu_arvalid(arvalid), .cpu_arready(arready),
    .cpu_rdata(rdata), .cpu_rresp(rresp), .cpu_rvalid(rvalid), .cpu_rready(rready),
    .dbg_paddr(paddr), .dbg_psel(psel), .dbg_penable(penable), .dbg_pwrite(pwrite), .dbg_pwdata(pwdata), .dbg_pstrb(pstrb),
    .dbg_prdata(prdata), .dbg_pready(pready), .dbg_pslverr(pslverr), .sub_timeout_irq(to_irq));
  int cyc = 0, pass = 0, fail = 0, irqs = 0, holds = 0;
  logic [33:0] rq [$]; int rt [$]; int at [$]; logic [1:0] bq [$];
  always @(posedge clk) begin
    cyc <= cyc + 1;
    if (rvalid && rready) begin rq.push_back({rresp, rdata}); rt.push_back(cyc); end
    if (arvalid && arready) at.push_back(cyc);
    if (bvalid && bready) bq.push_back(bresp);
    if (to_irq) irqs++;
    if (dut.o_hold[0]) holds++;
  end
  task automatic chk(input bit c, input string m);
    if (c) pass++; else begin fail++; $display("FAIL %s", m); end
  endtask
  task automatic aw_issue(input logic [31:0] a, input logic [31:0] d);
    @(negedge clk); awaddr = a; wdata = d; awvalid = 1; wvalid = 1; #0.1;
    while (!(awready && wready)) @(negedge clk);
    @(negedge clk); awvalid = 0; wvalid = 0;
  endtask
  task automatic axw(input logic [31:0] a, input logic [31:0] d, output logic [1:0] r);
    aw_issue(a, d);
    while (bq.size() == 0) @(negedge clk);
    r = bq.pop_front();
  endtask
  task automatic axr(input logic [31:0] a, output logic [31:0] d, output logic [1:0] r, output int lat);
    int t0;
    @(negedge clk); araddr = a; arvalid = 1; #0.1;
    while (!arready) @(negedge clk);
    @(negedge clk); arvalid = 0;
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
  localparam logic [31:0] SUB = 32'h00100000, TILE = 32'h00200000, CFG = 32'h00300000, SEC = 32'h00300100;
  logic [31:0] d, q; logic [1:0] r; logic e; int lat, lsub, lcfg, t0, dcyc;
  initial begin
    repeat (4) @(posedge sclk); rstn = 1; repeat (6) @(posedge sclk);
    // 1. partition-boundary CDC: both leaves of the 200 MHz 'sub' partition through ONE crossing
    axw(SUB, 32'h5B0C0001, r); chk(r == 2'b00, "write sub_ctrl");
    axw(SUB + 32'h100, 32'h5B0D0002, r); chk(r == 2'b00, "write sub_dma");
    axr(SUB, d, r, lsub); chk(r == 2'b00 && d == 32'h5B0C0001, $sformatf("read sub_ctrl %h", d));
    axr(SUB + 32'h100, d, r, lat); chk(r == 2'b00 && d == 32'h5B0D0002, $sformatf("read sub_dma %h", d));
    axw(CFG, 32'hC0F60000, r); chk(r == 2'b00, "write cfg");
    axr(CFG, d, r, lcfg); chk(r == 2'b00 && d == 32'hC0F60000, "read cfg");
    chk(lsub > lcfg, $sformatf("slow partition path longer (%0d vs %0d cycles)", lsub, lcfg));
    // 2. stamp-once tiles: 4 instances of soc9_split_tile, each tile independent
    for (int i = 0; i < 4; i++) begin
      axw(TILE + 32'h1000 * i, 32'h7100_0000 + i, r); chk(r == 2'b00, $sformatf("write tile%0d_ctrl", i));
      axw(TILE + 32'h1000 * i + 32'h104, 32'h7D00_0000 + i, r); chk(r == 2'b00, $sformatf("write tile%0d_dma+4", i));
    end
    for (int i = 0; i < 4; i++) begin
      axr(TILE + 32'h1000 * i, d, r, lat); chk(r == 2'b00 && d == 32'h7100_0000 + i, $sformatf("read tile%0d_ctrl %h", i, d));
      axr(TILE + 32'h1000 * i + 32'h104, d, r, lat); chk(r == 2'b00 && d == 32'h7D00_0000 + i, $sformatf("read tile%0d_dma+4 %h", i, d));
    end
    axr(TILE + 32'h800, d, r, lat); chk(r == 2'b11, $sformatf("hole inside tile_0 -> DECERR, got %b", r));
    apb(1, TILE + 32'h3008, 32'hDB6, q, e); chk(!e, "dbg write tile3_ctrl+8");
    axr(TILE + 32'h3008, d, r, lat); chk(r == 2'b00 && d == 32'hDB6, "cpu sees dbg write to tile3");
    // 3. MM-2 security through partitions: sec requires a secure AxPROT
    axw(SEC, 32'h5EC0, r); chk(r == 2'b00, "secure write sec");
    arprot = 3'b011; axr(SEC, d, r, lat); chk(r == 2'b10 && d == 0, $sformatf("non-secure read sec -> SLVERR, got %b", r));
    awprot = 3'b011; axw(SEC, 32'hBAD, r); chk(r == 2'b10, "non-secure write sec -> SLVERR");
    awprot = 3'b001; arprot = 3'b001; axr(SEC, d, r, lat); chk(r == 2'b00 && d == 32'h5EC0, "sec unchanged after denied write");
    apb(1, CFG, 32'hBAD, q, e); chk(e, "dbg write cfg (RO) -> SLVERR");
    // 4. ordering: strict: a write to cfg right after a write to the slow partition is held until that write completes
    holds = 0;
    aw_issue(SUB + 4, 32'h0D0E0001); aw_issue(CFG + 4, 32'h0D0E0002);
    while (bq.size() < 2) @(negedge clk);
    chk(bq[0] == 2'b00 && bq[1] == 2'b00, "both strict writes OK");
    chk(holds > 5, $sformatf("strict hold seen for %0d cycles while the slow write was in flight", holds));
    bq.delete();
    axr(CFG + 4, d, r, lat); chk(d == 32'h0D0E0002, "cfg+4 landed");
    axr(SUB + 4, d, r, lat); chk(d == 32'h0D0E0001, "sub_ctrl+4 landed");
    // 5. partition timeout + per-master response return: gate the subsystem clock and start a cpu read of 'sub'.
    //    Without waiting for the timeout, dbg reads cfg: it completes while cpu is still hung, then cpu times out.
    sclk_en = 0; irqs = 0;
    @(negedge clk); araddr = SUB; arvalid = 1; #0.1;
    while (!arready) @(negedge clk);
    @(negedge clk); arvalid = 0;
    repeat (2) @(negedge clk);
    t0 = cyc; apb(0, CFG, 0, q, e); dcyc = cyc - t0;
    chk(!e && q == 32'hC0F60000, $sformatf("dbg reads cfg while cpu is hung on sub (%h)", q));
    chk(dcyc < 25, $sformatf("dbg cfg read finished in %0d cycles while cpu is hung", dcyc));
    chk(rq.size() == 0 && irqs == 0, "cpu still waiting on sub after the dbg read (no response, no timeout yet)");
    while (rq.size() == 0) @(negedge clk);
    {r, d} = rq.pop_front(); lat = rt.pop_front() - at.pop_front();
    chk(r == 2'b10, $sformatf("hung partition read -> SLVERR, got %b", r));
    chk(lat >= 400 && lat < 440, $sformatf("timeout after %0d cycles (timeout_cycles 400)", lat));
    chk(irqs == 1, $sformatf("sub_timeout_irq pulsed %0d time(s)", irqs));
    $display("DBG_WHILE_HUNG dbg_cycles=%0d cpu_timeout_lat=%0d", dcyc, lat);
    axr(CFG, d, r, lat); chk(r == 2'b00 && d == 32'hC0F60000, "root not wedged: cfg read after the timeout answered");
    sclk_en = 1; repeat (200) @(negedge clk);
    axr(SUB, d, r, lat); chk(r == 2'b00 && d == 32'h5B0C0001, $sformatf("late response drained; sub_ctrl reads %h", d));
    chk(rq.size() == 0, "no stray late response reached the master");
    // 6. partition power isolation: power 'sub' down; ONE boundary isolator answers SLVERR, nothing hangs
    pwr = 0; repeat (20) @(negedge clk);
    axr(SUB, d, r, lat); chk(r == 2'b10, $sformatf("powered-down read -> SLVERR, got %b", r));
    chk(lat < 20, $sformatf("isolation answers locally in %0d cycles", lat));
    axw(SUB + 32'h100, 32'h1, r); chk(r == 2'b10, "powered-down write -> SLVERR");
    axr(TILE, d, r, lat); chk(r == 2'b00 && d == 32'h7100_0000, "other partitions unaffected while sub is off");
    pwr = 1; repeat (20) @(posedge sclk);
    axr(SUB, d, r, lat); chk(r == 2'b00 && d == 32'h0, $sformatf("after power-up sub_ctrl is reset (%h)", d));
    axw(SUB, 32'hA11FE, r); axr(SUB, d, r, lat); chk(r == 2'b00 && d == 32'hA11FE, "sub usable again");
    $display("LAT sub=%0d cfg=%0d", lsub, lcfg);
    $display("%s %0d/%0d", fail == 0 ? "PASS" : "FAIL", pass, pass + fail);
    $finish;
  end
  initial begin #200000; $display("TIMEOUT"); $finish; end
endmodule
