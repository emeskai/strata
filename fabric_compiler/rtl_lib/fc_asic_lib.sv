// fabric-compiler ASIC library (static, not generated): skid buffer and
// multi-hop link. Written from scratch; generic, no project-specific content.

// Full-throughput two-entry elastic buffer (behaves exactly like a skid buffer:
// 1-cycle latency, accepts every cycle while the consumer drains). Every output
// (out_valid, out_data, in_ready) comes straight from a flop or a 2:1 mux of flops
// selected by a flop, so neither the valid/data path nor the ready path crosses
// this stage combinationally.
// 2 GHz detail (from the acc64h OpenROAD critical path): the wide data registers are
// written with an enable that depends only on in_valid and local pointer/count flops,
// never on out_ready. out_ready only steers the 2-bit count and the read pointer, so
// a downstream ready cannot fan out into W-bit load enables (the old skid's 'take').
module fc_skid #(parameter int W = 32) (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         in_valid,
  output logic         in_ready,
  input  logic [W-1:0] in_data,
  output logic         out_valid,
  input  logic         out_ready,
  output logic [W-1:0] out_data
);
  logic [W-1:0] e0, e1;
  logic         wp, rp;        // write / read pointer
  logic         nz, full;      // count != 0, count == 2 (one-hot-ish count state)
  wire push = in_valid && !full;
  wire pop  = nz && out_ready;
  assign in_ready  = !full;
  assign out_valid = nz;
  // Read pointer replicated per 16-bit slice (acc64h: one rp flop driving a ~90-bit mux select
  // cost ~100 ps of repeaters). Copies toggle together; keep stops synthesis merging them.
  localparam int NS = (W + 15) / 16;
  (* keep *) logic [NS-1:0] rp_c;
  for (genvar j = 0; j < NS; j++) begin : g_rp
    localparam int LO = 16 * j;
    localparam int HI = (16 * j + 15 < W) ? 16 * j + 15 : W - 1;
    always_ff @(posedge clk or negedge rst_n)
      if (!rst_n) rp_c[j] <= 1'b0; else if (pop) rp_c[j] <= !rp_c[j];
    assign out_data[HI:LO] = rp_c[j] ? e1[HI:LO] : e0[HI:LO];
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin wp <= 1'b0; rp <= 1'b0; nz <= 1'b0; full <= 1'b0; end
    else begin
      if (push) wp <= !wp;
      if (pop)  rp <= !rp;
      case ({push, pop})
        2'b10: begin nz <= 1'b1; full <= nz; end
        2'b01: begin full <= 1'b0; nz <= full; end
        default: ;
      endcase
    end
  end
  // data enables: local flops only. Entry wp is free whenever !full, so it may be written every
  // such cycle; only push (in_valid) advances wp. This keeps in_valid (an upstream valid && select,
  // the acc64h 2 GHz endpoint) out of the W-bit enable fan-out.
  // wp/full are replicated per 16-bit slice too (acc64h: one wp flop -> ~180 enables through two
  // repeater trees was the next 2 GHz path, -56 ps in u_hub/u_wq_1_1).
  (* keep *) logic [NS-1:0] wp_c, full_c;
  for (genvar j = 0; j < NS; j++) begin : g_wr
    localparam int LO = 16 * j;
    localparam int HI = (16 * j + 15 < W) ? 16 * j + 15 : W - 1;
    always_ff @(posedge clk or negedge rst_n)
      if (!rst_n) begin wp_c[j] <= 1'b0; full_c[j] <= 1'b0; end
      else begin
        if (push) wp_c[j] <= !wp_c[j];
        if (push && !pop) full_c[j] <= nz; else if (pop && !push) full_c[j] <= 1'b0;
      end
    always_ff @(posedge clk) begin
      if (!full_c[j] && !wp_c[j]) e0[HI:LO] <= in_data[HI:LO];
      if (!full_c[j] &&  wp_c[j]) e1[HI:LO] <= in_data[HI:LO];
    end
  end
endmodule

