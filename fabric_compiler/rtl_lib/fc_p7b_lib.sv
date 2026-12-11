// fabric-compiler Phase 7B library (hand-written, generic; no project-specific content).
// fc_wr_order          per-master strict cross-target write ordering gate
// fc_sync_ratio_bridge synchronous integer-ratio clock bridge (edge-aligned fast/slow clocks, no synchronizers)
// fc_rst_sync_t        reset synchronizer with a DFT test_mode bypass
// fc_secded32          SECDED(39,32) Hamming encoder / decoder
// fc_sram_ecc          SRAM macro adapter: fixed read latency (generated rvalid), SECDED per 32-bit lane, error injection

// ordering: strict. A write to a different target than the master's previous write is held while any earlier
// write of this master is still outstanding (its response has not returned). Reads are not held.
module fc_wr_order #(parameter int TW = 4, parameter int CW = 4) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, input logic req_we, input logic [TW-1:0] req_tgt,
  input  logic acc,           // the request is granted this cycle
  input  logic wdone,         // a write response of this master returns this cycle
  output logic hold, output logic [CW-1:0] pend, output logic [TW-1:0] last
);
  assign hold = req_valid && req_we && (pend != '0) && (req_tgt != last);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin pend <= '0; last <= '0; end
    else begin
      pend <= pend + CW'(acc && req_we) - CW'(wdone);
      if (acc && req_we) last <= req_tgt;
    end
  end
endmodule

// Synchronous integer-ratio bridge. fclk and sclk come from one source (sclk = fclk / N, rising edges aligned), so
// every crossing is an ordinary single-fast-period timing path that STA checks: no synchronizers, no Gray pointers.
// One request and one response in flight each way (toggle handshake). Latency: <= 1 slow cycle each way.
module fc_sync_ratio_bridge #(parameter int QW = 69, parameter int SW = 35) (
  input  logic fclk, input logic frst_n,
  input  logic f_req_valid, output logic f_req_ready, input logic [QW-1:0] f_req_data,
  output logic f_resp_valid, input logic f_resp_ready, output logic [SW-1:0] f_resp_data,
  input  logic sclk, input logic srst_n,
  output logic s_req_valid, input logic s_req_ready, output logic [QW-1:0] s_req_data,
  input  logic s_resp_valid, output logic s_resp_ready, input logic [SW-1:0] s_resp_data
);
  logic q_tog, q_ack, r_tog, r_ack, q_take, r_take;
  logic [QW-1:0] q_dat; logic [SW-1:0] r_dat;
  // fast -> slow
  assign f_req_ready = (q_tog == q_ack);
  always_ff @(posedge fclk or negedge frst_n) if (!frst_n) q_tog <= 1'b0; else if (f_req_valid && f_req_ready) q_tog <= ~q_tog;
  always_ff @(posedge fclk) if (f_req_valid && f_req_ready) q_dat <= f_req_data;
  assign q_take = (q_tog != q_ack) && (!s_req_valid || s_req_ready);
  always_ff @(posedge sclk or negedge srst_n) begin
    if (!srst_n) begin s_req_valid <= 1'b0; q_ack <= 1'b0; end
    else begin
      if (s_req_valid && s_req_ready) s_req_valid <= 1'b0;
      if (q_take) begin s_req_valid <= 1'b1; q_ack <= q_tog; end
    end
  end
  always_ff @(posedge sclk) if (q_take) s_req_data <= q_dat;
  // slow -> fast
  assign s_resp_ready = (r_tog == r_ack);
  always_ff @(posedge sclk or negedge srst_n) if (!srst_n) r_tog <= 1'b0; else if (s_resp_valid && s_resp_ready) r_tog <= ~r_tog;
  always_ff @(posedge sclk) if (s_resp_valid && s_resp_ready) r_dat <= s_resp_data;
  assign r_take = (r_tog != r_ack) && (!f_resp_valid || f_resp_ready);
  always_ff @(posedge fclk or negedge frst_n) begin
    if (!frst_n) begin f_resp_valid <= 1'b0; r_ack <= 1'b0; end
    else begin
      if (f_resp_valid && f_resp_ready) f_resp_valid <= 1'b0;
      if (r_take) begin f_resp_valid <= 1'b1; r_ack <= r_tog; end
    end
  end
  always_ff @(posedge fclk) if (r_take) f_resp_data <= r_dat;
endmodule

// Reset synchronizer with DFT bypass: in test_mode the reset comes straight from the (tester-controlled) pin, so
// ATPG controls it and the synchronizer flops are not in the reset path.
module fc_rst_sync_t (input logic test_mode, input logic clk, input logic arst_n, output logic rst_n);
  logic q1, q2;
  always_ff @(posedge clk or negedge arst_n) begin
    if (!arst_n) begin q1 <= 1'b0; q2 <= 1'b0; end
    else begin q1 <= 1'b1; q2 <= q1; end
  end
  assign rst_n = test_mode ? arst_n : q2;
endmodule

