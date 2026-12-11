// Self-checking full-fabric testbench for examples/soc6 (Phase 5B): IRQ-1..4, PMU-1/2, PERF-9, PWR-5 through the generated fabric.
`timescale 1ps/1ps
module tb_soc6;
  logic clk_core = 0, rst_n_core = 0;
  always #250 clk_core = ~clk_core;
  logic pwr_on_pd_dsp = 1;
  integer errors = 0, checks = 0;
`define AXI_SIGS(m) logic [31:0] m``_awaddr = 0, m``_wdata = 0, m``_araddr = 0; logic [3:0] m``_wstrb = 4'hf; logic m``_awvalid = 0, m``_wvalid = 0, m``_bready = 0, m``_arvalid = 0, m``_rready = 0; wire m``_awready, m``_wready, m``_bvalid, m``_arready, m``_rvalid; wire [1:0] m``_bresp, m``_rresp; wire [31:0] m``_rdata;
  `AXI_SIGS(host)
  `AXI_SIGS(mcu)
  logic [3:0] irqc_irq_src = 4'b1100; wire [1:0] irqc_irq, irqc_irq_group;
  logic pmu0_pmu_ev = 0; wire pmu0_pmu_ovf_irq;
  logic qreqn_pd_dsp = 1, qdev_active_pd_dsp = 0; wire qacceptn_pd_dsp, qdeny_pd_dsp, qactive_pd_dsp;
  soc6_fabric dut (.*);
  task automatic check(input string what, input logic [31:0] got, input logic [31:0] exp);
    checks++;
    if (got !== exp) begin errors++; $display("FAIL %s: got %h exp %h @%0t", what, got, exp, $time); end
  endtask
