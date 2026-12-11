"""Phase 7B (partial): cross-target write ordering + fence, CDC hardening (2/3-FF synchronizers, data-path SDC,
synchronous integer-ratio bridge), DFT test_mode hooks, SRAM read_latency in the performance model.

All opt-in: a spec that uses none of it generates byte-identical fabric RTL, SVA, SDC and headers, except that an
asynchronous crossing with a clock >= 1500 MHz now gets 3-FF synchronizers (cdc.sync_stages overrides that).
The emission is a post-pass over the Phase 2..7A fabric text (soc.emit_fabric) so no earlier path changes shape.
"""
import re

from .findings import Finding

FENCE_MAGIC = 0x46454E43   # 'FENC'


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def add_blocks(raw):
    """fence: {base} -> a fabric-clock RO CSR every master can read (a read of it is a full barrier)."""
    c = raw.get("fence")
    if not c:
        return
    nm = c.get("name", "fence")
    raw["blocks"].append({"name": nm, "base": c["base"], "regs": 1, "registers": [
        {"name": "BARRIER", "offset": 0, "reset": FENCE_MAGIC, "fields": [{"name": "VALUE", "lsb": 0, "width": 32, "sw": "r", "reset": FENCE_MAGIC}]}]})
    for m in raw["masters"]:
        m["view"].setdefault("access", {}).setdefault(nm, "RO")


def sync_ratio(raw, clocks, fc, clk):
    """Integer ratio N if clock clk may use fc_sync_ratio_bridge (same group as the fabric, declared ratio: N)."""
    c = raw["clocks"].get(clk, {})
    if clk == fc or "ratio" not in c or clocks[clk]["group"] != clocks[fc]["group"]:
        return None
    return c["ratio"]


def elaborate(raw, M, fs):
    fc = M["fabric_clock"]
    clocks = M["clocks"]
    rawm = {m["name"]: m for m in raw["masters"]}
    for m in M["masters"]:
        o = rawm.get(m["name"], {}).get("ordering", "per_target")
        if o == "strict":
            m["ordering"] = "strict"
            if m["ot_depth"] == 1:
                fs.append(_f("FC901", f"/masters/{m['name']}/ordering", f"{m['name']}: ordering strict with OT 1 changes nothing (one transaction at a time)",
                             "Drop ordering or raise ot_depth.", "warning"))
    if raw.get("fence"):
        nm = raw["fence"].get("name", "fence")
        M["fence"] = {"block": nm}
    if raw.get("dft"):
        M["dft"] = True
    # CDC synchronizer depth. With a cdc: section, sync_stages auto (the default there) = 3 when either side of the
    # crossing is >= 1500 MHz, else 2; 2 / 3 force it. Without cdc: the Phase 2 2-FF FIFOs stay (byte-identical output)
    # and FC903 flags every >= 1500 MHz crossing.
    cdc = raw.get("cdc")
    st = (cdc or {}).get("sync_stages", "auto") if cdc is not None else 2
    for x in M["crossings"]:
        r = sync_ratio(raw, clocks, fc, x["to"])
        if r:
            fm, bm = clocks[fc]["freq_mhz"], clocks[x["to"]]["freq_mhz"]
            if abs(fm / bm - r) > 1e-6:
                fs.append(_f("FC902", f"/clocks/{x['to']}/ratio", f"clock {x['to']}: ratio {r} but {fm:g} MHz / {bm:g} MHz = {fm / bm:g}",
                             "Fix ratio or freq (the block clock must be the fabric clock divided by ratio)."))
            x.update(kind="sync_ratio_bridge", ratio=r, depth=1)
            continue
        hi = max(clocks[x["from"]]["freq_mhz"], clocks[x["to"]]["freq_mhz"])
        n = (3 if hi >= 1500 else 2) if st == "auto" else st
        if cdc is None and hi >= 1500:
            fs.append(_f("FC903", f"/blocks/{x['block']}/clock", f"{x['block']}: {x['from']} <-> {x['to']} crossing at {hi:g} MHz uses 2-FF synchronizers",
                         "Add cdc: {sync_stages: auto} (3-FF above 1500 MHz) or check the MTBF of 2-FF at this frequency.", "warning"))
        if n != 2:   # 2 is the Phase 2 default: keep the IR unchanged
            x["sync_stages"] = n
    if cdc is not None:
        M["cdc_sdc"] = True
    for b in M["blocks"]:
        if b["async"] and sync_ratio(raw, clocks, fc, b["clock"]):
            b["sync_ratio"] = raw["clocks"][b["clock"]]["ratio"]


