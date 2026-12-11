// Self-checking testbench for examples/soc4 (Phase 2). Hand-written; drives the generated fabric.
// +define+LITE selects the 'lite' variant checks. 2 GHz core clock, 500 MHz (phase-shifted) periph clock.
`timescale 1ps/1ps
module tb_soc4;
  logic clk_core = 0, clk_periph = 0, rst_n_core = 0, rst_n_periph = 0;
  always #250 clk_core = ~clk_core;
  initial begin #137; forever #1000 clk_periph = ~clk_periph; end
  logic pwr_on_pd_aux = 1;
`ifndef LITE
  logic pwr_on_pd_dsp = 1;
`endif
  integer errors = 0, checks = 0;
`define AXI_SIGS(m) logic [31:0] m``_awaddr = 0, m``_wdata = 0, m``_araddr = 0; logic [3:0] m``_wstrb = 4'hf; logic m``_awvalid = 0, m``_wvalid = 0, m``_bready = 0, m``_arvalid = 0, m``_rready = 0; wire m``_awready, m``_wready, m``_bvalid, m``_arready, m``_rvalid; wire [1:0] m``_bresp, m``_rresp; wire [31:0] m``_rdata;
  `AXI_SIGS(host)
  `AXI_SIGS(mcu)
  logic [31:0] debug_paddr = 0, debug_pwdata = 0; logic [3:0] debug_pstrb = 4'hf; logic debug_psel = 0, debug_penable = 0, debug_pwrite = 0;
  wire [31:0] debug_prdata; wire debug_pready, debug_pslverr;
  soc4_fabric dut (.*);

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

  task automatic dbg(input logic w, input [31:0] a, input [31:0] d, output [31:0] q, output logic e);
    @(posedge clk_core) #1 debug_paddr = a; debug_pwrite = w; debug_pwdata = d; debug_psel = 1; debug_penable = 0;
    @(posedge clk_core) #1 debug_penable = 1;
    forever begin @(negedge clk_core); if (debug_pready) break; end q = debug_prdata; e = debug_pslverr;
    @(posedge clk_core) #1 debug_psel = 0; debug_penable = 0;
  endtask

  logic [31:0] d, q; logic [1:0] r; logic e;
  integer i, k, kh, km, t0, t1, lat1, acc, got;
  logic [31:0] exp_q [0:63];
  integer seed = 7;

  initial begin
    #200000000; $display("FAIL: HANG watchdog"); $fatal(1);
  end

  initial begin
    repeat (4) @(posedge clk_core); rst_n_core = 1; rst_n_periph = 1;
    repeat (10) @(posedge clk_periph);
