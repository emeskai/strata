// fabric-compiler Phase 8 library (hand-written, generic): helpers for the standalone per-partition splitters.
// Internal bundles as in fc_soc_lib.sv: request {we, addr[31:0], wdata[31:0], strb[3:0]}, response {we, code[1:0], rdata[31:0]}.

// Internal request bundle -> AXI4-Lite master (partition boundary with bus: axi4lite). Up to 2**OAW transactions in
// flight; responses are taken in issue order from whichever channel (B or R) the oldest transaction is waiting on.
module fc_p8_axil_m #(parameter int OAW = 1) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  output logic [31:0] m_awaddr, output logic m_awvalid, input logic m_awready,
  output logic [31:0] m_wdata, output logic [3:0] m_wstrb, output logic m_wvalid, input logic m_wready,
  input  logic [1:0] m_bresp, input logic m_bvalid, output logic m_bready,
  output logic [31:0] m_araddr, output logic m_arvalid, input logic m_arready,
  input  logic [31:0] m_rdata, input logic [1:0] m_rresp, input logic m_rvalid, output logic m_rready
);
  logic we, aw_done, w_done, t_ir, t_ov, t_q, t_pop;
  assign we = req_data[68];
  assign m_awaddr = req_data[67:36]; assign m_araddr = req_data[67:36];
  assign m_wdata = req_data[35:4]; assign m_wstrb = req_data[3:0];
  assign m_arvalid = req_valid && !we && t_ir;
  assign m_awvalid = req_valid && we && t_ir && !aw_done;
  assign m_wvalid  = req_valid && we && t_ir && !w_done;
  assign req_ready = t_ir && (we ? ((aw_done || m_awready) && (w_done || m_wready)) : m_arready);
  fc_fifo #(.W(1), .AW(OAW)) u_type (.clk(clk), .rst_n(rst_n), .in_valid(req_valid && req_ready), .in_ready(t_ir), .in_data(we),
    .out_valid(t_ov), .out_ready(t_pop), .out_data(t_q));
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin aw_done <= 1'b0; w_done <= 1'b0; end
    else if (req_valid && req_ready) begin aw_done <= 1'b0; w_done <= 1'b0; end
    else begin
      if (m_awvalid && m_awready) aw_done <= 1'b1;
      if (m_wvalid && m_wready) w_done <= 1'b1;
    end
  end
  assign resp_valid = t_ov && (t_q ? m_bvalid : m_rvalid);
  assign resp_data  = t_q ? {1'b1, m_bresp, 32'd0} : {1'b0, m_rresp, m_rdata};
  assign m_bready = t_ov && t_q && resp_ready;
  assign m_rready = t_ov && !t_q && resp_ready;
  assign t_pop = resp_valid && resp_ready;
endmodule