def _cw(ot):
    return max(2, (ot + 1).bit_length())


def post_fabric(M, text):
    """Phase 7B edits of the generated fabric text."""
    ch = M["chip"]
    fc = M["fabric_clock"]
    L = text.split("\n")
    strict = [(i, m) for i, m in enumerate(M["masters"]) if m.get("ordering") == "strict"]
    if strict:
        L = [x.replace("arb_req[i] = m_req_valid[i] &&", "arb_req[i] = m_req_valid[i] && !o_hold[i] &&") for x in L]
        hdr = next(k for k, x in enumerate(L) if x.startswith("  logic [N-1:0] m_req_valid"))
        L.insert(hdr + 1, "  logic [N-1:0] o_hold;   // Phase 7B ordering: strict write hold per master")
        end = len(L) - 2   # before 'endmodule'
        add = ["  // Phase 7B cross-target write ordering (strict masters hold a write to a new target until earlier writes complete)"]
        for i, m in enumerate(M["masters"]):
            if m.get("ordering") != "strict":
                add.append(f"  assign o_hold[{i}] = 1'b0;   // {m['name']}: per_target")
                continue
            cw = _cw(m["ot_depth"])
            add += [f"  logic [{cw - 1}:0] o_pend_{i}; logic [TW-1:0] o_last_{i};",
                    f"  fc_wr_order #(.TW(TW), .CW({cw})) u_ord_{m['name']} (.clk(clk_{fc}), .rst_n(rn_{fc}), .req_valid(m_req_valid[{i}]), .req_we(m_we[{i}]),",
                    f"    .req_tgt(m_tgt[{i}]), .acc(gnt[{i}]), .wdone(m_resp_valid[{i}] && m_resp_ready[{i}] && m_resp_data[{i}][34]),",
                    f"    .hold(o_hold[{i}]), .pend(o_pend_{i}), .last(o_last_{i}));"]
        L[end:end] = add
    for x in M["crossings"]:
        nm = x["block"]
        if x.get("kind") == "sync_ratio_bridge":
            k = next(j for j, s in enumerate(L) if f" u_cdcq_{nm} (" in s)
            L[k:k + 4] = [f"  // synchronous {x['ratio']}:1 clock bridge (same clock group, edge-aligned): no synchronizers",
                          f"  fc_sync_ratio_bridge u_srb_{nm} (.fclk(clk_{fc}), .frst_n({nm}_crst_n), .f_req_valid({nm}_dv), .f_req_ready({nm}_dr), .f_req_data({nm}_dd),",
                          f"    .f_resp_valid({nm}_rv), .f_resp_ready({nm}_rr), .f_resp_data({nm}_rd), .sclk({nm}_clk), .srst_n({nm}_trst_n),",
                          f"    .s_req_valid({nm}_lv), .s_req_ready({nm}_lr), .s_req_data({nm}_ld), .s_resp_valid({nm}_bv), .s_resp_ready({nm}_br), .s_resp_data({nm}_bd));"]
        elif x.get("sync_stages", 2) != 2:
            L = [s.replace("fc_cdc_fifo #(.W(", f"fc_cdc_fifo #(.SYNC({x['sync_stages']}), .W(") if (f" u_cdcq_{nm} (" in s or f" u_cdcs_{nm} (" in s) else s for s in L]
    if M.get("dft"):
        k = next(j for j, s in enumerate(L) if s.startswith(f"module {ch}_fabric ("))
        L.insert(k + 1, "  input  logic test_mode,   // Phase 7B DFT: forces clock gates on, bypasses reset synchronizers")
        L = [s.replace(".test_en(1'b0)", ".test_en(test_mode)") for s in L]
        L = [re.sub(r"\bfc_rst_sync (u_\w+) \(", r"fc_rst_sync_t \1 (.test_mode(test_mode), ", s) for s in L]
    return "\n".join(L)


def needs_lib(M):
    from . import p7c   # fc_sram_ecc (Phase 7C memories) lives in the Phase 7B library
    return bool(any(m.get("ordering") == "strict" for m in M["masters"]) or M.get("dft")
                or any(x.get("kind") == "sync_ratio_bridge" for x in M["crossings"]) or p7c.any_mem_core(M))


