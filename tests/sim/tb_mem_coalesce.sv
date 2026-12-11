// Self-checking unit testbench for fc_mem_coalesce (Phase 5A, hand-written, generic).
// 100-bit x 16 entries, STRIDE 16 bytes (Phase 6: mem_wr_en/mem_rd_en port) (64-bit aligned), POLICY selectable with -DPOL=n.
`timescale 1ps/1ps
`ifndef POL
`define POL 0
`endif
module tb_mem_coalesce;
  localparam int W = 100, E = 16, S = 16;
  logic clk = 0, rst_n = 0; always #250 clk = ~clk;
  logic req_valid = 0, resp_ready = 1; logic [68:0] req_data = '0; wire req_ready, resp_valid; wire [34:0] resp_data;
  wire mem_wr_en, mem_rd_en; wire [3:0] mem_addr; wire [W-1:0] mem_wdata, mem_wmask; logic [W-1:0] mem_rdata; logic mem_rvalid = 0;
  logic hw_req_valid = 0, hw_req_write = 0, hw_resp_ready = 1; logic [3:0] hw_req_addr = 0; logic [W-1:0] hw_req_wdata = 0; logic [12:0] hw_req_wstrb = 0;
  wire hw_req_ready, hw_resp_valid; wire [W-1:0] hw_resp_rdata;
  fc_mem_coalesce #(.WIDTH(W), .ENTRIES(E), .STRIDE(S), .POLICY(`POL), .CTRL_OFF(256)) dut (.*);
  logic [W-1:0] sram [0:E-1];
  integer collide = 0, nwr = 0, nrd = 0, errors = 0, checks = 0, stalls = 0, cyc = 0;
  always @(posedge clk) begin
    mem_rvalid <= 1'b0;
    if (mem_wr_en && mem_rd_en) collide = collide + 1;
    if (mem_wr_en) begin nwr = nwr + 1; for (int b = 0; b < W; b++) if (mem_wmask[b]) sram[mem_addr][b] <= mem_wdata[b]; end
    if (mem_rd_en) begin nrd = nrd + 1; mem_rdata <= sram[mem_addr]; mem_rvalid <= 1'b1; end
    cyc = cyc + 1;
  end
  task automatic check(input string what, input logic [127:0] got, input logic [127:0] exp);
    checks++; if (got !== exp) begin errors++; $display("FAIL %s: got %h exp %h", what, got, exp); end
  endtask
  // collected responses
  logic [31:0] rq [$];
  always @(posedge clk) if (resp_valid && resp_ready && !resp_data[34]) rq.push_back(resp_data[31:0]);
  // stream n requests back-to-back (one per cycle when ready); counts stall cycles
  task automatic stream(input int n, input logic w [0:7], input logic [31:0] a [0:7], input logic [31:0] d [0:7]);
    for (int k = 0; k < n; k++) begin
      req_data = {w[k], a[k], d[k], 4'hf}; req_valid = 1;
      @(posedge clk); while (!req_ready) begin stalls++; @(posedge clk); end
      #1;
    end
    req_valid = 0;
    repeat (40) @(posedge clk); #1;   // Phase 6: pipeline + registered SRAM port/return (4 serial misses under write_through)
  endtask
  logic w [0:7]; logic [31:0] a [0:7]; logic [31:0] d [0:7];
  logic [W-1:0] pay; logic [127:0] got;
  integer s0, n0, r0, c0;
  initial begin
    for (int i = 0; i < E; i++) sram[i] = '0;
    repeat (3) @(posedge clk); #1 rst_n = 1; @(posedge clk); #1;
    // (a)+(b) write all 4 sub-words of entry 5 back-to-back -> exactly 1 wide SRAM write, 0 stall cycles
    pay = {4'h9, 32'hCAFE_F00D, 32'h1234_5678, 32'h89AB_CDEF};
    for (int k = 0; k < 4; k++) begin w[k] = 1; a[k] = 5 * S + 4 * k; d[k] = 32'(pay >> (32 * k)); end
    n0 = nwr; s0 = stalls; c0 = cyc;
    stream(4, w, a, d);
    check("b: 1 wide write for 4 sub-words", nwr - n0, `POL == 0 ? 1 : (`POL == 1 ? 0 : 4));
    if (`POL == 0) check("b: zero stall cycles on write burst", stalls - s0, 0);
    if (`POL == 1) begin w[0] = 1; a[0] = 256; d[0] = 1; stream(1, w, a, d); check("explicit flush -> 1 write", nwr - n0, 1); end
    check("b: exact 100-bit payload in entry 5", sram[5], pay);
    check("a: neighbours untouched", sram[4] | sram[6], 0);
    // (c) read all 4 sub-words -> exactly 1 wide SRAM read, exact data
    r0 = nrd; rq.delete();
    for (int k = 0; k < 4; k++) begin w[k] = 0; a[k] = 5 * S + 4 * k; end
    s0 = stalls; stream(4, w, a, d);
    check("c: 1 wide read for 4 sub-words", nrd - r0, `POL == 3 ? 4 : (`POL == 2 ? 0 : 1));
    got = {rq[3], rq[2], rq[1], rq[0]};
    check("c: read data", got, {28'd0, pay});
    check("e: bits above width_bits read 0", rq[3] & 32'hFFFF_FFF0, 0);
    if (`POL == 0) check("c: stalls on read burst = fill latency only (<=2)", (stalls - s0) <= 2, 1);
    // (d) partial write to entry 7 then switch to entry 2 -> staged data flushed (no loss)
    n0 = nwr; w[0] = 1; a[0] = 7 * S + 4; d[0] = 32'h5555_AAAA; w[1] = 1; a[1] = 2 * S; d[1] = 32'h0000_0042;
    w[2] = 0; a[2] = 7 * S + 4; stream(3, w, a, d);
    check("d: partial entry 7 flushed on entry switch", sram[7][63:32], 32'h5555_AAAA);
    check("d: rest of entry 7 untouched", {sram[7][99:64], sram[7][31:0]}, 0);
    check("d: read-back of flushed word", rq[$], 32'h5555_AAAA);
    // unused sub-words / out of range
    rq.delete(); w[0] = 0; a[0] = 3 * S + 12; w[1] = 0; a[1] = 3 * S + 8; stream(2, w, a, d);
    check("e: high sub-word (bits 96..127) of zero entry", rq[0], 0);
    // streaming throughput: 4 entries x 4 sub-words written back-to-back
    if (`POL == 0) begin
      // Phase 6: reads of other entries no longer flush the staging buffer (only RAW on the staged entry does), so
      // entry 2 from (d) is still staged here; drain it explicitly so the stream below starts from a clean buffer.
      w[0] = 1; a[0] = 256; d[0] = 1; stream(1, w, a, d);
      n0 = nwr; s0 = stalls;
      for (int e2 = 8; e2 < 10; e2++) begin
        for (int k = 0; k < 4; k++) begin w[k] = 1; a[k] = e2 * S + 4 * k; d[k] = 32'(e2 * 16 + k); end
        for (int k = 0; k < 4; k++) begin w[4 + k] = 1; a[4 + k] = (e2 + 2) * S + 4 * k; d[4 + k] = 32'(e2 * 32 + k); end
        stream(8, w, a, d);
      end
      check("stream: 16 sub-words -> 4 wide writes", nwr - n0, 4);
      check("stream: zero stall cycles (1 word/cycle)", stalls - s0, 0);
      check("stream: entry 11 word 2", sram[11][95:64], 32'(9 * 32 + 2));
    end
    check("no SRAM port collisions", collide, 0);
    $display("COUNTS nwr=%0d nrd=%0d stalls=%0d", nwr, nrd, stalls);
    if (errors == 0) $display("PASS: %0d checks", checks); else $display("FAIL: %0d/%0d", errors, checks);
    $finish;
  end
endmodule
