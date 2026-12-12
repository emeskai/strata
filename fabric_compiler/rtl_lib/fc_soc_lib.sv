// fabric-compiler Phase 2 SoC fabric library (hand-written, generic; no project-specific content).
// Internal request bundle: {we, addr[31:0], wdata[31:0], strb[3:0]} (69 bits).
// Internal response bundle: {we, code[1:0], rdata[31:0]} (35 bits); code 00 OKAY, 10 SLVERR, 11 DECERR.
/* verilator lint_off MULTIDRIVEN */

// Synchronous valid/ready FIFO, 2**AW entries, flop-driven outputs.
module fc_fifo #(parameter int W = 8, parameter int AW = 1) (
  input  logic clk, input logic rst_n,
  input  logic in_valid, output logic in_ready, input logic [W-1:0] in_data,
  output logic out_valid, input logic out_ready, output logic [W-1:0] out_data
);
  logic [W-1:0] mem [0:(1<<AW)-1];
  logic [AW:0] wp, rp;
  assign in_ready  = !((wp[AW] != rp[AW]) && (wp[AW-1:0] == rp[AW-1:0]));
  assign out_valid = (wp != rp);
  assign out_data  = mem[rp[AW-1:0]];
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin wp <= '0; rp <= '0; end
    else begin
      if (in_valid && in_ready)   wp <= wp + 1'b1;
      if (out_valid && out_ready) rp <= rp + 1'b1;
    end
  end
  always_ff @(posedge clk) if (in_valid && in_ready) mem[wp[AW-1:0]] <= in_data;
endmodule

// Asynchronous FIFO: Gray-coded pointers, SYNC-FF synchronizers each way (2 or 3; Phase 7B), 2**AW entries (AW >= 2).
module fc_cdc_fifo #(parameter int W = 8, parameter int AW = 2, parameter int SYNC = 2) (
  input  logic wclk, input logic wrst_n,
  input  logic in_valid, output logic in_ready, input logic [W-1:0] in_data,
  input  logic rclk, input logic rrst_n,
  output logic out_valid, input logic out_ready, output logic [W-1:0] out_data
);
  logic [W-1:0] mem [0:(1<<AW)-1];
  logic [AW:0] wbin, wgray, rbin, rgray;
  (* fc_cdc_sync *) logic [AW:0] rg_w1, rg_w2;   // rgray -> wclk
  (* fc_cdc_sync *) logic [AW:0] wg_r1, wg_r2;   // wgray -> rclk
  logic [AW:0] wbin_n, rbin_n;
  assign wbin_n   = wbin + 1'b1;
  assign rbin_n   = rbin + 1'b1;
  logic [AW:0] rg_ws, wg_rs;   // last synchronizer stage each way
  if (SYNC > 2) begin : g_s3
    (* fc_cdc_sync *) logic [AW:0] rg_w3, wg_r3;
    always_ff @(posedge wclk or negedge wrst_n) if (!wrst_n) rg_w3 <= '0; else rg_w3 <= rg_w2;
    always_ff @(posedge rclk or negedge rrst_n) if (!rrst_n) wg_r3 <= '0; else wg_r3 <= wg_r2;
    assign rg_ws = rg_w3; assign wg_rs = wg_r3;
  end else begin : g_s2
    assign rg_ws = rg_w2; assign wg_rs = wg_r2;
  end
  // Never ready while the write side is in reset: a request offered then would be dropped (wbin is held at 0).
  assign in_ready = wrst_n && (wgray != {~rg_ws[AW:AW-1], rg_ws[AW-2:0]});
  assign out_valid = (rgray != wg_rs);
  assign out_data = mem[rbin[AW-1:0]];
  always_ff @(posedge wclk or negedge wrst_n) begin
    if (!wrst_n) begin wbin <= '0; wgray <= '0; rg_w1 <= '0; rg_w2 <= '0; end
    else begin
      rg_w1 <= rgray; rg_w2 <= rg_w1;
      if (in_valid && in_ready) begin wbin <= wbin_n; wgray <= wbin_n ^ (wbin_n >> 1); end
    end
  end
  always_ff @(posedge wclk) if (in_valid && in_ready) mem[wbin[AW-1:0]] <= in_data;
  always_ff @(posedge rclk or negedge rrst_n) begin
    if (!rrst_n) begin rbin <= '0; rgray <= '0; wg_r1 <= '0; wg_r2 <= '0; end
    else begin
      wg_r1 <= wgray; wg_r2 <= wg_r1;
      if (out_valid && out_ready) begin rbin <= rbin_n; rgray <= rbin_n ^ (rbin_n >> 1); end
    end
  end
