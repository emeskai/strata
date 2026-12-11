// Phase 7B unit testbench: fc_sync_ratio_bridge (2 GHz <-> 500 MHz, 4:1) vs fc_cdc_fifo (3-FF), fc_sram_ecc
// (read_latency 3, SECDED with injected single / double bit errors) and fc_rst_sync_t (test_mode bypass).
`timescale 1ps/1ps
module tb_p7b_units;
  logic fclk = 0, sclk = 0, rst_n = 0;
  always #250 fclk = ~fclk;      // 2 GHz
  always #1000 sclk = ~sclk;     // 500 MHz, edge-aligned
  integer ck [0:1]; integer er [0:1];
  initial for (int g = 0; g < 2; g++) begin ck[g] = 0; er[g] = 0; end
  task automatic check(input int g, input string what, input logic [127:0] got, input logic [127:0] exp);
    ck[g]++;
    if (got !== exp) begin er[g]++; $display("FAIL [%0d] %s: got %h exp %h @%0t", g, what, got, exp, $time); end
  endtask
  // ---- two crossings, each with an echo leaf in the slow domain (resp = req + 1, 1 slow cycle)
  logic [1:0] fv, fr, rv, rr, sv, sr, bv, br; logic [68:0] fd [0:1]; logic [68:0] sd [0:1]; logic [34:0] rd [0:1]; logic [34:0] bd [0:1];
  fc_sync_ratio_bridge u_b (.fclk(fclk), .frst_n(rst_n), .f_req_valid(fv[0]), .f_req_ready(fr[0]), .f_req_data(fd[0]), .f_resp_valid(rv[0]), .f_resp_ready(rr[0]), .f_resp_data(rd[0]),
    .sclk(sclk), .srst_n(rst_n), .s_req_valid(sv[0]), .s_req_ready(sr[0]), .s_req_data(sd[0]), .s_resp_valid(bv[0]), .s_resp_ready(br[0]), .s_resp_data(bd[0]));
  fc_cdc_fifo #(.W(69), .AW(2), .SYNC(3)) u_q (.wclk(fclk), .wrst_n(rst_n), .in_valid(fv[1]), .in_ready(fr[1]), .in_data(fd[1]),
    .rclk(sclk), .rrst_n(rst_n), .out_valid(sv[1]), .out_ready(sr[1]), .out_data(sd[1]));
  fc_cdc_fifo #(.W(35), .AW(2), .SYNC(3)) u_s (.wclk(sclk), .wrst_n(rst_n), .in_valid(bv[1]), .in_ready(br[1]), .in_data(bd[1]),
    .rclk(fclk), .rrst_n(rst_n), .out_valid(rv[1]), .out_ready(rr[1]), .out_data(rd[1]));
  for (genvar k = 0; k < 2; k++) begin : g_echo
    logic hv; logic [34:0] hd;
    assign sr[k] = !hv; assign bv[k] = hv; assign bd[k] = hd;
    always_ff @(posedge sclk or negedge rst_n)
      if (!rst_n) hv <= 1'b0;
      else begin
        if (hv && br[k]) hv <= 1'b0;
        if (sv[k] && sr[k]) begin hv <= 1'b1; hd <= {sd[k][68], 2'b00, sd[k][35:4] + 32'd1}; end
      end
  end
  integer lat [0:1]; integer cnt [0:1];
  task automatic xfer(input int k, input int n);
    integer t0;
    for (int i = 0; i < n; i++) begin
      @(posedge fclk) #1 fd[k] = {1'b0, 32'(i), 32'(i * 7 + k), 4'hf}; fv[k] = 1; rr[k] = 1; t0 = $time;
      forever begin @(negedge fclk); if (fr[k]) break; end
      @(posedge fclk) #1 fv[k] = 0;
      forever begin @(negedge fclk); if (rv[k]) break; end
      check(0, "crossing echo", rd[k], {1'b0, 2'b00, 32'(i * 7 + k + 1)});
      lat[k] += ($time - t0 + 499) / 500; cnt[k]++;
      @(posedge fclk) #1 rr[k] = 0;
      repeat (i % 3) @(posedge fclk);
    end
  endtask
  // ---- SRAM: fc_sram_ecc (100-bit entries, read_latency 3) over a behavioural macro with a 3-cycle read pipe
  localparam int W = 100, MW = W + 7 * 4;
  logic c_we = 0, c_re = 0; logic [3:0] c_a = 0; logic [W-1:0] c_wd = 0, c_wm = 0; logic ij_s = 0, ij_d = 0;
  wire [W-1:0] c_rd; wire c_rv, c_sbe, c_dbe; wire m_we, m_re; wire [3:0] m_a; wire [MW-1:0] m_wd, m_wm; logic [MW-1:0] m_rd;
  fc_sram_ecc #(.WIDTH(W), .IW(4), .RL(3), .ECC(1'b1)) u_e (.clk(fclk), .rst_n(rst_n), .c_wr_en(c_we), .c_rd_en(c_re), .c_addr(c_a), .c_wdata(c_wd), .c_wmask(c_wm),
    .c_rdata(c_rd), .c_rvalid(c_rv), .c_sbe(c_sbe), .c_dbe(c_dbe), .inj_sbe(ij_s), .inj_dbe(ij_d),
    .m_wr_en(m_we), .m_rd_en(m_re), .m_addr(m_a), .m_wdata(m_wd), .m_wmask(m_wm), .m_rdata(m_rd));
  logic [MW-1:0] mem [0:15]; logic [MW-1:0] p1, p2;
  always @(posedge fclk) begin
    if (m_we) mem[m_a] <= (mem[m_a] & ~m_wm) | (m_wd & m_wm);
    p1 <= m_re ? mem[m_a] : 'x; p2 <= p1; m_rd <= p2;   // data valid 3 cycles after the sampling edge
  end
  task automatic swr(input [3:0] a, input [W-1:0] d, input s, input dd);
    @(posedge fclk) #1 c_we = 1; c_a = a; c_wd = d; c_wm = '1; ij_s = s; ij_d = dd;
    @(posedge fclk) #1 c_we = 0; ij_s = 0; ij_d = 0;
  endtask
  task automatic srd(input [3:0] a, output [W-1:0] d, output s, output dd, output integer l);
    integer n; n = 0;
    @(posedge fclk) #1 c_re = 1; c_a = a;
    @(posedge fclk) #1 c_re = 0;
    while (!c_rv) begin @(posedge fclk); #1 n++; end
    d = c_rd; s = c_sbe; dd = c_dbe; l = n + 1;
  endtask
  logic [W-1:0] q; logic s, dd; integer l; logic tm = 0, arn = 0; wire srn;
  fc_rst_sync_t u_rs (.test_mode(tm), .clk(fclk), .arst_n(arn), .rst_n(srn));
  initial begin
    fv = 0; rr = 0;
    lat[0] = 0; lat[1] = 0; cnt[0] = 0; cnt[1] = 0;
    repeat (4) @(posedge sclk); rst_n = 1; repeat (4) @(posedge sclk);
    xfer(0, 40); xfer(1, 40);
    $display("CROSS sync_ratio_bridge avg round trip %0d fast cycles, cdc_fifo(3FF) %0d fast cycles", lat[0] / cnt[0], lat[1] / cnt[1]);
    check(0, "bridge is faster than the async FIFO", lat[0] < lat[1], 1);
    // SRAM
    for (int e = 0; e < 4; e++) swr(4'(e), {4'(e), 96'h0123456789abcdef_00000000 + 96'(e)}, 0, 0);
    for (int e = 0; e < 4; e++) begin
      srd(4'(e), q, s, dd, l);
      check(1, "ecc clean read", {q, s, dd}, {{4'(e), 96'h0123456789abcdef_00000000 + 96'(e)}, 2'b00});
      check(1, "read_latency 3: rvalid 3 cycles after the read is sampled", l, 3);
    end
    swr(4'd5, 100'h5a5a5a5a5a5a5a5a5a5a5a5a5, 1, 0);
    check(1, "sbe injected in storage", mem[5][0], 1'b0);
    srd(4'd5, q, s, dd, l); check(1, "sbe corrected + flagged", {q, s, dd}, {100'h5a5a5a5a5a5a5a5a5a5a5a5a5, 2'b10});
    swr(4'd6, 100'h3c3c3c3c3c3c3c3c3c3c3c3c3, 0, 1);
    srd(4'd6, q, s, dd, l); check(1, "dbe detected", {s, dd}, 2'b01);
    swr(4'd6, 100'h3c3c3c3c3c3c3c3c3c3c3c3c3, 0, 0);
    srd(4'd6, q, s, dd, l); check(1, "rewrite repairs the dbe entry", {q, s, dd}, {100'h3c3c3c3c3c3c3c3c3c3c3c3c3, 2'b00});
    // partial lane mask (lane 1 only) keeps the other lanes and their check bits intact
    @(posedge fclk) #1 c_we = 1; c_a = 4'd5; c_wd = {100{1'b1}}; c_wm = {36'd0, 32'hffffffff, 32'd0};
    @(posedge fclk) #1 c_we = 0;
    srd(4'd5, q, s, dd, l); check(1, "lane write keeps other lanes (their injected flips still corrected)", {q, s, dd}, {100'h5_a5a5a5a5_ffffffff_a5a5a5a5, 2'b10});
    // rst_sync_t
    @(posedge fclk) #1; check(1, "rst sync held in reset", srn, 0);
    arn = 1; @(posedge fclk) #1; check(1, "rst sync: 1 cycle after release still low", srn, 0);
    @(posedge fclk) #1; check(1, "rst sync: released after 2 cycles", srn, 1);
    tm = 1; arn = 0; #1 check(1, "test_mode: reset follows pin (assert)", srn, 0);
    arn = 1; #1 check(1, "test_mode: reset follows pin (release, no sync)", srn, 1);
    $display("CROSS checks=%0d errors=%0d", ck[0], er[0]);
    $display("SRAM checks=%0d errors=%0d", ck[1], er[1]);
    $finish;
  end
endmodule
