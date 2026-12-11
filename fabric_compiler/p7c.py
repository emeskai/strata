"""Phase 7C: per-block soft (warm) reset with drain-before-reset and REG-7 warm-sticky fields.

All opt-in. A block with soft_reset: true gets an fc_soft_rst_ctrl between its fabric target port and its queues and a
generated CSR module with a synchronous warm_rst_n: every field is cleared by it except warm_sticky ones, which only the
cold reset clears. Software requests a soft reset through the soft_reset_ctrl CSR block (REQ doorbell, STATUS BUSY/DONE).
"""
from .findings import Finding


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def add_blocks(raw):
    """soft_reset_ctrl: {base} -> CSR block: REQ (doorbell, bit i = i-th soft_reset block), STATUS (BUSY[n-1:0], DONE[16+n-1:16])."""
    c = raw.get("soft_reset_ctrl")
    srb = [b["name"] for b in raw["blocks"] if b.get("soft_reset")]
    if not c or not srb:
        return
    n = len(srb)
    nm = c.get("name", "soft_rst")
    raw["blocks"].append({"name": nm, "base": c["base"], "regs": 2, "_softrst_ctrl": True, "registers": [
        {"name": "REQ", "offset": 0, "doorbell": True, "fields": [{"name": "MASK", "lsb": 0, "width": 32, "sw": "w"}]},
        {"name": "STATUS", "offset": 4, "fields": [
            {"name": "BUSY", "lsb": 0, "width": min(n, 16), "sw": "r", "hw": "w"},
            {"name": "DONE", "lsb": 16, "width": min(n, 16), "sw": "r", "hw": "w"}]}]})


def sr_blocks(M):
    return [b for b in M["blocks"] if b.get("soft_reset")]


def ctrl_block(M):
    return next((b for b in M["blocks"] if b.get("softrst_ctrl")), None)


def elaborate(raw, M, fs):
    mem_findings(M, fs)
    srs = sr_blocks(M)
    fc = M["fabric_clock"]
    for b in M["blocks"]:
        if b.get("soft_reset"):
            continue
        for r in b.get("registers", []):
            for fl in r.get("fields", []):
                if fl.get("warm_sticky") or r.get("warm_sticky"):
                    fs.append(_f("FC904", f"/blocks/{b['family']}/registers/{r['name']}", f"{b['name']}.{r['name']}: warm_sticky has no effect: the block has no soft_reset",
                                 "Add soft_reset: true to the block or drop warm_sticky.", "warning"))
                    break
    if not srs:
        return
    if not raw.get("soft_reset_ctrl"):
        fs.append(_f("FC905", "/soft_reset_ctrl", "blocks use soft_reset but there is no soft_reset_ctrl CSR block", "Add soft_reset_ctrl: {base: ...}."))
    if len(srs) > 16:
        fs.append(_f("FC905", "/soft_reset_ctrl", f"{len(srs)} soft_reset blocks (max 16)", "Use soft_reset on at most 16 blocks."))
    for b in srs:
        why = []
        if b.get("kind", "csr") != "csr":
            why.append(f"kind {b['kind']}")
        if b["async"]:
            why.append(f"clock {b['clock']} is not the fabric clock")
        if M["power_domains"][b["power_domain"]]["switchable"]:
            why.append(f"switchable power domain {b['power_domain']}")
        if (M.get("hierarchy") or {}).get("mode") == "grouped":
            why.append("grouped hierarchy")
        if why:
            fs.append(_f("FC905", f"/blocks/{b['family']}/soft_reset", f"{b['name']}: soft_reset needs a CSR block on the fabric clock in an always-on domain ({', '.join(why)})",
                         "Move the block to the fabric clock / aon domain or drop soft_reset."))
    M["soft_reset"] = {"ctrl": (ctrl_block(M) or {}).get("name"), "blocks": [b["name"] for b in srs]}


