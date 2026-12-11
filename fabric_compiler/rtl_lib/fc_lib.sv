// fabric-compiler spike library (static, not generated): pipe register,
// AXI4-Lite register slice and AXI4-Lite to APB4 bridge.
// Written from scratch for the spike; generic, no project-specific content.

module fc_pipe_reg #(parameter int W = 32) (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         in_valid,
  output logic         in_ready,
  input  logic [W-1:0] in_data,
  output logic         out_valid,
  input  logic         out_ready,
  output logic [W-1:0] out_data
);
  // Half-rate register stage: cuts the valid/data path and the ready path.
  logic         full;
  logic [W-1:0] q;
  assign in_ready  = !full;
  assign out_valid = full;
  assign out_data  = q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)        full <= 1'b0;
    else if (full)     begin if (out_ready) full <= 1'b0; end
    else if (in_valid) full <= 1'b1;
  end
  always_ff @(posedge clk) begin
    if (!full && in_valid) q <= in_data;
  end
endmodule

module fc_axil_slice #(parameter int STAGES = 1) (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [31:0] s_awaddr,  input  logic s_awvalid, output logic s_awready,
  input  logic [31:0] s_wdata,   input  logic [3:0] s_wstrb, input logic s_wvalid, output logic s_wready,
  output logic [1:0]  s_bresp,   output logic s_bvalid,  input  logic s_bready,
  input  logic [31:0] s_araddr,  input  logic s_arvalid, output logic s_arready,
  output logic [31:0] s_rdata,   output logic [1:0] s_rresp, output logic s_rvalid, input logic s_rready,
  output logic [31:0] m_awaddr,  output logic m_awvalid, input  logic m_awready,
  output logic [31:0] m_wdata,   output logic [3:0] m_wstrb, output logic m_wvalid, input logic m_wready,
  input  logic [1:0]  m_bresp,   input  logic m_bvalid,  output logic m_bready,
  output logic [31:0] m_araddr,  output logic m_arvalid, input  logic m_arready,
  input  logic [31:0] m_rdata,   input  logic [1:0] m_rresp, input logic m_rvalid, output logic m_rready
);
  generate
    if (STAGES == 0) begin : g_pass
      assign m_awaddr = s_awaddr; assign m_awvalid = s_awvalid; assign s_awready = m_awready;
      assign m_wdata  = s_wdata;  assign m_wstrb = s_wstrb; assign m_wvalid = s_wvalid; assign s_wready = m_wready;
      assign s_bresp  = m_bresp;  assign s_bvalid = m_bvalid; assign m_bready = s_bready;
      assign m_araddr = s_araddr; assign m_arvalid = s_arvalid; assign s_arready = m_arready;
      assign s_rdata  = m_rdata;  assign s_rresp = m_rresp; assign s_rvalid = m_rvalid; assign m_rready = s_rready;
    end else begin : g_reg
      fc_pipe_reg #(.W(32)) u_aw (.clk(clk), .rst_n(rst_n), .in_valid(s_awvalid), .in_ready(s_awready), .in_data(s_awaddr),
                                  .out_valid(m_awvalid), .out_ready(m_awready), .out_data(m_awaddr));
      fc_pipe_reg #(.W(36)) u_w  (.clk(clk), .rst_n(rst_n), .in_valid(s_wvalid), .in_ready(s_wready), .in_data({s_wstrb, s_wdata}),
                                  .out_valid(m_wvalid), .out_ready(m_wready), .out_data({m_wstrb, m_wdata}));
      fc_pipe_reg #(.W(2))  u_b  (.clk(clk), .rst_n(rst_n), .in_valid(m_bvalid), .in_ready(m_bready), .in_data(m_bresp),
                                  .out_valid(s_bvalid), .out_ready(s_bready), .out_data(s_bresp));
      fc_pipe_reg #(.W(32)) u_ar (.clk(clk), .rst_n(rst_n), .in_valid(s_arvalid), .in_ready(s_arready), .in_data(s_araddr),
                                  .out_valid(m_arvalid), .out_ready(m_arready), .out_data(m_araddr));
      fc_pipe_reg #(.W(34)) u_r  (.clk(clk), .rst_n(rst_n), .in_valid(m_rvalid), .in_ready(m_rready), .in_data({m_rresp, m_rdata}),
                                  .out_valid(s_rvalid), .out_ready(s_rready), .out_data({s_rresp, s_rdata}));
    end
  endgenerate
endmodule

module fc_axil2apb (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [31:0] s_awaddr,  input  logic s_awvalid, output logic s_awready,
  input  logic [31:0] s_wdata,   input  logic [3:0] s_wstrb, input logic s_wvalid, output logic s_wready,
  output logic [1:0]  s_bresp,   output logic s_bvalid,  input  logic s_bready,
  input  logic [31:0] s_araddr,  input  logic s_arvalid, output logic s_arready,
  output logic [31:0] s_rdata,   output logic [1:0] s_rresp, output logic s_rvalid, input logic s_rready,
  output logic [31:0] paddr,     output logic psel, output logic penable, output logic pwrite,
  output logic [31:0] pwdata,    output logic [3:0] pstrb,
  input  logic [31:0] prdata,    input  logic pready, input logic pslverr
);
  localparam logic [2:0] IDLE = 3'd0, SETUP = 3'd1, ACCESS = 3'd2, RRESP = 3'd3, BRESP = 3'd4;
  logic [2:0]  st;
  logic [31:0] rdata_q;
  logic        err_q;
  // idle_q is a flop that is 1 exactly when st == IDLE (it is loaded with "next state is IDLE").
  // Driving s_arready/s_awready from it instead of decoding st keeps the accept path flop-direct
  // (Phase 1 acc64h critical path: bridge accept state -> both port-buffer pointers).
  logic        idle_q;
  assign s_arready = idle_q;
  assign s_awready = idle_q && !s_arvalid && s_awvalid && s_wvalid;
  assign s_wready  = s_awready;
  assign psel      = (st == SETUP) || (st == ACCESS);
  assign penable   = (st == ACCESS);
  assign s_rvalid  = (st == RRESP);
  assign s_rdata   = rdata_q;
  assign s_rresp   = err_q ? 2'b10 : 2'b00;
  assign s_bvalid  = (st == BRESP);
  assign s_bresp   = err_q ? 2'b10 : 2'b00;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) st <= IDLE;
    else case (st)
      IDLE:    if (s_arvalid || (s_awvalid && s_wvalid)) st <= SETUP;
      SETUP:   st <= ACCESS;
      ACCESS:  if (pready) st <= pwrite ? BRESP : RRESP;
      RRESP:   if (s_rready) st <= IDLE;
      BRESP:   if (s_bready) st <= IDLE;
      default: st <= IDLE;
    endcase
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) idle_q <= 1'b1;
    else case (st)
      IDLE:    idle_q <= !(s_arvalid || (s_awvalid && s_wvalid));
      ACCESS:  idle_q <= 1'b0;
      RRESP:   idle_q <= s_rready;
      BRESP:   idle_q <= s_bready;
      default: idle_q <= 1'b0;
    endcase
  end
  always_ff @(posedge clk) begin
    if (st == IDLE) begin
      if (s_arvalid) begin
        paddr <= s_araddr; pwrite <= 1'b0;
      end else if (s_awvalid && s_wvalid) begin
        paddr <= s_awaddr; pwrite <= 1'b1; pwdata <= s_wdata; pstrb <= s_wstrb;
      end
    end
    if (st == ACCESS && pready) begin
      rdata_q <= prdata; err_q <= pslverr;
    end
  end
endmodule
