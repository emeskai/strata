"""Phase 5A: per-block CSR generator for blocks that need more than plain RW storage.

A block uses a generated '<chip>_<family>_csr' module (instead of the generic fc_apb_regs) when any
register is external, wide (64-bit atomic), a doorbell, or any field has write_once / lock_by /
hw write / side effects (w1c, w1s, rclr, swmod). The module attaches to the internal request/response
stream (after the block queue / CDC FIFO), so OT depth, CDC, permissions and isolation are unchanged.

Ports (prefixed '<instance>_' on the fabric top):
  external reg R : R_ext_wr_en, R_ext_wr_data[31:0], R_ext_wr_strb[3:0], R_ext_rd_en (out),
                   R_ext_rd_data[31:0], R_ext_rd_valid, R_ext_ready (in).
                   Write completes when ext_ready=1 while ext_wr_en=1 (tie ext_ready=1 for 0-wait).
                   Read: ext_rd_en held until ext_ready=1 (accept); data taken when ext_rd_valid=1
                   (same cycle = 0-wait, later = multi-cycle).
  field F of R, hw r/rw   : R_F_q[w-1:0] (out)
  field F of R, hw w/rw   : R_F_hw_we, R_F_hw_wdata[w-1:0] (in); hw_precedence hw_wins (default) | sw_wins
  field with swmod        : R_F_swmod (out, 1-cycle pulse on a software write that strobes the field)
  wide reg R (width 64)   : R_q[63:0] (out); hw w -> R_hw_we, R_hw_wdata[63:0] (in). LO at offset, HI at +4:
                            reading LO latches HI into a shadow (atomic read); writing LO stages, writing HI
                            commits all 64 bits at once (atomic write).
  doorbell R              : R_db_pulse (out, 1 cycle), R_db_data[31:0] (out). No storage; reads return 0.
  shadow R (REG-8, Ph 7A) : software writes land in shadow flops (what software reads back); the hw outputs
                            R_F_q come from live flops that load ALL shadow registers of the block on the same
                            clock edge when software writes a 1 to the block's shadow_commit trigger (REG[.FIELD]).
"""
SIDE_W = {"w1c": "w1c", "woclr": "w1c", "w1s": "w1s", "woset": "w1s"}


def onwrite(f):
    return SIDE_W.get(f.get("onwrite") or "", None)


def shadow_regs(b):
    """Phase 7A REG-8: names of the shadowed registers and (commit register, trigger mask) of a block."""
    sc = b.get("shadow_commit")
    if not sc:
        return set(), None, 0
    cr, _, cf = sc.partition(".")
    regs = b.get("registers", [])
    tgt = next((r for r in regs if r["name"] == cr), None)
    mask = 0xFFFFFFFF
    if tgt is not None and cf:
        f = next((x for x in _fields(tgt) if x["name"] == cf), None)
        mask = (((1 << f["width"]) - 1) << f["lsb"]) if f else 0
    names = {r["name"] for r in regs if r["name"] != cr and (r.get("shadow") or b.get("shadow"))}
    return names, cr, mask


def needs_custom(b):
    if b.get("shadow_commit") or b.get("soft_reset"):
        return True
    for r in b.get("registers", []):
        if r.get("external") or r.get("doorbell") or r.get("width", 32) > 32:
            return True
        for f in r.get("fields", []):
            if (f.get("write_once") or f.get("lock_by") or f.get("swmod") or onwrite(f) or f.get("onread") == "rclr"
                    or f["sw"] in ("rw1", "w1") or _hw(f, b)[1]):
                return True
    return False


def _fields(r):
    return r.get("fields") or [{"name": "DATA", "lsb": 0, "width": 32, "sw": "rw", "reset": r.get("reset", 0)}]


def _hw(f, b=None):
    """(hw read port, hw write port). RDL-imported blocks keep hw access as metadata unless the block sets
    hw_ports: true, so Phase 3 RDL blocks stay on the generic register file (no new ports appear)."""
    if b is not None and b.get("rdl") and not b.get("hw_ports"):
        return (False, False)
    h = (f.get("hw") or "na").lower()
    return ("r" in h and h != "na", "w" in h)


