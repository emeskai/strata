// Unloaded read-latency probe for the Phase 3 perf model (hand-written). Measures host AXI4-Lite reads
// from arvalid to rvalid in fabric (core) cycles for a synchronous block and an async (periph) block.
`timescale 1ps/1ps
module tb_soc4_latency;
  logic clk_core = 0, clk_periph = 0, rst_n_core = 0, rst_n_periph = 0;
  always #250 clk_core = ~clk_core;
  initial begin #137; forever #1000 clk_periph = ~clk_periph; end
  logic pwr_on_pd_aux = 1, pwr_on_pd_dsp = 1;
`define AXI_SIGS(m) logic [31:0] m``_awaddr = 0, m``_wdata = 0, m``_araddr = 0; logic [3:0] m``_wstrb = 4'hf; logic m``_awvalid = 0, m``_wvalid = 0, m``_bready = 0, m``_arvalid = 0, m``_rready = 0; wire m``_awready, m``_wready, m``_bvalid, m``_arready, m``_rvalid; wire [1:0] m``_bresp, m``_rresp; wire [31:0] m``_rdata;
  `AXI_SIGS(host)
  `AXI_SIGS(mcu)
  logic [31:0] debug_paddr = 0, debug_pwdata = 0; logic [3:0] debug_pstrb = 4'hf; logic debug_psel = 0, debug_penable = 0, debug_pwrite = 0;
  wire [31:0] debug_prdata; wire debug_pready, debug_pslverr;
  soc4_fabric dut (.*);
  task automatic rd(input [31:0] a, output integer cyc);
    @(posedge clk_core) #1 host_araddr = a; host_arvalid = 1; host_rready = 1; cyc = 0;
    forever begin @(posedge clk_core); cyc++; if (host_arvalid && host_arready) #1 host_arvalid = 0; if (host_rvalid) break; end
    #1 host_rready = 0;
  endtask
  integer c;
  initial begin
    #3000 rst_n_core = 1; rst_n_periph = 1; #20000;
    rd(32'h0000_0000, c); $display("LAT ctrl %0d", c);
    rd(32'h0000_0004, c); $display("LAT ctrl %0d", c);
    rd(32'h0000_2000, c); $display("LAT uart %0d", c);
    rd(32'h0000_2004, c); $display("LAT uart %0d", c);
    rd(32'h0000_2008, c); $display("LAT uart %0d", c);
    $finish;
  end
endmodule
