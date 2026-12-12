// Wave 3: generated fabric with an APB4 external port and an AXI4-Lite external port, each attached to a real
// slave responder (APB4: PREADY wait states and PSLVERR; AXI4-Lite: BVALID / RVALID stalls, SLVERR, AxPROT check).
`timescale 1ns/1ps
module tb_wave3_ext;
  logic clk = 0, rstn = 0;
  always #1 clk = ~clk;
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0, rdata; logic [3:0] wstrb = 4'hf; logic [2:0] awprot = 3'b000, arprot = 3'b000;
  logic awvalid = 0, awready, wvalid = 0, wready, bvalid, bready = 1, arvalid = 0, arready, rvalid, rready = 1;
  logic [1:0] bresp, rresp;
  // APB4 external port
  logic psel, penable, pwrite, pready, pslverr; logic [31:0] paddr, pwdata, prdata; logic [3:0] pstrb;
  // AXI4-Lite external port
  logic [31:0] x_awaddr, x_wdata, x_araddr, x_rdata; logic [2:0] x_awprot, x_arprot; logic [3:0] x_wstrb; logic [1:0] x_bresp, x_rresp;
  logic x_awvalid, x_awready, x_wvalid, x_wready, x_bvalid, x_bready, x_arvalid, x_arready, x_rvalid, x_rready;
  w3ext_fabric dut (.clk_core(clk), .rst_n_core(rstn),
    .cpu_awaddr(awaddr), .cpu_awprot(awprot), .cpu_awvalid(awvalid), .cpu_awready(awready), .cpu_wdata(wdata), .cpu_wstrb(wstrb), .cpu_wvalid(wvalid), .cpu_wready(wready),
    .cpu_bresp(bresp), .cpu_bvalid(bvalid), .cpu_bready(bready), .cpu_araddr(araddr), .cpu_arprot(arprot), .cpu_arvalid(arvalid), .cpu_arready(arready),
    .cpu_rdata(rdata), .cpu_rresp(rresp), .cpu_rvalid(rvalid), .cpu_rready(rready),
    .apbx_ext_psel(psel), .apbx_ext_penable(penable), .apbx_ext_pwrite(pwrite), .apbx_ext_paddr(paddr), .apbx_ext_pwdata(pwdata), .apbx_ext_pstrb(pstrb),
    .apbx_ext_prdata(prdata), .apbx_ext_pready(pready), .apbx_ext_pslverr(pslverr),
    .axix_ext_awaddr(x_awaddr), .axix_ext_awprot(x_awprot), .axix_ext_awvalid(x_awvalid), .axix_ext_awready(x_awready),
    .axix_ext_wdata(x_wdata), .axix_ext_wstrb(x_wstrb), .axix_ext_wvalid(x_wvalid), .axix_ext_wready(x_wready),
    .axix_ext_bresp(x_bresp), .axix_ext_bvalid(x_bvalid), .axix_ext_bready(x_bready),
    .axix_ext_araddr(x_araddr), .axix_ext_arprot(x_arprot), .axix_ext_arvalid(x_arvalid), .axix_ext_arready(x_arready),
    .axix_ext_rdata(x_rdata), .axix_ext_rresp(x_rresp), .axix_ext_rvalid(x_rvalid), .axix_ext_rready(x_rready));
  int pass = 0, fail = 0, apb_waits = 0, apb_viol = 0, axi_viol = 0;
  task automatic chk(input bit c, input string m);
    if (c) pass++; else begin fail++; $display("FAIL %s", m); end
  endtask
  // ---- APB4 slave: 16 words; wait states = paddr[5:2] % 3; offset 0xFC answers PSLVERR; pstrb honoured
  logic [31:0] amem [0:15]; int await_n = 0; logic hang = 0;
  assign pready = penable && !hang && (await_n == 0);
  assign prdata = (penable && pready && !pwrite) ? amem[paddr[5:2]] : 32'h0;
  assign pslverr = penable && pready && (paddr[11:0] == 12'hFFC);
  always @(posedge clk) begin
    if (psel && !penable) await_n <= paddr[5:2] % 3;
    else if (penable && await_n != 0) begin await_n <= await_n - 1; apb_waits++; end
    if (penable && !psel) apb_viol++;
    if (penable && pready && pwrite && paddr[11:0] != 12'hFFC)
      for (int b = 0; b < 4; b++) if (pstrb[b]) amem[paddr[5:2]][8*b +: 8] <= pwdata[8*b +: 8];
  end
  // ---- AXI4-Lite slave: 16 words; random-ish AW/W/AR ready and B/R stalls; offset 0xFF0 answers SLVERR; logs AxPROT
  logic [31:0] xmem [0:15]; logic [31:0] lfsr = 32'h1;
  logic aw_got, w_got; logic [31:0] aw_a, w_d; logic [3:0] w_s; logic [2:0] last_awprot, last_arprot;
  logic [31:0] r_q [0:7]; logic [1:0] rr_q [0:7]; logic [1:0] b_q [0:7]; logic [3:0] bw = 0, br = 0, rw = 0, rrp = 0;
  always @(posedge clk) lfsr <= {lfsr[30:0], lfsr[31] ^ lfsr[21] ^ lfsr[1] ^ lfsr[0]};
  assign x_awready = !aw_got && lfsr[3];
  assign x_wready = !w_got && lfsr[5];
  assign x_arready = lfsr[7] && (4'(rw - rrp) < 4);
  assign x_bvalid = (bw != br) && lfsr[9];
  assign x_bresp = b_q[br[2:0]];
  assign x_rvalid = (rw != rrp) && lfsr[11];
  assign x_rdata = r_q[rrp[2:0]];
  assign x_rresp = rr_q[rrp[2:0]];
  always @(posedge clk or negedge rstn) begin
    if (!rstn) begin aw_got <= 0; w_got <= 0; end
    else begin
      // VALID must stay high until READY (manager side): checked on the fabric's AW / W / AR outputs
      if (x_awvalid && x_awready) begin aw_got <= 1; aw_a = x_awaddr; last_awprot <= x_awprot; end
      if (x_wvalid && x_wready) begin w_got <= 1; w_d = x_wdata; w_s = x_wstrb; end
      if ((aw_got || (x_awvalid && x_awready)) && (w_got || (x_wvalid && x_wready))) begin
        if (aw_a[11:0] == 12'hFF0) begin b_q[bw[2:0]] <= 2'b10; bw <= bw + 1; end
        else begin for (int b = 0; b < 4; b++) if (w_s[b]) xmem[aw_a[5:2]][8*b +: 8] <= w_d[8*b +: 8]; b_q[bw[2:0]] <= 2'b00; bw <= bw + 1; end
        aw_got <= 0; w_got <= 0;
      end
      if (x_bvalid && x_bready) br <= br + 1;
      if (x_rvalid && x_rready) rrp <= rrp + 1;
      if (x_arvalid && x_arready) begin
        last_arprot <= x_arprot;
        r_q[rw[2:0]] <= (x_araddr[11:0] == 12'hFF0) ? 32'h0 : xmem[x_araddr[5:2]]; rr_q[rw[2:0]] <= (x_araddr[11:0] == 12'hFF0) ? 2'b10 : 2'b00; rw <= rw + 1;
      end
    end
  end
  logic awv_q, wv_q, arv_q; logic [31:0] ara_q;
  always @(posedge clk) begin
    if ((awv_q && !x_awvalid) || (wv_q && !x_wvalid) || (arv_q && !x_arvalid) || (arv_q && x_araddr != ara_q)) axi_viol++;
    awv_q <= x_awvalid && !x_awready; wv_q <= x_wvalid && !x_wready; arv_q <= x_arvalid && !x_arready; ara_q <= x_araddr;
  end
  // ---- cpu (AXI4-Lite manager on the fabric slave port)
  task automatic axw(input logic [31:0] a, input logic [31:0] d, input logic [3:0] s, output logic [1:0] r);
    @(negedge clk); awaddr = a; wdata = d; wstrb = s; awvalid = 1; wvalid = 1;
    fork
      begin while (1) begin @(posedge clk); if (awready) break; end @(negedge clk); awvalid = 0; end
      begin while (1) begin @(posedge clk); if (wready) break; end @(negedge clk); wvalid = 0; end
    join
    while (1) begin @(posedge clk); if (bvalid) break; end
    r = bresp;
  endtask
  task automatic axr(input logic [31:0] a, output logic [31:0] d, output logic [1:0] r);
    @(negedge clk); araddr = a; arvalid = 1;
    while (1) begin @(posedge clk); if (arready) break; end
    @(negedge clk); arvalid = 0;
    while (1) begin @(posedge clk); if (rvalid) break; end
    d = rdata; r = rresp;
  endtask
  logic [31:0] d; logic [1:0] r;
  localparam logic [31:0] APB = 32'h10000, AXI = 32'h20000;
  initial begin
    for (int i = 0; i < 16; i++) begin amem[i] = 0; xmem[i] = 0; end
    repeat (5) @(posedge clk); rstn = 1; repeat (3) @(posedge clk);
    // APB4: writes and reads with 0..2 wait states, byte strobes, PSLVERR
    for (int i = 0; i < 6; i++) begin axw(APB + 4 * i, 32'hA0B0_0000 + i, 4'hf, r); chk(r == 2'b00, $sformatf("apb write %0d", i)); end
    for (int i = 0; i < 6; i++) begin axr(APB + 4 * i, d, r); chk(r == 2'b00 && d == 32'hA0B0_0000 + i, $sformatf("apb read %0d = %h", i, d)); end
    axw(APB + 4, 32'h0000_00EE, 4'h1, r); axr(APB + 4, d, r); chk(d == 32'hA0B0_00EE, $sformatf("apb pstrb merge %h", d));
    axw(APB + 32'hFFC, 32'h1, 4'hf, r); chk(r == 2'b10, $sformatf("apb pslverr write -> SLVERR (%b)", r));
    axr(APB + 32'hFFC, d, r); chk(r == 2'b10, $sformatf("apb pslverr read -> SLVERR (%b)", r));
    chk(apb_waits > 0, $sformatf("apb wait states seen (%0d)", apb_waits));
    // AXI4-Lite: stalled B / R channels, SLVERR, byte strobes, AxPROT propagated from the master
    for (int i = 0; i < 6; i++) begin awprot = 3'(i); axw(AXI + 4 * i, 32'hC0D0_0000 + i, 4'hf, r); chk(r == 2'b00 && last_awprot == 3'(i), $sformatf("axi write %0d awprot %b", i, last_awprot)); end
    for (int i = 0; i < 6; i++) begin arprot = 3'(7 - i); axr(AXI + 4 * i, d, r); chk(r == 2'b00 && d == 32'hC0D0_0000 + i && last_arprot == 3'(7 - i), $sformatf("axi read %0d = %h arprot %b", i, d, last_arprot)); end
    axw(AXI + 8, 32'h00EE_0000, 4'h4, r); axr(AXI + 8, d, r); chk(d == 32'hC0EE_0002, $sformatf("axi wstrb merge %h", d));
    axw(AXI + 32'hFF0, 32'h1, 4'hf, r); chk(r == 2'b10, "axi SLVERR write");
    axr(AXI + 32'hFF0, d, r); chk(r == 2'b10, "axi SLVERR read");
    chk(x_awaddr[31:12] == 0 && x_araddr[31:12] == 0, "axi port sees block offsets (AxPROT bits stripped)");
    // regs still answer; a hung APB slave times out with SLVERR (timeout_cycles 64)
    axw(32'h4, 32'h1234, 4'hf, r); axr(32'h4, d, r); chk(r == 2'b00 && d == 32'h1234, "csr block");
    hang = 1; axr(APB, d, r); chk(r == 2'b10, $sformatf("hung apb slave -> SLVERR (%b)", r)); hang = 0;
    chk(apb_viol == 0, "apb protocol"); chk(axi_viol == 0, $sformatf("axi valid stable until ready (%0d)", axi_viol));
    $display("%s: %0d checks", fail == 0 ? "PASS" : "FAIL", pass + fail);
    $finish;
  end
  initial begin #400000; $display("TIMEOUT FAIL"); $finish; end
endmodule