// SECDED(39,32): Hamming(38,32) (check bits at codeword positions 1,2,4,8,16,32) + overall parity.
// Stored layout: {overall, hamming[5:0], data[31:0]}.
module fc_secded32 (
  input  logic [31:0] enc_d, output logic [6:0] enc_c,
  input  logic [31:0] dec_d, input logic [6:0] dec_c,
  output logic [31:0] dec_q, output logic sbe, output logic dbe
);
  function automatic logic [5:0] dpos(input int i);   // codeword position (1-based) of data bit i
    int p, k; p = 0; k = 0;
    for (int pos = 1; pos < 39; pos++) if ((pos & (pos - 1)) != 0) begin if (k == i) p = pos; k++; end
    return 6'(p);
  endfunction
  function automatic logic [5:0] ham(input logic [31:0] d);
    logic [5:0] h; h = '0;
    for (int i = 0; i < 32; i++) if (d[i]) h = h ^ dpos(i);
    return h;
  endfunction
  assign enc_c = {^{enc_d, ham(enc_d)}, ham(enc_d)};
  logic [5:0] syn; logic par;
  assign syn = ham(dec_d) ^ dec_c[5:0];
  assign par = ^{dec_d, dec_c};
  always_comb begin
    dec_q = dec_d;
    for (int i = 0; i < 32; i++) if (par && syn == dpos(i)) dec_q[i] = ~dec_d[i];
  end
  assign sbe = par;                    // odd number of flips: single (correctable; data or check bit)
  assign dbe = !par && (syn != '0);    // even number, non-zero syndrome: double (detected)
endmodule

// SRAM macro adapter for one memory window (sits between fc_mem_coalesce's SRAM port and the macro pins).
//  * RL: fixed macro read latency (>= 1). rvalid is generated here (macro pins have no rvalid).
//  * ECC: SECDED per 32-bit lane; check bits appended above the data ({chk[7*NSUB-1:0], data}). Lane masks are
//    widened to whole lanes; inj_sbe / inj_dbe flip bit 0 (/ bits 0 and 1) of every lane of the next write.
module fc_sram_ecc #(parameter int WIDTH = 64, parameter int IW = 4, parameter int RL = 1, parameter bit ECC = 1'b1,
                     parameter int NSUB = (WIDTH + 31) / 32, parameter int MW = WIDTH + (ECC ? 7 * NSUB : 0)) (
  input  logic clk, input logic rst_n,
  // core side
  input  logic c_wr_en, input logic c_rd_en, input logic [IW-1:0] c_addr,
  input  logic [WIDTH-1:0] c_wdata, input logic [WIDTH-1:0] c_wmask,
  output logic [WIDTH-1:0] c_rdata, output logic c_rvalid, output logic c_sbe, output logic c_dbe,
  input  logic inj_sbe, input logic inj_dbe,
  // macro side
  output logic m_wr_en, output logic m_rd_en, output logic [IW-1:0] m_addr,
  output logic [MW-1:0] m_wdata, output logic [MW-1:0] m_wmask, input logic [MW-1:0] m_rdata
);
  localparam int SW = 32 * NSUB;
  assign m_wr_en = c_wr_en; assign m_rd_en = c_rd_en; assign m_addr = c_addr;
  logic [RL-1:0] rv;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) rv <= '0;
    else rv <= (RL > 1) ? RL'({rv, c_rd_en}) : RL'(c_rd_en);
  end
  assign c_rvalid = rv[RL-1];
  if (ECC) begin : g_ecc
    logic [SW-1:0] wd, rd, q, lm; logic [7*NSUB-1:0] wc, rc; logic [NSUB-1:0] s, d;
    assign wd = SW'(c_wdata); assign rd = SW'(m_rdata[WIDTH-1:0]); assign rc = m_rdata[MW-1:WIDTH];
    for (genvar l = 0; l < NSUB; l++) begin : g_l
      logic [31:0] dq; logic [6:0] c;
      fc_secded32 u_c (.enc_d(wd[32*l +: 32]), .enc_c(c), .dec_d(rd[32*l +: 32]), .dec_c(rc[7*l +: 7]), .dec_q(dq), .sbe(s[l]), .dbe(d[l]));
      assign wc[7*l +: 7] = c;
      assign q[32*l +: 32] = dq;
      assign lm[32*l +: 32] = {32{|c_wmask[32*l +: ((l == NSUB-1) ? (WIDTH - 32*l) : 32)]}};
    end
    logic [SW-1:0] fl; logic [7*NSUB+SW-1:0] cw;
    always_comb for (int l = 0; l < NSUB; l++) fl[32*l +: 32] = {30'd0, inj_dbe, inj_sbe || inj_dbe};
    assign cw = {wc, (wd ^ fl)};
    always_comb begin m_wdata = '0; m_wdata[WIDTH-1:0] = cw[WIDTH-1:0]; m_wdata[MW-1:WIDTH] = wc; end
    always_comb begin
      m_wmask = '0;
      m_wmask[WIDTH-1:0] = lm[WIDTH-1:0];
      for (int l = 0; l < NSUB; l++) m_wmask[WIDTH + 7*l +: 7] = {7{lm[32*l]}};
    end
    assign c_rdata = q[WIDTH-1:0];
    assign c_sbe = c_rvalid && (|s) && !(|d);
    assign c_dbe = c_rvalid && (|d);
  end else begin : g_raw
    assign m_wdata = c_wdata; assign m_wmask = c_wmask; assign c_rdata = m_rdata[WIDTH-1:0];
    assign c_sbe = 1'b0; assign c_dbe = 1'b0;
  end
endmodule