// Multi-hop wire pipeline between the hub and one group: N skid stages on each
// of the four channels (AR, write request {addr,strb,data}, R, B). N = 0 is a wire.
module fc_link #(parameter int N = 1) (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        ar_i_valid, output logic ar_i_ready, input  logic [31:0] ar_i_data,
  output logic        ar_o_valid, input  logic ar_o_ready, output logic [31:0] ar_o_data,
  input  logic        wq_i_valid, output logic wq_i_ready, input  logic [67:0] wq_i_data,
  output logic        wq_o_valid, input  logic wq_o_ready, output logic [67:0] wq_o_data,
  input  logic        r_i_valid,  output logic r_i_ready,  input  logic [33:0] r_i_data,
  output logic        r_o_valid,  input  logic r_o_ready,  output logic [33:0] r_o_data,
  input  logic        b_i_valid,  output logic b_i_ready,  input  logic [1:0]  b_i_data,
  output logic        b_o_valid,  input  logic b_o_ready,  output logic [1:0]  b_o_data
);
  generate
    if (N == 0) begin : g_wire
      assign ar_o_valid = ar_i_valid; assign ar_i_ready = ar_o_ready; assign ar_o_data = ar_i_data;
      assign wq_o_valid = wq_i_valid; assign wq_i_ready = wq_o_ready; assign wq_o_data = wq_i_data;
      assign r_o_valid  = r_i_valid;  assign r_i_ready  = r_o_ready;  assign r_o_data  = r_i_data;
      assign b_o_valid  = b_i_valid;  assign b_i_ready  = b_o_ready;  assign b_o_data  = b_i_data;
    end else begin : g_hops
      logic [N:0] arv, arr, wqv, wqr, rv, rr, bv, br;
      logic [31:0] ard [N+1];
      logic [67:0] wqd [N+1];
      logic [33:0] rd  [N+1];
      logic [1:0]  bd  [N+1];
      assign arv[0] = ar_i_valid; assign ar_i_ready = arr[0]; assign ard[0] = ar_i_data;
      assign ar_o_valid = arv[N]; assign arr[N] = ar_o_ready; assign ar_o_data = ard[N];
      assign wqv[0] = wq_i_valid; assign wq_i_ready = wqr[0]; assign wqd[0] = wq_i_data;
      assign wq_o_valid = wqv[N]; assign wqr[N] = wq_o_ready; assign wq_o_data = wqd[N];
      assign rv[0] = r_i_valid; assign r_i_ready = rr[0]; assign rd[0] = r_i_data;
      assign r_o_valid = rv[N]; assign rr[N] = r_o_ready; assign r_o_data = rd[N];
      assign bv[0] = b_i_valid; assign b_i_ready = br[0]; assign bd[0] = b_i_data;
      assign b_o_valid = bv[N]; assign br[N] = b_o_ready; assign b_o_data = bd[N];
      for (genvar i = 0; i < N; i++) begin : g_hop
        fc_skid #(.W(32)) u_ar (.clk(clk), .rst_n(rst_n), .in_valid(arv[i]), .in_ready(arr[i]), .in_data(ard[i]),
                                .out_valid(arv[i+1]), .out_ready(arr[i+1]), .out_data(ard[i+1]));
        fc_skid #(.W(68)) u_wq (.clk(clk), .rst_n(rst_n), .in_valid(wqv[i]), .in_ready(wqr[i]), .in_data(wqd[i]),
                                .out_valid(wqv[i+1]), .out_ready(wqr[i+1]), .out_data(wqd[i+1]));
        fc_skid #(.W(34)) u_r  (.clk(clk), .rst_n(rst_n), .in_valid(rv[i]), .in_ready(rr[i]), .in_data(rd[i]),
                                .out_valid(rv[i+1]), .out_ready(rr[i+1]), .out_data(rd[i+1]));
        fc_skid #(.W(2))  u_b  (.clk(clk), .rst_n(rst_n), .in_valid(bv[i]), .in_ready(br[i]), .in_data(bd[i]),
                                .out_valid(bv[i+1]), .out_ready(br[i+1]), .out_data(bd[i+1]));
      end
    end
  endgenerate
endmodule
