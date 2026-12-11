// Phase 6 HW + SW memory-port stress testbench (hand-written, generic).
// SW: AXI4-Lite master -> fc_bus_axi4lite_s -> fc_mem_coalesce (staging buffer + read cache); HW: the hw_req/hw_resp
// port (entry-wide, byte strobes, posted writes). Single-port SRAM model with 1-cycle read latency.
// Scoreboard: a bit-exact golden memory updated at the instant the DUT serves each request (SW write/read in EX,
// HW write/read issue), so every SW and HW read must return exactly the bytes of all writes served before it; each
// side's service order must equal its own issue order; the final SRAM (after a flush) must equal the golden memory.
// Priority (HWP 0 hw_priority, 1 sw_priority, 2 round_robin) is checked on every cycle where both sides can proceed.
// Backpressure: random rready/bready = 0 (SW) and hw_resp_ready = 0 (HW) windows; both input readies must fall.
`timescale 1ps/1ps
`ifndef W
`define W 100
`endif
`ifndef S
`define S 16
`endif
`ifndef E
`define E 16
`endif
`ifndef POL
`define POL 0
`endif
`ifndef HWP
`define HWP 0
`endif
`ifndef SEED
`define SEED 7
`endif
`ifndef NTX
`define NTX 400
`endif
module tb_mem_hwsw;
  localparam int W = `W, S = `S, E = `E, POLICY = `POL, HWP = `HWP;
  localparam int NSUB = (W + 31) / 32, IW = (E > 1) ? $clog2(E) : 1, CTRL = E * S, NBY = (W + 7) / 8;
  logic clk = 0, rst_n = 0; always #250 clk = ~clk;
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0; logic [3:0] wstrb = 0;
  logic awvalid = 0, wvalid = 0, arvalid = 0, bready = 1, rready = 1;
  wire awready, wready, arready, bvalid, rvalid; wire [1:0] bresp, rresp; wire [31:0] rdata;
  wire req_valid, req_ready, resp_valid, resp_ready; wire [68:0] req_data; wire [34:0] resp_data;
  logic hw_req_valid = 0, hw_req_write = 0, hw_resp_ready = 1; logic [IW-1:0] hw_req_addr = 0; logic [W-1:0] hw_req_wdata = 0;
  logic [NBY-1:0] hw_req_wstrb = 0; wire hw_req_ready, hw_resp_valid; wire [W-1:0] hw_resp_rdata;
  fc_bus_axi4lite_s #(.OT(4), .RWP(0)) u_fe (.clk(clk), .rst_n(rst_n),
    .s_awaddr(awaddr), .s_awvalid(awvalid), .s_awready(awready), .s_wdata(wdata), .s_wstrb(wstrb), .s_wvalid(wvalid), .s_wready(wready),
    .s_bresp(bresp), .s_bvalid(bvalid), .s_bready(bready), .s_araddr(araddr), .s_arvalid(arvalid), .s_arready(arready),
    .s_rdata(rdata), .s_rresp(rresp), .s_rvalid(rvalid), .s_rready(rready),
    .req_valid(req_valid), .req_ready(req_ready), .req_data(req_data), .resp_valid(resp_valid), .resp_ready(resp_ready), .resp_data(resp_data));
  wire mem_wr_en, mem_rd_en; wire [IW-1:0] mem_addr; wire [W-1:0] mem_wdata, mem_wmask; logic [W-1:0] mem_rdata; logic mem_rvalid = 0;
  fc_mem_coalesce #(.WIDTH(W), .ENTRIES(E), .STRIDE(S), .POLICY(POLICY), .CTRL_OFF(CTRL), .HW_PORT(1'b1), .HW_PRIO(HWP)) dut (.clk(clk), .rst_n(rst_n),
    .req_valid(req_valid), .req_ready(req_ready), .req_data(req_data), .resp_valid(resp_valid), .resp_ready(resp_ready), .resp_data(resp_data),
    .mem_wr_en(mem_wr_en), .mem_rd_en(mem_rd_en), .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wmask(mem_wmask),
    .mem_rdata(mem_rdata), .mem_rvalid(mem_rvalid),
    .hw_req_valid(hw_req_valid), .hw_req_ready(hw_req_ready), .hw_req_write(hw_req_write), .hw_req_addr(hw_req_addr),
    .hw_req_wdata(hw_req_wdata), .hw_req_wstrb(hw_req_wstrb), .hw_resp_valid(hw_resp_valid), .hw_resp_ready(hw_resp_ready), .hw_resp_rdata(hw_resp_rdata));
  logic [W-1:0] sram [0:E-1];
  integer collide = 0, nwr = 0, nrd = 0, cyc = 0;
  always @(posedge clk) begin
    mem_rvalid <= 1'b0; cyc = cyc + 1;
    if (mem_wr_en && mem_rd_en) collide = collide + 1;
    if (mem_wr_en) begin nwr = nwr + 1; for (int b = 0; b < W; b++) if (mem_wmask[b]) sram[mem_addr][b] <= mem_wdata[b]; end
    else if (mem_rd_en) begin nrd = nrd + 1; mem_rdata <= sram[mem_addr]; mem_rvalid <= 1'b1; end
  end
  // ---- scoreboard ----
  logic [W-1:0] gold [0:E-1];
  logic [34:0] rexp [$]; logic [1:0] bexp [$]; logic [W-1:0] hexp [$];
  logic [32:0] sw_issue [$]; logic [IW:0] hw_issue [$];
  integer errors = 0, checks = 0, last_prog = 0, both_can = 0, prio_viol = 0, hw_served = 0, sw_served = 0, rr_hw_wins = 0;
  integer hw_stall = 0, sw_stall = 0, hw_bp = 0, sw_bp = 0, nr = 0, nb = 0, nh = 0, hw_cache_inval = 0, hw_flush = 0;
  always @(posedge clk) if (rst_n) begin
    // program order capture
    if (awvalid && awready) begin sw_issue.push_back({1'b1, awaddr}); last_prog = cyc; end
    if (arvalid && arready) begin sw_issue.push_back({1'b0, araddr}); last_prog = cyc; end
    if (hw_req_valid && hw_req_ready) begin hw_issue.push_back({hw_req_write, hw_req_addr}); last_prog = cyc; end
    if (hw_req_valid && !hw_req_ready) hw_stall = hw_stall + 1;
    if ((awvalid && !awready) || (arvalid && !arready)) sw_stall = sw_stall + 1;
    if (hw_resp_valid && !hw_resp_ready) hw_bp = hw_bp + 1;
    if ((rvalid && !rready) || (bvalid && !bready)) sw_bp = sw_bp + 1;
    // priority accounting
    if (!dut.busy && dut.hw_can && dut.sw_can) begin
      both_can = both_can + 1;
      if (HWP == 0 && !dut.pick_hw) prio_viol = prio_viol + 1;
      if (HWP == 1 && dut.pick_hw) prio_viol = prio_viol + 1;
      if (HWP == 2 && dut.pick_hw != dut.last_sw) prio_viol = prio_viol + 1;
      if (dut.pick_hw) rr_hw_wins = rr_hw_wins + 1;
    end
    if (dut.pick_hw && dut.hw_conf) hw_flush = hw_flush + 1;
    if (dut.hw_wr && dut.rc_valid && dut.rc_idx == dut.h_ent) hw_cache_inval = hw_cache_inval + 1;
    // service events (golden updated in DUT service order)
    if (dut.go) begin
      logic [32:0] o; int sb;
      sw_served = sw_served + 1;
      o = sw_issue.pop_front();
      if (o[32] !== dut.x_we) begin errors++; $display("FAIL SW service order (dir) @%0d", cyc); end
      sb = 0; for (int s = 0; s < NSUB; s++) if (dut.x_oh[s]) sb = s;
      if (dut.x_we) begin
        if (dut.x_ok) for (int b = 0; b < W; b++) if (dut.x_bm[b]) gold[dut.x_ent][b] = dut.x_wsh[b];
        bexp.push_back((dut.x_ok || dut.x_ctrl || dut.x_arr) ? 2'b00 : 2'b10);
      end else begin
        logic [31:0] g; g = '0;
        for (int k = 0; k < 32; k++) if (32 * sb + k < W) g[k] = gold[dut.x_ent][32 * sb + k];
        if (dut.x_ctrl) rexp.push_back({1'b1, 34'd0});            // control-word read: not scored
        else if (dut.x_ok) rexp.push_back({3'b000, g});
        else rexp.push_back({1'b0, dut.x_arr ? 2'b00 : 2'b10, 32'd0});
      end
    end
    if (dut.hw_wr || dut.hw_rd) begin
      logic [IW:0] o; hw_served = hw_served + 1;
      o = hw_issue.pop_front();
      if (o !== {dut.h_we, dut.h_ent}) begin errors++; $display("FAIL HW service order @%0d", cyc); end
      if (dut.hw_wr) begin for (int b = 0; b < W; b++) if (dut.h_st[b / 8]) gold[dut.h_ent][b] = dut.h_wd[b]; end
      else hexp.push_back(gold[dut.h_ent]);
    end
    // responses
    if (rvalid && rready) begin
      logic [34:0] x; checks++; nr++; last_prog = cyc; x = rexp.pop_front();
      if (!x[34] && {rresp, rdata} !== x[33:0]) begin errors++; $display("FAIL SW R #%0d @%0d: got %h/%h exp %h/%h", nr, cyc, rresp, rdata, x[33:32], x[31:0]); end
    end
    if (bvalid && bready) begin
      logic [1:0] x; checks++; nb++; last_prog = cyc; x = bexp.pop_front();
      if (bresp !== x) begin errors++; $display("FAIL SW B #%0d", nb); end
    end
    if (hw_resp_valid && hw_resp_ready) begin
      logic [W-1:0] x; checks++; nh++; last_prog = cyc; x = hexp.pop_front();
      if (hw_resp_rdata !== x) begin errors++; $display("FAIL HW R #%0d @%0d: got %h exp %h", nh, cyc, hw_resp_rdata, x); end
    end
    if (cyc - last_prog > 4000) begin errors++; $display("FAIL: no progress for 4000 cycles (deadlock)"); $finish; end
  end
  task automatic check(input string what, input logic [255:0] got, input logic [255:0] exp);
    checks++; if (got !== exp) begin errors++; $display("FAIL %s: got %h exp %h", what, got, exp); end
  endtask
  task automatic wr(input logic [31:0] a, input logic [31:0] d, input logic [3:0] st);
    awaddr = a; wdata = d; wstrb = st; awvalid = 1; wvalid = 1;
    @(posedge clk); while (!awready) @(posedge clk);
    #1 awvalid = 0; wvalid = 0;
  endtask
  task automatic rd(input logic [31:0] a);
    araddr = a; arvalid = 1;
    @(posedge clk); while (!arready) @(posedge clk);
    #1 arvalid = 0;
  endtask
  task automatic hw(input logic we, input int e, input logic [W-1:0] d, input logic [NBY-1:0] st);
    hw_req_write = we; hw_req_addr = IW'(e); hw_req_wdata = d; hw_req_wstrb = st; hw_req_valid = 1;
    @(posedge clk); while (!hw_req_ready) @(posedge clk);
    #1 hw_req_valid = 0;
  endtask
  logic [31:0] lastr; logic [W-1:0] lasth;
  always @(posedge clk) begin if (rvalid && rready) lastr <= rdata; if (hw_resp_valid && hw_resp_ready) lasth <= hw_resp_rdata; end
  task automatic drain(input int n); repeat (n) @(posedge clk); #1; endtask
  task automatic wait_idle;
    int g; g = 0;
    while ((rexp.size() || bexp.size() || hexp.size() || sw_issue.size() || hw_issue.size()) && g < 3000) begin @(posedge clk); g++; end
    drain(4);
  endtask
  function automatic logic [31:0] A(input int e, input int s); return 32'(e * S + 4 * s); endfunction
  function automatic logic [W-1:0] pat(input int k); logic [W-1:0] r; for (int b = 0; b < W; b++) r[b] = ((b * 7 + k * 13) % 5) < 2; return r; endfunction
  integer seed, nhw_rand, nsw_rand, c6;
  logic [W-1:0] tmp, hv; logic [31:0] old;
  initial begin
    seed = `SEED;
    for (int i = 0; i < E; i++) begin for (int k = 0; k < W; k++) tmp[k] = $random(seed); sram[i] = tmp; gold[i] = tmp; end
    repeat (3) @(posedge clk); #1 rst_n = 1; drain(2);
    // C1: SW caches entry 0, HW writes entry 0, SW must read the HW data (cache invalidated)
    rd(A(0, 0)); wait_idle;
    hv = pat(1); hw(1, 0, hv, '1); wait_idle;
    rd(A(0, 0)); wait_idle;
    check("C1 HW write invalidates SW read cache", lastr, hv[31:0]);
    // C2: SW partial (staged, dirty) write to entry 1 word 0, then HW reads entry 1: HW sees the SW bytes
    old = gold[1][31:0];
    wr(A(1, 0), 32'h0000_ABCD, 4'h3); drain(8);
    hw(0, 1, '0, '0); wait_idle;
    check("C2 HW read of SW-dirty entry sees SW bytes", lasth[31:0], {old[31:16], 16'hABCD});
    // C3: SW partial write to entry 2 word 1 (staged), HW writes byte 0 of entry 2: both survive
    old = gold[2][63:32];
    wr(A(2, 1), 32'h1234_0000, 4'hC); drain(8);
    hv = pat(2); hw(1, 2, hv, NBY'(1)); wait_idle;
    rd(A(2, 1)); wait_idle; check("C3 SW bytes not clobbered by HW write", lastr, {16'h1234, old[15:0]});
    rd(A(2, 0)); wait_idle; check("C3 HW byte 0 landed", lastr[7:0], hv[7:0]);
    // C4: SW read and HW write of the same entry with every relative arrival offset (meet in EX for some k)
    for (int k = 0; k < 8; k++) begin
      fork rd(A(3, 0)); begin repeat (k) @(posedge clk); #1 hw(1, 3, pat(10 + k), '1); end join
      wait_idle;
    end
    // C5: HW read vs SW write to the same entry, all offsets
    for (int k = 0; k < 8; k++) begin
      fork wr(A(4, k % NSUB), 32'hC500_0000 + k, 4'hF); begin repeat (k) @(posedge clk); #1 hw(0, 4, '0, '0); end join
      wait_idle;
    end
    // C6: both sides backpressured at once: rready = bready = hw_resp_ready = 0 while both issue; nothing escapes
    rready = 0; bready = 0; hw_resp_ready = 0; c6 = nr + nb + nh;
    fork
      begin for (int k = 0; k < 6; k++) begin wr(A(5, k % NSUB), 32'h6600_0000 + k, 4'hF); rd(A(5, k % NSUB)); end end
      begin for (int k = 0; k < 8; k++) hw(k % 2, 5, pat(20 + k), '1); end
      begin drain(80); check("C6 no SW/HW response while rready/bready/hw_resp_ready = 0", nr + nb + nh - c6, 0); check("C6 HW input stalled", hw_stall > 0, 1); bready = 1; rready = 1; drain(10); hw_resp_ready = 1; end
    join
    wait_idle;
    check("C6 queues drained", rexp.size() + bexp.size() + hexp.size(), 0);
    // ---- random HW + SW stress ----
    nhw_rand = 0; nsw_rand = 0;
    fork
      begin : sw_writer
        for (int k = 0; k < `NTX / 4; k++) begin
          int e, s, x; logic [31:0] a; logic [3:0] st;
          x = $urandom(seed) % 100; e = ($urandom(seed) % 100 < 75) ? ($urandom(seed) % 3) : ($urandom(seed) % E);
          s = $urandom(seed) % NSUB; st = 4'($urandom(seed)); if (st == 0) st = 4'hF;
          a = (x < 4) ? CTRL : A(e, s);
          repeat ($urandom(seed) % 3) @(posedge clk);
          #1 wr(a, (a == CTRL) ? 32'd1 : $urandom(seed), (a == CTRL) ? 4'hF : st); nsw_rand++;
        end
      end
      begin : sw_reader
        for (int k = 0; k < `NTX / 4; k++) begin
          int e, s; e = ($urandom(seed) % 100 < 75) ? ($urandom(seed) % 3) : ($urandom(seed) % E); s = $urandom(seed) % NSUB;
          repeat ($urandom(seed) % 3) @(posedge clk);
          #1 rd(A(e, s)); nsw_rand++;
        end
      end
      begin : hw_side
        for (int k = 0; k < `NTX / 2; k++) begin
          int e; logic [W-1:0] d; logic [NBY-1:0] st;
          e = ($urandom(seed) % 100 < 75) ? ($urandom(seed) % 3) : ($urandom(seed) % E);
          for (int b = 0; b < W; b++) d[b] = $urandom(seed); for (int b = 0; b < NBY; b++) st[b] = $urandom(seed);
          repeat ($urandom(seed) % 2) @(posedge clk);
          #1 hw($urandom(seed) % 2, e, d, st); nhw_rand++;
        end
      end
      begin : backpressure
        for (int k = 0; k < 50; k++) begin
          int x; repeat (5 + $urandom(seed) % 20) @(posedge clk);
          x = $urandom(seed) % 4;
          #1 if (x == 0) rready = 0; else if (x == 1) bready = 0; else if (x == 2) hw_resp_ready = 0; else begin rready = 0; bready = 0; hw_resp_ready = 0; end
          repeat (1 + $urandom(seed) % 15) @(posedge clk);
          #1 rready = 1; bready = 1; hw_resp_ready = 1;
        end
      end
    join
    rready = 1; bready = 1; hw_resp_ready = 1;
    wait_idle;
    wr(CTRL, 32'd1, 4'hF); wait_idle; drain(10);
    for (int i = 0; i < E; i++) check($sformatf("final SRAM entry %0d == golden", i), {255'd0, sram[i] == gold[i]}, 256'd1);
    check("random SW requests issued", nsw_rand, `NTX / 2); check("random HW requests issued", nhw_rand, `NTX / 2);
    check("no SRAM port collisions", collide, 0);
    check("priority rule held on every contended cycle", prio_viol, 0);
    check("contended cycles exercised", both_can > 20, 1);
    check("HW input backpressured (hw_req_ready = 0 seen)", hw_stall > 0, 1);
    check("SW input backpressured (awready/arready = 0 seen)", sw_stall > 0, 1);
    if (POLICY <= 1) check("HW-triggered flushes of SW-dirty entry exercised", hw_flush > 0, 1);   // always_rmw / write_through never stage
    if (POLICY != 3) check("HW-write cache invalidations exercised", hw_cache_inval > 0, 1);   // write_through never caches
    $display("STATS W=%0d S=%0d POL=%0d HWP=%0d: sw_served=%0d hw_served=%0d contended_cycles=%0d hw_won=%0d hw_flushes=%0d cache_invals=%0d hw_req_stall_cycles=%0d sw_req_stall_cycles=%0d hw_resp_bp=%0d sw_resp_bp=%0d sram_wr=%0d sram_rd=%0d collisions=%0d cycles=%0d",
             W, S, POLICY, HWP, sw_served, hw_served, both_can, rr_hw_wins, hw_flush, hw_cache_inval, hw_stall, sw_stall, hw_bp, sw_bp, nwr, nrd, collide, cyc);
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d/%0d", errors, checks);
    $finish;
  end
endmodule
