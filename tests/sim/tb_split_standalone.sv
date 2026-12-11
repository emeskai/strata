// Phase 8 standalone splitter test: the emitted soc8_split_hier_a (fc upstream) and the soc8_bus variant's
// soc8_split_hier_b (APB4 upstream) are simulated on their own, without soc8_fabric.sv -- as a physical block team
// would drop them into their partition. Only fc_soc_lib.sv / fc_p8_lib.sv are needed.
`timescale 1ns/1ps
module tb_child #(parameter logic [31:0] TAG = 32'h0, parameter int DLY = 1) (
  input logic clk, input logic rst_n, input logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data);
  logic busy; int cnt; logic [68:0] q;
  assign req_ready = !busy;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin busy <= 0; resp_valid <= 0; resp_data <= '0; cnt <= 0; q <= '0; end
    else if (req_valid && req_ready) begin busy <= 1; q <= req_data; cnt <= DLY; end
    else if (busy && !resp_valid) begin
      if (cnt <= 1) begin resp_valid <= 1; resp_data <= {q[68], 2'b00, q[67:36] ^ TAG}; end else cnt <= cnt - 1;
    end else if (resp_valid && resp_ready) begin resp_valid <= 0; busy <= 0; end
endmodule

module tb_split_standalone;
  logic clk = 0, rstn = 0;
  always #0.5 clk = ~clk;
  int pass = 0, fail = 0, cyc = 0;
  task automatic chk(input bit c, input string m);
    if (c) pass++; else begin fail++; $display("FAIL %s", m); end
  endtask
  // ---- fc-upstream splitter: soc8_split_hier_a (children ctrl_a @0x00100000, dma_a @0x00100100)
  logic uqv = 0, uqr, usv, usr = 1; logic [68:0] uqd = '0; logic [34:0] usd;
  logic a_qv, a_qr, a_sv, a_sr, b_qv, b_qr, b_sv, b_sr; logic [68:0] a_qd, b_qd; logic [34:0] a_sd, b_sd;
  soc8_split_hier_a u_a (.clk(clk), .rst_n(rstn), .up_req_valid(uqv), .up_req_ready(uqr), .up_req_data(uqd),
    .up_resp_valid(usv), .up_resp_ready(usr), .up_resp_data(usd),
    .dn_ctrl_a_req_valid(a_qv), .dn_ctrl_a_req_ready(a_qr), .dn_ctrl_a_req_data(a_qd), .dn_ctrl_a_resp_valid(a_sv), .dn_ctrl_a_resp_ready(a_sr), .dn_ctrl_a_resp_data(a_sd),
    .dn_dma_a_req_valid(b_qv), .dn_dma_a_req_ready(b_qr), .dn_dma_a_req_data(b_qd), .dn_dma_a_resp_valid(b_sv), .dn_dma_a_resp_ready(b_sr), .dn_dma_a_resp_data(b_sd));
  tb_child #(.TAG(32'hAAAA0000), .DLY(1)) c_a (.clk(clk), .rst_n(rstn), .req_valid(a_qv), .req_ready(a_qr), .req_data(a_qd), .resp_valid(a_sv), .resp_ready(a_sr), .resp_data(a_sd));
  tb_child #(.TAG(32'hBBBB0000), .DLY(8)) c_b (.clk(clk), .rst_n(rstn), .req_valid(b_qv), .req_ready(b_qr), .req_data(b_qd), .resp_valid(b_sv), .resp_ready(b_sr), .resp_data(b_sd));
  logic [34:0] rq [$]; int na = 0, nb = 0;
  always @(posedge clk) begin
    cyc <= cyc + 1;
    if (usv && usr) rq.push_back(usd);
    if (a_qv && a_qr) na <= na + 1;
    if (b_qv && b_qr) nb <= nb + 1;
  end
  task automatic send(input logic we, input logic [31:0] a);
    @(negedge clk); uqv = 1; uqd = {we, a, 32'h0, 4'h0}; #0.1;
    while (!uqr) @(negedge clk);
    @(negedge clk); uqv = 0;
  endtask
  // ---- APB4-upstream splitter: soc8_split_hier_b from soc8_bus (children ctrl_b @0x00200000, dma_b @0x00200100)
  logic [31:0] paddr = 0, pwdata = 0, prdata; logic [3:0] pstrb = 0; logic psel = 0, penable = 0, pwrite = 0, pready, pslverr;
  logic c_qv, c_qr, c_sv, c_sr, d_qv, d_qr, d_sv, d_sr; logic [68:0] c_qd, d_qd; logic [34:0] c_sd, d_sd;
  soc8_split_hier_b u_b (.clk(clk), .rst_n(rstn), .up_paddr(paddr), .up_psel(psel), .up_penable(penable), .up_pwrite(pwrite), .up_pwdata(pwdata), .up_pstrb(pstrb),
    .up_prdata(prdata), .up_pready(pready), .up_pslverr(pslverr),
    .dn_ctrl_b_req_valid(c_qv), .dn_ctrl_b_req_ready(c_qr), .dn_ctrl_b_req_data(c_qd), .dn_ctrl_b_resp_valid(c_sv), .dn_ctrl_b_resp_ready(c_sr), .dn_ctrl_b_resp_data(c_sd),
    .dn_dma_b_req_valid(d_qv), .dn_dma_b_req_ready(d_qr), .dn_dma_b_req_data(d_qd), .dn_dma_b_resp_valid(d_sv), .dn_dma_b_resp_ready(d_sr), .dn_dma_b_resp_data(d_sd));
  tb_child #(.TAG(32'hCCCC0000), .DLY(2)) c_c (.clk(clk), .rst_n(rstn), .req_valid(c_qv), .req_ready(c_qr), .req_data(c_qd), .resp_valid(c_sv), .resp_ready(c_sr), .resp_data(c_sd));
  tb_child #(.TAG(32'hDDDD0000), .DLY(3)) c_d (.clk(clk), .rst_n(rstn), .req_valid(d_qv), .req_ready(d_qr), .req_data(d_qd), .resp_valid(d_sv), .resp_ready(d_sr), .resp_data(d_sd));
  task automatic apb(input logic w, input logic [31:0] a, output logic [31:0] q, output logic e);
    @(negedge clk); psel = 1; pwrite = w; paddr = a;
    @(negedge clk); penable = 1; #0.1;
    while (!pready) @(negedge clk);
    q = prdata; e = pslverr;
    @(negedge clk); psel = 0; penable = 0;
  endtask
  logic [31:0] q; logic e; int n0;
  initial begin
    repeat (3) @(negedge clk); rstn = 1; repeat (3) @(negedge clk);
    // fc splitter: routing by immediate-child aperture, full address forwarded
    send(0, 32'h00100004); send(0, 32'h00100108);
    while (rq.size() < 2) @(negedge clk);
    chk(rq[0] == {1'b0, 2'b00, 32'h00100004 ^ 32'hAAAA0000}, $sformatf("ctrl_a routed, full address %h", rq[0]));
    chk(rq[1] == {1'b0, 2'b00, 32'h00100108 ^ 32'hBBBB0000}, $sformatf("dma_a routed, full address %h", rq[1]));
    rq.delete();
    // local hole (outside both children, even outside the partition aperture): DECERR, no child touched
    n0 = na + nb;
    send(0, 32'h00100300); send(1, 32'h00180000);
    while (rq.size() < 2) @(negedge clk);
    chk(rq[0] == {1'b0, 2'b11, 32'h0} && rq[1] == {1'b1, 2'b11, 32'h0}, $sformatf("holes -> DECERR %h %h", rq[0], rq[1]));
    chk(na + nb == n0, "hole did not touch any child");
    rq.delete();
    // multi-OT: slow child (dma_a, 8 cycles) first, fast child second -> responses still in order
    send(0, 32'h00100100); send(0, 32'h00100000); send(0, 32'h00100200);
    while (rq.size() < 3) @(negedge clk);
    chk(rq[0] == {1'b0, 2'b00, 32'h00100100 ^ 32'hBBBB0000} && rq[1] == {1'b0, 2'b00, 32'h00100000 ^ 32'hAAAA0000} && rq[2] == {1'b0, 2'b11, 32'h0},
        $sformatf("in-order across children %h %h %h", rq[0], rq[1], rq[2]));
    rq.delete();
    // APB4-upstream splitter
    apb(0, 32'h00200004, q, e); chk(!e && q == (32'h00200004 ^ 32'hCCCC0000), $sformatf("apb -> ctrl_b %h", q));
    apb(1, 32'h0020010C, q, e); chk(!e, "apb write -> dma_b");
    apb(0, 32'h00200800, q, e); chk(e, "apb hole -> pslverr");
    apb(0, 32'h00200104, q, e); chk(!e && q == (32'h00200104 ^ 32'hDDDD0000), $sformatf("apb -> dma_b %h", q));
    $display("%s %0d/%0d", fail == 0 ? "PASS" : "FAIL", pass, pass + fail);
    $finish;
  end
  initial begin #5000; $display("TIMEOUT"); $finish; end
endmodule