def ports(b):
    """[(dir, width, name)] without the instance prefix, deterministic order."""
    P = []
    for r in b.get("registers", []):
        n = r["name"]
        if r.get("external"):
            P += [("output", 1, f"{n}_ext_wr_en"), ("output", 32, f"{n}_ext_wr_data"), ("output", 4, f"{n}_ext_wr_strb"),
                  ("output", 1, f"{n}_ext_rd_en"), ("input", 32, f"{n}_ext_rd_data"), ("input", 1, f"{n}_ext_rd_valid"),
                  ("input", 1, f"{n}_ext_ready")]
        elif r.get("doorbell"):
            P += [("output", 1, f"{n}_db_pulse"), ("output", 32, f"{n}_db_data")]
        elif r.get("width", 32) > 32:
            P.append(("output", 64, f"{n}_q"))
            if "w" in (r.get("hw") or ""):
                P += [("input", 1, f"{n}_hw_we"), ("input", 64, f"{n}_hw_wdata")]
        else:
            for f in _fields(r):
                hr, hw = _hw(f, b)
                if hr:
                    P.append(("output", f["width"], f"{n}_{f['name']}_q"))
                if hw:
                    P += [("input", 1, f"{n}_{f['name']}_hw_we"), ("input", f["width"], f"{n}_{f['name']}_hw_wdata")]
                if f.get("swmod"):
                    P.append(("output", 1, f"{n}_{f['name']}_swmod"))
    return P


def _w(w):
    return f"[{w - 1}:0] " if w > 1 else ""


