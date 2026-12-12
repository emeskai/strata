`timescale 1ns/1ps
module verify_soc9;
  logic clk = 0, slow = 0, running = 1, rst_n = 0;
  always #1 clk = ~clk;
  always #5 if (running) slow = ~slow;
  logic aw = 0, w = 0, ar = 0, br = 0, rr = 0;
  logic [3:0] wstrb = 4'hf;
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
    .cpu_wdata(data), .cpu_wstrb(wstrb), .cpu_wvalid(w), .cpu_wready(wr),
    .cpu_bresp(bs), .cpu_bvalid(bv), .cpu_bready(br),
    .cpu_araddr(addr), .cpu_arprot(prot), .cpu_arvalid(ar), .cpu_arready(arr),
    .cpu_rdata(rd), .cpu_rresp(rs), .cpu_rvalid(rv), .cpu_rready(rr),
    .dbg_psel(psel), .dbg_penable(penable), .dbg_paddr(paddr), .dbg_pwrite(1'b0),
    .dbg_pwdata(32'd0), .dbg_pstrb(4'd0), .dbg_pready(pready), .dbg_pslverr(pslverr), .dbg_prdata(prdata));
  localparam logic [31:0] SUB = 32'h00100000, CFG = 32'h00300000;
  integer fd, op, completed_reads = 0;
  logic stress = 0;
  integer completed_writes = 0;
  wire writing = op == 1 || op >= 3;
  task automatic issue_read(input logic [31:0] a);
    addr = a; ar = 1;
    do @(posedge clk); while (!arr);
    @(negedge clk); ar = 0;
  endtask
  // A bus completion does not tell software whether a command executed.
  // Count successful destination writes independently, including late writes.
  integer leaf_writes = 0;
  logic track_commands = 0;
  always @(posedge dut.sub_ctrl_clk)
    if (track_commands && dut.sub_ctrl_trst_n && dut.sub_ctrl_psel &&
        dut.sub_ctrl_penable && dut.sub_ctrl_pready && dut.sub_ctrl_pwrite &&
        !dut.sub_ctrl_pslverr) begin
      if (!power_on || dut.sub_ctrl_pwdata !== 32'hc011abcd || dut.sub_ctrl_paddr !== 0)
        $fatal(1, "unexpected destination write during recovery");
      leaf_writes <= leaf_writes + 1;
    end

  task automatic issue_command(input bit data_first);
    op = 1; addr = SUB; data = 32'hc011abcd; wstrb = 4'hf;
    fork
      begin
        if (data_first) repeat (3) @(negedge clk);
        aw = 1;
        do @(posedge clk); while (!awr);
        @(negedge clk); aw = 0;
      end
      begin
        if (!data_first) repeat (3) @(negedge clk);
        w = 1;
        do @(posedge clk); while (!wr);
        @(negedge clk); w = 0;
      end
    join
  endtask
  task automatic collect_write;
    wait (bv);
    @(negedge clk); br = 1;
    @(negedge clk); br = 0;
  endtask
  task automatic read_command;
    op = 0; issue_read(SUB); rr = 1;
    do @(posedge clk); while (!rv);
    @(negedge clk); rr = 0;
  endtask
  task automatic debug_read(input logic [31:0] a);
    paddr = a; psel = 1;
    @(negedge clk); penable = 1;
    do @(posedge clk); while (!pready);
    @(negedge clk); psel = 0; penable = 0;
  endtask
  task automatic stress_returns;
    integer plan, offset, delay_cycles, cut_power, rounds, power_cuts;
    integer reads_before, writes_before, r_stalls, b_stalls;
    logic [31:0] pattern, tag;
    plan = $fopen("stress.txt", "r");
    if (!plan) $fatal(1, "missing stress schedule");
    rounds = 0; power_cuts = 0; r_stalls = 0; b_stalls = 0;
    stress = 1;
    while ($fscanf(plan, "%d %d %d %h %h", offset, delay_cycles, cut_power, pattern, tag) == 5) begin
      reads_before = completed_reads; writes_before = completed_writes;
      rr = 0; br = 0; running = 0;
      issue_read(SUB);
      issue_read(CFG + 4 * offset);
      issue_read(CFG + 4 * ((offset + 1) % 3));
      addr = CFG + 12; data = tag; wstrb = 4'hf; aw = 1; w = 1;
      while (aw || w) begin
        logic a_taken, w_taken;
        @(posedge clk); a_taken = aw && awr; w_taken = w && wr;
        @(negedge clk);
        if (a_taken) aw = 0;
        if (w_taken) w = 0;
      end
      // No earlier requests remain in either target from a previous batch.
      // Observe the younger read waiting at the root while the older slow
      // target still has no response. Count each four-slot batch only once.
      do @(posedge clk); while (!(dut.p8_misc_resp_valid && !dut.p8_misc_resp_ready &&
                                  !dut.p8_sub_resp_valid));
      @(negedge clk);
      repeat (delay_cycles) @(negedge clk);
      if (dut.p8_misc_resp_valid !== 1 || dut.p8_misc_resp_ready !== 0 ||
          dut.p8_misc_resp_data[34] !== 0 || dut.p8_sub_resp_valid !== 0)
        $fatal(1, "inversion disappeared before slow target release");
      if (cut_power) begin power_on = 0; power_cuts++; end
      else running = 1;
      fork
        debug_read(32'h0020000c);
        begin
          while (completed_reads < reads_before + 3 || completed_writes < writes_before + 1) begin
            pattern = {pattern[30:0], pattern[31] ^ pattern[21] ^ pattern[1] ^ pattern[0]};
            rr = pattern[0] && pattern[4]; br = pattern[11] && pattern[7];
            @(posedge clk);
            if (rv && !rr) r_stalls++;
            if (bv && !br) b_stalls++;
            @(negedge clk);
          end
        end
      join
      rr = 0; br = 0;
      debug_read(CFG + 12); // independent master observes the written tag
      if (cut_power) begin
        power_on = 1; running = 1;
        repeat (20) @(negedge slow);
        @(negedge clk);
      end
      rounds++;
    end
    $fclose(plan);
    if (rounds != 64 || power_cuts != 8 || !r_stalls || !b_stalls)
      $fatal(1, "incomplete stress coverage");
    $display("COVER %0d %0d %0d %0d", rounds, power_cuts, r_stalls, b_stalls);
  endtask
  always @(posedge clk) begin
    if (psel && penable && pready) $display("DBG %h %08h", pslverr, prdata);
    if (rv && rr) completed_reads <= completed_reads + 1;
    if (bv && br) begin
      completed_writes <= completed_writes + 1;
      if (stress) $display("STW %h 00000000", bs);
      else $display("TX %h 00000000", bs);
    end
    if (rv && rr) $display("TX %h %08h", rs, rd);
    if (!stress && ((bv && !writing) || (rv && writing))) $fatal(1, "unexpected response channel");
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
      wstrb = op >= 3 ? 4'(op - 3) : 4'hf;
      aw = writing; w = writing; ar = !writing;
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
      wait (writing ? bv : rv);
      begin
        logic [33:0] held;
        held = writing ? {bs, 32'd0} : {rs, rd};
        repeat (3) begin
          @(negedge clk);
          if (writing ? (bv !== 1'b1 || {bs, 32'd0} !== held)
                      : (rv !== 1'b1 || {rs, rd} !== held))
            $fatal(1, "response changed while stalled addr=%h", addr);
        end
      end
      br = writing; rr = !br;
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
    rr = 1;
    do @(posedge clk); while (!rv);
    @(negedge clk); rr = 0; track_commands = 1;

    // Lose power before the stopped destination could execute the write.
    running = 0;
    issue_command(0);
    repeat (18) @(negedge clk);
    power_on = 0;
    collect_write();
    debug_read(CFG + 12); // always-on bank remains accessible with the slow clock stopped
    issue_command(1); collect_write(); // another command while isolated
    running = 1; repeat (8) @(negedge slow);
    power_on = 1; repeat (20) @(negedge slow);
    @(negedge clk); read_command();
    if (leaf_writes != 0) $fatal(1, "isolated writes replayed after wake");

    // Cut power just after the destination accepted the command. Its
    // completion is still crossing to the fabric when power is removed.
    issue_command(1);
    wait (leaf_writes == 1);
    @(negedge clk); power_on = 0;
    collect_write();
    repeat (10) @(negedge slow);
    power_on = 1; repeat (20) @(negedge slow);
    @(negedge clk); read_command();
    issue_command(0); collect_write();
    if (leaf_writes != 2) $fatal(1, "post-commit retry count %0d", leaf_writes);
    read_command();

    // A clock stop alone preserves the parked write. It executes after
    // timeout on restart, then a software retry executes it a second time.
    running = 0; issue_command(0); collect_write();
    if (leaf_writes != 2) $fatal(1, "write reached stopped destination");
    running = 1;
    wait (leaf_writes == 3);
    @(negedge clk); issue_command(1); collect_write(); read_command();
    stress_returns();
    br = 1; rr = 1;
    repeat (500) @(negedge clk);
    if (leaf_writes != 4) $fatal(1, "unexpected command count %0d", leaf_writes);
    $display("DONE");
    $finish;
  end
  initial begin #2000000; $fatal(1, "watchdog addr=%h", addr); end
endmodule
