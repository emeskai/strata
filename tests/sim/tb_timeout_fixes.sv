// Regression bench for the timeout-recovery fixes in fc_leaf_timeout (default) and fc_p9_part_timeout (+define+PART).
// A per-cycle monitor checks valid/ready stability on the downstream request and the upstream response, that the
// late-response counter never wraps, and that drop + in-flight + parked offer never exceeds 255. A scoreboard checks
// every upstream completion against the request it answers (in order), so a shifted or stale response fails.
//   T1  255 -> 256 drop boundary: 260 back-to-back reads into a leaf that accepts and never answers, then 255 late
//       poison responses (drained), then 4 reads to distinct addresses that must return their own data.
//   T2A READY held low for TO-1 cycles and raised on the deadline cycle: one clean handshake, one OKAY completion.
//   T2B READY held low past the deadline: SLVERR, the offer stays valid and unchanged, a second request is answered
//       while the leaf is hung, the leaf then takes the first request, its late response is drained, a third succeeds.
//   T3  random READY / response delay / upstream back-pressure stress with the same scoreboard.
`timescale 1ns/1ps
module tb_timeout_fixes;
  localparam int TO = 8, AW = 2;
  localparam logic [31:0] BASE = 32'h4000_0000;
`ifdef PART
  localparam logic [1:0] TOC = 2'b10;
`else
  localparam logic [1:0] TOC = 2'b01;
`endif
  logic clk = 1'b0, rst_n = 1'b0;
  always #5 clk = ~clk;
  logic u_req_valid = 1'b0, u_req_ready; logic [68:0] u_req_data = '0;
  logic u_resp_valid, u_resp_ready; logic [34:0] u_resp_data;
  logic d_req_valid, d_req_ready; logic [68:0] d_req_data;
  logic d_resp_valid = 1'b0, d_resp_ready; logic [34:0] d_resp_data = '0;
  logic to_irq;
`ifdef PART
  fc_p9_part_timeout #(.TO(TO), .AW(AW)) dut (.clk(clk), .rst_n(rst_n), .dom_rst_n(1'b1),
    .u_req_valid(u_req_valid), .u_req_ready(u_req_ready), .u_req_data(u_req_data),
    .u_resp_valid(u_resp_valid), .u_resp_ready(u_resp_ready), .u_resp_data(u_resp_data),
    .d_req_valid(d_req_valid), .d_req_ready(d_req_ready), .d_req_data(d_req_data),
    .d_resp_valid(d_resp_valid), .d_resp_ready(d_resp_ready), .d_resp_data(d_resp_data), .to_irq(to_irq));
`else
  fc_leaf_timeout #(.TO(TO), .AW(AW), .BASE(BASE)) dut (.clk(clk), .rst_n(rst_n), .dom_rst_n(1'b1),
    .u_req_valid(u_req_valid), .u_req_ready(u_req_ready), .u_req_data(u_req_data),
    .u_resp_valid(u_resp_valid), .u_resp_ready(u_resp_ready), .u_resp_data(u_resp_data),
    .d_req_valid(d_req_valid), .d_req_ready(d_req_ready), .d_req_data(d_req_data),
    .d_resp_valid(d_resp_valid), .d_resp_ready(d_resp_ready), .d_resp_data(d_resp_data));
  assign to_irq = 1'b0;