def emit_module(chip, b, ver):
    fam = b["family"]
    mod = f"{chip}_{fam}_csr"
    regs = b.get("registers", [])
    P = ports(b)
    L = [f"// Generated by {ver}. Do not edit; edit the spec and regenerate.",
         f"// CSR block '{fam}': {len(regs)} registers (external / wide / doorbell / field side effects; see csrgen.py).",
         f"module {mod} (", "  input  logic clk, input logic rst_n," + (" input logic warm_rst_n,   // Phase 7C: synchronous warm reset (warm_sticky fields excepted)" if b.get("soft_reset") else ""),
         "  input  logic req_valid, output logic req_ready, input logic [68:0] req_data,",
         "  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data" + ("," if P else ""),
         ",\n".join(f"  {d:6s} logic {_w(w)}{n}" for d, w, n in P) + ("" if not P else ""), ");"]
    L += ["  logic we; logic [31:0] addr, wdata; logic [3:0] strb; logic [31:0] bm;",
          "  assign we = req_data[68]; assign addr = req_data[67:36]; assign wdata = req_data[35:4]; assign strb = req_data[3:0];",
          "  assign bm = {{8{strb[3]}}, {8{strb[2]}}, {8{strb[1]}}, {8{strb[0]}}};",
          "  logic acc, done, fire; logic [31:0] rdata; logic hit;",
          "  assign acc = req_valid && (!resp_valid || resp_ready);"]
    sel = []
    for r in regs:
        n, o = r["name"], r["offset"]
        L.append(f"  logic s_{n}; assign s_{n} = addr == 32'h{o:08x};")
        sel.append(f"s_{n}")
        if r.get("width", 32) > 32:
            L.append(f"  logic s_{n}_HI; assign s_{n}_HI = addr == 32'h{o + 4:08x};")
            sel.append(f"s_{n}_HI")
    L.append(f"  assign hit = {' || '.join(sel) or chr(39) + '0'};")
    shn, scr, scm = shadow_regs(b)
    if scr:
        L += [f"  // REG-8 shadow-commit bank: {len(shn)} shadow register(s) -> live on a write of 1 to {b['shadow_commit']}",
              f"  logic commit_fire; assign commit_fire = fire && we && s_{scr} && (|(wdata & bm & 32'h{scm:08x}));"]
    ext = [r for r in regs if r.get("external")]
    dn = []
    for r in ext:
        n = r["name"]
        L += [f"  logic {n}_racc;  // read request accepted, waiting for ext_rd_valid",
              f"  assign {n}_ext_wr_en = acc && we && s_{n}; assign {n}_ext_wr_data = wdata; assign {n}_ext_wr_strb = strb;",
              f"  assign {n}_ext_rd_en = acc && !we && s_{n} && !{n}_racc;"]
        dn.append(f"(s_{n} ? (we ? {n}_ext_ready : ({n}_ext_rd_valid && ({n}_racc || {n}_ext_ready))) : 1'b1)")
    L.append(f"  assign done = {' && '.join(dn) if dn else chr(49) + chr(39) + 'b1'};")
    L += ["  assign fire = acc && done;", "  assign req_ready = fire;"]
    # storage declarations
    seq, rd = [], []
    reset, warm = [], []
    for r in regs:
        n = r["name"]
        if r.get("external"):
            rd.append(f"s_{n} ? {n}_ext_rd_data")
            seq.append(f"      if (fire && !we && s_{n}) {n}_racc <= 1'b0; else if ({n}_ext_rd_en && {n}_ext_ready) {n}_racc <= 1'b1;")
            reset.append(f"{n}_racc <= 1'b0;")
            continue
        if r.get("doorbell"):
            L.append(f"  logic {n}_p; logic [31:0] {n}_d; assign {n}_db_pulse = {n}_p; assign {n}_db_data = {n}_d;")
            seq.append(f"      {n}_p <= fire && we && s_{n}; if (fire && we && s_{n}) {n}_d <= wdata & bm;")
            reset.append(f"{n}_p <= 1'b0; {n}_d <= '0;")
            warm.append(f"{n}_p <= 1'b0; {n}_d <= '0;")
            continue
        if r.get("width", 32) > 32:
            rv = r.get("reset", 0)
            L.append(f"  logic [63:0] r_{n}; logic [31:0] {n}_shadow, {n}_wstage; assign {n}_q = r_{n};")
            reset.append(f"r_{n} <= 64'h{rv:016x}; {n}_shadow <= '0; {n}_wstage <= '0;")
            if not r.get("warm_sticky"):
                warm.append(f"r_{n} <= 64'h{rv:016x}; {n}_shadow <= '0; {n}_wstage <= '0;")
            hwf = "w" in (r.get("hw") or "")
            prec = r.get("hw_precedence", "hw_wins")
            sw = [f"      if (fire && !we && s_{n}) {n}_shadow <= r_{n}[63:32];  // atomic read: LO latches HI",
                  f"      if (fire && we && s_{n}) {n}_wstage <= ({n}_wstage & ~bm) | (wdata & bm);",
                  f"      if (fire && we && s_{n}_HI) r_{n} <= {{(r_{n}[63:32] & ~bm) | (wdata & bm), {n}_wstage}};  // atomic write: HI commits"]
            hwl = [f"      if ({n}_hw_we) r_{n} <= {n}_hw_wdata;"] if hwf else []
            seq += (sw + hwl) if prec == "hw_wins" else (hwl + sw)
            rd += [f"s_{n} ? r_{n}[31:0]", f"s_{n}_HI ? {n}_shadow"]
            continue
        L.append(f"  logic [31:0] r_{n};")
        sh = n in shn
        if sh:
            L.append(f"  logic [31:0] l_{n};  // live copy (hw-facing) of shadow register {n}")
        rv = 0
        parts = []
        for f in _fields(r):
            fn, lo, w = f["name"], f["lsb"], f["width"]
            hi = lo + w - 1
            sl = f"[{hi}:{lo}]"
            fr = f.get("reset", (r.get("reset", 0) >> lo) & ((1 << w) - 1)) & ((1 << w) - 1)
            rv |= fr << lo
            if not (f.get("warm_sticky") or r.get("warm_sticky")):
                warm.append(f"r_{n}{sl} <= {w}'h{fr:x};" + (f" l_{n}{sl} <= {w}'h{fr:x};" if n in shn else ""))
            hr, hw = _hw(f, b)
            swr = f["sw"] in ("rw", "r", "rw1")
            sww = f["sw"] in ("rw", "w", "rw1", "w1")
            wo = f.get("write_once") or f["sw"] in ("rw1", "w1")
            if swr:
                parts.append(f"r_{n}{sl}")
            if hr:
                L.append(f"  assign {n}_{fn}_q = {'l' if sh else 'r'}_{n}{sl};")
            if f.get("swmod"):
                L.append(f"  assign {n}_{fn}_swmod = fire && we && s_{n} && (|bm{sl});")
            stmts = []
            if sww:
                conds = [f"fire && we && s_{n}"]
                if wo:
                    L.append(f"  logic {n}_{fn}_wr;  // write-once: set by the first write")
                    reset.append(f"{n}_{fn}_wr <= 1'b0;")
                    if not (f.get("warm_sticky") or r.get("warm_sticky")):
                        warm.append(f"{n}_{fn}_wr <= 1'b0;")
                    conds.append(f"!{n}_{fn}_wr")
                if f.get("lock_by"):
                    lr, _, lf = f["lock_by"].partition(".")
                    lk = next(x for x in _fields(next(q for q in regs if q["name"] == lr)) if x["name"] == lf)
                    conds.append(f"!(|r_{lr}[{lk['lsb'] + lk['width'] - 1}:{lk['lsb']}])")
                c = " && ".join(conds)
                ow = onwrite(f)
                if ow == "w1c":
                    val = f"r_{n}{sl} & ~(wdata{sl} & bm{sl})"
                elif ow == "w1s":
                    val = f"r_{n}{sl} | (wdata{sl} & bm{sl})"
                else:
                    val = f"(r_{n}{sl} & ~bm{sl}) | (wdata{sl} & bm{sl})"
                stmts.append(f"      if ({c}) begin r_{n}{sl} <= {val};{f' {n}_{fn}_wr <= |bm{sl};' if wo else ''} end")
            if f.get("onread") == "rclr":
                stmts.append(f"      if (fire && !we && s_{n}) r_{n}{sl} <= '0;  // read-to-clear")
            hwl = [f"      if ({n}_{fn}_hw_we) r_{n}{sl} <= {n}_{fn}_hw_wdata;"] if hw else []
            seq += (stmts + hwl) if f.get("hw_precedence", "hw_wins") == "hw_wins" else (hwl + stmts)
        reset.append(f"r_{n} <= 32'h{rv:08x};")
        if sh:
            reset.append(f"l_{n} <= 32'h{rv:08x};")
            seq.append(f"      if (commit_fire) l_{n} <= r_{n};   // atomic: every shadow register on this edge")
        if parts:
            rd.append(f"s_{n} ? ({' | '.join(_place(p) for p in parts)})")
    L.append("  always_comb begin")
    L.append("    rdata = 32'd0;")
    for x in rd:
        c, _, v = x.partition(" ? ")
        L.append(f"    if ({c}) rdata = 32'({v});")
    L.append("  end")
    L += ["  always_ff @(posedge clk or negedge rst_n) begin",
          "    if (!rst_n) begin",
          "      resp_valid <= 1'b0; resp_data <= '0;"] + ["      " + x for x in reset] + [
          "    end else begin",
          "      if (resp_valid && resp_ready) resp_valid <= 1'b0;",
          "      if (fire) begin resp_valid <= 1'b1; resp_data <= {we, hit ? 2'b00 : 2'b10, we ? 32'd0 : rdata}; end"] + seq + (
          ["      if (!warm_rst_n) begin   // Phase 7C warm reset: last assignment wins; warm_sticky (REG-7) fields are not listed"]
          + ["        " + x for x in warm] + ["      end"] if b.get("soft_reset") else []) + [
          "    end", "  end", "endmodule"]
    return mod, "\n".join(L) + "\n"


def _place(p):
    # r_X[hi:lo] -> value placed at its bit position within the 32-bit word
    name, sl = p.split("[")
    hi, lo = (int(x) for x in sl.rstrip("]").split(":"))
    return f"(32'({p}) << {lo})" if lo else f"32'({p})"
