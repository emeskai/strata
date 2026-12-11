// fabric-compiler Phase 7C library (hand-written, generic; no project-specific content).
// fc_soft_rst_ctrl  per-block soft (warm) reset with drain-before-reset (fabric clock domain)
// fc_mem_core       fc_mem_coalesce + SECDED error handling / ECC CSRs + SRAM sleep control

// Sits between the fabric target port of one block and the block's request/response queues.
// RUN: pass-through; pend counts requests accepted into the block whose response has not left it yet.
// req (1-cycle pulse) -> DRAIN: new requests are held (backpressure, not dropped) until pend == 0
// -> RST: warm_rst_n low for RC cycles (the cold reset of the queues / CDC logic is untouched) -> RUN, done = 1
// (done clears on the next request). test_mode (DFT) forces warm_rst_n high so ATPG controls reset from the pin.
module fc_soft_rst_ctrl #(parameter int CW = 8, parameter int RC = 4) (
  input  logic clk, input logic rst_n, input logic test_mode, input logic req,
  input  logic u_req_valid, output logic u_req_ready, input logic [68:0] u_req_data,
  output logic u_resp_valid, input logic u_resp_ready, output logic [34:0] u_resp_data,
  output logic d_req_valid, input logic d_req_ready, output logic [68:0] d_req_data,
  input  logic d_resp_valid, output logic d_resp_ready, input logic [34:0] d_resp_data,
  output logic warm_rst_n, output logic busy, output logic done
);
  localparam logic [1:0] RUN = 2'd0, DRAIN = 2'd1, RST = 2'd2;
  logic [1:0] st; logic [3:0] rc; logic wr_q, open; logic [CW-1:0] pend; logic [15:0] dcyc, drain_cycles;
  assign open = (st == RUN) && !req;
  assign d_req_valid = u_req_valid && open;
  assign u_req_ready = d_req_ready && open;
  assign d_req_data = u_req_data;
  assign u_resp_valid = d_resp_valid; assign d_resp_ready = u_resp_ready; assign u_resp_data = d_resp_data;
  assign busy = st != RUN;
  assign warm_rst_n = wr_q || test_mode;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin st <= RUN; rc <= '0; wr_q <= 1'b1; pend <= '0; done <= 1'b0; dcyc <= '0; drain_cycles <= '0; end
    else begin
      pend <= pend + CW'(d_req_valid && d_req_ready) - CW'(d_resp_valid && d_resp_ready);
      case (st)
        RUN: if (req) begin st <= DRAIN; done <= 1'b0; dcyc <= '0; end
        DRAIN: begin
          if (dcyc != 16'hffff) dcyc <= dcyc + 16'd1;
          if (pend == '0) begin st <= RST; wr_q <= 1'b0; rc <= 4'(RC - 1); drain_cycles <= dcyc; end
        end
        default: begin
          if (rc == '0) begin st <= RUN; wr_q <= 1'b1; done <= 1'b1; end
          else rc <= rc - 4'd1;
        end
      endcase
    end
  end
endmodule

// Phase 7C memory core: fc_mem_coalesce (left unchanged, so older specs stay byte-identical) plus
//  * ECCW: the SRAM side goes through fc_sram_ecc. A double-bit error on a SW fill marks the cached entry: SW reads of it
//    answer SLVERR. Single-bit errors are corrected by fc_sram_ecc and counted. SW writes with a partial strobe -> SLVERR.
//    CTRL+4 ECC_INJ (bit0 SBE, bit1 DBE: armed until the next SRAM write), CTRL+8 SBE_COUNT (saturating, write clears),
//    CTRL+12 ECC_STATUS (bit0 SBE, bit1 DBE, sticky, write-1-to-clear) = sbe_irq / dbe_irq (level).
//  * SLP: CTRL+16 MEM_PWR mode 0 ON, 1 LS (automatic light sleep when idle; a request wakes the macro: WAKE cycles),
//    2 DSLP, 3 SD (array unreachable: SW array access -> SLVERR, HW requests wait; leaving DSLP/SD waits WAKE+2 cycles;
//    SD invalidates the read cache). mem_dslp / mem_sd follow the mode through the SRAM strobe pipeline.
module fc_mem_core #(parameter int WIDTH = 100, parameter int ENTRIES = 16, parameter int STRIDE = 16,
                         parameter int POLICY = 0, parameter int CTRL_OFF = 256,
                         parameter bit HW_PORT = 1'b0, parameter int HW_PRIO = 0,
                         parameter bit ATOM = 1'b0, parameter int MSC = 0,
                         parameter bit ECCW = 1'b0, parameter bit SLP = 1'b0, parameter int WAKE = 2, parameter int PT = 0,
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
  output logic hw_resp_valid, input logic hw_resp_ready, output logic [WIDTH-1:0] hw_resp_rdata,
  // Phase 7C: ECC status from fc_sram_ecc (valid with mem_rvalid), injection, IRQs, SRAM sleep pins
  input  logic mem_rsbe, input logic mem_rdbe, output logic inj_sbe, output logic inj_dbe,
  output logic sbe_irq, output logic dbe_irq, output logic mem_ls, output logic mem_dslp, output logic mem_sd,
  // Phase 7C second SRAM channel (PT 1 = 1R1W: channel A writes only, B reads only; PT 2 = 2RW: A = SW, B = HW). PT 0: unused.
  output logic mem_b_wr_en, output logic mem_b_rd_en, output logic [IW-1:0] mem_b_addr,
  output logic [WIDTH-1:0] mem_b_wdata, output logic [WIDTH-1:0] mem_b_wmask,
  input  logic [WIDTH-1:0] mem_b_rdata, input logic mem_b_rvalid, input logic mem_b_rsbe, input logic mem_b_rdbe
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
  logic [2:0] csel; logic ebad;   // Phase 7C: 0 CTRL, 1 ECC_INJ, 2 SBE_COUNT, 3 ECC_STATUS, 4 MEM_PWR
  logic [31:0] coff;
  assign coff = addr - 32'(CTRL_OFF);
  assign csel = coff[4:2];
  assign is_ctrl = (addr >= 32'(CTRL_OFF)) && (addr <= 32'(CTRL_OFF + 16)) && (addr[1:0] == 2'b00);
  assign ebad = ECCW && we && (strb != 4'hf);   // ECC: a partial 32-bit lane write would break the code -> SLVERR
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
  assign sub_ok = in_arr && !ebad && (sub32 < 32'(NSUB)) && (addr[1:0] == 2'b00);
  localparam int WA = 3 + 1 + 32 + 4 + IW + SB + 3;
  logic a_v, a_r; logic [WA-1:0] a_d;
  fc_skid #(.W(WA)) u_a (.clk(clk), .rst_n(rst_n), .in_valid(p0_v), .in_ready(p0_r),
                         .in_data({csel, we, wdata, strb, ent32[IW-1:0], sub32[SB-1:0], sub_ok, in_arr && !ebad, is_ctrl}),
                         .out_valid(a_v), .out_ready(a_r), .out_data(a_d));
  // ---------------- B: lane decode ----------------
  logic [2:0] a_csel; logic a_we, a_ok, a_arr, a_ctrl; logic [31:0] a_wd; logic [3:0] a_strb; logic [IW-1:0] a_ent; logic [SB-1:0] a_sub;
  assign {a_csel, a_we, a_wd, a_strb, a_ent, a_sub, a_ok, a_arr, a_ctrl} = a_d;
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
  assign a_wrok = a_we && a_ok; assign a_rdok = !a_we && a_ok; assign a_flctl = a_ctrl && (a_csel == 3'd0) && a_we && a_wd[0]; assign a_last = a_oh[NSUB-1];
  localparam int WB = 3 + 1 + 32 + IW + NSUB + 3 + 4 + SW;
  logic b_v, go; logic [WB-1:0] b_d;
  fc_skid #(.W(WB)) u_b (.clk(clk), .rst_n(rst_n), .in_valid(a_v), .in_ready(a_r),
                         .in_data({a_csel, a_we, a_wd, a_ent, a_oh, a_ok, a_arr, a_ctrl, a_wrok, a_rdok, a_flctl, a_last, a_bm}),
                         .out_valid(b_v), .out_ready(go), .out_data(b_d));
  // ---------------- EX: D (decide: narrow state only) -> X (apply: wide data, from flops) ----------------
  logic [2:0] x_csel; logic x_we, x_ok, x_arr, x_ctrl, x_wrok, x_rdok, x_flctl, last_sub;
  logic r_ok, r_arr, r_wrok, r_rdok, r_flctl, dead;
  logic [1:0] inj_arm, est, pmode; logic [15:0] sbe_cnt; logic rc_err, sbe_q, dbe_q; logic [31:0] x_wd; logic [IW-1:0] x_ent;
  logic [NSUB-1:0] x_oh; logic [SW-1:0] x_bm, x_wsh;
  assign {x_csel, x_we, x_wd, x_ent, x_oh, r_ok, r_arr, x_ctrl, r_wrok, r_rdok, r_flctl, last_sub, x_bm} = b_d;
  // Phase 7C sleep: in DSLP / SD the array is unreachable: SW array accesses answer SLVERR (no SRAM access), HW waits
  assign x_ok = r_ok && !dead; assign x_arr = r_arr && !dead; assign x_wrok = r_wrok && !dead; assign x_rdok = r_rdok && !dead; assign x_flctl = r_flctl && !dead;
  assign x_wsh = {NSUB{x_wd}};   // the write word replicated in every lane; x_bm selects the lane
  logic [SW-1:0] stg, dirty, rc; logic [IW-1:0] stg_idx, rc_idx; logic stg_dirty, rc_valid, filling;
  // ---- HW port: input buffer (flop-direct hw_req_ready) and response buffer ----
  localparam int WH = 1 + IW + WIDTH + NBY;
  logic rv_fill, rv_hw; logic [WIDTH-1:0] rd_q;
  logic [WIDTH-1:0] rd_qb; logic dbe_sw_q, rv_a, rv_b;
  always_ff @(posedge clk) begin   // registered read data (no enable)
    rd_q <= (PT == 1) ? mem_b_rdata : mem_rdata; rd_qb <= mem_b_rdata;
    sbe_q <= (mem_rsbe && mem_rvalid) || (mem_b_rsbe && mem_b_rvalid); dbe_q <= (mem_rdbe && mem_rvalid) || (mem_b_rdbe && mem_b_rvalid);
    dbe_sw_q <= (PT == 1) ? (mem_b_rdbe && mem_b_rvalid) : (mem_rdbe && mem_rvalid);
  end
  assign rv_a = (PT == 1) ? mem_b_rvalid : mem_rvalid;   // channel that returns SW fills
  assign rv_b = (PT == 0) ? mem_rvalid : mem_b_rvalid;   // channel that returns HW reads
  logic h_v, h_pop, h_we, h_oir, hw_filling; logic [IW-1:0] h_ent; logic [WIDTH-1:0] h_wd; logic [NBY-1:0] h_st;
  if (HW_PORT) begin : g_hw
    logic [WH-1:0] h_d;
    fc_skid #(.W(WH)) u_hin (.clk(clk), .rst_n(rst_n), .in_valid(hw_req_valid), .in_ready(hw_req_ready),
                             .in_data({hw_req_write, hw_req_addr, hw_req_wdata, hw_req_wstrb}),
                             .out_valid(h_v), .out_ready(h_pop), .out_data(h_d));
    assign {h_we, h_ent, h_wd, h_st} = h_d;
    fc_skid #(.W(WIDTH)) u_hout (.clk(clk), .rst_n(rst_n), .in_valid(rv_hw), .in_ready(h_oir), .in_data((PT == 2) ? rd_qb : rd_q),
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
  logic slp_busy;
  assign busy = filling || hw_filling || slp_busy;
  assign hw_conf = !ATOM && stg_dirty && (stg_idx == h_ent);     // HW touches the SW-dirty staged entry: flush first (ATOM: never)
  assign hw_can = h_v && !dead && (hw_conf || h_we || h_oir);
  assign sw_can = b_v && (need_flush || need_fill || o_room);
  // pick_hw / go are written out per priority mode so go never chains through pick_hw (timing; same function as
  // go = sw_ok && !busy && !pick_hw).
  logic sw_ok;
  assign sw_ok = b_v && !need_flush && !need_fill && o_room;
  // Phase 7A starvation bound: boost (a flop) = the lower-priority side has waited MSC cycles -> it wins the next grant.
  logic boost;
  logic issue_rd_sw, commit, flush_op, stage_w, rc_upd;
  logic sw_w, sw_r, hw_w, hw_r, sw_free, hw_free, rport, cwr, crd, hw_wins, sw_wgo, sw_rd0, hw_rd0, commit_c;
  logic [IW-1:0] sw_wa;
  if (PT == 0) begin : g_1p
  assign pick_hw = !busy && hw_can && (HW_PRIO == 0 ? !(boost && sw_can) : HW_PRIO == 1 ? (!sw_can || boost) : (!sw_can || last_sw));
  assign sw_sel = !busy && !pick_hw;
  assign hw_wr = pick_hw && !hw_conf && h_we;
  assign hw_rd = pick_hw && !hw_conf && !h_we;
  assign h_pop = hw_wr || hw_rd;
  assign go = !busy && sw_ok && (HW_PRIO == 0 ? (!hw_can || boost) : HW_PRIO == 1 ? !(boost && hw_can) : (!hw_can || !last_sw));
  assign flush_op = (sw_sel && need_flush) || (pick_hw && hw_conf);
  assign issue_rd_sw = sw_sel && !need_flush && need_fill;
    assign {sw_w, sw_r, hw_w, hw_r, sw_free, hw_free, rport, cwr, crd, hw_wins, sw_wgo, sw_rd0, hw_rd0, commit_c} = '0;
    assign sw_wa = '0;
  end else begin : g_2p
    // Phase 7C dual issue: SW and HW decide independently; they only meet on a shared port (1R1W) or the same entry.
    assign commit_c = x_wrok && (POLICY == 3 || POLICY == 2 || (POLICY == 0 && last_sub));
    assign sw_w = b_v && (need_flush || (sw_ok && commit_c));
    assign sw_r = b_v && !need_flush && need_fill;
    assign sw_wa = need_flush ? stg_idx : x_ent;
    assign hw_w = h_v && !dead && h_we;
    assign hw_r = h_v && !dead && !h_we && h_oir;
    assign sw_free = !filling && !slp_busy;
    assign hw_free = !hw_filling && !slp_busy;
    assign rport = (PT == 1) ? (!filling && !hw_filling && !slp_busy) : 1'b1;
    assign hw_wins = (HW_PRIO == 0) ? !boost : (HW_PRIO == 1) ? boost : last_sw;
    assign cwr = (PT == 1) && sw_free && sw_w && hw_free && hw_w;    // one write port: both want it
    assign crd = (PT == 1) && sw_free && sw_r && hw_free && hw_r && rport;
    assign sw_wgo = sw_free && sw_w && !(cwr && hw_wins);
    // same-entry hazards: write-write -> HW one cycle later (2RW); read vs write -> the read waits one cycle (write first)
    assign hw_wr = hw_free && hw_w && !(cwr && !hw_wins) && !((PT == 2) && sw_wgo && sw_wa == h_ent);
    assign sw_rd0 = sw_free && sw_r && rport && !(crd && hw_wins);
    assign hw_rd0 = hw_free && hw_r && rport && !(crd && !hw_wins);
    assign issue_rd_sw = sw_rd0 && !(hw_wr && h_ent == x_ent);
    assign hw_rd = hw_rd0 && !(sw_wgo && sw_wa == h_ent);
    assign h_pop = hw_wr || hw_rd;
    assign pick_hw = hw_wr || hw_rd;
    assign sw_sel = sw_free;
    assign flush_op = sw_wgo && need_flush;
    assign go = sw_free && sw_ok && !(commit_c && cwr && hw_wins);
  end
  assign commit = go && x_wrok && (POLICY == 3 || POLICY == 2 || (POLICY == 0 && last_sub));
  assign stage_w = go && x_wrok && (POLICY == 0 || POLICY == 1) && !commit;
  assign rc_upd = !ATOM && go && x_wrok && hit;   // ATOM: a SW write invalidates the cached (committed) copy instead
  // X registers: action bits (narrow, reset) + unconditional copies of the request fields (wide, no enable)
  logic xa_flush, xa_commit, xa_stage, xa_merge, xa_rcupd, xa_hwwr, xa_rd, xa_resp;
  logic [IW-1:0] xa_addr, xa_addr_b; logic xa_rd_hw, fill_stale; logic [SW-1:0] xq_bm, xq_wsh, xq_hwd, xq_hwm; logic [NSUB-1:0] xq_oh;
  logic xq_we, xq_ok, xq_arr, xq_ctrl, xq_sd, xq_abn, abn; logic [IW-1:0] xq_si; logic [2:0] xq_csel;
  always_ff @(posedge clk) begin
    xq_bm <= x_bm; xq_wsh <= x_wsh; xq_oh <= x_oh; xq_we <= x_we; xq_ok <= x_ok; xq_arr <= x_arr; xq_ctrl <= x_ctrl;
    xq_sd <= stg_dirty; xq_si <= stg_idx; xq_abn <= abn; xq_csel <= x_csel;
    xq_hwd <= '0; xq_hwm <= '0;
    xq_hwd[WIDTH-1:0] <= h_wd;
    for (int i = 0; i < WIDTH; i++) xq_hwm[i] <= h_st[i / 8];
    xa_addr <= (PT == 1) ? (hw_wr ? h_ent : (flush_op ? stg_idx : x_ent)) : (PT == 2) ? (flush_op ? stg_idx : x_ent) : (flush_op ? stg_idx : (pick_hw ? h_ent : x_ent));
    xa_addr_b <= (PT == 1) ? (hw_rd ? h_ent : x_ent) : h_ent;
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
    else if (xq_ctrl && xq_csel == 3'd0) resp_n = {1'b0, 2'b00, xq_sd, xq_abn, 14'd0, 16'(xq_si)};
    else if (xq_ctrl && xq_csel == 3'd1) resp_n = {1'b0, 2'b00, 30'd0, inj_arm};
    else if (xq_ctrl && xq_csel == 3'd2) resp_n = {1'b0, 2'b00, 16'd0, sbe_cnt};
    else if (xq_ctrl && xq_csel == 3'd3) resp_n = {1'b0, 2'b00, 30'd0, est};
    else if (xq_ctrl) resp_n = {1'b0, 2'b00, 30'd0, pmode};
    else if (xq_ok) resp_n = {1'b0, (ECCW && rc_err) ? 2'b10 : 2'b00, rword};   // DBE in the entry -> SLVERR
    else resp_n = {1'b0, xq_arr ? 2'b00 : 2'b10, 32'd0};
  end
  assign r_push = xa_resp;
  fc_fifo #(.W(35), .AW(2)) u_out (.clk(clk), .rst_n(rst_n), .in_valid(r_push), .in_ready(o_ir_unused), .in_data(resp_n),
                                   .out_valid(resp_valid), .out_ready(resp_ready), .out_data(resp_data));
  // SRAM port registers (data loaded every cycle: no enable fan-out; only the strobes are qualified)
  logic [SW-1:0] mwd_q, mwm_q;
  always_ff @(posedge clk) begin
    mwd_q <= wd_n; mwm_q <= wm_n; mem_addr <= xa_addr; mem_b_addr <= xa_addr_b;
  end
  assign mem_wdata = mwd_q[WIDTH-1:0];
  assign mem_wmask = mwm_q[WIDTH-1:0];
  logic [WIDTH-1:0] mbd_q, mbm_q;
  always_ff @(posedge clk) begin mbd_q <= xq_hwd[WIDTH-1:0]; mbm_q <= xq_hwm[WIDTH-1:0]; end   // 2RW: HW write data on channel B
  assign mem_b_wdata = mbd_q; assign mem_b_wmask = mbm_q;
  always_ff @(posedge clk) begin   // wide state: written only by X (action flops)
    if (xa_stage) stg <= merged_stg;
    if (xa_rcupd) rc <= merged_rc;                                   // write-update keeps the cache coherent
    else if (rv_fill) rc <= {{(SW-WIDTH){1'b0}}, rd_q};
  end
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      dirty <= '0; mem_wr_en <= 1'b0; mem_rd_en <= 1'b0; rv_fill <= 1'b0; rv_hw <= 1'b0; mem_b_wr_en <= 1'b0; mem_b_rd_en <= 1'b0; xa_rd_hw <= 1'b0; fill_stale <= 1'b0;
      xa_flush <= 1'b0; xa_commit <= 1'b0; xa_stage <= 1'b0; xa_merge <= 1'b0; xa_rcupd <= 1'b0; xa_hwwr <= 1'b0; xa_rd <= 1'b0; xa_resp <= 1'b0;
      stg_idx <= '0; stg_dirty <= 1'b0; rc_idx <= '0; rc_valid <= 1'b0; filling <= 1'b0; hw_filling <= 1'b0; last_sw <= 1'b0; ocnt <= '0;
      abn <= 1'b0;
    end else begin
      // D -> X action bits
      xa_flush <= flush_op; xa_commit <= commit; xa_stage <= stage_w; xa_merge <= match_stg && stg_dirty; xa_rcupd <= rc_upd;
      xa_hwwr <= hw_wr; xa_rd <= (PT == 0) ? (issue_rd_sw || hw_rd) : issue_rd_sw; xa_rd_hw <= hw_rd; xa_resp <= go;
      // X -> SRAM strobes
      mem_wr_en <= xa_flush || xa_commit || (PT != 2 && xa_hwwr);
      mem_rd_en <= (PT == 1) ? 1'b0 : xa_rd;
      mem_b_wr_en <= (PT == 2) && xa_hwwr;
      mem_b_rd_en <= (PT == 1) ? (xa_rd || xa_rd_hw) : (PT == 2) && xa_rd_hw;
      rv_fill <= filling && rv_a;      // SRAM read return is registered (rd_q) before it loads rc / the HW response
      rv_hw <= hw_filling && rv_b;
      if (xa_flush || xa_commit) dirty <= '0; else if (xa_stage) dirty <= new_dirty;
      // D: narrow state
      ocnt <= go ? ocnt_g : ocnt_n;
      if (pick_hw) last_sw <= 1'b0; else if (sw_sel && sw_can) last_sw <= 1'b1;
      if (flush_op || commit) stg_dirty <= 1'b0;
      if (stage_w) begin stg_idx <= x_ent; stg_dirty <= 1'b1; end
      if (hw_rd) hw_filling <= 1'b1;
      if (rv_hw) hw_filling <= 1'b0;
      if (issue_rd_sw) begin filling <= 1'b1; rc_idx <= x_ent; rc_valid <= 1'b0; end
      if (rv_fill) begin filling <= 1'b0; rc_valid <= !fill_stale; fill_stale <= 1'b0; end   // stale fill (HW wrote the entry meanwhile): refetch
      if (PT != 0 && hw_wr && filling && rc_idx == h_ent) fill_stale <= 1'b1;
      if (hw_wr && rc_idx == h_ent) rc_valid <= 1'b0;              // HW write invalidates SW's cached copy
      if (go && x_rdok && POLICY == 3) rc_valid <= 1'b0;           // write_through: no read caching
      if (SLP && go && x_ctrl && x_we && x_csel == 3'd4 && x_wd[1:0] == 2'd3) rc_valid <= 1'b0;   // Phase 7C: SD loses the array
      if (ECCW && go && x_wrok && hit) rc_valid <= 1'b0;   // Phase 7C ECC: a write drops the cached copy (and its DBE flag): refetch
      // Phase 7A entry atomicity (ATOM): HW reads / SW entry switches never flush a partial entry; a SW write to the
      // cached entry or an explicit commit of it drops the cached copy; replacing a partial entry sets ABANDONED.
      if (ATOM && go && x_wrok && hit) rc_valid <= 1'b0;
      if (ATOM && flush_op && rc_idx == stg_idx) rc_valid <= 1'b0;
      if (ATOM && go && x_wrok && stg_dirty && !match_stg) abn <= 1'b1;
      else if (go && x_ctrl && x_csel == 3'd0 && x_we && x_wd[1]) abn <= 1'b0;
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
  // ---------------- Phase 7C: ECC CSRs (CTRL+4 ECC_INJ, +8 SBE_COUNT, +12 ECC_STATUS) and SRAM sleep (CTRL+16 MEM_PWR) ----------------
  logic cw_go; logic [3:0] wk; logic [2:0] idle; logic ls_act; logic [1:0] pm1, pm2;
  assign cw_go = go && x_ctrl && x_we;
  assign inj_sbe = ECCW && inj_arm[0]; assign inj_dbe = ECCW && inj_arm[1];
  assign sbe_irq = ECCW && est[0]; assign dbe_irq = ECCW && est[1];
  assign dead = SLP && pmode[1];
  assign slp_busy = SLP && (ls_act || wk != '0);
  assign mem_ls = SLP && ls_act; assign mem_dslp = SLP && pm2 == 2'd2; assign mem_sd = SLP && pm2 == 2'd3;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin inj_arm <= '0; est <= '0; sbe_cnt <= '0; rc_err <= 1'b0; pmode <= '0; pm1 <= '0; pm2 <= '0; wk <= '0; idle <= '0; ls_act <= 1'b0; end
    else begin
      if (rv_fill) rc_err <= dbe_sw_q;
      if (mem_wr_en || mem_b_wr_en) inj_arm <= '0;
      if (cw_go && x_csel == 3'd1) inj_arm <= x_wd[1:0];
      if (cw_go && x_csel == 3'd2) sbe_cnt <= '0; else if (sbe_q && !dbe_q && sbe_cnt != 16'hffff) sbe_cnt <= sbe_cnt + 16'd1;
      est <= (est & ~((cw_go && x_csel == 3'd3) ? x_wd[1:0] : 2'b00)) | {dbe_q, sbe_q && !dbe_q};
      pm1 <= pmode; pm2 <= pm1;   // sleep pins follow the mode with the SRAM strobe pipeline delay
      if (SLP && cw_go && x_csel == 3'd4) begin
        pmode <= x_wd[1:0];
        if (pmode[1] && !x_wd[1]) wk <= 4'(WAKE + 2);   // DSLP / SD -> on: pins drop 2 cycles later, then WAKE cycles
      end else if (wk != '0) wk <= wk - 4'd1;
      // LS: automatic light sleep while idle in mode 1; a pending request wakes the macro (WAKE cycles)
      if (!SLP || pmode != 2'd1) begin ls_act <= 1'b0; idle <= '0; end
      else if (b_v || h_v) begin idle <= '0; if (ls_act) begin ls_act <= 1'b0; wk <= 4'(WAKE); end end
      else if (filling || hw_filling || mem_wr_en || mem_rd_en || mem_b_wr_en || mem_b_rd_en || xa_rd_hw || xa_flush || xa_commit || xa_hwwr || xa_rd || xa_resp || wk != '0) idle <= '0;
      else if (idle != 3'd4) idle <= idle + 3'd1;
      else ls_act <= 1'b1;
    end
  end
`ifndef SYNTHESIS
  // Single-port SRAM safety: a write and a read are never issued in the same cycle.
  always @(posedge clk) if (mem_wr_en && mem_rd_en) $error("fc_mem_core: SRAM port collision (mem_wr_en && mem_rd_en)");
  always @(posedge clk) if (mem_b_wr_en && mem_b_rd_en) $error("fc_mem_core: SRAM port B collision");
  always @(posedge clk) if (PT == 2 && mem_wr_en && mem_b_wr_en && mem_addr == mem_b_addr) $error("fc_mem_core: same-entry write-write on both ports");
  always @(posedge clk) if (PT != 0 && ((mem_wr_en && mem_b_rd_en && mem_addr == mem_b_addr) || (PT == 2 && mem_b_wr_en && mem_rd_en && mem_addr == mem_b_addr))) $error("fc_mem_core: same-entry read/write on both ports");
`endif
endmodule