endmodule

// Reset synchronizer: asynchronous assert, synchronous (2-FF) deassert.
module fc_rst_sync (input logic clk, input logic arst_n, output logic rst_n);
  logic q1, q2;
  always_ff @(posedge clk or negedge arst_n) begin
    if (!arst_n) begin q1 <= 1'b0; q2 <= 1'b0; end
    else begin q1 <= 1'b1; q2 <= q1; end
  end
  assign rst_n = q2;
endmodule

// 2-FF level synchronizer (asynchronous level -> clk domain), clears to 0 on reset.
module fc_sync_2ff (input logic clk, input logic rst_n, input logic d, output logic q);
  logic q1, q2;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin q1 <= 1'b0; q2 <= 1'b0; end
    else begin q1 <= d; q2 <= q1; end
  end
  assign q = q2;
endmodule

// Integrated clock gate (latch + AND). Replace with the library ICG cell at synthesis.
module fc_icg (input logic clk, input logic en, input logic test_en, output logic gclk);
  logic en_l;
  /* verilator lint_off LATCH */
  always_latch begin
    if (!clk) en_l = en | test_en;
  end
  /* verilator lint_on LATCH */
  assign gclk = clk & en_l;
endmodule

// ---- Bus layer (pluggable). Master-side adapters: <bus> slave port -> internal request bundle. ----

// AXI4-Lite slave -> internal; at most OT transactions outstanding (reads + writes, completed in order).
// Phase 6 RWP (same-cycle AW/W vs AR arbitration): 0 write_first, 1 read_first. On a conflict the policy picks the
// winner and the loser is owed the next slot (it wins the following conflict), so neither channel is dropped or
// starved and the order is deterministic. A request is only accepted with a free OT slot and queue space, so
// rready/bready backpressure only delays acceptance (responses return in acceptance order).
module fc_bus_axi4lite_s #(parameter int OT = 1, parameter int RWP = 0) (
  input  logic clk, input logic rst_n,
  input  logic [31:0] s_awaddr, input logic s_awvalid, output logic s_awready,
  input  logic [31:0] s_wdata, input logic [3:0] s_wstrb, input logic s_wvalid, output logic s_wready,
  output logic [1:0] s_bresp, output logic s_bvalid, input logic s_bready,
  input  logic [31:0] s_araddr, input logic s_arvalid, output logic s_arready,
  output logic [31:0] s_rdata, output logic [1:0] s_rresp, output logic s_rvalid, input logic s_rready,
  output logic req_valid, input logic req_ready, output logic [68:0] req_data,
  input  logic resp_valid, output logic resp_ready, input logic [34:0] resp_data
);
  logic [7:0] cnt;
  logic rd_owed, wr_owed, q_ready, can, wr_ok, pick_rd, pick_wr, push, pop;
  assign can     = (cnt < 8'(OT)) && q_ready;
  assign wr_ok   = s_awvalid && s_wvalid;
  assign pick_wr = wr_ok && (!s_arvalid || (RWP == 0 ? !rd_owed : wr_owed));
  assign pick_rd = s_arvalid && !pick_wr;
  assign s_arready = can && pick_rd;
  assign s_awready = can && pick_wr;
  assign s_wready  = can && pick_wr;
  assign push = can && (pick_rd || pick_wr);
  assign pop  = resp_valid && resp_ready;
  fc_fifo #(.W(69), .AW(1)) u_q (.clk(clk), .rst_n(rst_n), .in_valid(push), .in_ready(q_ready),
    .in_data(pick_rd ? {1'b0, s_araddr, 32'd0, 4'd0} : {1'b1, s_awaddr, s_wdata, s_wstrb}),
    .out_valid(req_valid), .out_ready(req_ready), .out_data(req_data));
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin cnt <= '0; rd_owed <= 1'b0; wr_owed <= 1'b0; end
    else begin
      cnt <= cnt + {7'd0, push} - {7'd0, pop};
      if (push) begin rd_owed <= pick_wr && s_arvalid; wr_owed <= pick_rd && wr_ok; end
    end
  end
  assign resp_ready = resp_data[34] ? s_bready : s_rready;
  assign s_rvalid = resp_valid && !resp_data[34];
  assign s_bvalid = resp_valid && resp_data[34];
  assign s_rdata  = resp_data[31:0];
  assign s_rresp  = resp_data[33:32];
  assign s_bresp  = resp_data[33:32];
endmodule