def sva_lines(M):
    if not any(m.get("ordering") == "strict" for m in M["masters"]):
        return []
    ch = M["chip"]
    return ["// Phase 7B: a strict master's write to a new target is only granted once all its earlier writes completed",
            f"module {ch}_order_sva #(parameter int TW = 4, parameter int CW = 4) (input logic clk, input logic rst_n, input logic acc, input logic req_we,",
            "  input logic [TW-1:0] req_tgt, input logic [TW-1:0] last, input logic [CW-1:0] pend);",
            "  a_strict_write_order: assert property (@(posedge clk) disable iff (!rst_n) acc && req_we && pend != '0 |-> req_tgt == last);",
            "endmodule",
            f"bind fc_wr_order {ch}_order_sva #(.TW(TW), .CW(CW)) u_osva (.clk(clk), .rst_n(rst_n), .acc(acc), .req_we(req_we), .req_tgt(req_tgt), .last(last), .pend(pend));"]


def sdc_lines(M):
    L = []
    for x in M["crossings"]:
        f, t = M["clocks"][x["from"]], M["clocks"][x["to"]]
        if x.get("kind") == "sync_ratio_bridge":
            L += [f"# {x['block']}: synchronous {x['ratio']}:1 bridge ({x['from']} -> {x['to']}); generate {x['to']} from {x['from']} in the clock tree:",
                  f"#   create_generated_clock -name {x['to']} -divide_by {x['ratio']} -source [get_ports clk_{x['from']}] [get_ports clk_{x['to']}]"]
        elif x.get("sync_stages", 2) != 2 or M.get("cdc_sdc"):
            per = min(f["period_ps"], t["period_ps"]) / 1000
            L += [f"# {x['block']}: {x.get('sync_stages', 2)}-FF Gray FIFO; data path: FIFO storage -> read side bounded to one destination period",
                  f"set_max_delay -datapath_only {t['period_ps'] / 1000:.4f} -from [get_cells -hier *u_cdcq_{x['block']}*mem*] -to [get_clocks {x['to']}]",
                  f"set_max_delay -datapath_only {f['period_ps'] / 1000:.4f} -from [get_cells -hier *u_cdcs_{x['block']}*mem*] -to [get_clocks {x['from']}]",
                  f"set_max_delay -datapath_only {per:.4f} -to [get_cells -hier *u_cdc*_{x['block']}*_w1*]"]
    return L


def header_lines(M, m, g):
    L = []
    fe = M.get("fence")
    vb = {}
    for v in m["map"]:
        vb.setdefault(v["block"], v["view_base"])
    strict = m.get("ordering") == "strict"
    if fe and fe["block"] in vb:
        L += ["", "/* ---- Phase 7B: ordering and barriers ----",
              f" * Writes of this master are {'strictly ordered across targets (a write to a new target waits for earlier writes)' if strict else 'ordered per target only: a write to another target may land first'}.",
              " * Responses return in issue order, so a completed read is a full barrier for every earlier access of this master. */",
              f"#define {g}_ORDERING_{'STRICT' if strict else 'PER_TARGET'} 1u",
              f"#define {g}_FENCE_ADDR 0x{vb[fe['block']]:08x}u",
              f"#define {g}_FENCE_MAGIC 0x{FENCE_MAGIC:08x}u",
              f"static inline void {g.lower()}_fence(void) {{ (void)*(volatile uint32_t *)(uintptr_t){g}_FENCE_ADDR; }}"]
    elif strict:
        L += ["", "/* ---- Phase 7B: this master's writes are strictly ordered across targets ---- */", f"#define {g}_ORDERING_STRICT 1u"]
    return L


def markdown_lines(M, m):
    rows = []
    if m.get("ordering") == "strict":
        rows.append("| write ordering | strict: a write to a different target waits until every earlier write has its response |")
    elif M.get("fence"):
        rows.append("| write ordering | per_target: writes to different targets may complete out of order; use the fence |")
    if M.get("fence"):
        rows.append(f"| fence | read {M['fence']['block']}.BARRIER: returns after every earlier access of this master completed |")
    if not rows:
        return []
    return ["", "## Phase 7B: ordering and barriers", "", "| feature | this view |", "|---|---|"] + rows