`endif

  // ---------------------------------------------------------------- control knobs (changed on the falling edge)
  int ready_mode = 0;      // 0 hold low, 1 high, 2 random
  int urr_mode = 0;        // 0 upstream always ready, 1 random back-pressure
  int dly_mode = 0;        // 0 fixed 2-cycle response delay, 1 random 0..13
  int gap_mode = 0;        // 0 back-to-back issue, 1 random gaps
  bit dresp_en = 1'b0, poison = 1'b0;
  logic rnd_ready = 1'b0, rnd_urr = 1'b1;
  assign d_req_ready  = (ready_mode == 1) ? 1'b1 : (ready_mode == 2) ? rnd_ready : 1'b0;
  assign u_resp_ready = urr_mode ? rnd_urr : 1'b1;

  // ---------------------------------------------------------------- bookkeeping
  int cyc = 0, checks = 0, fails = 0, stab = 0, wraps = 0, owed_over = 0;
  int n_resp = 0, n_ok = 0, n_to = 0, n_irq = 0, d_acc = 0, d_rsp = 0, max_drop = 0, at254 = 0, pidx = 0;
  logic [68:0] iss_q[$];
  logic [32:0] exp_q[$];
  logic [34:0] rq[$]; int rdue[$];
  logic [68:0] last_acc;
  logic pv_d, pr_d, pv_u, pr_u; logic [68:0] pdd; logic [34:0] pud; int pdrop;

  task automatic check(input bit ok, input string what);
    checks++;
    if (!ok) begin fails++; $display("FAIL [%0d] %s", cyc, what); end
  endtask

  function automatic logic [31:0] good(input logic [31:0] a);
    return 32'h600D_0000 | {16'd0, a[15:0]};
  endfunction

  always @(posedge clk) begin
    cyc <= cyc + 1;
    rnd_ready <= ($urandom % 10) < 6;
    rnd_urr   <= ($urandom % 10) < 7;
    if (rst_n) begin
      // ---- protocol monitor (values sampled before this edge)
      if (pv_d && !pr_d && !(d_req_valid && d_req_data == pdd)) begin stab++; $display("STAB d_req retract/change @%0d", cyc); end
      if (pv_u && !pr_u && !(u_resp_valid && u_resp_data == pud)) begin stab++; $display("STAB u_resp retract/change @%0d", cyc); end
      pv_d = d_req_valid; pr_d = d_req_ready; pdd = d_req_data; pv_u = u_resp_valid; pr_u = u_resp_ready; pud = u_resp_data;
      if ((pdrop == 255 && dut.drop == 8'd0) || int'(dut.drop) > pdrop + 2 || int'(dut.drop) < pdrop - 1) begin wraps++; $display("WRAP drop %0d -> %0d @%0d", pdrop, dut.drop, cyc); end
      pdrop = int'(dut.drop);
      if (pdrop > max_drop) max_drop = pdrop;
      if (int'(dut.owed) > 255) owed_over++;
      if (dut.drop == 8'd254 && (dut.if_cnt != 0 || dut.ab_v)) at254++;
      if (to_irq) n_irq++;
      // ---- scoreboard
      if (u_resp_valid && u_resp_ready) begin
        n_resp++;
        if (exp_q.size() == 0) begin fails++; $display("FAIL spurious upstream response %h @%0d", u_resp_data, cyc); end
        else begin : sb
          logic [32:0] e; e = exp_q.pop_front();
          if (u_resp_data[34] != e[32]) begin fails++; $display("FAIL we mismatch @%0d", cyc); end
          if (u_resp_data[33:32] == TOC) begin
            n_to++;
`ifdef PART
            if (u_resp_data[31:0] != 32'd0) begin fails++; $display("FAIL timeout rdata %h", u_resp_data[31:0]); end
`else
            if (u_resp_data[31:0] != BASE + e[31:0]) begin fails++; $display("FAIL timeout addr %h exp %h", u_resp_data[31:0], BASE + e[31:0]); end
`endif
          end else if (u_resp_data[33:32] == 2'b00) begin
            n_ok++;
            if (u_resp_data[31:0] != (e[32] ? 32'd0 : good(e[31:0]))) begin
              fails++; $display("FAIL stale/shifted data %h for addr %h @%0d", u_resp_data[31:0], e[31:0], cyc); end
          end else begin fails++; $display("FAIL bad code %b @%0d", u_resp_data[33:32], cyc); end
        end
      end
      // ---- upstream driver
      if (u_req_valid && u_req_ready) begin exp_q.push_back(u_req_data[68:36]); end
      if (!u_req_valid || u_req_ready) begin
        if (iss_q.size() > 0 && (gap_mode == 0 || ($urandom % 4) != 0)) begin u_req_valid <= 1'b1; u_req_data <= iss_q.pop_front(); end
        else u_req_valid <= 1'b0;
      end
      // ---- downstream model: accepts, answers in order after a delay
      if (d_resp_valid && d_resp_ready) begin void'(rq.pop_front()); void'(rdue.pop_front()); d_rsp++; end
      if (d_req_valid && d_req_ready) begin
        d_acc++; last_acc = d_req_data;
        if (poison) begin rq.push_back({d_req_data[68], 2'b00, 32'hBAD0_0000 + pidx}); pidx++; end
        else rq.push_back({d_req_data[68], 2'b00, d_req_data[68] ? 32'd0 : good(d_req_data[67:36])});
        rdue.push_back(cyc + 1 + (dly_mode ? int'($urandom % 14) : 1));
      end
      if (!(d_resp_valid && !d_resp_ready)) begin
        if (dresp_en && rq.size() > 0 && cyc + 1 >= rdue[0]) begin d_resp_valid <= 1'b1; d_resp_data <= rq[0]; end
        else d_resp_valid <= 1'b0;
      end
    end else begin
      pv_d = 1'b0; pv_u = 1'b0; pdrop = 0;
    end
  end

  task automatic do_reset();
    @(negedge clk); rst_n = 1'b0;
    iss_q.delete(); exp_q.delete(); rq.delete(); rdue.delete();
    u_req_valid = 1'b0; d_resp_valid = 1'b0; ready_mode = 0; urr_mode = 0; dly_mode = 0; gap_mode = 0; dresp_en = 1'b0; poison = 1'b0;
    n_resp = 0; n_ok = 0; n_to = 0; n_irq = 0; d_acc = 0; d_rsp = 0; max_drop = 0; at254 = 0; pidx = 0;
    repeat (3) @(negedge clk); rst_n = 1'b1;
  endtask

  task automatic wait_until(input int lim, input string what, ref int v, input int target);
    int k; k = 0;
    while (v < target && k < lim) begin @(negedge clk); k++; end
    check(v >= target, $sformatf("%s (%0d/%0d)", what, v, target));
  endtask

  function automatic logic [68:0] rd(input logic [31:0] a); return {1'b0, a, 32'd0, 4'h0}; endfunction
  function automatic logic [68:0] wr(input logic [31:0] a, input logic [31:0] d); return {1'b1, a, d, 4'hf}; endfunction

  int t1c, t2ac, t2bc, t3c, k, stab0;
  logic [68:0] r1, r2;
  initial begin
    // ================================================================ T1: 255 -> 256 drop boundary
    do_reset(); t1c = checks;
    ready_mode = 1; dresp_en = 1'b0; poison = 1'b1;
    for (int i = 0; i < 260; i++) iss_q.push_back(rd(32'h1000 + 4 * i));
    wait_until(20000, "T1 all 260 requests answered while the leaf is silent", n_resp, 260);
    check(n_to == 260, $sformatf("T1 all 260 timed out (%0d)", n_to));
    check(d_acc == 255, $sformatf("T1 exactly 255 requests reached the leaf, 5 answered locally (%0d)", d_acc));
    check(dut.drop == 8'd255 && max_drop == 255, $sformatf("T1 drop saturates at 255 (now %0d, max %0d)", dut.drop, max_drop));
    check(at254 > 0, "T1 drop reached 254 with a request still in flight");
    check(wraps == 0 && owed_over == 0, $sformatf("T1 drop never wrapped (%0d) and owed <= 255 (%0d)", wraps, owed_over));
`ifdef PART
    check(n_irq == 260, $sformatf("T1 to_irq pulsed once per timeout (%0d)", n_irq));
`endif
    @(negedge clk); dresp_en = 1'b1;
    wait_until(5000, "T1 all 255 late poison responses drained", d_rsp, 255);
    repeat (4) @(negedge clk);
    check(dut.drop == 8'd0 && n_resp == 260, $sformatf("T1 drop back to 0 (%0d), no poison forwarded (%0d responses)", dut.drop, n_resp));
    poison = 1'b0;
    for (int i = 0; i < 4; i++) iss_q.push_back(rd(32'h100 + 4 * i));
    wait_until(500, "T1 4 new reads answered", n_resp, 264);
    check(n_ok == 4 && n_to == 260, $sformatf("T1 4 new reads OKAY with own data (%0d ok)", n_ok));
    t1c = checks - t1c;

    // ================================================================ T2A: READY rises on the deadline cycle
    t2ac = checks;
    for (int w = 0; w < 2; w++) begin
      do_reset(); ready_mode = 0; dresp_en = 1'b1; poison = 1'b0;
      r1 = w ? wr(32'h204, 32'h1234_5678) : rd(32'h200);
      iss_q.push_back(r1);
      while (!d_req_valid) @(negedge clk);
      k = 0;
      while (dut.tmr != (TO - 1)) begin @(negedge clk); k++; end
      check(k == TO - 1 && d_req_valid && d_req_data == r1, $sformatf("T2A offer held for TO-1 = %0d cycles (%0d) unchanged", TO - 1, k));
      check(dut.expire, "T2A this is the deadline cycle (expire is high)");
      ready_mode = 1;
      @(posedge clk); #1;
      check(d_acc == 1 && last_acc == r1, "T2A downstream handshake on the deadline with the exact request");
      repeat (4 * TO) @(negedge clk);
      check(n_resp == 1 && n_ok == 1 && n_to == 0 && n_irq == 0, $sformatf("T2A exactly one OKAY completion (resp %0d ok %0d to %0d irq %0d)", n_resp, n_ok, n_to, n_irq));
      check(d_acc == 1 && dut.drop == 8'd0, "T2A no duplicate downstream access, nothing owed");
    end
    t2ac = checks - t2ac;

    // ================================================================ T2B: permanent stall, second request, recovery
    t2bc = checks;
    do_reset(); ready_mode = 0; dresp_en = 1'b1; poison = 1'b1;
    r1 = rd(32'h300); r2 = wr(32'h304, 32'hDEAD_BEEF);
    iss_q.push_back(r1);
    wait_until(4 * TO, "T2B req1 answered while READY is low", n_resp, 1);
    check(n_to == 1, "T2B req1 -> timeout response");
    check(d_req_valid && d_req_data == r1, "T2B req1 still offered downstream, payload unchanged");
    iss_q.push_back(r2);
    wait_until(4 * TO, "T2B req2 answered while the leaf is hung", n_resp, 2);
    check(n_to == 2 && d_acc == 0, $sformatf("T2B req2 -> timeout, nothing accepted downstream (%0d)", d_acc));
    repeat (3 * TO) @(negedge clk);
    check(d_req_valid && d_req_data == r1 && n_resp == 2, "T2B offer still req1 after a long stall, no extra completions");
`ifdef PART
    check(n_irq == 2, $sformatf("T2B to_irq pulsed twice (%0d)", n_irq));
`endif
    ready_mode = 1;
    wait_until(4 * TO, "T2B leaf finally accepts req1", d_acc, 1);
    check(last_acc == r1, "T2B the accepted request is req1, req2 never reached the leaf");
    wait_until(4 * TO, "T2B late poison response returned", d_rsp, 1);
    repeat (2) @(negedge clk);
    check(n_resp == 2 && dut.drop == 8'd0, "T2B late response drained, not forwarded");
    poison = 1'b0;
    iss_q.push_back(rd(32'h308)); iss_q.push_back(wr(32'h30C, 32'h0BAD_F00D));
    wait_until(8 * TO, "T2B req3 + req4 answered", n_resp, 4);
    check(n_ok == 2 && d_acc == 3, $sformatf("T2B req3 read / req4 write OKAY with own data (ok %0d acc %0d)", n_ok, d_acc));
    t2bc = checks - t2bc;

    // ================================================================ T3: random stress
    t3c = checks;
    do_reset(); ready_mode = 2; urr_mode = 1; dly_mode = 1; gap_mode = 1; dresp_en = 1'b1; poison = 1'b0;
    for (int i = 0; i < 3000; i++) iss_q.push_back(($urandom % 4 == 0) ? wr(32'h8000 + 4 * i, $urandom) : rd(32'h8000 + 4 * i));
    wait_until(200000, "T3 3000 random requests answered", n_resp, 3000);
    ready_mode = 1; urr_mode = 0;
    repeat (200) @(negedge clk);
    check(n_ok + n_to == 3000 && n_ok > 300 && n_to > 30, $sformatf("T3 mix of OKAY (%0d) and timeouts (%0d)", n_ok, n_to));
    check(dut.drop == 8'd0 && dut.if_cnt == 0 && !dut.ab_v && rq.size() == 0, "T3 quiesced: nothing owed or in flight");
    t3c = checks - t3c;

    check(stab == 0, $sformatf("valid/ready stability violations: %0d", stab));
    check(wraps == 0 && owed_over == 0, "drop never wrapped, owed never above 255");
`ifdef PART
    $display("DUT fc_p9_part_timeout");
`else
    $display("DUT fc_leaf_timeout");
`endif
    $display("T1_boundary=%0d T2A_deadline_ready=%0d T2B_stall_recovery=%0d T3_random=%0d STAB_VIOLATIONS=%0d", t1c, t2ac, t2bc, t3c, stab);
    if (fails == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d of %0d checks", fails, checks);
    $finish;
  end
  initial begin #20000000; $display("FAIL: TIMEOUT"); $finish; end
endmodule
