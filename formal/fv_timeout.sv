// Formal harnesses for fc_leaf_timeout and fc_p9_part_timeout (TO = 4, AW = 1). Port-level properties only.
// A domain model answers in order and echoes a tag (the request address); timeouts, late (poison) responses,
// parked offers and domain resets (dom_rst_n) are all free. Proves: every OKAY response carries the tag of the
// oldest outstanding upstream request (a timeout never shifts later responses onto the wrong request); no response
// without a request; d_req_valid / d_req_data never retract or change before d_req_ready.
module fv_to_leaf (input logic clk, input logic dom_rst_n, input logic u_req_valid, input logic [68:0] u_req_data,
    input logic u_resp_ready, input logic d_req_ready, input logic d_resp_valid, input logic [34:0] d_resp_data);
  logic u_req_ready, u_resp_valid, d_req_valid, d_resp_ready, to_irq; logic [34:0] u_resp_data; logic [68:0] d_req_data;
  logic rst_n; logic [1:0] age = '0;   // reset held two steps (asynchronous reset settles one solver step late)
  always @(posedge clk) if (age != 2'd3) age <= age + 1'b1;
  assign rst_n = (age >= 2'd2);
  fc_leaf_timeout #(.TO(4), .AW(1)) dut (.clk(clk), .rst_n(rst_n), .dom_rst_n(dom_rst_n), .u_req_valid(u_req_valid), .u_req_ready(u_req_ready),
    .u_req_data(u_req_data), .u_resp_valid(u_resp_valid), .u_resp_ready(u_resp_ready), .u_resp_data(u_resp_data), .d_req_valid(d_req_valid),
    .d_req_ready(d_req_ready), .d_req_data(d_req_data), .d_resp_valid(d_resp_valid), .d_resp_ready(d_resp_ready), .d_resp_data(d_resp_data));
  assign to_irq = 1'b0;
  // upstream follows valid/ready: an offer stays, unchanged, until accepted
  logic uo_q = 1'b0; logic [68:0] ud_q;
  always @(posedge clk) begin uo_q <= rst_n && u_req_valid && !u_req_ready; ud_q <= u_req_data; end
  always @* if (uo_q) assume (u_req_valid && u_req_data == ud_q);
  // upstream scoreboard: the address of every accepted request, in order (the address doubles as a tag)
  logic [7:0] uq [0:7]; logic [3:0] un = '0;
  logic u_acc, u_ret; assign u_acc = rst_n && u_req_valid && u_req_ready; assign u_ret = rst_n && u_resp_valid && u_resp_ready;
  always @* if (un >= 4'd6 && !uo_q) assume (!u_req_valid);
  always @(posedge clk) begin
    if (u_ret) begin for (int k = 0; k < 7; k++) uq[k] <= uq[k + 1]; end
    if (u_acc) uq[3'(un - 4'(u_ret))] <= u_req_data[43:36];
    un <= un + 4'(u_acc) - 4'(u_ret);
  end
  // domain model: answers forwarded requests in order and echoes the tag; a domain reset loses everything in it
  logic [7:0] dq [0:7]; logic [3:0] dn = '0;
  logic d_acc, d_ret; assign d_acc = rst_n && dom_rst_n && d_req_valid && d_req_ready; assign d_ret = rst_n && d_resp_valid && d_resp_ready;
  always @* begin
    if (dn == 4'd0 || !dom_rst_n || !rst_n) assume (!d_resp_valid);
    if (d_resp_valid) assume (d_resp_data[31:0] == {24'd0, dq[0]} && d_resp_data[33:32] == 2'b00);
    if (dn >= 4'd6) assume (!d_req_ready);
  end
  always @(posedge clk) begin
    if (d_ret) begin for (int k = 0; k < 7; k++) dq[k] <= dq[k + 1]; end
    if (d_acc) dq[3'(dn - 4'(d_ret))] <= d_req_data[43:36];
    dn <= !dom_rst_n ? 4'd0 : dn + 4'(d_acc) - 4'(d_ret);
  end
  // A reset cancels the old stability obligation. Stalls in the next epoch create fresh obligations.
  logic reset_seen = 1'b0, recovered_stall = 1'b0;
  always @(posedge clk) if (rst_n) begin
    if (!dom_rst_n) reset_seen <= 1'b1;
    if (reset_seen && dom_rst_n && d_req_valid && !d_req_ready) recovered_stall <= 1'b1;
  end
  logic dv_q = 1'b0; logic [68:0] dd_q;
  always @(posedge clk) begin dv_q <= rst_n && dom_rst_n && d_req_valid && !d_req_ready; dd_q <= d_req_data; end
  always @* if (rst_n && age == 2'd3) begin
    if (u_resp_valid) a_no_spurious_response: assert (un != 4'd0);
    if (u_resp_valid && u_resp_data[33:32] == 2'b00) a_response_is_for_oldest_request: assert (u_resp_data[7:0] == uq[0]);
    if (dv_q && dom_rst_n) begin
      a_req_valid_stable: assert (d_req_valid);
      a_req_data_stable: assert (d_req_data == dd_q);
    end
  end
  always @* if (rst_n && age == 2'd3) begin
    c_timeout_then_ok: cover (u_resp_valid && u_resp_data[33:32] == 2'b00 && un >= 4'd2);
    c_reset_after_recovered_stall: cover (recovered_stall && !dom_rst_n);
    c_timeout_error: cover (u_resp_valid && u_resp_data[33:32] != 2'b00);
  end
endmodule

module fv_to_p9 (input logic clk, input logic dom_rst_n, input logic u_req_valid, input logic [68:0] u_req_data,
    input logic u_resp_ready, input logic d_req_ready, input logic d_resp_valid, input logic [34:0] d_resp_data);
  logic u_req_ready, u_resp_valid, d_req_valid, d_resp_ready, to_irq; logic [34:0] u_resp_data; logic [68:0] d_req_data;
  logic rst_n; logic [1:0] age = '0;   // reset held two steps (asynchronous reset settles one solver step late)
  always @(posedge clk) if (age != 2'd3) age <= age + 1'b1;
  assign rst_n = (age >= 2'd2);
  fc_p9_part_timeout #(.TO(4), .AW(1)) dut (.clk(clk), .rst_n(rst_n), .dom_rst_n(dom_rst_n), .u_req_valid(u_req_valid), .u_req_ready(u_req_ready),
    .u_req_data(u_req_data), .u_resp_valid(u_resp_valid), .u_resp_ready(u_resp_ready), .u_resp_data(u_resp_data), .d_req_valid(d_req_valid),
    .d_req_ready(d_req_ready), .d_req_data(d_req_data), .d_resp_valid(d_resp_valid), .d_resp_ready(d_resp_ready), .d_resp_data(d_resp_data), .to_irq(to_irq));
  // upstream follows valid/ready: an offer stays, unchanged, until accepted
  logic uo_q = 1'b0; logic [68:0] ud_q;
  always @(posedge clk) begin uo_q <= rst_n && u_req_valid && !u_req_ready; ud_q <= u_req_data; end
  always @* if (uo_q) assume (u_req_valid && u_req_data == ud_q);
  // upstream scoreboard: the address of every accepted request, in order (the address doubles as a tag)
  logic [7:0] uq [0:7]; logic [3:0] un = '0;
  logic u_acc, u_ret; assign u_acc = rst_n && u_req_valid && u_req_ready; assign u_ret = rst_n && u_resp_valid && u_resp_ready;
  always @* if (un >= 4'd6 && !uo_q) assume (!u_req_valid);
  always @(posedge clk) begin
    if (u_ret) begin for (int k = 0; k < 7; k++) uq[k] <= uq[k + 1]; end
    if (u_acc) uq[3'(un - 4'(u_ret))] <= u_req_data[43:36];
    un <= un + 4'(u_acc) - 4'(u_ret);
  end
  // domain model: answers forwarded requests in order and echoes the tag; a domain reset loses everything in it
  logic [7:0] dq [0:7]; logic [3:0] dn = '0;
  logic d_acc, d_ret; assign d_acc = rst_n && dom_rst_n && d_req_valid && d_req_ready; assign d_ret = rst_n && d_resp_valid && d_resp_ready;
  always @* begin
    if (dn == 4'd0 || !dom_rst_n || !rst_n) assume (!d_resp_valid);
    if (d_resp_valid) assume (d_resp_data[31:0] == {24'd0, dq[0]} && d_resp_data[33:32] == 2'b00);
    if (dn >= 4'd6) assume (!d_req_ready);
  end
  always @(posedge clk) begin
    if (d_ret) begin for (int k = 0; k < 7; k++) dq[k] <= dq[k + 1]; end
    if (d_acc) dq[3'(dn - 4'(d_ret))] <= d_req_data[43:36];
    dn <= !dom_rst_n ? 4'd0 : dn + 4'(d_acc) - 4'(d_ret);
  end
  // A reset cancels the old stability obligation. Stalls in the next epoch create fresh obligations.
  logic reset_seen = 1'b0, recovered_stall = 1'b0;
  always @(posedge clk) if (rst_n) begin
    if (!dom_rst_n) reset_seen <= 1'b1;
    if (reset_seen && dom_rst_n && d_req_valid && !d_req_ready) recovered_stall <= 1'b1;
  end
  logic dv_q = 1'b0; logic [68:0] dd_q;
  always @(posedge clk) begin dv_q <= rst_n && dom_rst_n && d_req_valid && !d_req_ready; dd_q <= d_req_data; end
  always @* if (rst_n && age == 2'd3) begin
    if (u_resp_valid) a_no_spurious_response: assert (un != 4'd0);
    if (u_resp_valid && u_resp_data[33:32] == 2'b00) a_response_is_for_oldest_request: assert (u_resp_data[7:0] == uq[0]);
    if (dv_q && dom_rst_n) begin
      a_req_valid_stable: assert (d_req_valid);
      a_req_data_stable: assert (d_req_data == dd_q);
    end
  end
  always @* if (rst_n && age == 2'd3) begin
    c_timeout_then_ok: cover (u_resp_valid && u_resp_data[33:32] == 2'b00 && un >= 4'd2);
    c_reset_after_recovered_stall: cover (recovered_stall && !dom_rst_n);
    c_timeout_error: cover (u_resp_valid && u_resp_data[33:32] != 2'b00);
  end
endmodule
