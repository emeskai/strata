// Wave 1 regression bench: independent resets, power-up race and backpressure across one async crossing built exactly
// like the generated fabrics (fc_iso guard -> fc_cdc_fifo pair -> leaf), plus the timeout downstream-reset flush.
// Core clock 10 ns, leaf clock 17 ns (non-integer ratio). Random request issue, random response backpressure, several
// requests in flight, in-order scoreboard: every request gets exactly one response, read data must match the model.
`timescale 1ns/1ps
module w1_leaf (input logic clk, input logic rst_n, input logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data, input logic hang, output int nacc);
  logic [31:0] regs [0:7]; logic busy; int dly;
  assign req_ready = !busy && !hang && rst_n;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin busy <= 0; resp_valid <= 0; resp_data <= '0; dly <= 0; nacc <= 0; for (int i = 0; i < 8; i++) regs[i] <= 0; end
    else begin
      if (resp_valid && resp_ready) begin resp_valid <= 0; busy <= 0; end
      if (req_valid && req_ready) begin
        busy <= 1; nacc <= nacc + 1; dly <= $urandom % 3;
        if (req_data[68]) regs[req_data[38:36]] <= req_data[35:4];
        resp_data <= {req_data[68], 2'b00, req_data[68] ? 32'd0 : regs[req_data[38:36]]};
      end else if (busy && !resp_valid && !hang) begin
        if (dly == 0) resp_valid <= 1; else dly <= dly - 1;
      end
    end
  end
endmodule

module tb_wave1_fixes;
  logic clk_core = 0, clk_slow = 0, rn_core = 0, rn_slow = 0, pwr_on = 1, hang = 0;
  always #5 clk_core = ~clk_core;
  always #8.5 clk_slow = ~clk_slow;
  // ---- the generated structure (soc.py, switchable async block) ----
  logic u_v, u_r, s_v, s_r; logic [68:0] u_d; logic [34:0] s_d;
  logic dv, dr, rv, rr, lv, lr, bv, br; logic [68:0] dd, ld; logic [34:0] rd, bd;
  logic crst_n, trst_n, tbk, pws, rdy; int nacc;
  fc_iso #(.AW(3)) u_iso (.clk(clk_core), .rst_n(rn_core), .pwr_on(rdy),
    .u_req_valid(u_v), .u_req_ready(u_r), .u_req_data(u_d), .u_resp_valid(s_v), .u_resp_ready(s_r), .u_resp_data(s_d),
    .d_req_valid(dv), .d_req_ready(dr), .d_req_data(dd), .d_resp_valid(rv), .d_resp_ready(rr), .d_resp_data(rd));
  fc_rst_sync u_crst (.clk(clk_core), .arst_n(rn_core && rn_slow && pwr_on), .rst_n(crst_n));
  fc_rst_sync u_trst (.clk(clk_slow), .arst_n(rn_core && rn_slow && pwr_on), .rst_n(trst_n));
  fc_sync_2ff u_tbk (.clk(clk_core), .rst_n(crst_n), .d(trst_n), .q(tbk));
  fc_sync_2ff u_pws (.clk(clk_core), .rst_n(rn_core), .d(pwr_on), .q(pws));
  assign rdy = pws && tbk;
  fc_cdc_fifo #(.W(69), .AW(2)) u_cdcq (.wclk(clk_core), .wrst_n(crst_n), .in_valid(dv), .in_ready(dr), .in_data(dd),
    .rclk(clk_slow), .rrst_n(trst_n), .out_valid(lv), .out_ready(lr), .out_data(ld));
  fc_cdc_fifo #(.W(35), .AW(2)) u_cdcs (.wclk(clk_slow), .wrst_n(trst_n), .in_valid(bv), .in_ready(br), .in_data(bd),
    .rclk(clk_core), .rrst_n(crst_n), .out_valid(rv), .out_ready(rr), .out_data(rd));
  w1_leaf u_leaf (.clk(clk_slow), .rst_n(trst_n), .req_valid(lv), .req_ready(lr), .req_data(ld), .resp_valid(bv), .resp_ready(br),
    .resp_data(bd), .hang(1'b0), .nacc(nacc));

  int checks = 0, errors = 0;
  task automatic check(string what, logic ok);
    checks++; if (!ok) begin errors++; $display("FAIL: %s", what); end
  endtask
  // in-reset invariant: the write side never accepts while in reset
  int rst_accepts = 0;
  always @(posedge clk_core) if (!crst_n && dv && dr) rst_accepts++;
  always @(posedge clk_slow) if (!trst_n && bv && br) rst_accepts++;

  // ---- scoreboard ----
  logic [31:0] model [0:7];
  typedef struct packed { logic we; logic [2:0] a; logic [31:0] d; logic strict; } exp_t;
  exp_t e_in, e_out;
  logic [36:0] q[$]; int nresp = 0, nok = 0, nerr = 0;
  bit strict_now = 1, issue_en = 0, stall_en = 1;
  integer sseed = 11;
  // driver: random reads/writes; strict = response must be OKAY with exact data
  always @(posedge clk_core) begin
    if (!rn_core) begin u_v <= 0; q.delete(); end
    else begin
      if (u_v && u_r) begin
        e_in.we = u_d[68]; e_in.a = u_d[38:36]; e_in.d = u_d[35:4]; e_in.strict = strict_now;
        if (e_in.we && strict_now) model[e_in.a] = e_in.d;
        e_in.d = e_in.we ? 32'd0 : model[e_in.a];
        q.push_back(e_in);
        u_v <= 0;
      end
      if ((!u_v || u_r) && issue_en && ($urandom(sseed) % 4 != 0)) begin
        u_v <= 1; u_d <= {1'($urandom(sseed) % 2), 27'd0, 3'($urandom(sseed)), 2'b00, $urandom(sseed), 4'hf};
      end
    end
  end
  logic s_rr = 1; always @(negedge clk_core) s_rr <= !stall_en || ($urandom % 3 != 0);
  assign s_r = s_rr;
  always @(posedge clk_core) if (rn_core && s_v && s_r) begin
    if (q.size() == 0) begin errors++; checks++; $display("FAIL: response with nothing outstanding"); end
    else begin
      e_out = q.pop_front(); nresp++;
      if (s_d[33:32] == 2'b00) nok++; else nerr++;
      if (s_d[34] !== e_out.we) begin errors++; $display("FAIL: response kind mismatch (misattributed)"); end
      if (e_out.strict && (s_d[33:32] != 2'b00 || (!e_out.we && s_d[31:0] !== e_out.d))) begin
        errors++; $display("FAIL: strict resp we=%0d a=%0d got %h/%h exp %h", e_out.we, e_out.a, s_d[33:32], s_d[31:0], e_out.d);
      end
    end
  end
  task automatic run(int cyc); issue_en = 1; repeat (cyc) @(posedge clk_core); issue_en = 0; endtask
  task automatic drain(string what);
    int w = 0;
    while ((q.size() != 0 || u_v) && w < 4000) begin @(posedge clk_core); w++; end
    check({what, ": every request answered (no hang)"}, q.size() == 0 && !u_v);
  endtask
  task automatic model_reset(); for (int i = 0; i < 8; i++) model[i] = 0; endtask
  task automatic wait_ready(); int w = 0; while (!rdy && w < 200) begin @(posedge clk_core); w++; end check("crossing ready", rdy); repeat (2) @(posedge clk_core); endtask
  task automatic no_replay(string what);
    int n0 = nacc; repeat (60) @(posedge clk_core);
    check({what, ": no stale request replayed into the leaf"}, nacc == n0);
    for (int i = 0; i < 8; i++) check({what, ": leaf state reset"}, u_leaf.regs[i] == 0);
  endtask

  // ---- timeout downstream-reset flush (fc_p9_part_timeout, TO = 12) ----
  logic t_uv, t_ur, t_sv, t_sr, t_dv, t_dr, t_rv, t_rr, t_dom = 1, t_hang = 0, t_lr0, t_irq; logic [68:0] t_ud, t_dd; logic [34:0] t_sd, t_rd; int t_nacc;
  fc_p9_part_timeout #(.TO(12), .AW(2)) u_to (.clk(clk_core), .rst_n(rn_core), .dom_rst_n(t_dom),
    .u_req_valid(t_uv), .u_req_ready(t_ur), .u_req_data(t_ud), .u_resp_valid(t_sv), .u_resp_ready(t_sr), .u_resp_data(t_sd),
    .d_req_valid(t_dv), .d_req_ready(t_dr), .d_req_data(t_dd), .d_resp_valid(t_rv), .d_resp_ready(t_rr), .d_resp_data(t_rd), .to_irq(t_irq));
  w1_leaf u_tleaf (.clk(clk_core), .rst_n(rn_core && t_dom), .req_valid(t_dv), .req_ready(t_dr), .req_data(t_dd), .resp_valid(t_rv),
    .resp_ready(t_rr), .resp_data(t_rd), .hang(t_hang), .nacc(t_nacc));
  assign t_sr = 1'b1;
  task automatic t_req(logic we, logic [2:0] a, logic [31:0] d, output logic [1:0] code, output logic [31:0] data);
    int w = 0;
    @(posedge clk_core) #1 t_uv = 1; t_ud = {we, 27'd0, a, 2'b00, d, 4'hf};
    while (!t_ur) begin @(posedge clk_core) #1; end
    @(posedge clk_core) #1 t_uv = 0;
    while (!t_sv && w < 500) begin @(posedge clk_core) #1; w++; end
    code = t_sd[33:32]; data = t_sd[31:0];
  endtask

  logic [1:0] c; logic [31:0] dt;
  initial begin
    t_uv = 0; t_ud = '0; u_v = 0; u_d = '0; model_reset();
    repeat (5) @(posedge clk_slow); rn_core = 1; rn_slow = 1; wait_ready();
    // 1. steady traffic: random backpressure, several in flight, 10 ns vs 17 ns
    strict_now = 1; run(3000); drain("steady");
    check("steady: thousands of strict responses", nresp > 400 && nerr == 0);
    // 2. core-only reset with traffic in flight (the whole core side resets, as in the generated fabric)
    strict_now = 0; issue_en = 1; repeat (37) @(posedge clk_core); issue_en = 0;
    rn_core = 0; repeat (3) @(posedge clk_core); rn_core = 1; model_reset();
    check("core reset: scoreboard restarted", q.size() == 0);
    no_replay("core-only reset"); wait_ready();
    strict_now = 1; run(1500); drain("after core-only reset");
    // 3. leaf-only (slow) reset with traffic in flight: in-flight requests answered locally, no stale responses
    strict_now = 0; issue_en = 1; repeat (41) @(posedge clk_core);
    rn_slow = 0; repeat (40) @(posedge clk_core); issue_en = 0;
    drain("slow-only reset (held)"); rn_slow = 1;
    drain("slow-only reset (in flight)"); model_reset(); no_replay("slow-only reset");
    wait_ready(); strict_now = 1; run(1500); drain("after slow-only reset");
    // 4. power off with traffic in flight, then requests on the exact cycle pwr_on rises and 1..3 cycles after
    strict_now = 0; issue_en = 1; repeat (29) @(posedge clk_core);
    pwr_on = 0; repeat (60) @(posedge clk_core); issue_en = 0; drain("power-off with traffic"); model_reset();
    for (int k = 0; k < 4; k++) begin
      pwr_on = 0; repeat (20) @(posedge clk_core);
      issue_en = 1; @(posedge clk_core); repeat (k) @(posedge clk_core); pwr_on = 1;
      repeat (12) @(posedge clk_core); issue_en = 0; drain("request at pwr_on rise + k");
      model_reset();
    end
    pwr_on = 0; repeat (20) @(posedge clk_core); pwr_on = 1; model_reset();
    wait_ready(); strict_now = 1; run(1500); drain("after power cycles");
    check("no request accepted by a FIFO side in reset", rst_accepts == 0);
    check("one response per request overall", q.size() == 0);
    $display("W1 crossing responses=%0d okay=%0d slverr=%0d", nresp, nok, nerr);
    // 5. timeout + downstream reset: 3 timeouts owe 3 late responses; the domain then resets and never sends them
    t_req(1, 3, 32'hA5A5_0001, c, dt); check("to: write ok", c == 2'b00);
    t_hang = 1;
    for (int k = 0; k < 3; k++) begin t_req(0, 3, 0, c, dt); check("to: hung read -> SLVERR", c == 2'b10); end
    check("to: late responses owed", u_to.drop != 0 || u_to.ab_v);
    @(posedge clk_core) #1 t_dom = 0; repeat (3) @(posedge clk_core); #1 t_dom = 1; t_hang = 0;
    repeat (2) @(posedge clk_core);
    check("to: downstream reset clears drop / parked offer", u_to.drop == 0 && !u_to.ab_v);
    t_req(1, 2, 32'hBEEF_0002, c, dt); check("to: post-reset write OKAY", c == 2'b00);
    t_req(0, 2, 0, c, dt); check("to: post-reset read not swallowed, exact data", c == 2'b00 && dt == 32'hBEEF_0002);
    t_req(0, 3, 0, c, dt); check("to: reset domain lost old value (reads 0)", c == 2'b00 && dt == 32'h0);
    // flush with a request in flight inside the domain
    t_hang = 1; fork t_req(0, 2, 0, c, dt); join_none
    repeat (4) @(posedge clk_core); #1 t_dom = 0; repeat (2) @(posedge clk_core); #1 t_dom = 1; t_hang = 0;
    repeat (20) @(posedge clk_core);
    check("to: in-flight request answered SLVERR on downstream reset, no irq storm", c == 2'b10);
    t_req(0, 2, 0, c, dt); check("to: next read after flush exact (0 after reset)", c == 2'b00 && dt == 32'h0);
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d errors in %0d checks", errors, checks);
    $finish;
  end
  initial begin #3000000; $display("FAIL: timeout"); $finish; end
endmodule
