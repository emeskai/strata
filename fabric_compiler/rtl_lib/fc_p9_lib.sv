// Phase 9 library: partition-boundary timeout (fc_p9_part_timeout).
// Sits on the parent side of a partition boundary. If the oldest request in flight gets no response in TO parent-clock
// cycles (hung or clock-gated subsystem), it answers SLVERR (rdata 0), pulses to_irq for one cycle and later drains the
// late response, so the parent splitter never deadlocks.
module fc_p9_part_timeout #(parameter int TO = 64, parameter int AW = 2) (
  input  logic clk, input logic rst_n,
  input  logic u_req_valid, output logic u_req_ready, input logic [68:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [68:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data,
  output logic to_irq
);
  localparam int CW = $clog2(TO + 1);
  logic if_ir, if_v, if_pop, fwd, swallow, tox, pass, expire, to_v, to_we;
  logic [0:0] if_d; logic [7:0] drop; logic [CW-1:0] tmr;
  assign d_req_data = u_req_data;
  fc_fifo #(.W(1), .AW(AW)) u_if (.clk(clk), .rst_n(rst_n), .in_valid(fwd), .in_ready(if_ir), .in_data(u_req_data[68]),
    .out_valid(if_v), .out_ready(if_pop), .out_data(if_d));
  assign pass    = d_resp_valid && (drop == 8'd0) && !to_v;
  assign expire  = (tmr == CW'(TO - 1)) && !to_v && !(d_resp_valid && drop == 8'd0);
  assign tox     = expire && if_v;
  assign swallow = expire && !if_v && u_req_valid;
  assign d_req_valid = u_req_valid && if_ir && (drop != 8'hff) && !swallow;
  assign fwd = d_req_valid && d_req_ready;
  assign u_req_ready = fwd || swallow;
  assign u_resp_valid = to_v || pass;
  assign u_resp_data  = to_v ? {to_we, 2'b10, 32'd0} : d_resp_data;
  assign d_resp_ready = (drop != 8'd0) || (u_resp_ready && !to_v);
  assign if_pop = (pass && u_resp_ready) || tox;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin drop <= '0; tmr <= '0; to_v <= 1'b0; to_we <= 1'b0; to_irq <= 1'b0; end
    else begin
      to_irq <= tox || swallow;
      drop <= drop + 8'(tox) - 8'(d_resp_valid && drop != 8'd0);
      if (to_v && u_resp_ready) to_v <= 1'b0;
      if (tox) begin to_v <= 1'b1; to_we <= if_d[0]; end
      else if (swallow) begin to_v <= 1'b1; to_we <= u_req_data[68]; end
      if (tox || swallow || (pass && u_resp_ready) || (fwd && !if_v)) tmr <= '0;
      else if ((if_v || u_req_valid) && tmr != CW'(TO - 1)) tmr <= tmr + 1'b1;
    end
  end
endmodule