`ifndef LITE
    // ---- T1 basic reach through every block family (core, async periph, switchable domains, arrays)
    host_wr(32'h0000_0000, 32'hA5A5_0001, r); check("ctrl wr resp", r, 0);
    host_wr(32'h0000_1004, 32'hA5A5_0002, r); check("dma wr resp", r, 0);
    host_wr(32'h0000_2008, 32'hA5A5_0003, r); check("uart wr resp", r, 0);
    host_wr(32'h0000_300c, 32'hA5A5_0004, r); check("dsp wr resp", r, 0);
    host_wr(32'h0000_4004, 32'hA5A5_0005, r); check("aux wr resp", r, 0);
    host_wr(32'h0000_8204, 32'hA5A5_0006, r); check("tile2 wr resp", r, 0);
    host_rd(32'h0000_0000, q, r); check("ctrl rd", q, 32'hA5A5_0001);
    host_rd(32'h0000_1004, q, r); check("dma rd", q, 32'hA5A5_0002);
    host_rd(32'h0000_2008, q, r); check("uart rd (CDC)", q, 32'hA5A5_0003);
    host_rd(32'h0000_300c, q, r); check("dsp rd (CDC+iso)", q, 32'hA5A5_0004);
    host_rd(32'h0000_4004, q, r); check("aux rd (icg)", q, 32'hA5A5_0005);
    host_rd(32'h0000_8204, q, r); check("tile2 rd", q, 32'hA5A5_0006);
    $display("T1 basic done (%0d checks, %0d errors)", checks, errors);

    // ---- T2 per-master views and permissions
    host_wr(32'h0000_5000, 32'h1111_1111, r); check("host wr secure RO -> SLVERR", r, 2);
    host_rd(32'h0000_5000, q, r); check("host rd secure RO ok", r, 0); check("secure untouched", q, 0);
    host_wr(32'h0000_0024, 32'h2222_2222, r); check("host wr ctrl RO region -> SLVERR", r, 2);
    host_rd(32'h0000_0024, q, r); check("host rd ctrl RO region", r, 0); check("ctrl region untouched", q, 0);
    host_wr(32'h0000_001c, 32'h3333_3333, r); check("host wr ctrl below RO region ok", r, 0);
    host_wr(32'h0000_0040, 32'h3333_3333, r); check("ctrl beyond 16 regs (in span) -> leaf SLVERR", r, 2);
    host_rd(32'h0000_9000, q, r); check("host unmapped -> DECERR", r, 3);
    host_wr(32'h0001_1004, 32'h0, r); check("host above map -> DECERR", r, 3);
    mcu_rd(32'h0001_1004, q, r); check("mcu dma via base_offset", r, 0); check("mcu sees dma[1]", q, 32'hA5A5_0002);
    mcu_rd(32'h0000_1004, q, r); check("mcu below its offset -> DECERR", r, 3);
    mcu_rd(32'h0001_5000, q, r); check("mcu secure unreachable -> DECERR", r, 3);
    mcu_rd(32'h0001_4000, q, r); check("mcu aux unreachable -> DECERR", r, 3);
    mcu_rd(32'h0001_3000, q, r); check("mcu rd dsp WO -> SLVERR", r, 2);
    mcu_wr(32'h0001_3000, 32'h4444_4444, r); check("mcu wr dsp WO ok", r, 0);
    host_rd(32'h0000_3000, q, r); check("dsp got mcu write", q, 32'h4444_4444);
    dbg(1, 32'h0000_5004, 32'h5555_5555, q, e); check("debug wr secure RW", e, 0);
    host_rd(32'h0000_5004, q, r); check("host sees debug's secure write", q, 32'h5555_5555);
    dbg(0, 32'h0000_7000, 0, q, e); check("debug unmapped -> PSLVERR", e, 1);
    host_rd(32'h0000_2010, q, r); check("uart beyond regs (in span) -> leaf SLVERR", r, 2);
    $display("T2 permissions done (%0d checks, %0d errors)", checks, errors);

    // ---- T3 outstanding-transaction depth: host OT=4 to the slow 500 MHz uart
    for (i = 0; i < 4; i++) begin host_wr(32'h0000_2000 + 4*i, 32'hC0DE_0000 + i, r); end
    t0 = $time; host_rd(32'h0000_2000, q, r); lat1 = ($time - t0) / 500;
    acc = 0; host_rready = 0;
    @(posedge clk_core) #1 host_arvalid = 1;
    for (k = 0; k < 60; k++) begin
      host_araddr = 32'h0000_2000 + 4*(acc % 4);
      @(negedge clk_core); if (host_arready) begin @(posedge clk_core) #1 acc++; end else @(posedge clk_core) #1;
    end
    host_arvalid = 0;
    check("OT window: exactly 4 reads accepted while R is backpressured", acc, 4);
    host_rready = 1; got = 0;
    for (k = 0; k < 4; k++) begin
      forever begin @(negedge clk_core); if (host_rvalid) break; end
      check("OT in-order read data", host_rdata, 32'hC0DE_0000 + k); check("OT read resp", host_rresp, 0); got++;
      @(posedge clk_core) #1;
    end
    host_rready = 0;
    check("OT: all 4 responses, zero drops", got, 4);
    // writes: 4 outstanding with B backpressured, 5th blocked
    acc = 0; host_bready = 0;
    @(posedge clk_core) #1 host_awvalid = 1; host_wvalid = 1;
    for (k = 0; k < 60; k++) begin
      host_awaddr = 32'h0000_2000 + 4*(acc % 4); host_wdata = 32'hBEE0_0000 + acc;
      @(negedge clk_core); if (host_awready) begin @(posedge clk_core) #1 acc++; end else @(posedge clk_core) #1;
    end
    host_awvalid = 0; host_wvalid = 0;
    check("OT window: exactly 4 writes accepted while B is backpressured", acc, 4);
    host_bready = 1;
    for (k = 0; k < 4; k++) begin forever begin @(negedge clk_core); if (host_bvalid) break; end check("OT write resp", host_bresp, 0); @(posedge clk_core) #1; end
    host_bready = 0;
    for (k = 0; k < 4; k++) begin host_rd(32'h0000_2000 + 4*k, q, r); check("OT write landed", q, 32'hBEE0_0000 + k); end
    // pipelining: 16 back-to-back reads (issuer and collector in parallel) vs 16 x single latency
    t0 = $time;
    fork
      begin for (k = 0; k < 16; k++) begin @(posedge clk_core) #1 host_araddr = 32'h0000_2000 + 4*(k % 4); host_arvalid = 1;
              forever begin @(negedge clk_core); if (host_arready) break; end end @(posedge clk_core) #1 host_arvalid = 0; end
      begin host_rready = 1; for (i = 0; i < 16; i++) begin forever begin @(negedge clk_core); if (host_rvalid) break; end
              check("pipelined read data", host_rdata, 32'hBEE0_0000 + (i % 4)); @(posedge clk_core); end #1 host_rready = 0; end
    join
    t1 = ($time - t0) / 500;
    $display("T3 OT: single read %0d core cycles, 16 pipelined reads %0d cycles (serial would be %0d)", lat1, t1, 16*lat1);
    // the 500 MHz APB leaf is the throughput bound (3 leaf cycles = 12 core cycles per access), so require >= 25% overlap
    if (t1 * 4 > 3 * 16 * lat1) begin errors++; $display("FAIL: OT>1 did not overlap transactions"); end
    $display("T3 OT done (%0d checks, %0d errors)", checks, errors);

    // ---- T4 arbitration: three masters at once, all complete with correct data
    fork
      begin for (kh = 0; kh < 40; kh++) begin logic [31:0] qq; logic [1:0] rr; host_wr(32'h0000_8000 + 4*(kh%4), 32'h1000_0000 + kh, rr); host_rd(32'h0000_8000 + 4*(kh%4), qq, rr); check("arb host", qq, 32'h1000_0000 + kh); end end
      begin for (km = 0; km < 40; km++) begin logic [31:0] qq; logic [1:0] rr; mcu_wr(32'h0001_8100 + 4*(km%4), 32'h2000_0000 + km, rr); mcu_rd(32'h0001_8100 + 4*(km%4), qq, rr); check("arb mcu", qq, 32'h2000_0000 + km); end end
      begin for (i = 0; i < 20; i++) begin logic [31:0] qq; logic ee; dbg(1, 32'h0000_8300 + 4*(i%4), 32'h3000_0000 + i, qq, ee); dbg(0, 32'h0000_8300 + 4*(i%4), 0, qq, ee); check("arb debug", qq, 32'h3000_0000 + i); end end
    join
    $display("T4 arbitration done (%0d checks, %0d errors)", checks, errors);

    // ---- T5 CDC stress: random data both ways across 2 GHz <-> 500 MHz, mcu and host interleaved
    for (k = 0; k < 150; k++) begin
      d = $random(seed);
      if (k % 2) begin host_wr(32'h0000_2000 + 4*(k%4), d, r); host_rd(32'h0000_2000 + 4*(k%4), q, r); end
      else begin mcu_wr(32'h0001_3000 + 4*(k%8), d, r); host_rd(32'h0000_3000 + 4*(k%8), q, r); end
      check("CDC data integrity", q, d);
    end
    $display("T5 CDC done (%0d checks, %0d errors)", checks, errors);

    // ---- T6 power isolation
    @(posedge clk_core) #1 pwr_on_pd_dsp = 0; pwr_on_pd_aux = 0;
    t0 = $time; host_rd(32'h0000_3000, q, r); t1 = ($time - t0) / 500;
    check("dsp off: read -> SLVERR", r, 2); check("dsp off: read data clamped", q, 0);
    if (t1 > 10) begin errors++; $display("FAIL: powered-off read took %0d cycles", t1); end
    host_wr(32'h0000_3000, 32'h7, r); check("dsp off: write -> SLVERR", r, 2);
    host_rd(32'h0000_4000, q, r); check("aux off: safe value", q, 32'hDEAD_BEEF); check("aux off: OKAY", r, 0);
    host_rd(32'h0000_0000, q, r); check("aon still works while domains off", q, 32'hA5A5_0001);
    @(posedge clk_core) #1 pwr_on_pd_dsp = 1; pwr_on_pd_aux = 1;
    repeat (8) @(posedge clk_periph);
    host_rd(32'h0000_3000, q, r); check("dsp back on: OKAY", r, 0); check("dsp regs reset (no retention)", q, 0);
    host_wr(32'h0000_3008, 32'h600D_600D, r); host_rd(32'h0000_3008, q, r); check("dsp back on: rd/wr", q, 32'h600D_600D);
    // power drop with 4 reads in flight: every request still gets a response, no hang
    acc = 0; host_rready = 0;
    @(posedge clk_core) #1 host_arvalid = 1; host_araddr = 32'h0000_3008;
    for (k = 0; k < 40 && acc < 4; k++) begin @(negedge clk_core); if (host_arready) begin @(posedge clk_core) #1 acc++; end else @(posedge clk_core) #1; end
    host_arvalid = 0; pwr_on_pd_dsp = 0;
    host_rready = 1; got = 0;
    for (k = 0; k < 4; k++) begin forever begin @(negedge clk_core); if (host_rvalid) break; end got++; @(posedge clk_core) #1; end
    host_rready = 0;
    check("power drop with reads in flight: all answered", got, 4);
    @(posedge clk_core) #1 pwr_on_pd_dsp = 1; repeat (8) @(posedge clk_periph);
    host_wr(32'h0000_3004, 32'h0BAD_F00D, r); host_rd(32'h0000_3004, q, r); check("dsp recovers after drop", q, 32'h0BAD_F00D);
    $display("T6 power done (%0d checks, %0d errors)", checks, errors);
`else
    // ---- lite variant: dsp disabled, dma moved to 0x1800, tiles 0..1 only
    host_rd(32'h0000_3000, q, r); check("lite: dsp removed -> DECERR", r, 3);
    host_rd(32'h0000_1000, q, r); check("lite: old dma base -> DECERR", r, 3);
    host_wr(32'h0000_1804, 32'h1234_5678, r); host_rd(32'h0000_1804, q, r); check("lite: dma at 0x1800", q, 32'h1234_5678);
    host_rd(32'h0000_8200, q, r); check("lite: tile2 removed -> DECERR", r, 3);
    host_wr(32'h0000_8104, 32'h55, r); host_rd(32'h0000_8104, q, r); check("lite: tile1 present", q, 32'h55);
    mcu_rd(32'h0001_1804, q, r); check("lite: mcu sees moved dma", q, 32'h1234_5678);
`endif
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAILED: %0d errors / %0d checks", errors, checks);
    $finish;
  end
endmodule