// APB4 slave -> internal (APB is OT = 1 by construction).
module fc_bus_apb4_s #(parameter int OT = 1) (
  input  logic clk, input logic rst_n,
  input  logic [31:0] s_paddr, input logic s_psel, input logic s_penable, input logic s_pwrite,
  input  logic [31:0] s_pwdata, input logic [3:0] s_pstrb,
  output logic [31:0] s_prdata, output logic s_pready, output logic s_pslverr,
  output logic req_valid, input logic req_ready, output logic [68:0] req_data,
  input  logic resp_valid, output logic resp_ready, input logic [34:0] resp_data
);
  logic pend;
  assign req_valid  = s_psel && s_penable && !pend;
  assign req_data   = {s_pwrite, s_paddr, s_pwdata, s_pwrite ? s_pstrb : 4'd0};
  assign s_pready   = pend && resp_valid;
  assign resp_ready = pend && s_psel && s_penable;
  assign s_prdata   = resp_data[31:0];
  assign s_pslverr  = (resp_data[33:32] != 2'b00);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) pend <= 1'b0;
    else if (req_valid && req_ready) pend <= 1'b1;
    else if (resp_valid && resp_ready) pend <= 1'b0;
  end
endmodule

// Leaf-side adapter: internal request -> APB4 master (runs in the leaf clock domain).
module fc_bus_apb4_m (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  output logic [31:0] paddr, output logic psel, output logic penable, output logic pwrite,
  output logic [31:0] pwdata, output logic [3:0] pstrb,
  input  logic [31:0] prdata, input logic pready, input logic pslverr
);
  localparam logic [1:0] IDLE = 2'd0, SETUP = 2'd1, ACCESS = 2'd2, RESP = 2'd3;
  logic [1:0] st;
  assign req_ready = (st == IDLE);
  assign psel = (st == SETUP) || (st == ACCESS);
  assign penable = (st == ACCESS);
  assign resp_valid = (st == RESP);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      st <= IDLE; paddr <= '0; pwrite <= 1'b0; pwdata <= '0; pstrb <= '0; resp_data <= '0;
    end else case (st)
      IDLE:   if (req_valid) begin
                st <= SETUP; pwrite <= req_data[68]; paddr <= req_data[67:36]; pwdata <= req_data[35:4]; pstrb <= req_data[3:0];
              end
      SETUP:  st <= ACCESS;
      ACCESS: if (pready) begin st <= RESP; resp_data <= {pwrite, pslverr ? 2'b10 : 2'b00, pwrite ? 32'd0 : prdata}; end
      RESP:   if (resp_ready) st <= IDLE;
      default: st <= IDLE;
    endcase
  end
endmodule

// Generic APB4 register block: NREGS x 32-bit RW registers, zero wait, PSLVERR beyond NREGS.
module fc_apb_regs #(parameter int NREGS = 4,
  // Phase 3: per-register reset value, software write mask and read mask (32 bits per register,
  // register i at [32*i +: 32]); defaults keep the Phase 2 behaviour (all bits RW, reset 0).
  parameter logic [32*NREGS-1:0] RST = '0,
  parameter logic [32*NREGS-1:0] WMASK = {(32*NREGS){1'b1}},
  parameter logic [32*NREGS-1:0] RMASK = {(32*NREGS){1'b1}}) (
  input  logic clk, input logic rst_n,
  input  logic [31:0] paddr, input logic psel, input logic penable, input logic pwrite,
  input  logic [31:0] pwdata, input logic [3:0] pstrb,
  output logic [31:0] prdata, output logic pready, output logic pslverr
);
  localparam int IW = (NREGS > 1) ? $clog2(NREGS) : 1;
  logic [31:0] regs [0:NREGS-1];
  logic [31:0] idx;
  logic [IW-1:0] ri;
  logic hit;
  assign idx = {2'b00, paddr[31:2]};
  assign ri = idx[IW-1:0];
  assign hit = (idx < 32'(NREGS)) && (paddr[1:0] == 2'b00);
  assign pready = 1'b1;
  assign pslverr = psel && !hit;
  assign prdata = hit ? (regs[ri] & RMASK[32*ri +: 32]) : 32'd0;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int i = 0; i < NREGS; i++) regs[i] <= RST[32*i +: 32];
    end else if (psel && penable && pwrite && hit) begin
      for (int b = 0; b < 4; b++) if (pstrb[b])
        regs[ri][8*b +: 8] <= (regs[ri][8*b +: 8] & ~WMASK[32*ri + 8*b +: 8]) | (pwdata[8*b +: 8] & WMASK[32*ri + 8*b +: 8]);
    end
  end
endmodule

// ---- Fabric core helpers ----

// Arbiter: RR=1 round-robin (pointer after last grant), RR=0 fixed priority (index 0 highest).
module fc_arb #(parameter int N = 2, parameter bit RR = 1'b1) (
  input logic clk, input logic rst_n, input logic [N-1:0] req, input logic adv,
  output logic [N-1:0] gnt, output logic [7:0] gidx
);
  logic [7:0] ptr;
  logic found;
  logic [7:0] idx;
  /* verilator lint_off WIDTHTRUNC */
  always_comb begin
    gnt = '0; gidx = '0; found = 1'b0; idx = '0;
    for (int k = 0; k < N; k++) begin
      idx = RR ? 8'((32'(ptr) + k) % N) : 8'(k);
      if (!found && req[idx]) begin gnt[idx] = 1'b1; gidx = idx; found = 1'b1; end
    end
  end
  /* verilator lint_on WIDTHTRUNC */
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) ptr <= '0;
    else if (adv && RR) ptr <= 8'((32'(gidx) + 1) % N);
  end
endmodule

// Power isolation at a switchable-domain boundary (core clock side).
// pwr_on = 0: nothing is forwarded (outputs clamped to 0), new requests get an immediate local
// response (MODE 0: SLVERR, MODE 1: OKAY with SAFE read data), and every request already in
// flight into the domain is answered locally in order, so the fabric never hangs. Late responses
// from the domain are dropped; the domain and its crossing are held in reset while off.
// pwr_on must be synchronous to clk. The generators drive it with a ready level (synchronized pwr_on AND both sides of
// the crossing behind it out of reset), so nothing is forwarded into a FIFO that is still in reset, and a reset of
// either clock domain alone is seen here as "off": every request in flight is answered locally (no hang, no replay).
module fc_iso #(parameter int AW = 2, parameter bit MODE = 1'b0, parameter logic [31:0] SAFE = 32'h0) (
  input  logic clk, input logic rst_n, input logic pwr_on,
  input  logic u_req_valid, output logic u_req_ready, input logic [68:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [68:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data
);
  logic off, drain, wf_iv, wf_ir, wf_ov, wf_or, wf_od, loc_v, loc_we;
  logic [34:0] loc_resp;
  assign off = !pwr_on || drain || loc_v;   // a pending local answer is always delivered before forwarding resumes
  assign loc_resp = MODE ? {loc_we, 2'b00, loc_we ? 32'd0 : SAFE} : {loc_we, 2'b10, 32'd0};
  // in-flight tracker: we-bit per request forwarded into the domain
  fc_fifo #(.W(1), .AW(AW)) u_wf (.clk(clk), .rst_n(rst_n), .in_valid(wf_iv), .in_ready(wf_ir), .in_data(u_req_data[68]),
    .out_valid(wf_ov), .out_ready(wf_or), .out_data(wf_od));
  always_comb begin
    if (!off) begin
      d_req_valid = u_req_valid && wf_ir; d_req_data = u_req_data;
      u_req_ready = d_req_ready && wf_ir; wf_iv = u_req_valid && d_req_ready && wf_ir;
      u_resp_valid = d_resp_valid; u_resp_data = d_resp_data; d_resp_ready = u_resp_ready;
      wf_or = d_resp_valid && u_resp_ready;
    end else begin
      d_req_valid = 1'b0; d_req_data = '0; wf_iv = 1'b0; d_resp_ready = 1'b1;
      if (wf_ov) begin   // answer requests lost in the domain first (keeps order)
        u_req_ready = 1'b0; u_resp_valid = 1'b1;
        u_resp_data = MODE ? {wf_od, 2'b00, wf_od ? 32'd0 : SAFE} : {wf_od, 2'b10, 32'd0};
        wf_or = u_resp_ready;
      end else begin
        u_req_ready = !loc_v; u_resp_valid = loc_v; u_resp_data = loc_resp; wf_or = 1'b0;
      end
    end
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin drain <= 1'b0; loc_v <= 1'b0; loc_we <= 1'b0; end
    else begin
      if (!pwr_on && (wf_ov || loc_v)) drain <= 1'b1;
      else if (!wf_ov && !loc_v) drain <= 1'b0;
      if (off && !wf_ov) begin
        if (loc_v && u_resp_ready) loc_v <= 1'b0;
        else if (!loc_v && u_req_valid) begin loc_v <= 1'b1; loc_we <= u_req_data[68]; end
      end
    end
  end
endmodule
/* verilator lint_on MULTIDRIVEN */
