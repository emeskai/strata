// Phase 5B unit testbench: fc_irq_agg, fc_pmu, fc_perf_mon, fc_qchannel (Icarus, -g2012).
module tb_p5b_units;
  logic clk = 0, rst_n = 0;
  always #5 clk = ~clk;
  int pass = 0, fail = 0;
  task automatic chk(input bit c, input string msg);
    if (c) pass++; else begin fail++; $display("FAIL: %s", msg); end
  endtask
  // ---------------- IRQ: src0 edge/high, src1 level/high, src2 level/low, src3 edge/low; out0 <- {0,1}, out1 <- {2,3}; groups g0={0,1} g1={2,3}
  logic [3:0] src; logic [1:0] irq, irqg;
  logic iv, ir, iw, isv, isr, ie; logic [31:0] ia, id, ird;
  fc_irq_agg #(.N(4), .NOUT(2), .NG(2), .EDGE(32'h9), .ACTLOW(32'hc), .ROUTE({32'hc, 32'h3}), .GROUP({32'hc, 32'h3})) u_irq (
    .clk(clk), .rst_n(rst_n), .src(src), .irq(irq), .irq_group(irqg),
    .rq_valid(iv), .rq_ready(ir), .rq_write(iw), .rq_addr(ia), .rq_wdata(id), .rs_valid(isv), .rs_ready(isr), .rs_rdata(ird), .rs_err(ie));
  // ---------------- PMU: 2 counters over 4 events
  logic [3:0] ev; logic povf;
  logic pv, pr, pw, psv, psr, pe; logic [31:0] pa, pd, prd;
  fc_pmu #(.NC(2), .NEV(4)) u_pmu (.clk(clk), .rst_n(rst_n), .ev(ev), .ovf_irq(povf),
    .rq_valid(pv), .rq_ready(pr), .rq_write(pw), .rq_addr(pa), .rq_wdata(pd), .rs_valid(psv), .rs_ready(psr), .rs_rdata(prd), .rs_err(pe));
  // ---------------- perf monitor: 2 masters
  logic [1:0] mqv, mqr, msv, msr;
  logic mv, mr, mw, msv2, msr2, me; logic [31:0] ma, md, mrd;
  fc_perf_mon #(.N(2), .D(8)) u_pm (.clk(clk), .rst_n(rst_n), .req_valid(mqv), .req_ready(mqr), .resp_valid(msv), .resp_ready(msr),
    .rq_valid(mv), .rq_ready(mr), .rq_write(mw), .rq_addr(ma), .rq_wdata(md), .rs_valid(msv2), .rs_ready(msr2), .rs_rdata(mrd), .rs_err(me));
  // ---------------- Q-channel
  logic qreqn, qacceptn, qdeny, qactive, busy, wake, dact, hold;
  fc_qchannel u_q (.clk(clk), .rst_n(rst_n), .qreqn(qreqn), .qacceptn(qacceptn), .qdeny(qdeny), .qactive(qactive),
    .busy(busy), .wake_req(wake), .dev_active(dact), .hold(hold));

  task automatic irq_acc(input bit wr, input int word, input logic [31:0] wd, output logic [31:0] rd);
    @(negedge clk); iv = 1; iw = wr; ia = word * 4; id = wd;
    @(negedge clk); iv = 0;
    while (!isv) @(negedge clk);
    rd = ird; @(negedge clk);
  endtask
  task automatic pmu_acc(input bit wr, input int word, input logic [31:0] wd, output logic [31:0] rd);
    @(negedge clk); pv = 1; pw = wr; pa = word * 4; pd = wd;
    @(negedge clk); pv = 0;
    while (!psv) @(negedge clk);
    rd = prd; @(negedge clk);
  endtask
  task automatic pm_acc(input bit wr, input int word, input logic [31:0] wd, output logic [31:0] rd);
    @(negedge clk); mv = 1; mw = wr; ma = word * 4; md = wd;
    @(negedge clk); mv = 0;
    while (!msv2) @(negedge clk);
    rd = mrd; @(negedge clk);
  endtask
  logic [31:0] r, lo, hi;
  initial begin
    src = 4'b1100; iv = 0; iw = 0; ia = 0; id = 0; isr = 1;
    ev = 0; pv = 0; pw = 0; pa = 0; pd = 0; psr = 1;
    mqv = 0; mqr = 0; msv = 0; msr = 0; mv = 0; mw = 0; ma = 0; md = 0; msr2 = 1;
    qreqn = 1; busy = 0; wake = 0; dact = 0;
    repeat (3) @(negedge clk); rst_n = 1; repeat (4) @(negedge clk);
    // ===== IRQ =====
    irq_acc(0, 7, 0, r); chk(r == {8'd2, 8'd2, 16'd4}, "irq INFO");
    irq_acc(0, 1, 0, r); chk(r == 0, "irq status idle (active-low inputs high)");
    irq_acc(1, 2, 32'hf, r);                                  // enable all
    // edge source 0: pulse -> latched after it drops
    @(negedge clk); src[0] = 1; @(negedge clk); src[0] = 0; repeat (5) @(negedge clk);
    irq_acc(0, 0, 0, r); chk(r[0] == 0, "irq raw[0] back low after pulse");
    irq_acc(0, 1, 0, r); chk(r[0] == 1, "irq edge src0 latched (sticky)");
    chk(irq[0] == 1 && irq[1] == 0, "irq out0 asserted by src0, out1 not");
    chk(irqg == 2'b01, "irq group0 rollup only");
    irq_acc(1, 1, 32'h1, r); repeat (2) @(negedge clk);    // W1C
    irq_acc(0, 1, 0, r); chk(r[0] == 0, "irq edge src0 cleared by W1C");
    chk(irq == 2'b00, "irq outputs drop after W1C");
    // level source 1: pass-through; W1C does not clear while asserted
    src[1] = 1; repeat (4) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[1] == 1, "irq level src1 status follows raw");
    irq_acc(1, 1, 32'h2, r); repeat (2) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[1] == 1, "irq level src1 stays while asserted after W1C");
    src[1] = 0; repeat (4) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[1] == 0, "irq level src1 drops with source");
    chk(irq[0] == 0, "irq out0 low after level deasserts");
    // active-low level source 2
    src[2] = 0; repeat (4) @(negedge clk);
    irq_acc(0, 0, 0, r); chk(r[2] == 1, "irq active-low src2 raw asserted when pin low");
    chk(irq[1] == 1 && irqg == 2'b10, "irq out1/group1 from active-low src2");
    // mask
    irq_acc(1, 2, 32'hb, r); repeat (3) @(negedge clk);
    chk(irq[1] == 0, "irq masked src2 does not reach out1");
    irq_acc(0, 4, 0, r); chk(r[2] == 0, "irq pending excludes masked src2");
    irq_acc(0, 1, 0, r); chk(r[2] == 1, "irq status still shows masked src2");
    src[2] = 1; irq_acc(1, 2, 32'hf, r);
    // active-low edge source 3 (falling pin edge)
    @(negedge clk); src[3] = 0; @(negedge clk); src[3] = 1; repeat (5) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[3] == 1, "irq active-low edge src3 latched on falling pin");
    irq_acc(1, 1, 32'h8, r);
    // software set
    irq_acc(1, 3, 32'h2, r); repeat (3) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[1] == 1, "irq software set on level src1");
    chk(irq[0] == 1, "irq sw-set reaches out0");
    irq_acc(0, 3, 0, r); chk(r == 0, "irq SET reads 0");
    irq_acc(1, 1, 32'h2, r); repeat (3) @(negedge clk);
    irq_acc(0, 1, 0, r); chk(r[1] == 0, "irq sw-set cleared by W1C");
    irq_acc(0, 6, 0, r); chk(r == 0, "irq OUT register idle");
    // ===== PMU =====
    pmu_acc(0, 3, 0, r); chk(r == {16'd4, 16'd2}, "pmu INFO");
    pmu_acc(1, 4, 1, r); pmu_acc(1, 8, 2, r);              // c0 <- ev1, c1 <- ev2
    pmu_acc(1, 0, 1, r);                                   // enable
    for (int k = 0; k < 10; k++) begin @(negedge clk); ev = 4'b0010; end
    for (int k = 0; k < 3; k++) begin @(negedge clk); ev = 4'b0100; end
    @(negedge clk); ev = 0;
    pmu_acc(1, 0, 0, r);                                   // freeze
    pmu_acc(0, 5, 0, lo); pmu_acc(0, 6, 0, hi); chk(lo == 10 && hi == 0, "pmu c0 counts ev1 = 10");
    pmu_acc(0, 9, 0, lo); chk(lo == 3, "pmu c1 counts ev2 = 3");
    for (int k = 0; k < 5; k++) begin @(negedge clk); ev = 4'b0010; end
    @(negedge clk); ev = 0;
    pmu_acc(0, 5, 0, lo); chk(lo == 10, "pmu frozen: no counting while disabled");
    // atomic 64-bit read across a carry: preset c0 = 0x1_ffff_fffe, count while reading
    pmu_acc(1, 5, 32'hfffffffe, r); pmu_acc(1, 6, 32'h1, r);
    pmu_acc(1, 0, 1, r); ev = 4'b0010;
    pmu_acc(0, 5, 0, lo); pmu_acc(0, 6, 0, hi);
    chk({hi, lo} >= 64'h1_ffff_fffe && {hi, lo} < 64'h2_0000_0020 && !(hi == 1 && lo < 32'hfffffff0), "pmu atomic 64-bit LO/HI snapshot consistent across carry");
    ev = 0; pmu_acc(1, 0, 0, r);
    // overflow: preset c1 to all-ones - 1, enable overflow irq
    pmu_acc(1, 9, 32'hfffffffe, r); pmu_acc(1, 10, 32'hffffffff, r); pmu_acc(1, 2, 32'h2, r);
    pmu_acc(1, 0, 1, r);
    for (int k = 0; k < 3; k++) begin @(negedge clk); ev = 4'b0100; end
    @(negedge clk); ev = 0; pmu_acc(1, 0, 0, r);
    pmu_acc(0, 1, 0, r); chk(r[1] == 1, "pmu c1 overflow flag");
    chk(povf == 1, "pmu overflow irq hook asserted");
    pmu_acc(0, 9, 0, lo); pmu_acc(0, 10, 0, hi); chk(hi == 0 && lo == 1, "pmu c1 wrapped through 0 to 1 after 3 events");
    pmu_acc(1, 1, 32'h2, r); @(negedge clk); chk(povf == 0, "pmu overflow W1C clears irq");
    pmu_acc(1, 0, 32'h2, r); pmu_acc(0, 5, 0, lo); pmu_acc(0, 6, 0, hi); chk(lo == 0 && hi == 0, "pmu clear-all");
    // ===== perf monitor =====
    // master 0: 3 requests, 2 stall cycles before the first accept; responses at latencies; master 1: 1 request
    @(negedge clk); mqv = 2'b01; mqr = 2'b00;                // stall
    @(negedge clk);                                          // stall
    @(negedge clk); mqr = 2'b01;                             // accept #1 (cycle t)
    @(negedge clk);                                          // accept #2
    @(negedge clk);                                          // accept #3
    @(negedge clk); mqv = 2'b10; mqr = 2'b10;                // m1 accept
    @(negedge clk); mqv = 0; mqr = 0;
    repeat (3) @(negedge clk);
    msv = 2'b01; msr = 2'b01; @(negedge clk); msv = 0; msr = 0;  // resp #1
    @(negedge clk); msv = 2'b11; msr = 2'b11; @(negedge clk); msv = 0; msr = 0;  // resp #2 + m1 resp
    repeat (4) @(negedge clk); msv = 2'b01; msr = 2'b01; @(negedge clk); msv = 0; msr = 0;  // resp #3
    pm_acc(0, 0, 0, r); chk(r == 3, "perfmon m0 txn = 3");
    pm_acc(0, 1, 0, r); chk(r == 2, "perfmon m0 stall cycles = 2");
    pm_acc(0, 2, 0, r); chk(r == 3, "perfmon m0 peak OT = 3");
    pm_acc(0, 3, 0, r); chk(r == 12, "perfmon m0 max latency = 12 cycles (3rd request)");
    pm_acc(0, 4, 0, r); chk(r == 1, "perfmon m1 txn = 1");
    pm_acc(0, 7, 0, r); chk(r == 6, "perfmon m1 latency = 6 cycles");
    pm_acc(0, 10, 0, r); chk(r == {16'd8, 16'd2}, "perfmon INFO");
    pm_acc(1, 8, 1, r); pm_acc(0, 0, 0, r); chk(r == 0, "perfmon clear");
    // ===== Q-channel =====
    chk(qacceptn == 1 && qdeny == 0 && !hold, "q RUN out of reset");
    busy = 1; @(negedge clk); qreqn = 0; repeat (2) @(negedge clk);
    chk(qdeny == 1 && qacceptn == 1, "q denies while transactions in flight");
    chk(qactive == 1, "q qactive while busy");
    qreqn = 1; repeat (2) @(negedge clk); chk(qdeny == 0 && qacceptn == 1, "q CONTINUE -> RUN after deny");
    busy = 0; dact = 1; qreqn = 0; repeat (2) @(negedge clk); chk(qdeny == 1, "q denies while device qactive");
    qreqn = 1; repeat (2) @(negedge clk); dact = 0;
    qreqn = 0; repeat (2) @(negedge clk); chk(qacceptn == 0 && qdeny == 0 && hold, "q accepts once drained (STOPPED, hold)");
    wake = 1; @(negedge clk); chk(qactive == 1 && hold, "q stopped: new request waits, qactive requests wake");
    qreqn = 1; repeat (2) @(negedge clk); chk(qacceptn == 1 && !hold, "q EXIT -> RUN, traffic resumes");
    wake = 0;
    $display("P5B_UNITS pass=%0d fail=%0d", pass, fail);
    $finish;
  end
endmodule
