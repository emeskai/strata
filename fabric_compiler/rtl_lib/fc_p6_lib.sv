// fabric-compiler Phase 6 library (hand-written, generic): grouped 2 GHz SoC core.
// fc_tnode is one node of the <= 4-ary request/response tree that replaces the flat (T+1)-way target fan-out and
// (T+1):1 response mux of the multi-master core. Every boundary is a flop-direct fc_skid (fc_asic_lib.sv), so no
// valid, data or ready signal crosses a node combinationally. The request carries its route (PW bits, 2 per
// level; this node reads bits [LO +: CW]); a local order FIFO remembers which child each request went to, so the
// node returns responses in its own arrival order (global order is kept by the root order FIFO per master).
module fc_tnode #(parameter int K = 4, parameter int PW = 2, parameter int LO = 0, parameter int AW = 2,
                  parameter int CW = (K > 1) ? $clog2(K) : 1) (
  input  logic clk, input logic rst_n,
  input  logic in_valid, output logic in_ready, input logic [68:0] in_data, input logic [PW-1:0] in_path,
  output logic [K-1:0] c_valid, input logic [K-1:0] c_ready, output logic [68:0] c_data, output logic [PW-1:0] c_path,
  input  logic [K-1:0] c_rvalid, output logic [K-1:0] c_rready, input logic [35*K-1:0] c_rdata,
  output logic out_rvalid, input logic out_rready, output logic [34:0] out_rdata
);
  logic q_v, q_pop; logic [68+PW:0] q_d;
  fc_skid #(.W(69 + PW)) u_q (.clk(clk), .rst_n(rst_n), .in_valid(in_valid), .in_ready(in_ready), .in_data({in_path, in_data}),
                              .out_valid(q_v), .out_ready(q_pop), .out_data(q_d));
  assign c_data = q_d[68:0];
  assign c_path = q_d[68+PW:69];
  logic [PW-1:0] shp; logic [CW-1:0] sel, head;
  assign shp = c_path >> LO;
  assign sel = (K > 1) ? shp[CW-1:0] : '0;
  logic o_ir, o_ov, r_ir, rdy, crv; logic [34:0] crd;
  always_comb begin
    rdy = 1'b0; crv = 1'b0; crd = '0;
    for (int k = 0; k < K; k++) begin
      c_valid[k] = q_v && o_ir && (sel == CW'(k));
      c_rready[k] = o_ov && r_ir && (head == CW'(k));
      if (sel == CW'(k)) rdy = c_ready[k];
      if (head == CW'(k)) begin crv = c_rvalid[k]; crd = c_rdata[35*k +: 35]; end
    end
  end
  assign q_pop = q_v && o_ir && rdy;
  fc_fifo #(.W(CW), .AW(AW)) u_ord (.clk(clk), .rst_n(rst_n), .in_valid(q_pop), .in_ready(o_ir), .in_data(sel),
                                    .out_valid(o_ov), .out_ready(o_ov && crv && r_ir), .out_data(head));
  fc_skid #(.W(35)) u_r (.clk(clk), .rst_n(rst_n), .in_valid(o_ov && crv), .in_ready(r_ir), .in_data(crd),
                         .out_valid(out_rvalid), .out_ready(out_rready), .out_data(out_rdata));
endmodule