`define AXI_TASKS(m) \
  task automatic m``_wr(input [31:0] a, input [31:0] d, output [1:0] r); \
    @(posedge clk_core) #1 m``_awaddr = a; m``_wdata = d; m``_awvalid = 1; m``_wvalid = 1; m``_bready = 1; \
    forever begin @(negedge clk_core); if (m``_awready) break; end @(posedge clk_core) #1 m``_awvalid = 0; m``_wvalid = 0; \
    forever begin @(negedge clk_core); if (m``_bvalid) break; end r = m``_bresp; @(posedge clk_core) #1 m``_bready = 0; \
  endtask \
  task automatic m``_rd(input [31:0] a, output [31:0] d, output [1:0] r); \
    @(posedge clk_core) #1 m``_araddr = a; m``_arvalid = 1; m``_rready = 1; \
    forever begin @(negedge clk_core); if (m``_arready) break; end @(posedge clk_core) #1 m``_arvalid = 0; \
    forever begin @(negedge clk_core); if (m``_rvalid) break; end d = m``_rdata; r = m``_rresp; @(posedge clk_core) #1 m``_rready = 0; \
  endtask
  `AXI_TASKS(host)
  `AXI_TASKS(mcu)
  logic [31:0] d, lo, hi, t0; logic [1:0] r;
  initial begin
    repeat (4) @(posedge clk_core); rst_n_core = 1; repeat (4) @(posedge clk_core);
    // ---------- IRQ ----------
    host_rd(32'h101c, d, r); check("irq INFO", d, {8'd2, 8'd2, 16'd4});
    host_wr(32'h1008, 32'hf, r); check("irq enable write OKAY", r, 0);
    host_rd(32'h1004, d, r); check("irq idle status (active-low pins high)", d, 0);
    @(posedge clk_core) #1 irqc_irq_src[0] = 1; @(posedge clk_core) #1 irqc_irq_src[0] = 0; repeat (6) @(posedge clk_core);
    check("irq edge dma_done -> irq_cpu", irqc_irq, 2'b01); check("irq group rollup dma", irqc_irq_group, 2'b01);
    host_rd(32'h1004, d, r); check("irq edge latched in STATUS", d, 32'h1);
    host_wr(32'h1004, 32'h1, r); repeat (3) @(posedge clk_core);
    host_rd(32'h1004, d, r); check("irq W1C clears edge", d, 0); check("irq lines low after W1C", irqc_irq, 0);
    irqc_irq_src[1] = 1; repeat (5) @(posedge clk_core);
    check("irq level uart_rx -> both lines", irqc_irq, 2'b11); check("irq group io", irqc_irq_group, 2'b10);
    host_rd(32'h1000, d, r); check("irq RAW uart_rx", d, 32'h2);
    irqc_irq_src[1] = 0; repeat (5) @(posedge clk_core); check("irq level pass-through drops", irqc_irq, 0);
    irqc_irq_src[2] = 0; repeat (5) @(posedge clk_core); check("irq active-low wdog -> irq_mcu", irqc_irq, 2'b10);
    irqc_irq_src[2] = 1; repeat (5) @(posedge clk_core);
    host_wr(32'h100c, 32'h4, r); repeat (3) @(posedge clk_core); check("irq software set wdog -> irq_mcu", irqc_irq, 2'b10);
    host_wr(32'h1004, 32'h4, r); repeat (3) @(posedge clk_core); check("irq sw-set cleared by W1C", irqc_irq, 0);
    host_wr(32'h1008, 32'h0, r); irqc_irq_src[1] = 1; repeat (5) @(posedge clk_core);
    check("irq masked: no line", irqc_irq, 0);
    host_rd(32'h1010, d, r); check("irq PENDING masked = 0", d, 0);
    host_rd(32'h1004, d, r); check("irq STATUS shows masked source", d, 32'h2);
    irqc_irq_src[1] = 0;
    mcu_wr(32'h1008, 32'hf, r); check("irq mcu RO view: write -> SLVERR", r, 2'b10);
    mcu_rd(32'h1004, d, r); check("irq mcu RO view: read OKAY", r, 0);
    // ---------- PMU (fabric events) ----------
    host_wr(32'h2010, 32'd0, r); host_wr(32'h2020, 32'd1, r);   // c0 <- fabric.host.req, c1 <- fabric.mcu.req
    host_wr(32'h2000, 32'h3, r);                                 // clear + enable
    mcu_rd(32'h0000, d, r); mcu_rd(32'h0004, d, r); mcu_rd(32'h0008, d, r);
    host_rd(32'h0000, d, r); host_rd(32'h0004, d, r);
    host_wr(32'h2000, 32'h0, r);                                 // freeze
    host_rd(32'h2024, lo, r); host_rd(32'h2028, hi, r); check("pmu c1 counts 3 mcu requests", {hi, lo} == 64'd3, 1);
    host_rd(32'h2014, lo, r); host_rd(32'h2018, hi, r); check("pmu c0 counts host requests (2 reads + freeze write)", {hi, lo} == 64'd3, 1);
    host_rd(32'h200c, d, r); check("pmu INFO", d, {16'd4, 16'd2});
    // ---------- perf monitor ----------
    host_rd(32'h3000, t0, r); check("perfmon host TXN > 10", t0 > 10, 1);
    host_rd(32'h3010, d, r); check("perfmon mcu TXN = 5 (1 write + 4 reads)", d, 5);
    host_rd(32'h300c, d, r); check("perfmon host max latency > 0", d > 0 && d < 100, 1);
    host_rd(32'h3008, d, r); check("perfmon host peak OT >= 1", d >= 1, 1);
    host_wr(32'h3020, 32'h1, r); host_rd(32'h3000, d, r); check("perfmon clear -> host TXN = 1 (this read)", d, 1);
    // ---------- Q-channel ----------
    host_wr(32'h4000, 32'h1234_5678, r); check("dsp write OKAY", r, 0);
    @(posedge clk_core) #1 qreqn_pd_dsp = 0; repeat (4) @(posedge clk_core);
    check("q accepts when drained", {qacceptn_pd_dsp, qdeny_pd_dsp}, 2'b00);
    fork
      begin host_rd(32'h4000, d, r); end
      begin
        repeat (20) @(posedge clk_core);
        check("q stopped: read held (no response yet)", host_rvalid, 0);
        check("q stopped: qactive requests wake", qactive_pd_dsp, 1);
        #1 qreqn_pd_dsp = 1;
      end
    join
    check("q resume: held read completes with data", d, 32'h1234_5678); check("q resume: OKAY", r, 0);
    check("q back in RUN", {qacceptn_pd_dsp, qdeny_pd_dsp}, 2'b10);
    fork
      begin host_rd(32'h4000, d, r); end
      begin
        @(posedge clk_core); @(posedge clk_core) #1 qreqn_pd_dsp = 0;
        repeat (2) @(posedge clk_core); #1;
        check("q denies while in flight", {qacceptn_pd_dsp, qdeny_pd_dsp}, 2'b11);
      end
    join
    check("q denied: read completes", d, 32'h1234_5678);
    qreqn_pd_dsp = 1; repeat (3) @(posedge clk_core); check("q CONTINUE -> RUN", {qacceptn_pd_dsp, qdeny_pd_dsp}, 2'b10);
    #1 qdev_active_pd_dsp = 1; qreqn_pd_dsp = 0; repeat (3) @(posedge clk_core); #1; check("q denies while device qactive", qdeny_pd_dsp, 1);
    qreqn_pd_dsp = 1; qdev_active_pd_dsp = 0; repeat (3) @(posedge clk_core);
    host_wr(32'h4004, 32'hcafe, r); host_rd(32'h4004, d, r); check("dsp traffic after Q-channel cycles", d, 32'hcafe);
    $display("SOC6 checks=%0d errors=%0d", checks, errors);
    $finish;
  end
  initial begin #2000000; $display("TIMEOUT"); $finish; end
endmodule
