// fabric-compiler Phase 7A library (hand-written, generic; no project-specific content).
// Security / widened master bundle (MM-2), per-leaf timeout + fault capture (FAB-7), runtime firewall,
// composite-array broadcast expander. All modules speak the internal bundles of fc_soc_lib.sv:
//   request  [68:0] {we, addr[31:0], wdata[31:0], strb[3:0]}  (+ master-side sideband above bit 68, see below)
//   response [34:0] {we, code[1:0], rdata[31:0]}; code 00 OKAY, 10 SLVERR, 11 DECERR.
//   Internal-only code 01 = "leaf timed out" (rdata = faulting global address); the fabric converts it to SLVERR
//   (rdata 0) at the master edge after the fault-capture unit has latched it. Masters never see 01.
// Master-side sideband (only on fabrics that enable the widened bundle; leaves keep the 69-bit core bundle):
//   [68+AHW:69] addr[63:32] (AHW = 32 when addr_width = 64, else absent), then prot[2:0], size[2:0], id[IDW-1:0],
//   user[UW-1:0]. prot follows AxPROT: [0] privileged, [1] non-secure, [2] instruction.

// AXI4-Lite slave -> internal, widened: optional 64-bit address, AxPROT, AxID (echoed on BID/RID in order), AxUSER.
// Wraps the Phase 6 adapter (same RW policy / OT / backpressure behaviour) and carries the sideband in a FIFO that
// moves in lockstep with the adapter's request queue; IDs are echoed from an OT-deep FIFO (responses are in order).
module fc_bus_axi4lite_sx #(parameter int OT = 1, parameter int RWP = 0, parameter int AXW = 32, parameter int IDW = 1,
                            parameter int UW = 1, parameter int SBW = AXW - 32 + 6 + IDW + UW) (
  input  logic clk, input logic rst_n,
  input  logic [AXW-1:0] s_awaddr, input logic [2:0] s_awprot, input logic [IDW-1:0] s_awid, input logic [UW-1:0] s_awuser,
  input  logic s_awvalid, output logic s_awready,
  input  logic [31:0] s_wdata, input logic [3:0] s_wstrb, input logic s_wvalid, output logic s_wready,
  output logic [1:0] s_bresp, output logic [IDW-1:0] s_bid, output logic s_bvalid, input logic s_bready,
  input  logic [AXW-1:0] s_araddr, input logic [2:0] s_arprot, input logic [IDW-1:0] s_arid, input logic [UW-1:0] s_aruser,
  input  logic s_arvalid, output logic s_arready,
  output logic [31:0] s_rdata, output logic [1:0] s_rresp, output logic [IDW-1:0] s_rid, output logic s_rvalid, input logic s_rready,
  output logic req_valid, input logic req_ready, output logic [68+SBW:0] req_data,
  input  logic resp_valid, output logic resp_ready, input logic [34:0] resp_data
);
  localparam int OAW = (OT > 1) ? $clog2(OT) : 1;
  logic [68:0] core; logic wr_push, rd_push, sb_ir, id_ir, sb_ov, id_ov;
  logic [SBW-1:0] wsb, rsb, sb_q; logic [IDW-1:0] id_q;
  fc_bus_axi4lite_s #(.OT(OT), .RWP(RWP)) u_core (.clk(clk), .rst_n(rst_n),
    .s_awaddr(s_awaddr[31:0]), .s_awvalid(s_awvalid), .s_awready(s_awready), .s_wdata(s_wdata), .s_wstrb(s_wstrb),
    .s_wvalid(s_wvalid), .s_wready(s_wready), .s_bresp(s_bresp), .s_bvalid(s_bvalid), .s_bready(s_bready),
    .s_araddr(s_araddr[31:0]), .s_arvalid(s_arvalid), .s_arready(s_arready), .s_rdata(s_rdata), .s_rresp(s_rresp),
    .s_rvalid(s_rvalid), .s_rready(s_rready), .req_valid(req_valid), .req_ready(req_ready), .req_data(core),
    .resp_valid(resp_valid), .resp_ready(resp_ready), .resp_data(resp_data));
  if (AXW > 32) begin : g_a64
    assign wsb = {s_awuser, s_awid, 3'b010, s_awprot, s_awaddr[AXW-1:32]};
    assign rsb = {s_aruser, s_arid, 3'b010, s_arprot, s_araddr[AXW-1:32]};
  end else begin : g_a32
    assign wsb = {s_awuser, s_awid, 3'b010, s_awprot};
    assign rsb = {s_aruser, s_arid, 3'b010, s_arprot};
  end
  assign wr_push = s_awvalid && s_awready;
  assign rd_push = s_arvalid && s_arready;
  // same push / pop as the adapter's 2-entry request queue -> always in lockstep with it
  fc_fifo #(.W(SBW), .AW(1)) u_sb (.clk(clk), .rst_n(rst_n), .in_valid(wr_push || rd_push), .in_ready(sb_ir),
    .in_data(wr_push ? wsb : rsb), .out_valid(sb_ov), .out_ready(req_valid && req_ready), .out_data(sb_q));
  // ID echo: one entry per accepted transaction, popped by its (in-order) response
  fc_fifo #(.W(IDW), .AW(OAW)) u_id (.clk(clk), .rst_n(rst_n), .in_valid(wr_push || rd_push), .in_ready(id_ir),
    .in_data(wr_push ? s_awid : s_arid), .out_valid(id_ov), .out_ready(resp_valid && resp_ready), .out_data(id_q));
  assign req_data = {sb_q, core};
  assign s_bid = id_q;
  assign s_rid = id_q;
endmodule

// Per-leaf timeout (FAB-7), in the leaf clock domain between the leaf queue and the leaf.
// Every request handed to the leaf is tracked ({we, offset}, oldest first). If the oldest one gets no response
// within TO leaf cycles it is answered upstream with code 01 (timeout, rdata = BASE + offset) and one late
// response is owed: the next response the leaf produces is discarded, so the in-order return path never shifts.
// If nothing is outstanding and the leaf does not accept the waiting request within TO cycles, that request is answered
// the same way, but the offer is not withdrawn: it stays valid and unchanged until the leaf accepts it, and its
// response is then drained. A request that cannot be offered at all (a parked offer, or 255 responses already owed)
// is answered after TO cycles without reaching the leaf. Responses stay in order; a leaf that recovers serves later
// requests normally.
module fc_leaf_timeout #(parameter int TO = 64, parameter int AW = 2, parameter logic [31:0] BASE = 32'h0) (
  input  logic clk, input logic rst_n, input logic dom_rst_n,
  input  logic u_req_valid, output logic u_req_ready, input logic [68:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [68:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data
);
  localparam int CW = $clog2(TO + 1);
  localparam int OW = AW + 10;
  logic if_ir, if_v, if_pop, fwd, offer, abort, swallow, tox, pass, expire, to_v, to_we, ab_v, ab_fire, room, fl, flq, ftox, fsw;
  logic [32:0] if_d; logic [7:0] drop; logic [CW-1:0] tmr; logic [AW:0] if_cnt; logic [OW-1:0] owed;
  logic [68:0] ab_d; logic [31:0] to_a;
  // owed = late responses still due (drop) + requests the leaf holds (if_cnt) + a parked offer (ab_v). Admission needs
  // owed < 255, so owed <= 255 always and drop can never wrap: every late response is drained, never forwarded.
  assign owed = OW'(drop) + OW'(if_cnt) + OW'(ab_v);
  assign room = !fl && !ab_v && if_ir && (owed < OW'(255));
  assign offer = u_req_valid && room;                     // the upstream request goes straight through (no added latency)
  assign d_req_valid = (ab_v && !fl) || offer;                     // never depends on d_req_ready or on the timer
  assign d_req_data  = ab_v ? ab_d : u_req_data;
  assign fwd     = offer && d_req_ready;
  assign ab_fire = ab_v && !fl && d_req_ready;                   // the parked (already answered) request is finally accepted
  fc_fifo #(.W(33), .AW(AW)) u_if (.clk(clk), .rst_n(rst_n), .in_valid(fwd), .in_ready(if_ir), .in_data(u_req_data[68:36]),
    .out_valid(if_v), .out_ready(if_pop), .out_data(if_d));
  // Downstream reset (dom_rst_n low, synchronous to clk): everything behind this unit is lost. While flushing (fl), nothing
  // is offered, the parked offer is withdrawn, owed late responses are forgotten (drop = 0), and every request still
  // tracked is answered locally, oldest first, without owing a late response; new requests are answered locally too.
  // fl stays up until the tracker is empty, so no request forwarded before the reset can time out later and make
  // the unit swallow a post-reset response. Tie dom_rst_n to 1 when the downstream always answers (e.g. behind fc_iso).
  assign fl      = !dom_rst_n || flq;
  assign ftox    = fl && if_v && !to_v;
  assign fsw     = fl && !if_v && u_req_valid && !to_v;
  assign pass    = d_resp_valid && (drop == 8'd0) && !to_v && !fl;
  assign expire  = !fl && (tmr == CW'(TO - 1)) && !to_v && !(d_resp_valid && drop == 8'd0);
  assign tox     = expire && if_v;                                       // oldest accepted request got no response
  assign abort   = expire && !if_v && offer && !d_req_ready;             // offered but not accepted by the deadline
  assign swallow = expire && !if_v && u_req_valid && !offer;             // could not be offered (parked offer / owed full)
  assign u_req_ready = fwd || abort || swallow || fsw;
  assign u_resp_valid = to_v || pass;
  assign u_resp_data  = to_v ? {to_we, 2'b01, BASE + to_a} : d_resp_data;
  assign d_resp_ready = fl || (drop != 8'd0) || (u_resp_ready && !to_v);
  assign if_pop = (pass && u_resp_ready) || tox || ftox;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      drop <= '0; tmr <= '0; to_v <= 1'b0; to_we <= 1'b0; to_a <= '0; if_cnt <= '0; ab_v <= 1'b0; ab_d <= '0; flq <= 1'b0;
    end else begin
      flq <= !dom_rst_n || (flq && (if_cnt > (AW+1)'(if_pop)));
      if (fl) drop <= '0;
      else drop <= drop + 8'(tox) + 8'(ab_fire) - 8'(d_resp_valid && drop != 8'd0);
      if_cnt <= if_cnt + (AW+1)'(fwd) - (AW+1)'(if_pop);
      // a timed-out offer stays valid and unchanged until the receiver takes it; its response is then drained
      if (ab_fire || fl) ab_v <= 1'b0;
      if (abort && !fl) begin ab_v <= 1'b1; ab_d <= u_req_data; end
      if (to_v && u_resp_ready) to_v <= 1'b0;
      if (tox || ftox) begin to_v <= 1'b1; to_we <= if_d[32]; to_a <= if_d[31:0]; end
      else if (abort || swallow || fsw) begin to_v <= 1'b1; to_we <= u_req_data[68]; to_a <= u_req_data[67:36]; end
      if (fl || tox || abort || swallow || (pass && u_resp_ready) || (fwd && !if_v)) tmr <= '0;
      else if ((if_v || u_req_valid) && tmr != CW'(TO - 1)) tmr <= tmr + 1'b1;
    end
  end
endmodule

// Fault capture (FAB-7): latches the first leaf timeout {master, write, global address} seen on the per-master
// response streams, counts all of them, pulses fault_irq. CSR leaf (fabric clock):
//   0x0 STATUS  [0] VALID (W1C)  [1] OVERFLOW (W1C: another fault while VALID)  [2] WRITE  [15:8] MASTER
//   0x4 ADDR    faulting global address (base_offset 0)
//   0x8 COUNT   faults since reset (saturating, RO)
module fc_fault_cap #(parameter int N = 1) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  input  logic [N-1:0] ev_valid, input logic [N-1:0] ev_write, input logic [32*N-1:0] ev_addr,
  output logic fault_irq, output logic fault_valid, output logic [7:0] fault_master, output logic fault_write,
  output logic [31:0] fault_addr
);
  logic any; logic [7:0] fi; logic fw; logic [31:0] fa; logic ovf; logic [31:0] cnt;
  always_comb begin
    any = 1'b0; fi = '0; fw = 1'b0; fa = '0;
    for (int i = N - 1; i >= 0; i--) if (ev_valid[i]) begin any = 1'b1; fi = 8'(i); fw = ev_write[i]; fa = ev_addr[32*i +: 32]; end
  end
  logic we, fire; logic [31:0] a, wd;
  assign we = req_data[68]; assign a = req_data[67:36]; assign wd = req_data[35:4];
  assign fire = req_valid && (!resp_valid || resp_ready);
  assign req_ready = fire;
  logic [31:0] rd; logic ok;
  always_comb begin
    ok = 1'b1; rd = '0;
    case (a)
      32'h0: rd = {16'd0, fault_master, 5'd0, fault_write, ovf, fault_valid};
      32'h4: rd = fault_addr;
      32'h8: rd = cnt;
      default: ok = 1'b0;
    endcase
    if (we && a != 32'h0) ok = 1'b0;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      resp_valid <= 1'b0; resp_data <= '0; fault_irq <= 1'b0; fault_valid <= 1'b0; fault_master <= '0; fault_write <= 1'b0;
      fault_addr <= '0; ovf <= 1'b0; cnt <= '0;
    end else begin
      if (resp_valid && resp_ready) resp_valid <= 1'b0;
      if (fire) begin resp_valid <= 1'b1; resp_data <= {we, ok ? 2'b00 : 2'b10, we ? 32'd0 : rd}; end
      if (fire && we && a == 32'h0 && req_data[4]) fault_valid <= 1'b0;   // STATUS.VALID is W1C (strb ignored: 1 bit)
      if (fire && we && a == 32'h0 && req_data[5]) ovf <= 1'b0;
      fault_irq <= any;
      if (any) begin
        if (cnt != 32'hffffffff) cnt <= cnt + 1'b1;
        if (!fault_valid || (fire && we && a == 32'h0 && req_data[4])) begin
          fault_valid <= 1'b1; fault_master <= fi; fault_write <= fw; fault_addr <= fa;
        end else ovf <= 1'b1;
      end
    end
  end
endmodule

// Runtime lock-until-reset firewall (MM-2). CSR leaf (fabric clock, always-on):
//   0x0 WLOCK  write-1-to-set, one bit per lockable block: further writes to that block are denied
//   0x4 RLOCK  write-1-to-set: further reads are denied
//   0x8 INFO   [7:0] number of lockable blocks (RO)
// Bits only ever set; only reset clears them, so boot firmware can lock blocks before untrusted software runs.
module fc_firewall #(parameter int NB = 1) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  output logic [NB-1:0] wlock, output logic [NB-1:0] rlock
);
  logic we, fire, ok; logic [31:0] a, wd, bm, rd;
  assign we = req_data[68]; assign a = req_data[67:36]; assign wd = req_data[35:4];
  assign bm = {{8{req_data[3]}}, {8{req_data[2]}}, {8{req_data[1]}}, {8{req_data[0]}}};
  assign fire = req_valid && (!resp_valid || resp_ready);
  assign req_ready = fire;
  always_comb begin
    ok = 1'b1; rd = '0;
    case (a)
      32'h0: rd = 32'(wlock);
      32'h4: rd = 32'(rlock);
      32'h8: rd = 32'(NB);
      default: ok = 1'b0;
    endcase
    if (we && a == 32'h8) ok = 1'b0;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin resp_valid <= 1'b0; resp_data <= '0; wlock <= '0; rlock <= '0; end
    else begin
      if (resp_valid && resp_ready) resp_valid <= 1'b0;
      if (fire) begin resp_valid <= 1'b1; resp_data <= {we, ok ? 2'b00 : 2'b10, we ? 32'd0 : rd}; end
      if (fire && we && a == 32'h0) wlock <= wlock | NB'(wd & bm);
      if (fire && we && a == 32'h4) rlock <= rlock | NB'(wd & bm);
    end
  end
endmodule

// Composite-array broadcast / multicast expander (one per master and broadcast window), master side of the decode.
// Window [LO, LO + 2*WIN), WIN = power of two >= STR:
//   LO + off (off < STR), write : fanned out as N unicast writes to PE0 + k*STR + off for every enabled k (mask
//                                 bit k), in index order; one response with the OR of their codes.
//   LO + off, read             : SLVERR (write-only window).
//   LO + WIN + 0x0 / 0x4       : MASK_LO / MASK_HI (RW, reset all-ones over N bits; per master, no shared state).
//   anything else in the window: SLVERR. A write with an all-zero mask is answered OKAY without traffic.
// Pass-through requests go through one output register (+1 cycle). Local answers are given only when nothing is in
// flight, so the response order is the request order.
module fc_bcast #(parameter int RQW = 69, parameter int N = 4, parameter logic [31:0] LO = 32'h0, parameter int WIN = 256,
                  parameter logic [31:0] STR = 32'h100, parameter logic [31:0] PE0 = 32'h0, parameter int AW = 2) (
  input  logic clk, input logic rst_n,
  input  logic u_req_valid, output logic u_req_ready, input logic [RQW-1:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [RQW-1:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data
);
  localparam logic [63:0] NMASK = (N >= 64) ? {64{1'b1}} : ((64'd1 << N) - 64'd1);
  localparam logic [31:0] WM = 32'(2 * WIN - 1);
  logic [31:0] ua, rel, bm; logic hit, in_data, uwe, mz;
  assign ua = u_req_data[67:36]; assign uwe = u_req_data[68];
  assign hit = (ua & ~WM) == LO;
  assign rel = ua & WM;
  assign in_data = rel < STR;
  assign bm = {{8{u_req_data[3]}}, {8{u_req_data[2]}}, {8{u_req_data[1]}}, {8{u_req_data[0]}}};
  logic bc, ov, lv; logic [63:0] mask, sm; logic [31:0] cur; logic [RQW-1:0] lat, od; logic [34:0] ld; logic [1:0] acc;
  logic tr_ir, tr_v, mem, last; logic [1:0] tr_d;
  assign mz = (mask & NMASK) == 64'd0;
  logic can_out, empty, pass_acc, bc_acc, loc_acc, bc_iss, bc_skip, bc_last, load;
  assign can_out = (!ov || d_req_ready) && tr_ir;
  assign empty = !tr_v && !ov;
  assign pass_acc = !bc && !lv && u_req_valid && !hit && can_out;
  assign bc_acc   = !bc && !lv && u_req_valid && hit && in_data && uwe && !mz;
  assign loc_acc  = !bc && !lv && u_req_valid && hit && !(in_data && uwe && !mz) && empty;
  assign u_req_ready = pass_acc || bc_acc || loc_acc;
  assign bc_iss = bc && sm[0] && can_out;
  assign bc_skip = bc && !sm[0];
  assign bc_last = sm[63:1] == 63'd0;
  assign load = pass_acc || bc_iss;
  fc_fifo #(.W(2), .AW(AW)) u_tr (.clk(clk), .rst_n(rst_n), .in_valid(load), .in_ready(tr_ir), .in_data({bc_iss, bc_iss && bc_last}),
    .out_valid(tr_v), .out_ready(d_resp_valid && d_resp_ready), .out_data(tr_d));
  assign {mem, last} = tr_d;
  assign d_req_valid = ov; assign d_req_data = od;
  assign u_resp_valid = lv || (tr_v && d_resp_valid && (!mem || last));
  assign u_resp_data  = lv ? ld : (mem ? {1'b1, acc | d_resp_data[33:32], 32'd0} : d_resp_data);
  assign d_resp_ready = !lv && tr_v && ((mem && !last) || u_resp_ready);
  // local answers (data-window read, mask registers, empty mask, holes)
  logic [34:0] lr; logic is_lo, is_hi;
  assign is_lo = rel == 32'(WIN); assign is_hi = (rel == 32'(WIN + 4)) && (N > 32);
  always_comb begin
    if (uwe) lr = {1'b1, ((in_data && mz) || is_lo || is_hi) ? 2'b00 : 2'b10, 32'd0};
    else if (is_lo) lr = {1'b0, 2'b00, mask[31:0]};
    else if (is_hi) lr = {1'b0, 2'b00, mask[63:32]};
    else lr = {1'b0, 2'b10, 32'd0};
  end
  always_ff @(posedge clk) begin
    if (load) od <= bc_iss ? {lat[RQW-1:68], cur, lat[35:0]} : u_req_data;
    if (bc_acc) lat <= u_req_data;
    if (loc_acc) ld <= lr;
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin ov <= 1'b0; lv <= 1'b0; bc <= 1'b0; mask <= NMASK; sm <= '0; cur <= '0; acc <= '0; end
    else begin
      if (load) ov <= 1'b1; else if (ov && d_req_ready) ov <= 1'b0;
      if (loc_acc) lv <= 1'b1; else if (lv && u_resp_ready) lv <= 1'b0;
      if (loc_acc && uwe && is_lo) mask[31:0] <= ((mask[31:0] & ~bm) | (u_req_data[35:4] & bm)) & NMASK[31:0];
      if (loc_acc && uwe && is_hi) mask[63:32] <= ((mask[63:32] & ~bm) | (u_req_data[35:4] & bm)) & NMASK[63:32];
      if (bc_acc) begin bc <= 1'b1; sm <= mask & NMASK; cur <= PE0 + rel; end
      else if (bc_iss || bc_skip) begin
        sm <= sm >> 1; cur <= cur + STR;
        if (bc_iss && bc_last) bc <= 1'b0;
      end
      if (d_resp_valid && d_resp_ready && mem) acc <= last ? 2'b00 : (acc | d_resp_data[33:32]);
    end
  end
endmodule
