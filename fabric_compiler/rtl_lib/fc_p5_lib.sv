// fabric-compiler Phase 5A library (hand-written, generic): external regions + coalescing memory windows.
// Both attach to the internal request/response streams (see fc_soc_lib.sv) after the block queue / CDC FIFO,
// so OT depth, CDC, permissions and power isolation apply unchanged.

// External region: internal stream -> clean valid/ready request + in-order response port.
module fc_ext_region #(parameter int AW = 2) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  output logic ext_req_valid, input logic ext_req_ready, output logic ext_req_write,
  output logic [31:0] ext_req_addr, output logic [31:0] ext_req_wdata, output logic [3:0] ext_req_wstrb,
  input  logic ext_resp_valid, output logic ext_resp_ready, input logic [31:0] ext_resp_rdata, input logic ext_resp_err
);
  logic wf_ir, wf_ov, wf_q;
  assign ext_req_valid = req_valid && wf_ir;
  assign req_ready = ext_req_ready && wf_ir;
  assign ext_req_write = req_data[68]; assign ext_req_addr = req_data[67:36];
  assign ext_req_wdata = req_data[35:4]; assign ext_req_wstrb = req_data[3:0];
  // remembers the direction of each accepted request so the response carries it (in-order)
  fc_fifo #(.W(1), .AW(AW)) u_wf (.clk(clk), .rst_n(rst_n), .in_valid(req_valid && req_ready), .in_ready(wf_ir), .in_data(req_data[68]),
    .out_valid(wf_ov), .out_ready(resp_valid && resp_ready), .out_data(wf_q));
  assign resp_valid = ext_resp_valid && wf_ov;
  assign ext_resp_ready = resp_ready && wf_ov;
  assign resp_data = {wf_q, ext_resp_err ? 2'b10 : 2'b00, wf_q ? 32'd0 : ext_resp_rdata};
endmodule

// Memory window with arbitrary entry width and STRIDE-byte (64-bit aligned) entries, plus wide-entry
// access coalescing. POLICY: 0 on_last_word, 1 explicit_flush, 2 always_rmw, 3 write_through (no coalescing).
// Entry i sub-word s (32-bit) lives at byte offset i*STRIDE + 4*s; sub-words at/above NSUB read 0, ignore writes.
// Control word at CTRL_OFF: write bit0 = flush (commit) the staged entry, bit1 = clear ABANDONED;
// read = {dirty [31], abandoned [30], 14'b0, staged index}.
//
// Phase 6: 2 GHz pipeline + read/write conflict resolution (needs fc_skid from fc_asic_lib.sv).
//   P0 input elastic buffer (req_ready is a flop) -> A: address decode (reciprocal-multiply entry / sub-word index)
//   -> B: lane decode (one-hot sub-word, byte mask) -> EX: one in-order execute stage that owns the staging buffer,
//   the read cache and the SRAM port -> output elastic buffer (resp_ready never reaches EX combinationally).
//   SRAM port outputs (mem_wr_en / mem_rd_en / addr / wdata / wmask) are registered.
// Conflict rules (all enforced in EX, which executes requests strictly in arrival order):
//   * single port: EX issues at most one SRAM operation per cycle (flush > fill > commit), so mem_wr_en && mem_rd_en
//     is never true (checked below in simulation; safe for single- and dual-port macros alike).
//   * RAW: a read of the entry that is dirty in the staging buffer and not in the read cache first flushes the staged
//     bytes (masked SRAM write), then fills; the fill therefore sees every earlier write, partial words included.
//     A read that hits the read cache is answered from it: the cache is write-updated (below), so it already holds
//     the staged bytes merged over the SRAM bytes.
//   * WAR / stale cache: every accepted write to the cached entry merges its bytes into the read cache in the same
//     cycle (write-update); always_rmw writes go through the cache. Requests behind a fill wait (EX stalls while a
//     fill is outstanding), so no write can overtake a read in flight and no read can see a half-written entry.
//   * same-cycle AW/W vs AR arbitration happens where the two channels meet (fc_bus_axi4lite_s RWP); this module
//     receives one ordered stream.
// HW port (HW_PORT = 1): a second, hardware-side request interface (entry-wide, byte strobes; reads return one
// hw_resp beat, writes are posted). EX serves exactly one owner per cycle (HW or SW), so there is still at most one
// SRAM access per cycle. HW_PRIO: 0 hw_priority, 1 sw_priority, 2 round_robin (alternate when both can proceed).
// A side that cannot proceed (its response buffer is full) does not block the other. Coherence:
//   * HW access (read or write) to the entry staged dirty by SW: the SW staging buffer is flushed first (HW waits,
//     hw_req_ready falls once its input buffer is full), so HW reads see SW's bytes and later HW writes win.
//   * HW write to the entry in SW's read cache invalidates it (SW refetches the HW-written data).
//   * One SRAM read is outstanding at a time across both sides, so no write can land between a fill and its data.
// Backpressure: hw_req_ready / req_ready are flops of the input buffers; hw_resp_ready = 0 stops HW reads from
// being issued (data always has a slot when it returns); resp_ready = 0 stops SW requests from executing.
// Zero-bubble: one sub-word write per cycle is accepted and on_last_word commits the merged entry with the last
// sub-word; read hits on the cached entry stream one per cycle. Latency: request -> response 4 cycles on a hit.
// Phase 7A entry atomicity (ATOM = 1; the compiler's default for memories with hw_port): the staging buffer is never flushed
// early (no HW-conflict or RAW flush, no entry-switch flush), so HW only ever sees whole entries. POLICY 0 commits on
// the last sub-word, POLICY 1 (shadow) only on a control write with bit0. Writing a different entry while one is
// partially staged abandons the partial bytes and sets ABANDONED (ctrl bit 30). SW reads return committed data
// (the read cache is invalidated, not write-updated). ATOM = 0 is the old allow_partial behaviour.
// Starvation bound (MSC > 0, HW_PRIO 0 or 1): once the losing side has waited MSC cycles it is granted next
// (one grant): under 100% traffic on the favoured side the wait is <= MSC cycles (<= MSC + 2 while that side reads).
module fc_mem_coalesce #(parameter int WIDTH = 100, parameter int ENTRIES = 16, parameter int STRIDE = 16,
                         parameter int POLICY = 0, parameter int CTRL_OFF = 256,
                         parameter bit HW_PORT = 1'b0, parameter int HW_PRIO = 0,
                         parameter bit ATOM = 1'b0, parameter int MSC = 0,
                         parameter int NBY = (WIDTH + 7) / 8,
                         parameter int IW = (ENTRIES > 1) ? $clog2(ENTRIES) : 1) (
  input  logic clk, input logic rst_n,
  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data,
  output logic mem_wr_en, output logic mem_rd_en, output logic [IW-1:0] mem_addr,
  output logic [WIDTH-1:0] mem_wdata, output logic [WIDTH-1:0] mem_wmask,
  input  logic [WIDTH-1:0] mem_rdata, input logic mem_rvalid,
  // hardware-side port (tie hw_req_valid = 0 / hw_resp_ready = 1 when HW_PORT = 0)
  input  logic hw_req_valid, output logic hw_req_ready, input logic hw_req_write, input logic [IW-1:0] hw_req_addr,
  input  logic [WIDTH-1:0] hw_req_wdata, input logic [NBY-1:0] hw_req_wstrb,
  output logic hw_resp_valid, input logic hw_resp_ready, output logic [WIDTH-1:0] hw_resp_rdata
);
  localparam int NSUB = (WIDTH + 31) / 32;
  localparam int SW = NSUB * 32;
  localparam int SB = (NSUB > 1) ? $clog2(NSUB) : 1;
  localparam logic [SW-1:0] VMASK = {{(SW-WIDTH){1'b0}}, {WIDTH{1'b1}}};
  // ---------------- P0: input elastic buffer ----------------
  logic p0_v, p0_r; logic [68:0] p0_d;
  fc_skid #(.W(69)) u_in (.clk(clk), .rst_n(rst_n), .in_valid(req_valid), .in_ready(req_ready), .in_data(req_data),
                          .out_valid(p0_v), .out_ready(p0_r), .out_data(p0_d));
  // ---------------- A: address decode ----------------
  logic we, in_arr, is_ctrl, sub_ok; logic [31:0] addr, wdata; logic [3:0] strb;
  assign we = p0_d[68]; assign addr = p0_d[67:36]; assign wdata = p0_d[35:4]; assign strb = p0_d[3:0];
  logic [31:0] ent32, sub32;
  assign in_arr = addr < 32'(ENTRIES * STRIDE);
  assign is_ctrl = addr == 32'(CTRL_OFF);
  // Divider-free index (Phase 5B): STRIDE = 8*K. ent = floor((addr>>3) / K) by multiply-by-reciprocal
  // (Granlund-Montgomery: MAG = ceil(2^S / K), S = NX + ceil(log2 K), exact for every x < 2^NX); power-of-2 K is a shift.
  localparam int K = STRIDE / 8;
  localparam int NX = $clog2(ENTRIES * K + 1);
  localparam int LK = (K > 1) ? $clog2(K) : 0;
  localparam int S = NX + LK;
  localparam logic [63:0] MAG = ((64'd1 << S) + 64'(K) - 64'd1) / 64'(K);
  logic [63:0] xq, prod, rem;
  assign xq = 64'(addr[31:3]) & ((64'd1 << NX) - 64'd1);
  assign prod = (xq * MAG) >> S;
  assign rem = xq - prod * 64'(K);
  assign ent32 = prod[31:0];
  assign sub32 = {rem[29:0], addr[2], 1'b0} >> 1;
  assign sub_ok = in_arr && (sub32 < 32'(NSUB)) && (addr[1:0] == 2'b00);
  localparam int WA = 1 + 32 + 4 + IW + SB + 3;
  logic a_v, a_r; logic [WA-1:0] a_d;
  fc_skid #(.W(WA)) u_a (.clk(clk), .rst_n(rst_n), .in_valid(p0_v), .in_ready(p0_r),
                         .in_data({we, wdata, strb, ent32[IW-1:0], sub32[SB-1:0], sub_ok, in_arr, is_ctrl}),
                         .out_valid(a_v), .out_ready(a_r), .out_data(a_d));
  // ---------------- B: lane decode ----------------
  logic a_we, a_ok, a_arr, a_ctrl; logic [31:0] a_wd; logic [3:0] a_strb; logic [IW-1:0] a_ent; logic [SB-1:0] a_sub;
  assign {a_we, a_wd, a_strb, a_ent, a_sub, a_ok, a_arr, a_ctrl} = a_d;
  logic [NSUB-1:0] a_oh; logic [SW-1:0] a_bm;
  always_comb begin
    for (int s = 0; s < NSUB; s++) begin
      a_oh[s] = a_sub == SB'(s);
      for (int b = 0; b < 4; b++) a_bm[32*s + 8*b +: 8] = {8{a_oh[s] && a_strb[b]}};
    end
    a_bm = a_bm & VMASK;
  end
  // pre-decoded single-bit request classes (keep them off the EX decision path)
  logic a_wrok, a_rdok, a_flctl, a_last;
  assign a_wrok = a_we && a_ok; assign a_rdok = !a_we && a_ok; assign a_flctl = a_ctrl && a_we && a_wd[0]; assign a_last = a_oh[NSUB-1];
  localparam int WB = 1 + 32 + IW + NSUB + 3 + 4 + SW;
  logic b_v, go; logic [WB-1:0] b_d;
  fc_skid #(.W(WB)) u_b (.clk(clk), .rst_n(rst_n), .in_valid(a_v), .in_ready(a_r),
                         .in_data({a_we, a_wd, a_ent, a_oh, a_ok, a_arr, a_ctrl, a_wrok, a_rdok, a_flctl, a_last, a_bm}),
                         .out_valid(b_v), .out_ready(go), .out_data(b_d));
  // ---------------- EX: D (decide: narrow state only) -> X (apply: wide data, from flops) ----------------
  logic x_we, x_ok, x_arr, x_ctrl, x_wrok, x_rdok, x_flctl, last_sub; logic [31:0] x_wd; logic [IW-1:0] x_ent;
  logic [NSUB-1:0] x_oh; logic [SW-1:0] x_bm, x_wsh;
  assign {x_we, x_wd, x_ent, x_oh, x_ok, x_arr, x_ctrl, x_wrok, x_rdok, x_flctl, last_sub, x_bm} = b_d;
  assign x_wsh = {NSUB{x_wd}};   // the write word replicated in every lane; x_bm selects the lane
  logic [SW-1:0] stg, dirty, rc; logic [IW-1:0] stg_idx, rc_idx; logic stg_dirty, rc_valid, filling;
  // ---- HW port: input buffer (flop-direct hw_req_ready) and response buffer ----
  localparam int WH = 1 + IW + WIDTH + NBY;
  logic rv_fill, rv_hw; logic [WIDTH-1:0] rd_q;
  always_ff @(posedge clk) rd_q <= mem_rdata;   // registered SRAM read data (no enable)
  logic h_v, h_pop, h_we, h_oir, hw_filling; logic [IW-1:0] h_ent; logic [WIDTH-1:0] h_wd; logic [NBY-1:0] h_st;
  if (HW_PORT) begin : g_hw
    logic [WH-1:0] h_d;
    fc_skid #(.W(WH)) u_hin (.clk(clk), .rst_n(rst_n), .in_valid(hw_req_valid), .in_ready(hw_req_ready),
                             .in_data({hw_req_write, hw_req_addr, hw_req_wdata, hw_req_wstrb}),
                             .out_valid(h_v), .out_ready(h_pop), .out_data(h_d));
    assign {h_we, h_ent, h_wd, h_st} = h_d;
    fc_skid #(.W(WIDTH)) u_hout (.clk(clk), .rst_n(rst_n), .in_valid(rv_hw), .in_ready(h_oir), .in_data(rd_q),
                                 .out_valid(hw_resp_valid), .out_ready(hw_resp_ready), .out_data(hw_resp_rdata));
  end else begin : g_nohw
    assign h_v = 1'b0; assign h_we = 1'b0; assign h_ent = '0; assign h_wd = '0; assign h_st = '0; assign h_oir = 1'b0;
    assign hw_req_ready = 1'b0; assign hw_resp_valid = 1'b0; assign hw_resp_rdata = '0;
  end
  // response FIFO (4 entries); ocnt counts entries plus the push still in X, so D only decides when X can push
  logic [2:0] ocnt; logic o_room, o_ir_unused; logic r_push; logic [34:0] resp_n;
  assign o_room = !ocnt[2];
  logic [2:0] ocnt_g, ocnt_n;   // next ocnt with / without a push, computed in parallel with go
  assign ocnt_n = ocnt - 3'(resp_valid && resp_ready);
  assign ocnt_g = ocnt_n + 3'd1;
  logic match_stg, hit, need_flush, need_fill, busy, hw_conf, hw_can, sw_can, pick_hw, sw_sel, last_sw, hw_wr, hw_rd;
  assign match_stg = stg_idx == x_ent;
  assign hit = rc_valid && (rc_idx == x_ent);
  always_comb begin
    need_flush = stg_dirty && b_v && ((!ATOM && x_wrok && !match_stg) ||   // write to another entry: drain staging first
                                       (!ATOM && x_rdok && match_stg && !hit) || // RAW: read of a dirty staged entry
                                       x_flctl);                        // explicit flush
    need_fill = b_v && (POLICY == 2 ? x_ok : x_rdok) && !hit;
  end
  // owner arbitration: one of HW / SW per cycle, never while a read is outstanding
  assign busy = filling || hw_filling;
  assign hw_conf = !ATOM && stg_dirty && (stg_idx == h_ent);     // HW touches the SW-dirty staged entry: flush first (ATOM: never)
  assign hw_can = h_v && (hw_conf || h_we || h_oir);
  assign sw_can = b_v && (need_flush || need_fill || o_room);
  // pick_hw / go are written out per priority mode so go never chains through pick_hw (timing; same function as
  // go = sw_ok && !busy && !pick_hw).
  logic sw_ok;
  assign sw_ok = b_v && !need_flush && !need_fill && o_room;
  // Phase 7A starvation bound: boost (a flop) = the lower-priority side has waited MSC cycles -> it wins the next grant.
  logic boost;
  assign pick_hw = !busy && hw_can && (HW_PRIO == 0 ? !(boost && sw_can) : HW_PRIO == 1 ? (!sw_can || boost) : (!sw_can || last_sw));
  assign sw_sel = !busy && !pick_hw;
  assign hw_wr = pick_hw && !hw_conf && h_we;
  assign hw_rd = pick_hw && !hw_conf && !h_we;
  assign h_pop = hw_wr || hw_rd;
  assign go = !busy && sw_ok && (HW_PRIO == 0 ? (!hw_can || boost) : HW_PRIO == 1 ? !(boost && hw_can) : (!hw_can || !last_sw));
  logic issue_rd_sw, commit, flush_op, stage_w, rc_upd;
  assign flush_op = (sw_sel && need_flush) || (pick_hw && hw_conf);
  assign issue_rd_sw = sw_sel && !need_flush && need_fill;
  assign commit = go && x_wrok && (POLICY == 3 || POLICY == 2 || (POLICY == 0 && last_sub));
  assign stage_w = go && x_wrok && (POLICY == 0 || POLICY == 1) && !commit;
  assign rc_upd = !ATOM && go && x_wrok && hit;   // ATOM: a SW write invalidates the cached (committed) copy instead
  // X registers: action bits (narrow, reset) + unconditional copies of the request fields (wide, no enable)
  logic xa_flush, xa_commit, xa_stage, xa_merge, xa_rcupd, xa_hwwr, xa_rd, xa_resp;
  logic [IW-1:0] xa_addr; logic [SW-1:0] xq_bm, xq_wsh, xq_hwd, xq_hwm; logic [NSUB-1:0] xq_oh;
  logic xq_we, xq_ok, xq_arr, xq_ctrl, xq_sd, xq_abn, abn; logic [IW-1:0] xq_si;
  always_ff @(posedge clk) begin
    xq_bm <= x_bm; xq_wsh <= x_wsh; xq_oh <= x_oh; xq_we <= x_we; xq_ok <= x_ok; xq_arr <= x_arr; xq_ctrl <= x_ctrl;
    xq_sd <= stg_dirty; xq_si <= stg_idx; xq_abn <= abn;
    xq_hwd <= '0; xq_hwm <= '0;
    xq_hwd[WIDTH-1:0] <= h_wd;
    for (int i = 0; i < WIDTH; i++) xq_hwm[i] <= h_st[i / 8];
    xa_addr <= flush_op ? stg_idx : (pick_hw ? h_ent : x_ent);
  end
  // X: wide datapath (every select below is a flop)
  logic [SW-1:0] merged_stg, merged_rc, new_dirty, wd_n, wm_n;
  assign merged_stg = (stg & ~xq_bm) | (xq_wsh & xq_bm);
  assign merged_rc = (rc & ~xq_bm) | (xq_wsh & xq_bm);
  assign new_dirty = (xa_merge ? dirty : '0) | xq_bm;
  always_comb begin
    if (xa_flush) begin wd_n = stg; wm_n = dirty; end
    else if (xa_hwwr) begin wd_n = xq_hwd; wm_n = xq_hwm; end
    else if (POLICY == 2) begin wd_n = merged_rc; wm_n = VMASK; end
    else if (POLICY == 3) begin wd_n = xq_wsh; wm_n = xq_bm; end
    else begin wd_n = merged_stg; wm_n = new_dirty; end
  end
  logic [31:0] rword;
  always_comb begin
    rword = '0;
    for (int s = 0; s < NSUB; s++) if (xq_oh[s]) rword = rword | rc[32*s +: 32];
  end
  always_comb begin
    if (xq_we) resp_n = {1'b1, (xq_ok || xq_ctrl || xq_arr) ? 2'b00 : 2'b10, 32'd0};
    else if (xq_ctrl) resp_n = {1'b0, 2'b00, xq_sd, xq_abn, 14'd0, 16'(xq_si)};
    else if (xq_ok) resp_n = {1'b0, 2'b00, rword};
    else resp_n = {1'b0, xq_arr ? 2'b00 : 2'b10, 32'd0};
  end
  assign r_push = xa_resp;
  fc_fifo #(.W(35), .AW(2)) u_out (.clk(clk), .rst_n(rst_n), .in_valid(r_push), .in_ready(o_ir_unused), .in_data(resp_n),
                                   .out_valid(resp_valid), .out_ready(resp_ready), .out_data(resp_data));
  // SRAM port registers (data loaded every cycle: no enable fan-out; only the strobes are qualified)
  logic [SW-1:0] mwd_q, mwm_q;
  always_ff @(posedge clk) begin
    mwd_q <= wd_n; mwm_q <= wm_n; mem_addr <= xa_addr;
  end
  assign mem_wdata = mwd_q[WIDTH-1:0];
  assign mem_wmask = mwm_q[WIDTH-1:0];
  always_ff @(posedge clk) begin   // wide state: written only by X (action flops)
    if (xa_stage) stg <= merged_stg;
    if (xa_rcupd) rc <= merged_rc;                                   // write-update keeps the cache coherent
    else if (rv_fill) rc <= {{(SW-WIDTH){1'b0}}, rd_q};
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      dirty <= '0; mem_wr_en <= 1'b0; mem_rd_en <= 1'b0; rv_fill <= 1'b0; rv_hw <= 1'b0;
      xa_flush <= 1'b0; xa_commit <= 1'b0; xa_stage <= 1'b0; xa_merge <= 1'b0; xa_rcupd <= 1'b0; xa_hwwr <= 1'b0; xa_rd <= 1'b0; xa_resp <= 1'b0;
      stg_idx <= '0; stg_dirty <= 1'b0; rc_idx <= '0; rc_valid <= 1'b0; filling <= 1'b0; hw_filling <= 1'b0; last_sw <= 1'b0; ocnt <= '0;
      abn <= 1'b0;
    end else begin
      // D -> X action bits
      xa_flush <= flush_op; xa_commit <= commit; xa_stage <= stage_w; xa_merge <= match_stg && stg_dirty; xa_rcupd <= rc_upd;
      xa_hwwr <= hw_wr; xa_rd <= issue_rd_sw || hw_rd; xa_resp <= go;
      // X -> SRAM strobes
      mem_wr_en <= xa_flush || xa_commit || xa_hwwr;
      mem_rd_en <= xa_rd;
      rv_fill <= filling && mem_rvalid;      // SRAM read return is registered (rd_q) before it loads rc / the HW response
      rv_hw <= hw_filling && mem_rvalid;
      if (xa_flush || xa_commit) dirty <= '0; else if (xa_stage) dirty <= new_dirty;
      // D: narrow state
      ocnt <= go ? ocnt_g : ocnt_n;
      if (pick_hw) last_sw <= 1'b0; else if (sw_sel && sw_can) last_sw <= 1'b1;
      if (flush_op || commit) stg_dirty <= 1'b0;
      if (stage_w) begin stg_idx <= x_ent; stg_dirty <= 1'b1; end
      if (hw_rd) hw_filling <= 1'b1;
      if (rv_hw) hw_filling <= 1'b0;
      if (issue_rd_sw) begin filling <= 1'b1; rc_idx <= x_ent; rc_valid <= 1'b0; end
      if (rv_fill) begin filling <= 1'b0; rc_valid <= 1'b1; end
      if (hw_wr && rc_idx == h_ent) rc_valid <= 1'b0;              // HW write invalidates SW's cached copy
      if (go && x_rdok && POLICY == 3) rc_valid <= 1'b0;           // write_through: no read caching
      // Phase 7A entry atomicity (ATOM): HW reads / SW entry switches never flush a partial entry; a SW write to the
      // cached entry or an explicit commit of it drops the cached copy; replacing a partial entry sets ABANDONED.
      if (ATOM && go && x_wrok && hit) rc_valid <= 1'b0;
      if (ATOM && flush_op && rc_idx == stg_idx) rc_valid <= 1'b0;
      if (ATOM && go && x_wrok && stg_dirty && !match_stg) abn <= 1'b1;
      else if (go && x_ctrl && x_we && x_wd[1]) abn <= 1'b0;
    end
  end
  if (MSC > 0 && HW_PRIO != 2) begin : g_msc
    logic lo_pend, lo_srv; logic [15:0] stc;
    assign lo_pend = (HW_PRIO == 0) ? b_v : h_v;
    assign lo_srv = (HW_PRIO == 0) ? (sw_sel && sw_can) : pick_hw;
    always_ff @(posedge clk or negedge rst_n) begin
      if (!rst_n) begin stc <= '0; boost <= 1'b0; end
      else if (!lo_pend || lo_srv) begin stc <= '0; boost <= 1'b0; end
      else begin
        if (stc != 16'hffff) stc <= stc + 1'b1;
        boost <= 32'(stc) + 32'd1 >= 32'(MSC);
      end
    end
  end else begin : g_nomsc
    assign boost = 1'b0;
  end
`ifndef SYNTHESIS
  // Single-port SRAM safety: a write and a read are never issued in the same cycle.
  always @(posedge clk) if (mem_wr_en && mem_rd_en) $error("fc_mem_coalesce: SRAM port collision (mem_wr_en && mem_rd_en)");
`endif
endmodule