def ctrl_lines(M, b, t):
    nm, fc = b["name"], M["fabric_clock"]
    i = M["soft_reset"]["blocks"].index(nm)
    ctl = M["soft_reset"]["ctrl"]
    tm = "test_mode" if M.get("dft") else "1'b0"
    return [f"  // Phase 7C soft reset: drain-before-reset controller (REQ bit {i} of {ctl})",
            f"  logic {nm}_wrst_n, {nm}_srbusy, {nm}_srdone;",
            f"  fc_soft_rst_ctrl u_srst_{nm} (.clk(clk_{fc}), .rst_n(rn_{fc}), .test_mode({tm}), .req({ctl}_REQ_db_pulse && {ctl}_REQ_db_data[{i}]),",
            f"    .u_req_valid(t_in_valid[{t}]), .u_req_ready(t_in_ready[{t}]), .u_req_data(t_in_data),",
            f"    .u_resp_valid(t_resp_valid[{t}]), .u_resp_ready(t_resp_ready[{t}]), .u_resp_data(t_resp_data[{t}]),",
            f"    .d_req_valid({nm}_dv), .d_req_ready({nm}_dr), .d_req_data({nm}_dd), .d_resp_valid({nm}_rv), .d_resp_ready({nm}_rr), .d_resp_data({nm}_rd),",
            f"    .warm_rst_n({nm}_wrst_n), .busy({nm}_srbusy), .done({nm}_srdone));"]


def post_fabric(M, text):
    sr = M.get("soft_reset")
    if not sr or not sr["ctrl"]:
        return text
    from . import csrgen
    ctl = ctrl_block(M)
    L = text.split("\n")
    k = next(j for j, s in enumerate(L) if s.startswith("  localparam int MW"))
    L.insert(k + 1, "  // Phase 7C soft-reset control CSR block: internal hw ports\n  " + " ".join(
        f"logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{ctl['name']}_{n};" for _, w, n in csrgen.ports(ctl)))
    n = len(sr["blocks"])
    busy = ", ".join(f"{x}_srbusy" for x in reversed(sr["blocks"]))
    done = ", ".join(f"{x}_srdone" for x in reversed(sr["blocks"]))
    c = ctl["name"]
    add = [f"  assign {c}_STATUS_BUSY_hw_we = 1'b1; assign {c}_STATUS_BUSY_hw_wdata = {{{busy}}};",
           f"  assign {c}_STATUS_DONE_hw_we = 1'b1; assign {c}_STATUS_DONE_hw_wdata = {{{done}}};"]
    end = max(j for j, s in enumerate(L) if s == "endmodule")
    L[end:end] = add
    return "\n".join(L)


def needs_lib(M):
    return bool(M.get("soft_reset")) or any_mem_core(M)


def header_lines(M, m, g):
    return _sr_header_lines(M, m, g) + mem_header_lines(M, m, g)


def _sr_header_lines(M, m, g):
    sr = M.get("soft_reset")
    if not sr or not sr["ctrl"] or not any(v["block"] == sr["ctrl"] for v in m["map"]):
        return []
    L = ["", "/* ---- Phase 7C: soft reset. Write the block's bit to REQ; poll STATUS.DONE (bit 16 + i). New requests to the",
         " * block are held while it drains; warm_sticky fields keep their value, every other field returns to reset. */"]
    for i, b in enumerate(sr["blocks"]):
        L += [f"#define {g}_SOFT_RST_{b.upper()}_BIT (1u << {i})", f"#define {g}_SOFT_RST_{b.upper()}_DONE (1u << {16 + i})"]
    for bn in sr["blocks"]:
        blk = next(x for x in M["blocks"] if x["name"] == bn)
        for r in blk.get("registers", []):
            for fl in r.get("fields", []):
                if fl.get("warm_sticky") or r.get("warm_sticky"):
                    L.append(f"#define {g}_{bn.upper()}_{r['name']}_{fl['name']}_WARM_STICKY 1u")
    return L


# ---------------------------------------------------------------- memories: ECC wiring + sleep pins
def mem_core(g):
    """A memory uses fc_mem_core + fc_sram_ecc (fixed-latency macro pins, no mem_rvalid) when it opts into ECC, sleep pins
    or sram_adapter. read_latency alone keeps the Phase 7B behaviour (performance model only, macro drives mem_rvalid)."""
    return bool(g.get("ecc") or g.get("sleep_pins") or g.get("sram_adapter") or g.get("port_type"))


PT_ID = {"1rw": 0, "1r1w": 1, "2rw": 2}


