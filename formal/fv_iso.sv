// Formal harness for fc_iso (AW = 1, MODE = 0: SLVERR while off). Port-level properties only.
// The domain model answers forwarded requests in order and echoes their write bit. Proves: nothing is forwarded
// while pwr_on is low; no response without an accepted request; every response carries the write bit of the
// oldest outstanding request, so no answer (a local SLVERR included, also when pwr_on rises) is dropped or reordered.
module fv_iso (input logic clk, input logic pwr_on, input logic u_req_valid, input logic [68:0] u_req_data, input logic u_resp_ready,
               input logic d_req_ready, input logic d_resp_valid, input logic [34:0] d_resp_data);
  logic u_req_ready, u_resp_valid, d_req_valid, d_resp_ready; logic [34:0] u_resp_data; logic [68:0] d_req_data;
  logic rst_n; logic [1:0] age = '0;   // reset held two steps (asynchronous reset settles one solver step late)
  always @(posedge clk) if (age != 2'd3) age <= age + 1'b1;
  assign rst_n = (age >= 2'd2);
  fc_iso #(.AW(1)) dut (.clk(clk), .rst_n(rst_n), .pwr_on(pwr_on), .u_req_valid(u_req_valid), .u_req_ready(u_req_ready), .u_req_data(u_req_data),
    .u_resp_valid(u_resp_valid), .u_resp_ready(u_resp_ready), .u_resp_data(u_resp_data), .d_req_valid(d_req_valid), .d_req_ready(d_req_ready),
    .d_req_data(d_req_data), .d_resp_valid(d_resp_valid), .d_resp_ready(d_resp_ready), .d_resp_data(d_resp_data));
  // domain: in-order answers that echo the write bit of the forwarded request; power-off loses everything inside
  logic [7:0] dq = '0; logic [3:0] dn = '0; logic d_acc, d_ret;
  assign d_acc = rst_n && d_req_valid && d_req_ready; assign d_ret = rst_n && d_resp_valid && d_resp_ready;
  always @* begin
    if (dn == 4'd0 || !rst_n || !pwr_on) assume (!d_resp_valid);
    if (d_resp_valid) assume (d_resp_data[34] == dq[0]);
    if (dn >= 4'd6) assume (!d_req_ready);
  end
  always @(posedge clk) begin
    dq <= d_ret ? (dq >> 1) : dq;
    if (d_acc) dq[3'(dn - 4'(d_ret))] <= d_req_data[68];
    dn <= !pwr_on ? 4'd0 : dn + 4'(d_acc) - 4'(d_ret);   // a powered-off domain loses every request in it
  end
  // upstream scoreboard of write bits
  logic [7:0] uq = '0; logic [3:0] un = '0; logic u_acc, u_ret;
  assign u_acc = rst_n && u_req_valid && u_req_ready; assign u_ret = rst_n && u_resp_valid && u_resp_ready;
  always @* if (un >= 4'd6) assume (!u_req_valid);
  always @(posedge clk) begin
    uq <= u_ret ? (uq >> 1) : uq;
    if (u_acc) uq[3'(un - 4'(u_ret))] <= u_req_data[68];
    un <= un + 4'(u_acc) - 4'(u_ret);
  end
  always @* if (rst_n && age == 2'd3) begin
    if (!pwr_on) a_no_forward_when_off: assert (!d_req_valid);
    if (u_resp_valid) a_no_spurious_response: assert (un != 4'd0);
    if (u_resp_valid) a_in_order_response: assert (u_resp_data[34] == uq[0]);
  end
  logic pw_q = 1'b0; always @(posedge clk) pw_q <= pwr_on;
  always @* if (rst_n && age == 2'd3) c_local_slverr_after_pwr_rise: cover (pwr_on && !pw_q && u_resp_valid && u_resp_data[33:32] == 2'b10);
endmodule
