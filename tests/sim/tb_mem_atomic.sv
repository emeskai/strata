// Phase 7A fc_mem_coalesce testbench (hand-written, generic): HW/SW entry atomicity and starvation bounds.
// MODE 0 (entry atomicity, ATOM = 1): POL 0 = commit_on_last_word_only, POL 1 = shadow (explicit commit only).
//   ATOM = 0 runs the same partial-write scenario on the old allow_partial behaviour and reports TEARS (> 0 expected).
// MODE 1 (anti-starvation): one side issues a request every cycle (100% duty) under HWP (0 hw_priority, 1 sw_priority);
//   reports the longest continuous wait of the other side and how many of its requests were served.
`timescale 1ps/1ps
`ifndef W
`define W 100
`endif
`ifndef S
`define S 16
`endif
`ifndef POL
`define POL 0
`endif
`ifndef ATOM
`define ATOM 1
`endif
`ifndef MODE
`define MODE 0
`endif
`ifndef HWP
`define HWP 0
`endif
`ifndef MSC
`define MSC 8
`endif
`ifndef HWOP
`define HWOP 1
`endif

module tb_mem_atomic;
  localparam int W = `W, S = `S, E = 8, NSUB = (W + 31) / 32, IW = 3, NBY = (W + 7) / 8, CTRL = E * S;
  logic clk = 0, rst_n = 0; always #250 clk = ~clk;
  logic req_valid = 0, resp_ready = 1; logic [68:0] req_data = 0; wire req_ready, resp_valid; wire [34:0] resp_data;
  logic hw_req_valid = 0, hw_req_write = 0, hw_resp_ready = 1; logic [IW-1:0] hw_req_addr = 0; logic [W-1:0] hw_req_wdata = 0;
  logic [NBY-1:0] hw_req_wstrb = 0; wire hw_req_ready, hw_resp_valid; wire [W-1:0] hw_resp_rdata;
  wire mem_wr_en, mem_rd_en; wire [IW-1:0] mem_addr; wire [W-1:0] mem_wdata, mem_wmask; logic [W-1:0] mem_rdata; logic mem_rvalid = 0;
  fc_mem_coalesce #(.WIDTH(W), .ENTRIES(E), .STRIDE(S), .POLICY(`POL), .CTRL_OFF(CTRL), .HW_PORT(1'b1), .HW_PRIO(`HWP), .ATOM(`ATOM), .MSC(`MSC)) dut (
    .clk(clk), .rst_n(rst_n), .req_valid(req_valid), .req_ready(req_ready), .req_data(req_data), .resp_valid(resp_valid), .resp_ready(resp_ready),
    .resp_data(resp_data), .mem_wr_en(mem_wr_en), .mem_rd_en(mem_rd_en), .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wmask(mem_wmask),
    .mem_rdata(mem_rdata), .mem_rvalid(mem_rvalid), .hw_req_valid(hw_req_valid), .hw_req_ready(hw_req_ready), .hw_req_write(hw_req_write),
    .hw_req_addr(hw_req_addr), .hw_req_wdata(hw_req_wdata), .hw_req_wstrb(hw_req_wstrb), .hw_resp_valid(hw_resp_valid),
    .hw_resp_ready(hw_resp_ready), .hw_resp_rdata(hw_resp_rdata));
  logic [W-1:0] sram [0:E-1];
  integer collide = 0, checks = 0, errors = 0, tears = 0;
  always @(posedge clk) begin
    mem_rvalid <= 1'b0;
    if (mem_wr_en && mem_rd_en) collide = collide + 1;
    if (mem_wr_en) begin for (int b = 0; b < W; b++) if (mem_wmask[b]) sram[mem_addr][b] <= mem_wdata[b]; end
    else if (mem_rd_en) begin mem_rdata <= sram[mem_addr]; mem_rvalid <= 1'b1; end
  end
  task automatic sw(input bit we, input logic [31:0] a, input logic [31:0] d, output logic [34:0] r);
    @(negedge clk); req_valid = 1; req_data = {we, a, d, we ? 4'hf : 4'h0};
    while (1) begin @(posedge clk); if (req_ready) break; end
    @(negedge clk); req_valid = 0;
    while (1) begin @(posedge clk); if (resp_valid) break; end
    r = resp_data;
  endtask
  task automatic hwr(input int e, output logic [W-1:0] d);
    @(negedge clk); hw_req_valid = 1; hw_req_write = 0; hw_req_addr = IW'(e);
    while (1) begin @(posedge clk); if (hw_req_ready) break; end
    @(negedge clk); hw_req_valid = 0;
    while (1) begin @(posedge clk); if (hw_resp_valid) break; end
    d = hw_resp_rdata;
  endtask
  task automatic hww(input int e, input logic [W-1:0] v);
    @(negedge clk); hw_req_valid = 1; hw_req_write = 1; hw_req_addr = IW'(e); hw_req_wdata = v; hw_req_wstrb = '1;
    while (1) begin @(posedge clk); if (hw_req_ready) break; end
    @(negedge clk); hw_req_valid = 0; hw_req_write = 0;
    repeat (4) @(posedge clk);
  endtask
  function automatic logic [W-1:0] pat(input int seed);
    logic [W-1:0] v;
    for (int k = 0; k < NSUB; k++) for (int b = 0; b < 32; b++) if (32 * k + b < W) v[32 * k + b] = (((seed * 32'h9e3779b1) ^ (k * 32'h85ebca6b)) >> (b % 29)) & 1;
    return v;
  endfunction
  function automatic logic [31:0] word(input logic [W-1:0] v, input int k);
    logic [31:0] x; x = '0;
    for (int b = 0; b < 32; b++) if (32 * k + b < W) x[b] = v[32 * k + b];
    return x;
  endfunction
  task automatic chk(input bit c, input string what);
    checks++; if (!c) begin errors++; $display("FAIL %s", what); end
  endtask
  task automatic wr_entry(input int e, input logic [W-1:0] v, input int upto);
    logic [34:0] r;
    for (int k = 0; k < upto; k++) begin sw(1, 32'(e * S + 4 * k), word(v, k), r); chk(r[33:32] == 2'b00, "sw write OKAY"); end
  endtask
  logic [W-1:0] got, O, N, X; logic [34:0] r;
  integer maxwait = 0, curwait = 0, lo_served = 0, cyc = 0;
  initial begin
    for (int e = 0; e < E; e++) sram[e] = '0;
    repeat (4) @(posedge clk); rst_n = 1; repeat (2) @(posedge clk);
    if (`MODE == 0) begin
    O = pat(1); N = pat(2);
    // establish a committed entry 2 = O (shadow mode needs the explicit commit)
    wr_entry(2, O, NSUB); if (`POL == 1) sw(1, CTRL, 32'd1, r);
    hwr(2, got); chk(got == O, "HW sees the committed old entry");
    // partial SW update: after every non-final word HW must still see the complete OLD entry
    for (int k = 0; k < NSUB - 1; k++) begin
      sw(1, 32'(2 * S + 4 * k), word(N, k), r);
      hwr(2, got);
      if (got != O) tears++;
      if (`ATOM) chk(got == O, $sformatf("no tearing after word %0d of %0d", k, NSUB));
    end
    sw(0, CTRL, 0, r); if (`ATOM) chk(r[31] == 1'b1, "ctrl: partial entry still staged");
    sw(1, 32'(2 * S + 4 * (NSUB - 1)), word(N, NSUB - 1), r);
    hwr(2, got);
    if (`ATOM && `POL == 0) chk(got == N, "last word commits the whole NEW entry, seen by HW at once");
    if (`ATOM && `POL == 1) begin
      chk(got == O, "shadow: all words written, still invisible until commit");
      sw(1, CTRL, 32'd1, r); chk(r[33:32] == 2'b00, "shadow commit OKAY");
      hwr(2, got); chk(got == N, "shadow: explicit commit makes the full NEW entry visible");
    end
    if (`ATOM) begin
      // SW reads are of committed data; a SW write to the cached entry drops the cache
      for (int k = 0; k < NSUB; k++) begin sw(0, 32'(2 * S + 4 * k), 0, r); chk(r[31:0] == word(N, k), "SW reads the committed entry"); end
      X = pat(3);
      sw(1, 32'(2 * S), word(X, 0), r);
      sw(0, 32'(2 * S), 0, r); chk(r[31:0] == word(N, 0), "SW read of a partially re-written entry returns committed data");
      wr_entry(2, X, NSUB); if (`POL == 1) sw(1, CTRL, 32'd1, r);
      sw(0, 32'(2 * S), 0, r); chk(r[31:0] == word(X, 0), "SW read after commit returns the new data");
      hwr(2, got); chk(got == X, "HW sees the second full update");
      // entry switch abandons a partial entry instead of flushing it (ABANDONED status, W1C via ctrl bit 1)
      wr_entry(3, O, NSUB); if (`POL == 1) sw(1, CTRL, 32'd1, r);
      sw(1, 32'(3 * S), word(N, 0), r);
      sw(1, 32'(4 * S), word(N, 0), r);
      hwr(3, got); chk(got == O, "entry switch does not flush the partial entry");
      sw(0, CTRL, 0, r); chk(r[30] == 1'b1, "ABANDONED set"); chk(r[15:0] == 16'd4, "staging now holds entry 4");
      sw(1, CTRL, 32'd2, r); sw(0, CTRL, 0, r); chk(r[30] == 1'b0, "ABANDONED cleared (W1C bit 1)");
      // HW write during a SW partial entry: HW wins whole-entry; the SW lanes land only on SW's commit
      hww(5, O); sw(1, 32'(5 * S), word(X, 0), r);
      hww(5, N); hwr(5, got); chk(got == N, "HW write visible, SW partial invisible");
      for (int k = 1; k < NSUB; k++) sw(1, 32'(5 * S + 4 * k), word(X, k), r);
      if (`POL == 1) sw(1, CTRL, 32'd1, r);
      hwr(5, got); chk(got == X, "SW commit of all its words lands atomically after HW's write");
      // explicit commit of a partial entry (deliberate): word 0 new, the rest unchanged
      wr_entry(6, O, NSUB); if (`POL == 1) sw(1, CTRL, 32'd1, r);
      sw(1, 32'(6 * S), word(N, 0), r); sw(1, CTRL, 32'd1, r);
      hwr(6, got); chk(word(got, 0) == word(N, 0) && (NSUB < 2 || word(got, 1) == word(O, 1)), "explicit commit publishes the staged words");
    end
    chk(collide == 0, "no SRAM port collision");
    $display("ATOMIC W=%0d POL=%0d ATOM=%0d TEARS=%0d", W, `POL, `ATOM, tears);
    end else begin
    // MODE 1: anti-starvation. High-priority side floods (every cycle) for 3000 cycles; low side keeps one request pending.
    fork
      begin : hi
        if (`HWP == 0) begin
          @(negedge clk); hw_req_valid = 1; hw_req_write = `HWOP; hw_req_wstrb = '1; hw_req_addr = 3'd1; hw_req_wdata = pat(9);
        end else begin
          @(negedge clk); req_valid = 1; req_data = {1'b1, 32'(1 * S), 32'h1234, 4'hf};
        end
      end
      begin : lo
        if (`HWP == 0) begin @(negedge clk); req_valid = 1; req_data = {1'b0, 32'(2 * S), 32'd0, 4'h0}; end
        else begin @(negedge clk); hw_req_valid = 1; hw_req_write = `HWOP; hw_req_wstrb = '1; hw_req_addr = 3'd2; hw_req_wdata = pat(9); end
      end
    join
    repeat (3000) begin
      @(posedge clk); cyc++;
      if (`HWP == 0) begin
        if (dut.b_v && !(dut.sw_sel && dut.sw_can)) curwait++; else curwait = 0;
        if (dut.go) lo_served++;
      end else begin
        if (dut.h_v && !dut.pick_hw) curwait++; else curwait = 0;
        if (dut.h_pop) lo_served++;
      end
      if (curwait > maxwait) maxwait = curwait;
    end
    $display("STARVE HWP=%0d MSC=%0d HWOP=%0d maxwait=%0d lo_served=%0d", `HWP, `MSC, `HWOP, maxwait, lo_served);
    if (`MSC > 0) begin chk(maxwait <= `MSC + 6, "low-priority side served within max_stall_cycles (+ SRAM read latency)"); chk(lo_served >= 3000 / (`MSC + 8), "low-priority side keeps being served"); end
    chk(collide == 0, "no SRAM port collision");
    end
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d errors / %0d checks", errors, checks);
    $finish;
  end
  initial begin #50000000; $display("FAIL timeout"); $finish; end
endmodule