def mem_ports(b):
    g = b["memory"]
    iw = max(1, (g["entries"] - 1).bit_length())
    w = g["width_bits"]
    mw = w + (7 * g["nsub"] if g.get("ecc") else 0)
    pt = g.get("port_type", "1rw")
    if pt == "1r1w":
        p = [("output", 1, "mem_wr_en"), ("output", iw, "mem_wr_addr"), ("output", mw, "mem_wdata"), ("output", mw, "mem_wmask"),
             ("output", 1, "mem_rd_en"), ("output", iw, "mem_rd_addr"), ("input", mw, "mem_rdata")]
    elif pt == "2rw":
        p = [(d, wd, f"mem_{c}_{n}") for c in "ab" for d, wd, n in (("output", 1, "wr_en"), ("output", 1, "rd_en"), ("output", iw, "addr"),
                                                                     ("output", mw, "wdata"), ("output", mw, "wmask"), ("input", mw, "rdata"))]
    else:
        p = [("output", 1, "mem_wr_en"), ("output", 1, "mem_rd_en"), ("output", iw, "mem_addr"), ("output", mw, "mem_wdata"),
             ("output", mw, "mem_wmask"), ("input", mw, "mem_rdata")]
    if g.get("hw_port"):
        p += [("input", 1, "hw_req_valid"), ("output", 1, "hw_req_ready"), ("input", 1, "hw_req_write"), ("input", iw, "hw_req_addr"),
              ("input", w, "hw_req_wdata"), ("input", (w + 7) // 8, "hw_req_wstrb"), ("output", 1, "hw_resp_valid"), ("input", 1, "hw_resp_ready"),
              ("output", w, "hw_resp_rdata")]
    if g.get("ecc"):
        p += [("output", 1, "sbe_irq"), ("output", 1, "dbe_irq")]
    if g.get("sleep_pins"):
        p += [("output", 1, "mem_ls"), ("output", 1, "mem_dslp"), ("output", 1, "mem_sd")]
    return p


def mem_instance(M, b, io, hwp):
    nm, g = b["name"], b["memory"]
    w, iw = g["width_bits"], max(1, (g["entries"] - 1).bit_length())
    ecc, slp = bool(g.get("ecc")), bool(g.get("sleep_pins"))
    rl = g.get("read_latency", 1)
    L = [f"  // memory window: {g['entries']} x {w}b, stride {g['stride_bytes']} B, policy {g['commit_policy']}; Phase 7C core: "
         f"ecc {'secded' if ecc else 'none'}, read_latency {rl} (fc_sram_ecc), sleep pins {'on' if slp else 'off'}"
         + (f", HW port ({g['hw_sw_priority']})" if g.get("hw_port") else ""),
         f"  logic {nm}_cwr, {nm}_crd, {nm}_crv, {nm}_csbe, {nm}_cdbe, {nm}_isbe, {nm}_idbe; logic [{iw - 1}:0] {nm}_cad;"
         f" logic [{w - 1}:0] {nm}_cwd, {nm}_cwm, {nm}_crdat;",
         f"  logic {nm}_bwr, {nm}_brd, {nm}_brv, {nm}_bsbe, {nm}_bdbe; logic [{iw - 1}:0] {nm}_bad; logic [{w - 1}:0] {nm}_bwd, {nm}_bwm, {nm}_brdat;"]
    pt = g.get("port_type", "1rw")
    mw = w + (7 * g["nsub"] if ecc else 0)
    nc = []
    if not ecc:
        nc += [f"{nm}_sbe_irq", f"{nm}_dbe_irq"]
    if not slp:
        nc += [f"{nm}_mem_ls", f"{nm}_mem_dslp", f"{nm}_mem_sd"]
    if nc:
        L.append("  logic " + ", ".join(nc) + ";   // unused core outputs (feature off)")
    if g.get("hw_port"):
        hw = ", ".join(f".{n}({nm}_{n})" for n in ("hw_req_valid", "hw_req_ready", "hw_req_write", "hw_req_addr", "hw_req_wdata", "hw_req_wstrb",
                                                    "hw_resp_valid", "hw_resp_ready", "hw_resp_rdata"))
    else:
        L.append(f"  logic {nm}_hw_nc_r, {nm}_hw_nc_v; logic [{w - 1}:0] {nm}_hw_nc_d;")
        hw = (f".hw_req_valid(1'b0), .hw_req_ready({nm}_hw_nc_r), .hw_req_write(1'b0), .hw_req_addr({iw}'d0), .hw_req_wdata({w}'d0),"
              f" .hw_req_wstrb({(w + 7) // 8}'d0), .hw_resp_valid({nm}_hw_nc_v), .hw_resp_ready(1'b1), .hw_resp_rdata({nm}_hw_nc_d)")
    L += [f"  fc_mem_core #(.WIDTH({w}), .ENTRIES({g['entries']}), .STRIDE({g['stride_bytes']}), .POLICY({g['policy_id']}), .CTRL_OFF({g['ctrl_offset']}){hwp}, .ECCW(1'b{int(ecc)}), .SLP(1'b{int(slp)}){f', .PT({PT_ID[pt]})' if pt != '1rw' else ''}) u_mem_{nm} ({io},",
          f"    .mem_wr_en({nm}_cwr), .mem_rd_en({nm}_crd), .mem_addr({nm}_cad), .mem_wdata({nm}_cwd), .mem_wmask({nm}_cwm), .mem_rdata({nm}_crdat), .mem_rvalid({nm}_crv),",
          f"    {hw},",
          f"    .mem_rsbe({nm}_csbe), .mem_rdbe({nm}_cdbe), .inj_sbe({nm}_isbe), .inj_dbe({nm}_idbe), .sbe_irq({nm}_sbe_irq), .dbe_irq({nm}_dbe_irq),",
          f"    .mem_ls({nm}_mem_ls), .mem_dslp({nm}_mem_dslp), .mem_sd({nm}_mem_sd),",
          f"    .mem_b_wr_en({nm}_bwr), .mem_b_rd_en({nm}_brd), .mem_b_addr({nm}_bad), .mem_b_wdata({nm}_bwd), .mem_b_wmask({nm}_bwm), .mem_b_rdata({nm}_brdat),"
          f" .mem_b_rvalid({nm}_brv), .mem_b_rsbe({nm}_bsbe), .mem_b_rdbe({nm}_bdbe));"]
    if pt == "1rw":
        L += [f"  assign {nm}_brdat = '0; assign {nm}_brv = 1'b0; assign {nm}_bsbe = 1'b0; assign {nm}_bdbe = 1'b0;   // single-port: channel B unused"]
        ma = dict(wr=f"{nm}_mem_wr_en", rd=f"{nm}_mem_rd_en", ad=f"{nm}_mem_addr", wd=f"{nm}_mem_wdata", wm=f"{nm}_mem_wmask", rq=f"{nm}_mem_rdata")
        mb = None
    elif pt == "1r1w":   # A = write port, B = read port
        L += [f"  logic {nm}_a_rd_nc, {nm}_b_wr_nc; logic [{iw - 1}:0] {nm}_a_ad; logic [{mw - 1}:0] {nm}_b_wd_nc, {nm}_b_wm_nc, {nm}_a_rq;",
              f"  assign {nm}_mem_wr_addr = {nm}_a_ad; assign {nm}_a_rq = '0;"]
        ma = dict(wr=f"{nm}_mem_wr_en", rd=f"{nm}_a_rd_nc", ad=f"{nm}_a_ad", wd=f"{nm}_mem_wdata", wm=f"{nm}_mem_wmask", rq=f"{nm}_a_rq")
        mb = dict(wr=f"{nm}_b_wr_nc", rd=f"{nm}_mem_rd_en", ad=f"{nm}_mem_rd_addr", wd=f"{nm}_b_wd_nc", wm=f"{nm}_b_wm_nc", rq=f"{nm}_mem_rdata")
    else:
        ma = {k: f"{nm}_mem_a_{v}" for k, v in dict(wr="wr_en", rd="rd_en", ad="addr", wd="wdata", wm="wmask", rq="rdata").items()}
        mb = {k: f"{nm}_mem_b_{v}" for k, v in dict(wr="wr_en", rd="rd_en", ad="addr", wd="wdata", wm="wmask", rq="rdata").items()}
    L += [f"  fc_sram_ecc #(.WIDTH({w}), .IW({iw}), .RL({rl}), .ECC(1'b{int(ecc)})) u_sram_{nm} (.clk({nm}_clk), .rst_n({nm}_trst_n),",
          f"    .c_wr_en({nm}_cwr), .c_rd_en({nm}_crd), .c_addr({nm}_cad), .c_wdata({nm}_cwd), .c_wmask({nm}_cwm), .c_rdata({nm}_crdat), .c_rvalid({nm}_crv),",
          f"    .c_sbe({nm}_csbe), .c_dbe({nm}_cdbe), .inj_sbe({nm}_isbe), .inj_dbe({nm}_idbe),",
          f"    .m_wr_en({ma['wr']}), .m_rd_en({ma['rd']}), .m_addr({ma['ad']}), .m_wdata({ma['wd']}), .m_wmask({ma['wm']}), .m_rdata({ma['rq']}));"]
    if mb:
        L += [f"  fc_sram_ecc #(.WIDTH({w}), .IW({iw}), .RL({rl}), .ECC(1'b{int(ecc)})) u_sramb_{nm} (.clk({nm}_clk), .rst_n({nm}_trst_n),",
              f"    .c_wr_en({nm}_bwr), .c_rd_en({nm}_brd), .c_addr({nm}_bad), .c_wdata({nm}_bwd), .c_wmask({nm}_bwm), .c_rdata({nm}_brdat), .c_rvalid({nm}_brv),",
              f"    .c_sbe({nm}_bsbe), .c_dbe({nm}_bdbe), .inj_sbe({nm}_isbe), .inj_dbe({nm}_idbe),",
              f"    .m_wr_en({mb['wr']}), .m_rd_en({mb['rd']}), .m_addr({mb['ad']}), .m_wdata({mb['wd']}), .m_wmask({mb['wm']}), .m_rdata({mb['rq']}));"]
    return L


def any_mem_core(M):
    return any(mem_core(b.get("memory") or {}) for b in M["blocks"] if b.get("kind") == "memory")


def mem_findings(M, fs):
    for b in M["blocks"]:
        g = b.get("memory") or {}
        if g.get("port_type", "1rw") != "1rw" and not (g.get("hw_port") and g.get("atom")):
            fs.append(_f("FC907", f"/blocks/{b['family']}/memory/port_type", f"memory {b['name']}: port_type {g['port_type']} needs hw_port: true with entry atomicity "
                         "(commit_on_last_word_only or shadow)", "Add hw_port: true (and keep the default atomicity) or use port_type: 1rw."))
        if g.get("ecc") and g["commit_policy"] == "always_rmw":
            fs.append(_f("FC906", f"/blocks/{b['family']}/memory/ecc", f"memory {b['name']}: ecc secded with commit_policy always_rmw would re-encode an uncorrectable entry",
                         "Use on_last_word, explicit_flush or write_through with ecc."))


def mem_header_lines(M, m, g):
    L = []
    for v in m["map"]:
        b = next(x for x in M["blocks"] if x["name"] == v["block"])
        mg = b.get("memory") or {}
        if b.get("kind") != "memory" or not mem_core(mg) or v["lo"] != v["view_base"]:
            continue
        c = v["view_base"] + mg["ctrl_offset"]
        p = f"{g}_{b['name'].upper()}"
        L += ["", f"/* ---- Phase 7C memory {b['name']}: ecc {mg.get('ecc', 'none')}, sleep pins {'on' if mg.get('sleep_pins') else 'off'} ---- */"]
        if mg.get("ecc"):
            L += [f"#define {p}_ECC_INJ_ADDR 0x{c + 4:08x}u     /* bit0 SBE, bit1 DBE: corrupt the next SRAM write */",
                  f"#define {p}_SBE_COUNT_ADDR 0x{c + 8:08x}u   /* saturating; any write clears */",
                  f"#define {p}_ECC_STATUS_ADDR 0x{c + 12:08x}u  /* bit0 SBE, bit1 DBE; sticky, write 1 to clear */"]
        if mg.get("sleep_pins"):
            L += [f"#define {p}_MEM_PWR_ADDR 0x{c + 16:08x}u     /* 0 on, 1 light sleep when idle, 2 deep sleep, 3 shut down */",
                  f"#define {p}_MEM_PWR_ON 0u", f"#define {p}_MEM_PWR_LS 1u", f"#define {p}_MEM_PWR_DSLP 2u", f"#define {p}_MEM_PWR_SD 3u"]
    return L

