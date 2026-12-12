`timescale 1ns/1ps
module verify_soc9;
  logic clk = 0, slow = 0, running = 1, rst_n = 0;
  always #1 clk = ~clk;
  always #5 if (running) slow = ~slow;
  logic aw = 0, w = 0, ar = 0, br = 0, rr = 0;
  wire awr, wr, arr, bv, rv;
  wire [1:0] bs, rs;
  wire [31:0] rd;
  logic [31:0] addr, data;
  logic [2:0] prot;
  logic power_on = 1, psel = 0, penable = 0;
  logic [31:0] paddr;
  wire pready, pslverr;
  wire [31:0] prdata;
  soc9_fabric dut (.test_mode(1'b0), .clk_core(clk), .clk_slow(slow),
    .rst_n_core(rst_n), .rst_n_slow(rst_n), .pwr_on_psub(power_on),
    .cpu_awaddr(addr), .cpu_awprot(prot), .cpu_awvalid(aw), .cpu_awready(awr),
    .cpu_wdata(data), .cpu_wstrb(4'hf), .cpu_wvalid(w), .cpu_wready(wr),
    .cpu_bresp(bs), .cpu_bvalid(bv), .cpu_bready(br),
    .cpu_araddr(addr), .cpu_arprot(prot), .cpu_arvalid(ar), .cpu_arready(arr),
    .cpu_rdata(rd), .cpu_rresp(rs), .cpu_rvalid(rv), .cpu_rready(rr),
    .dbg_psel(psel), .dbg_penable(penable), .dbg_paddr(paddr), .dbg_pwrite(1'b0),
    .dbg_pwdata(32'd0), .dbg_pstrb(4'd0), .dbg_pready(pready), .dbg_pslverr(pslverr), .dbg_prdata(prdata));
  localparam logic [31:0] SUB = 32'h00100000, CFG = 32'h00300000;
  integer fd, op, completed_reads = 0;
  task automatic issue_read(input logic [31:0] a);
    addr = a; ar = 1;
    do @(posedge clk); while (!arr);
    @(negedge clk); ar = 0;
  endtask
  task automatic debug_read(input logic [31:0] a);
    paddr = a; psel = 1;
    @(negedge clk); penable = 1;
    do @(posedge clk); while (!pready);
    @(negedge clk); psel = 0; penable = 0;
  endtask
  always @(posedge clk) begin
    if (psel && penable && pready) $display("DBG %h %08h", pslverr, prdata);
    if (rv && rr) completed_reads <= completed_reads + 1;
    if (bv && br) $display("TX %h 00000000", bs);
    if (rv && rr) $display("TX %h %08h", rs, rd);
    if ((bv && op != 1) || (rv && op == 1)) $fatal(1, "unexpected response channel");
  end
  initial begin
    repeat (5) @(negedge slow);
    rst_n = 1;
    repeat (8) @(negedge slow);
    fd = $fopen("vectors.txt", "r");
    if (!fd) $fatal(1, "cannot read vectors");
    while ($fscanf(fd, "%d %h %h %h", op, addr, data, prot) == 4) begin
      @(negedge clk);
      if (op == 2) running = 0;
      aw = op == 1; w = aw; ar = !aw;
      // Each AXI channel may handshake independently.
      while (aw || w || ar) begin
        logic take_aw, take_w, take_ar;
        @(posedge clk);
        take_aw = aw && awr; take_w = w && wr; take_ar = ar && arr;
        @(negedge clk);
        if (take_aw) aw = 0;
        if (take_w) w = 0;
        if (take_ar) ar = 0;
      end
      wait (op == 1 ? bv : rv);
      begin
        logic [33:0] held;
        held = op == 1 ? {bs, 32'd0} : {rs, rd};
        repeat (3) begin
          @(negedge clk);
          if (op == 1 ? (bv !== 1'b1 || {bs, 32'd0} !== held)
                      : (rv !== 1'b1 || {rs, rd} !== held))
            $fatal(1, "response changed while stalled addr=%h", addr);
        end
      end
      br = op == 1; rr = !br;
      @(posedge clk);
      @(negedge clk);
      br = 0; rr = 0;
      running = 1;
    end
    // Fill all four CPU read slots before allowing any CPU completion.
    // Stop the slow clock to keep the first read outstanding at power loss.
    begin
      integer before_reads;
      before_reads = completed_reads;
      op = 0; prot = 1; running = 0;
      issue_read(SUB);
      issue_read(CFG);
      issue_read(CFG + 4);
      issue_read(CFG + 8);
      power_on = 0;
      debug_read(32'h0020000c); // must complete while CPU RREADY is still low
      // Now contend for the same splitter with bounded CPU backpressure.
      fork
        debug_read(CFG + 12);
        begin
          repeat (8) @(negedge clk);
          rr = 1;
          wait (completed_reads == before_reads + 4);
        end
      join
      @(negedge clk); rr = 0;
      running = 1; power_on = 1;
      repeat (20) @(negedge slow);
      @(negedge clk); issue_read(SUB);
    end
    br = 1; rr = 1;
    repeat (500) @(negedge clk);
    $display("DONE");
    $finish;
  end
  initial begin #200000; $fatal(1, "watchdog addr=%h", addr); end
endmodule
