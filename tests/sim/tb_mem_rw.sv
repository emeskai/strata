// Phase 6 read/write-conflict stress testbench (hand-written, generic).
// AXI4-Lite master -> fc_bus_axi4lite_s (RWP same-cycle arbitration) -> fc_mem_coalesce -> single-port SRAM model.
// Directed: same-cycle AW+W+AR (same entry / different entries), RAW on a partially written dirty entry, WAR /
// read-cache invalidation, rready/bready backpressure during conflicts. Random: NTX interleaved R/W transactions
// (writer and reader run concurrently, so AW/W and AR collide often) checked against a bit-exact golden model.
// Also counts SRAM port collisions (mem_wr_en && mem_rd_en) and fails on any, and on any stall > 4000 cycles.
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
`ifndef RWP
`define RWP 0
`endif
`ifndef SEED
`define SEED 1
`endif
`ifndef NTX
`define NTX 400
`endif
module tb_mem_rw;
  localparam int W = `W, S = `S, E = `E, POLICY = `POL, RWP = `RWP;
  localparam int NSUB = (W + 31) / 32, IW = (E > 1) ? $clog2(E) : 1, CTRL = E * S;
  logic clk = 0, rst_n = 0; always #250 clk = ~clk;
  // AXI4-Lite master signals
  logic [31:0] awaddr = 0, wdata = 0, araddr = 0; logic [3:0] wstrb = 0;
  logic awvalid = 0, wvalid = 0, arvalid = 0, bready = 1, rready = 1;
  wire awready, wready, arready, bvalid, rvalid; wire [1:0] bresp, rresp; wire [31:0] rdata;
  wire req_valid, req_ready, resp_valid, resp_ready; wire [68:0] req_data; wire [34:0] resp_data;
  fc_bus_axi4lite_s #(.OT(4), .RWP(RWP)) u_fe (.clk(clk), .rst_n(rst_n),
    .s_awaddr(awaddr), .s_awvalid(awvalid), .s_awready(awready), .s_wdata(wdata), .s_wstrb(wstrb), .s_wvalid(wvalid), .s_wready(wready),
    .s_bresp(bresp), .s_bvalid(bvalid), .s_bready(bready), .s_araddr(araddr), .s_arvalid(arvalid), .s_arready(arready),
    .s_rdata(rdata), .s_rresp(rresp), .s_rvalid(rvalid), .s_rready(rready),
    .req_valid(req_valid), .req_ready(req_ready), .req_data(req_data), .resp_valid(resp_valid), .resp_ready(resp_ready), .resp_data(resp_data));
  wire mem_wr_en, mem_rd_en; wire [IW-1:0] mem_addr; wire [W-1:0] mem_wdata, mem_wmask; logic [W-1:0] mem_rdata; logic mem_rvalid = 0;
  fc_mem_coalesce #(.WIDTH(W), .ENTRIES(E), .STRIDE(S), .POLICY(POLICY), .CTRL_OFF(CTRL)) dut (.clk(clk), .rst_n(rst_n),
    .req_valid(req_valid), .req_ready(req_ready), .req_data(req_data), .resp_valid(resp_valid), .resp_ready(resp_ready), .resp_data(resp_data),
    .mem_wr_en(mem_wr_en), .mem_rd_en(mem_rd_en), .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wmask(mem_wmask),
    .mem_rdata(mem_rdata), .mem_rvalid(mem_rvalid),
    .hw_req_valid(1'b0), .hw_req_ready(), .hw_req_write(1'b0), .hw_req_addr('0), .hw_req_wdata('0), .hw_req_wstrb('0), .hw_resp_valid(), .hw_resp_ready(1'b1), .hw_resp_rdata());
  // single-port SRAM, 1-cycle read latency
  logic [W-1:0] sram [0:E-1];
  integer collide = 0, nwr = 0, nrd = 0, cyc = 0;
  always @(posedge clk) begin
    mem_rvalid <= 1'b0; cyc = cyc + 1;
    if (mem_wr_en && mem_rd_en) collide = collide + 1;
    if (mem_wr_en) begin nwr = nwr + 1; for (int b = 0; b < W; b++) if (mem_wmask[b]) sram[mem_addr][b] <= mem_wdata[b]; end
    else if (mem_rd_en) begin nrd = nrd + 1; mem_rdata <= sram[mem_addr]; mem_rvalid <= 1'b1; end
  end
  // golden model: requests execute in acceptance order
  logic [W-1:0] gold [0:E-1];
  logic [33:0] rexp [$]; logic [1:0] bexp [$];
  integer errors = 0, checks = 0, conflicts = 0, nr = 0, nb = 0, last_prog = 0, xw = 0, xr = 0, both_hs = 0;
  function automatic logic [31:0] gword(input logic [31:0] a);
    logic [31:0] r; int e, s, bit_i;
    r = '0; e = a / S; s = (a % S) / 4;
    for (int k = 0; k < 32; k++) begin bit_i = 32 * s + k; if (bit_i < W) r[k] = gold[e][bit_i]; end
    return r;
  endfunction
  function automatic bit sub_ok(input logic [31:0] a);
    return a < CTRL && a[1:0] == 2'b00 && ((a % S) / 4) < NSUB;
  endfunction
  always @(posedge clk) if (rst_n) begin
    if (awvalid && awready && arvalid && arready) both_hs = both_hs + 1;
    if (awvalid && wvalid && arvalid) conflicts = conflicts + 1;
    if (awvalid && awready) begin
      xw = xw + 1; last_prog = cyc;
      if (sub_ok(awaddr)) begin
        int e, s, bit_i; e = awaddr / S; s = (awaddr % S) / 4;
        for (int b = 0; b < 4; b++) if (wstrb[b]) for (int k = 0; k < 8; k++) begin
          bit_i = 32 * s + 8 * b + k; if (bit_i < W) gold[e][bit_i] = wdata[8 * b + k];
        end
      end
      bexp.push_back((awaddr < CTRL || awaddr == CTRL) ? 2'b00 : 2'b10);
    end
    if (arvalid && arready) begin
      xr = xr + 1; last_prog = cyc;
      if (sub_ok(araddr)) rexp.push_back({2'b00, gword(araddr)});
      else rexp.push_back({(araddr < CTRL) ? 2'b00 : 2'b10, 32'd0});
    end
    if (rvalid && rready) begin
      logic [33:0] x; checks = checks + 1; nr = nr + 1; last_prog = cyc;
      if (rexp.size() == 0) begin errors++; $display("FAIL unexpected R"); end
      else begin x = rexp.pop_front(); if ({rresp, rdata} !== x) begin errors++; $display("FAIL R #%0d @%0d: got %h/%h exp %h/%h", nr, cyc, rresp, rdata, x[33:32], x[31:0]); end end
    end
    if (bvalid && bready) begin
      logic [1:0] x; checks = checks + 1; nb = nb + 1; last_prog = cyc;
      if (bexp.size() == 0) begin errors++; $display("FAIL unexpected B"); end
      else begin x = bexp.pop_front(); if (bresp !== x) begin errors++; $display("FAIL B #%0d: got %h exp %h", nb, bresp, x); end end
    end
    if (cyc - last_prog > 4000) begin $display("FAIL: no progress for 4000 cycles (deadlock) cyc=%0d aw=%b w=%b ar=%b awr=%b arr=%b rv=%b bv=%b rr=%b br=%b reqv=%b reqr=%b respv=%b fill=%b bv=%b go=%b xw=%0d xr=%0d nr=%0d nb=%0d", cyc, awvalid, wvalid, arvalid, awready, arready, rvalid, bvalid, rready, bready, req_valid, req_ready, resp_valid, dut.filling, dut.b_v, dut.go, xw, xr, nr, nb); errors++; $finish; end
  end
  task automatic check(input string what, input logic [63:0] got, input logic [63:0] exp);
    checks++; if (got !== exp) begin errors++; $display("FAIL %s: got %h exp %h", what, got, exp); end
  endtask
  // ---- AXI master tasks ----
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
  // capture the next read data returned
  logic [31:0] lastr; integer rcount = 0;
  always @(posedge clk) if (rvalid && rready) begin lastr <= rdata; rcount <= rcount + 1; end
  task automatic drain(input int n); repeat (n) @(posedge clk); #1; endtask
  task automatic wait_idle;
    int g; g = 0;
    while ((rexp.size() != 0 || bexp.size() != 0) && g < 3000) begin @(posedge clk); g++; end
    drain(4);
  endtask
  function automatic logic [31:0] A(input int e, input int s); return 32'(e * S + 4 * s); endfunction
  logic [31:0] old, v0, v1; integer r0, seed, nw_rand, nr_rand;
  logic [W-1:0] tmp;
  initial begin
    seed = `SEED;
    for (int i = 0; i < E; i++) begin
      for (int k = 0; k < W; k++) tmp[k] = $random(seed);
      sram[i] = tmp; gold[i] = tmp;
    end
    repeat (3) @(posedge clk); #1 rst_n = 1; drain(2);
    // T1: same-cycle AW+W+AR to the SAME entry/word: write_first -> read sees the new data; read_first -> old data
    old = gword(A(1, 0));
    fork wr(A(1, 0), 32'hA1A1_0001, 4'hF); rd(A(1, 0)); join
    wait_idle;
    check("T1 same-cycle same-word read obeys rw_policy", lastr, RWP == 0 ? 32'hA1A1_0001 : old);
    // T2: same-cycle AW+W+AR to DIFFERENT entries (both complete, read sees its own entry)
    v0 = gword(A(3, 0)); r0 = rcount;
    fork wr(A(2, 1), 32'hB2B2_0002, 4'hF); rd(A(3, 0)); join
    wait_idle;
    check("T2 different-entry read data", lastr, v0); check("T2 one read returned", rcount - r0, 1);
    // T3: RAW on a partially written dirty entry: write the low half of word 0, then immediately read word 0 and word 1
    v1 = gword(A(4, 1)); old = gword(A(4, 0));
    wr(A(4, 0), 32'h0000_C3C3, 4'h3); rd(A(4, 0));
    wait_idle;
    check("T3 RAW word 0 = new low half over old SRAM high half", lastr, {old[31:16], 16'hC3C3});
    rd(A(4, 1)); wait_idle;
    check("T3 RAW word 1 untouched", lastr, v1);
    // T3b: back-to-back without gaps through the pipeline (write w0, read w0, write w1, read w1, read w0)
    fork begin wr(A(6, 0), 32'h6060_6060, 4'hF); wr(A(6, 1), 32'h6161_6161, 4'h5); end
         begin rd(A(6, 0)); rd(A(6, 1)); rd(A(6, 0)); end join
    wait_idle;
    // T4: WAR / stale read cache: read word 0 (fills the cache), write word 1 of the same entry, read word 1 and 0
    rd(A(5, 0)); wait_idle; v0 = lastr;
    wr(A(5, 1), 32'h5151_5151, 4'hF); rd(A(5, 1)); wait_idle;
    check("T4 WAR: read of written word 1 is not stale", lastr, 32'h5151_5151);
    rd(A(5, 0)); wait_idle;
    check("T4 WAR: word 0 unchanged", lastr, v0);
    // T4b: write the cached word itself, then read it (cache write-update)
    wr(A(5, 0), 32'h0F0F_0F0F, 4'hC); rd(A(5, 0)); wait_idle;
    check("T4b cached word write-update", lastr, {16'h0F0F, v0[15:0]});
    // T5: backpressure (rready = 0, bready = 0) during same-cycle conflicts: nothing dropped, no deadlock
    // (3 pairs = 6 requests > OT 4: the third pair is only accepted once responses drain; acceptance is delayed, never dropped)
    rready = 0; bready = 0; r0 = rcount;
    fork
      begin
        fork wr(A(7, 2 % NSUB), 32'h7777_0007, 4'hF); rd(A(7, 2 % NSUB)); join
        fork wr(A(8, 0), 32'h8888_0008, 4'hF); rd(A(9, 0)); join
        fork wr(A(7, 0), 32'h7070_7070, 4'hF); rd(A(7, 0)); join
      end
      begin
        drain(60);
        check("T5 no response escapes while rready/bready = 0", rcount - r0, 0);
        check("T5 front-end stops at OT = 4 accepted", xw + xr - nr - nb, 4);
        bready = 1; drain(20); rready = 1;
      end
    join
    wait_idle;
    check("T5 all three reads returned after release", rcount - r0, 3);
    check("T5 queues drained", rexp.size() + bexp.size(), 0);
    // ---- random interleaved stress ----
    nw_rand = 0; nr_rand = 0;
    fork
      begin : writer
        for (int k = 0; k < `NTX / 2; k++) begin
          int e, s, x; logic [31:0] a; logic [3:0] st;
          x = $urandom(seed) % 100; e = ($urandom(seed) % 100 < 70) ? ($urandom(seed) % 3) : ($urandom(seed) % E);
          s = $urandom(seed) % NSUB; st = 4'($urandom(seed)); if (st == 0) st = 4'hF;
          if (x < 4) a = CTRL; else if (x < 6) a = CTRL + 8; else a = A(e, s);
          repeat ($urandom(seed) % 3) @(posedge clk);
          #1 wr(a, (a == CTRL) ? 32'd1 : $urandom(seed), (a == CTRL) ? 4'hF : st); nw_rand++;
        end
      end
      begin : reader
        for (int k = 0; k < `NTX / 2; k++) begin
          int e, s, x; logic [31:0] a;
          x = $urandom(seed) % 100; e = ($urandom(seed) % 100 < 70) ? ($urandom(seed) % 3) : ($urandom(seed) % E);
          s = $urandom(seed) % NSUB;
          a = (x < 3) ? CTRL + 12 : A(e, s);
          repeat ($urandom(seed) % 3) @(posedge clk);
          #1 rd(a); nr_rand++;
        end
      end
      begin : backpressure
        for (int k = 0; k < 40; k++) begin
          repeat (5 + $urandom(seed) % 25) @(posedge clk);
          #1 if ($urandom(seed) % 2) rready = 0; else bready = 0; if ($urandom(seed) % 3 == 0) begin rready = 0; bready = 0; end
          repeat (1 + $urandom(seed) % 12) @(posedge clk);
          #1 rready = 1; bready = 1;
        end
      end
    join
    rready = 1; bready = 1;
    wait_idle;
    // drain the staging buffer and compare the whole SRAM with the golden model
    wr(CTRL, 32'd1, 4'hF); wait_idle; drain(10);
    for (int i = 0; i < E; i++) check($sformatf("final SRAM entry %0d == golden", i), (sram[i] == gold[i]) ? 64'd1 : 64'd0, 64'd1);
    check("random writes issued", nw_rand, `NTX / 2); check("random reads issued", nr_rand, `NTX / 2);
    check("no SRAM port collisions (mem_wr_en && mem_rd_en)", collide, 0);
    check("never two AXI handshakes in one cycle", both_hs, 0);
    $display("STATS W=%0d S=%0d POL=%0d RWP=%0d: axi_writes=%0d axi_reads=%0d same_cycle_conflict_cycles=%0d sram_wr=%0d sram_rd=%0d collisions=%0d cycles=%0d",
             W, S, POLICY, RWP, xw, xr, conflicts, nwr, nrd, collide, cyc);
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d/%0d", errors, checks);
    $finish;
  end
endmodule
