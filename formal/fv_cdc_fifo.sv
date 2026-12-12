// Formal harness for fc_cdc_fifo (AW = 2, 4 entries): two free-running asynchronous clocks (multiclock).
// Proves: in_ready is never high while the write side is in reset; the FIFO never overflows or underflows
// (0 <= writes - reads <= 4); data comes out in the order it went in. Port-level properties only.
module fv_cdc_fifo (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
                    input logic in_valid, input logic out_ready, input logic [3:0] in_data);
  logic in_ready, out_valid; logic [3:0] out_data;
  fc_cdc_fifo #(.W(4), .AW(2)) dut (.wclk(wclk), .wrst_n(wrst_n), .in_valid(in_valid), .in_ready(in_ready), .in_data(in_data),
    .rclk(rclk), .rrst_n(rrst_n), .out_valid(out_valid), .out_ready(out_ready), .out_data(out_data));
  // Reset: both sides start in reset; once a side is released it stays released (the generator couples both resets).
  logic init = 1'b1; logic [1:0] age = '0;   // the asynchronous resets take effect one solver step late: hold them two steps
  always @($global_clock) begin init <= 1'b0; if (age != 2'd3) age <= age + 1'b1; end
  always @* if (age < 2'd2) assume (!wrst_n && !rrst_n);
  always @($global_clock) if (!init && $past(wrst_n)) assume (wrst_n);
  always @($global_clock) if (!init && $past(rrst_n)) assume (rrst_n);
  // Reference model: count accepted writes and reads; remember every written value by write index.
  logic [3:0] nw = '0, nr = '0;   // modulo-16 counters (at most 4 apart)
  logic [3:0] model [0:15];
  always @(posedge wclk) if (in_valid && in_ready) begin model[nw] <= in_data; nw <= nw + 1'b1; end
  always @(posedge rclk) if (out_valid && out_ready) nr <= nr + 1'b1;
  logic [3:0] occ; assign occ = nw - nr;
  always @* if (age == 2'd3) begin
    if (!wrst_n) a_no_ready_in_reset: assert (!in_ready);
    a_no_overflow_underflow: assert (occ <= 4'd4);
    if (out_valid && wrst_n && rrst_n) a_not_empty: assert (occ != 4'd0);
    if (out_valid && wrst_n && rrst_n) a_in_order_data: assert (out_data == model[nr]);
  end
  always @* if (age == 2'd3) c_full: cover (occ == 4'd4 && wrst_n && rrst_n);
endmodule
