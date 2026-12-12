// Phase 9 library: partition-boundary timeout (fc_p9_part_timeout).
// Sits on the parent side of a partition boundary. If the oldest request in flight gets no response in TO parent-clock
// cycles (hung or clock-gated subsystem), it answers SLVERR (rdata 0), pulses to_irq for one cycle and later drains the
// late response, so the parent splitter never deadlocks. A request offered but not accepted by the deadline is answered
// the same way and stays offered, unchanged, until the subsystem accepts it (valid/ready stability); its response is
// drained. At most 255 responses are ever owed, so the drain counter cannot wrap.
module fc_p9_part_timeout #(parameter int TO = 64, parameter int AW = 2) (
  input  logic clk, input logic rst_n,
  input  logic u_req_valid, output logic u_req_ready, input logic [68:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [68:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data,
  output logic to_irq
);
  localparam int CW = $clog2(TO + 1);
  localparam int OW = AW + 10;
  logic if_ir, if_v, if_pop, fwd, offer, abort, swallow, tox, pass, expire, to_v, to_we, ab_v, ab_fire, room;
  logic [0:0] if_d; logic [7:0] drop; logic [CW-1:0] tmr; logic [AW:0] if_cnt; logic [OW-1:0] owed;
  logic [68:0] ab_d;
  // owed = late responses still due (drop) + requests the leaf holds (if_cnt) + a parked offer (ab_v). Admission needs
  // owed < 255, so owed <= 255 always and drop can never wrap: every late response is drained, never forwarded.
  assign owed = OW'(drop) + OW'(if_cnt) + OW'(ab_v);
  assign room = !ab_v && if_ir && (owed < OW'(255));
  assign offer = u_req_valid && room;                     // the upstream request goes straight through (no added latency)
  assign d_req_valid = ab_v || offer;                     // never depends on d_req_ready or on the timer
  assign d_req_data  = ab_v ? ab_d : u_req_data;
  assign fwd     = offer && d_req_ready;
  assign ab_fire = ab_v && d_req_ready;                   // the parked (already answered) request is finally accepted
  fc_fifo #(.W(1), .AW(AW)) u_if (.clk(clk), .rst_n(rst_n), .in_valid(fwd), .in_ready(if_ir), .in_data(u_req_data[68]),
    .out_valid(if_v), .out_ready(if_pop), .out_data(if_d));
  assign pass    = d_resp_valid && (drop == 8'd0) && !to_v;
  assign expire  = (tmr == CW'(TO - 1)) && !to_v && !(d_resp_valid && drop == 8'd0);
  assign tox     = expire && if_v;                                       // oldest accepted request got no response
  assign abort   = expire && !if_v && offer && !d_req_ready;             // offered but not accepted by the deadline
  assign swallow = expire && !if_v && u_req_valid && !offer;             // could not be offered (parked offer / owed full)
  assign u_req_ready = fwd || abort || swallow;
  assign u_resp_valid = to_v || pass;
  assign u_resp_data  = to_v ? {to_we, 2'b10, 32'd0} : d_resp_data;
  assign d_resp_ready = (drop != 8'd0) || (u_resp_ready && !to_v);
  assign if_pop = (pass && u_resp_ready) || tox;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      drop <= '0; tmr <= '0; to_v <= 1'b0; to_we <= 1'b0; to_irq <= 1'b0; if_cnt <= '0; ab_v <= 1'b0; ab_d <= '0;
    end else begin
      to_irq <= tox || abort || swallow;
      drop <= drop + 8'(tox) + 8'(ab_fire) - 8'(d_resp_valid && drop != 8'd0);
      if_cnt <= if_cnt + (AW+1)'(fwd) - (AW+1)'(if_pop);
      // a timed-out offer stays valid and unchanged until the receiver takes it; its response is then drained
      if (ab_fire) ab_v <= 1'b0;
      if (abort) begin ab_v <= 1'b1; ab_d <= u_req_data; end
      if (to_v && u_resp_ready) to_v <= 1'b0;
      if (tox) begin to_v <= 1'b1; to_we <= if_d[0]; end
      else if (abort || swallow) begin to_v <= 1'b1; to_we <= u_req_data[68]; end
      if (tox || abort || swallow || (pass && u_resp_ready) || (fwd && !if_v)) tmr <= '0;
      else if ((if_v || u_req_valid) && tmr != CW'(TO - 1)) tmr <= tmr + 1'b1;
    end
  end
endmodule
