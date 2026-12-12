"""Phase 7A: widened master bundle + dynamic security (MM-2), per-leaf timeout + fault capture (FAB-7), HW/SW memory
entry atomicity + starvation bounds (memory side lives in soc.mem_geom / fc_mem_coalesce), shadow-commit register
banks (REG-8, csrgen.py) and composite-array broadcast / multicast write windows.

Design choices (all opt-in; a spec that uses none of them generates byte-identical RTL to Phase 6):
  * The bundle is widened once, at the master edge only: AXI4-Lite masters get an fc_bus_axi4lite_sx adapter whose
    request carries a sideband {user, id, size, prot, addr[63:32]} above the 69-bit core bundle. The sideband is
    consumed by the security stage right after decode; leaves keep the 69-bit core bundle (nothing behind the decode
    needs it), so the 2 GHz core, queues and CDC FIFOs do not grow.
  * Security is resolved per (master, target) after the decode: AxPROT secure / privileged requirements, runtime
    firewall locks and the 64-bit aperture check turn the request into an error-leaf request (SLVERR, or DECERR for an
    address outside the aperture). on_deny then maps every fabric-generated denial (unmapped, permission, security)
    per master at the error leaf: slverr (default: keep the decode's code, DECERR for holes / aperture, SLVERR for
    permission / security / firewall) | decerr (every denial DECERR) | raz_wi (OKAY, reads 0, writes dropped).
  * Leaf timeouts sit in the leaf clock domain (fc_leaf_timeout) and answer with an internal code 01 that carries the
    faulting global address; the master edge latches it (fc_fault_cap) and converts it to SLVERR with rdata 0.
  * Broadcast windows are expanded per master before the decode (fc_bcast), so every unicast write goes through the
    normal decode, permission / security checks, OT and ordering: no new paths into the leaves and no deadlock.
"""
from .findings import Finding

ON_DENY = {"slverr": 0, "decerr": 1, "raz_wi": 2}
FW_REGS = [("WLOCK", 0x0, "W1S"), ("RLOCK", 0x4, "W1S"), ("INFO", 0x8, "RO")]
FC_REGS = [("STATUS", 0x0, "W1C"), ("ADDR", 0x4, "RO"), ("COUNT", 0x8, "RO")]


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def _pow2(x):
    p = 1
    while p < x:
        p <<= 1
    return p


def add_blocks(raw):
    """firewall: {base} and fault_capture: {base} become fabric-clock CSR blocks (before structure expansion)."""
    for key, kind, dn in (("firewall", "firewall", "firewall"), ("fault_capture", "faultcap", "fault")):
        c = raw.get(key)
        if c:
            raw["blocks"].append({"name": c.get("name", dn), "base": c["base"], "kind": kind})   # fabric clock, always-on


def elaborate(raw, M, fs):
    B, masters = M["blocks"], M["masters"]
    T = len(B)
    fc = M["fabric_clock"]
    rawm = {m["name"]: m for m in raw["masters"]}
    pds = M["power_domains"]
    # ---- firewall
    fwb = next((b for b in B if b.get("kind") == "firewall"), None)
    lockable = [t for t, b in enumerate(B) if b.get("lockable")]
    if lockable and fwb is None:
        fs.append(_f("FC801", "/firewall", f"{len(lockable)} block(s) are marked firewall: true but there is no firewall block",
                     "Add a top-level firewall: {base: ...} (lock-until-reset CSR)."))
    if fwb is not None:
        if not 1 <= len(lockable) <= 32:
            fs.append(_f("FC802", "/firewall", f"{len(lockable)} lockable blocks; one firewall locks 1..32", "Mark 1..32 blocks with firewall: true."))
        if fwb.get("lockable"):
            fs.append(_f("FC802", "/firewall", "the firewall block cannot lock itself", "Drop firewall: true from it."))
        fwb["firewall"] = {"blocks": [B[t]["name"] for t in lockable],
                           "registers": [{"name": n, "offset": o, "access": a} for n, o, a in FW_REGS]}
        M["firewall"] = {"block": fwb["name"], "bits": {B[t]["name"]: k for k, t in enumerate(lockable)}}
    # ---- fail-closed control CSRs: the firewall locks and the fault-capture record (faulting addresses of secure
    # blocks) are always secure + privileged only, whatever the spec says (Wave 1). A non-secure or unprivileged
    # access gets SLVERR (or the master's on_deny code), so untrusted software can neither lock out secure firmware
    # nor read where a secure access faulted.
    for b in B:
        if b.get("kind") in ("firewall", "faultcap"):
            b["require_secure"] = True
            b["require_privileged"] = True
    # ---- masters: on_deny, AxPROT, static attributes
    any_req = False
    for i, m in enumerate(masters):
        r = rawm.get(m["name"], {})
        od = r.get("on_deny", raw.get("on_deny", "slverr"))
        sec_t = sorted({v["tgt"] for v in m["map"] if v.get("sec") or B[v["tgt"]].get("require_secure")})
        priv_t = sorted({v["tgt"] for v in m["map"] if v.get("priv") or B[v["tgt"]].get("require_privileged")})
        any_req |= bool(sec_t or priv_t)
        pp = r.get("security_prot")
        if pp is None:
            pp = m["bus"] == "axi4-lite" and bool(sec_t or priv_t)
        if pp and m["bus"] != "axi4-lite":
            fs.append(_f("FC803", f"/masters/{m['name']}/security_prot", f"{m['bus']} master '{m['name']}' has no AxPROT ports",
                         "Drop security_prot and give the master static secure / privileged attributes."))
            pp = False
        if (sec_t or priv_t) and not pp and "secure" not in r and "privileged" not in r:
            fs.append(_f("FC804", f"/masters/{m['name']}", f"master '{m['name']}' reaches secure / privileged blocks without AxPROT; it defaults "
                         "to non-secure + unprivileged and is denied there (fail closed)",
                         "Set secure: true / privileged: true on the master if it really is trusted (or enable security_prot).", "warning"))
        sec = {"on_deny": od, "prot_ports": bool(pp), "secure": bool(r.get("secure", False)), "privileged": bool(r.get("privileged", False)),
               "firewall_exempt": bool(r.get("firewall_exempt", False)), "secure_targets": sec_t, "privileged_targets": priv_t,
               "addr_hi": r.get("addr_hi", 0)}
        if od != "slverr" or pp or sec_t or priv_t or fwb is not None or "secure" in r or "privileged" in r or raw.get("bundle"):
            m["security"] = sec
        if r.get("completion_timeout_cycles"):
            m["completion_timeout_cycles"] = r["completion_timeout_cycles"]
    # ---- bundle
    bc = raw.get("bundle") or {}
    if bc or any((m.get("security") or {}).get("prot_ports") for m in masters):
        aw, idw, uw = bc.get("addr_width", 32), bc.get("id_width", 0), bc.get("user_width", 0)
        ahw = 32 if aw == 64 else 0
        sbw = ahw + 6 + max(1, idw) + max(1, uw)
        M["bundle"] = {"addr_width": aw, "id_width": idw, "user_width": uw, "sideband_bits": sbw, "rqw": 69 + sbw,
                       "layout": {"addr_hi": [69, ahw] if ahw else None, "prot": [69 + ahw, 3], "size": [72 + ahw, 3],
                                  "id": [75 + ahw, max(1, idw)], "user": [75 + ahw + max(1, idw), max(1, uw)]}}
    if any_req or fwb is not None or (M.get("bundle") or {}).get("addr_width") == 64:
        M["security_stage"] = True
    # ---- timeouts + fault capture
    tos = [b for b in B if b.get("timeout_cycles")]
    fcb = next((b for b in B if b.get("kind") == "faultcap"), None)
    if tos or fcb is not None:
        M["fault"] = {"block": fcb["name"] if fcb else None, "leaves": {b["name"]: b["timeout_cycles"] for b in tos}}
        if fcb is not None:
            fcb["faultcap"] = {"registers": [{"name": n, "offset": o, "access": a} for n, o, a in FC_REGS]}
        if not tos:
            fs.append(_f("FC805", "/fault_capture", "fault_capture without any block timeout_cycles: nothing can fault", "Set timeout_cycles on leaves.", "warning"))
    # ---- broadcast windows
    arrays = {}
    for rb in raw["blocks"]:
        par = rb.get("_parent")
        bcfg = (par or {}).get("broadcast") if par else (rb.get("broadcast") or ({"base": rb["broadcast_base"]} if "broadcast_base" in rb else None))
        if not bcfg or not rb.get("enabled", True):
            continue
        if par:
            arrays.setdefault(par["name"], {"name": par["name"], "base": par["base"], "stride": par["stride"], "count": par["count"], "cfg": bcfg})
        elif rb.get("count", 1) > 1:
            arrays.setdefault(rb["name"], {"name": rb["name"], "base": rb["base"], "stride": rb.get("stride", rb.get("_span", 0)), "count": rb["count"], "cfg": bcfg})
    for a, A in sorted(arrays.items()):
        fam = [t for t, b in enumerate(B) if (b.get("array") or {}).get("name") == a or (b["family"] == a and not b.get("array"))]
        if not A["stride"]:
            A["stride"] = B[fam[1]]["base"] - B[fam[0]]["base"] if len(fam) > 1 else 0x100
        win = _pow2(A["stride"])
        lo = A["cfg"]["base"]
        A.update({"win": win, "lo": lo, "hi": lo + 2 * win, "mask": A["cfg"].get("mask", True), "targets": fam})
        if lo % (2 * win):
            fs.append(_f("FC806", f"/blocks/{a}/broadcast/base", f"broadcast window 0x{lo:x} must be aligned to its size 0x{2 * win:x}",
                         f"Use a multiple of 0x{2 * win:x}."))
        if A["count"] > 64 or A["count"] < 2:
            fs.append(_f("FC807", f"/blocks/{a}/broadcast", f"{a}: broadcast needs 2..64 instances (has {A['count']})", "Split the array."))
        for b in B:
            if b["base"] < A["hi"] and lo < b["base"] + b["span"]:
                fs.append(_f("FC808", f"/blocks/{a}/broadcast/base", f"broadcast window 0x{lo:x}-0x{A['hi'] - 1:x} overlaps block {b['name']}", "Move the window."))
        if len(fam) != A["count"] * max(1, len({(B[t].get("array") or {}).get("sub") for t in fam})):
            fs.append(_f("FC807", f"/blocks/{a}/broadcast", f"{a}: an instance is disabled; broadcast needs the whole array", "Enable every instance."))
    if arrays:
        M["broadcast"] = {a: {k: A[k] for k in ("base", "stride", "count", "win", "lo", "hi", "mask")} for a, A in sorted(arrays.items())}
        for m in masters:
            wr = {v["tgt"] for v in m["map"] if v["perm"] in ("RW", "WO")}
            xs = []
            for a, A in sorted(arrays.items()):
                if wr & set(A["targets"]):
                    off = m["base_offset"]
                    xs.append({"array": a, "lo": off + A["lo"], "pe0": off + A["base"], "stride": A["stride"], "win": A["win"], "count": A["count"]})
            if xs:
                m["bcast"] = xs
    # ---- memories: starvation bound + atomicity sanity
    for b in B:
        g = b.get("memory")
        if not g or not g.get("hw_port"):
            continue
        if g["hw_sw_priority"] == "hw_priority" and not g.get("max_stall_cycles"):
            fs.append(_f("FC809", f"/blocks/{b['family']}/memory/max_stall_cycles",
                         f"memory {b['name']}: hw_priority without max_stall_cycles lets continuous HW traffic starve software forever",
                         "Set max_stall_cycles (e.g. 8) or use round_robin.", "warning"))
        if g.get("atomicity") == "allow_partial" and g["nsub"] > 1:
            fs.append(_f("FC810", f"/blocks/{b['family']}/memory/atomicity",
                         f"memory {b['name']}: HW can read a half-written {g['width_bits']}-bit entry (allow_partial / {g['commit_policy']})",
                         "Use atomicity: commit_on_last_word_only or shadow.", "warning"))
    for e in M.pop("_mem_errors", []):
        fs.append(e)
    M["p7a_edge"] = bool(M.get("bundle") or arrays or M.get("fault"))
    if not M["p7a_edge"]:
        M.pop("p7a_edge")


def perf_findings(M, L0):
    """FAB-7 pre-RTL check: a leaf's timeout + the fabric path must fire before the master's own completion timeout."""
    fs = []
    fc = M["fabric_clock"]
    Tf = M["clocks"][fc]["period_ps"]
    B = {b["name"]: b for b in M["blocks"]}
    for m in M["masters"]:
        ct = m.get("completion_timeout_cycles")
        if not ct:
            continue
        for n in sorted({v["block"] for v in m["map"]}):
            b = B[n]
            to = b.get("timeout_cycles")
            if not to:
                if b.get("kind") == "external" or (b.get("memory") or {}).get("hw_port"):
                    fs.append(_f("FC812", f"/blocks/{b['family']}/timeout_cycles", f"master {m['name']} (completion timeout {ct} cycles) reaches {n} which has no "
                                 "timeout_cycles: a stalled leaf hangs the master", "Set timeout_cycles on the block.", "warning"))
                continue
            tot = L0[n] / Tf + to * M["clocks"][b["clock"]]["period_ps"] / Tf
            if tot > ct:
                fs.append(_f("FC811", f"/masters/{m['name']}/completion_timeout_cycles",
                             f"{n}: leaf timeout {to} {b['clock']} cycles + fabric path {L0[n] / Tf:.1f} = {tot:.1f} {fc} cycles > master "
                             f"{m['name']} completion timeout {ct}: the master times out before the fabric answers SLVERR",
                             f"Lower {n}.timeout_cycles to <= {int((ct - L0[n] / Tf) * Tf / M['clocks'][b['clock']]['period_ps'])} or raise completion_timeout_cycles."))
    return fs


# ------------------------------------------------------------------ RTL
def rqw(M):
    return (M.get("bundle") or {}).get("rqw", 69)


def master_ports(M, m):
    bd = M.get("bundle")
    if not bd or m["bus"] != "axi4-lite":
        return None
    sec = m.get("security") or {}
    aw, idw, uw = bd["addr_width"], bd["id_width"], bd["user_width"]

    def ax(ch):
        p = [("input", aw, f"{ch}addr")]
        if sec.get("prot_ports"):
            p.append(("input", 3, f"{ch}prot"))
        if idw:
            p.append(("input", idw, f"{ch}id"))
        if uw:
            p.append(("input", uw, f"{ch}user"))
        return p + [("input", 1, f"{ch}valid"), ("output", 1, f"{ch}ready")]
    return (ax("aw") + [("input", 32, "wdata"), ("input", 4, "wstrb"), ("input", 1, "wvalid"), ("output", 1, "wready"), ("output", 2, "bresp")]
            + ([("output", idw, "bid")] if idw else []) + [("output", 1, "bvalid"), ("input", 1, "bready")]
            + ax("ar") + [("output", 32, "rdata"), ("output", 2, "rresp")] + ([("output", idw, "rid")] if idw else [])
            + [("output", 1, "rvalid"), ("input", 1, "rready")])


def _static_sb(M, m):
    """Sideband of a master without AxPROT ports: prot = {data, !secure, privileged}, size = 4 bytes, id / user 0."""
    bd = M["bundle"]
    sec = m.get("security") or {}
    prot = (0 if sec.get("secure", False) else 2) | (1 if sec.get("privileged", False) else 0)
    lay = bd["layout"]
    v = (prot << (lay["prot"][0] - 69)) | (2 << (lay["size"][0] - 69))
    if lay["addr_hi"]:
        v |= sec.get("addr_hi", 0) & 0xFFFFFFFF
    return f"{bd['sideband_bits']}'h{v:x}"


def master_lines(M, i, m, grouped, rwp):
    """Master adapter + edge chain (broadcast expanders, fault-code normalisation). None = Phase 6 emission."""
    if not M.get("p7a_edge"):
        return None
    from .soc import BUSES
    fc, W, bd = M["fabric_clock"], rqw(M), M.get("bundle")
    nm, e = m["name"], f"e{i}"
    xs = m.get("bcast", [])
    J = len(xs)
    cv, cr, cd = (f"m0_valid[{i}]", f"m0_ready[{i}]", f"m0_data[{i}]") if grouped else (f"m_req_valid[{i}]", f"m_req_ready[{i}]", f"m_req_data[{i}]")
    L = [f"  // master {i}: {nm} ({m['bus']}, OT {m['ot_depth']}{', ' + m['rw_policy'] if m.get('rw_policy') else ''})"
         + (f"; bundle {W} bits" if W != 69 else "") + (f"; {J} broadcast expander(s)" if J else ""),
         f"  logic [{J}:0] {e}_qv, {e}_qr, {e}_sv, {e}_sr; logic [{W - 1}:0] {e}_qd [0:{J}]; logic [34:0] {e}_sd [0:{J}];"]
    io = (f".req_valid({e}_qv[0]), .req_ready({e}_qr[0]), .req_data({'%s_nd' % e if (W != 69 and not (bd and m['bus'] == 'axi4-lite')) else e + '_qd[0]'}),"
          f" .resp_valid({e}_sv[0]), .resp_ready({e}_sr[0]), .resp_data({e}_sd[0])")
    if bd and m["bus"] == "axi4-lite":
        sec = m.get("security") or {}
        prot = (0 if sec.get("secure", False) else 2) | (1 if sec.get("privileged", False) else 0)
        idw, uw = bd["id_width"], bd["user_width"]
        c = []
        for ch in ("aw", "ar"):
            c += [f".s_{ch}addr({nm}_{ch}addr)", f".s_{ch}prot({nm}_{ch}prot)" if sec.get("prot_ports") else f".s_{ch}prot(3'd{prot})",
                  f".s_{ch}id({nm}_{ch}id)" if idw else f".s_{ch}id(1'b0)", f".s_{ch}user({nm}_{ch}user)" if uw else f".s_{ch}user(1'b0)",
                  f".s_{ch}valid({nm}_{ch}valid)", f".s_{ch}ready({nm}_{ch}ready)"]
        c += [f".s_{n}({nm}_{n})" for n in ("wdata", "wstrb", "wvalid", "wready", "bresp", "bvalid", "bready", "rdata", "rresp", "rvalid", "rready")]
        if idw:
            c += [f".s_bid({nm}_bid)", f".s_rid({nm}_rid)"]
        else:
            L.append(f"  logic {e}_nc_bid, {e}_nc_rid;")
            c += [f".s_bid({e}_nc_bid)", f".s_rid({e}_nc_rid)"]
        L += [f"  fc_bus_axi4lite_sx #(.OT({m['ot_depth']}){rwp}, .AXW({bd['addr_width']}), .IDW({max(1, idw)}), .UW({max(1, uw)})) u_m_{nm} (.clk(clk_{fc}), .rst_n(rn_{fc}),",
              "    " + ", ".join(c) + ",", f"    {io});"]
    else:
        bp = BUSES[m["bus"]]
        conns = ", ".join(f".s_{n}({nm}_{n})" for _, _, n in bp["ports"])
        if W != 69:
            L.append(f"  logic [68:0] {e}_nd; assign {e}_qd[0] = {{{_static_sb(M, m)}, {e}_nd}};   // static sideband (no AxPROT ports)")
        L += [f"  {bp['module']} #(.OT({m['ot_depth']}){rwp}) u_m_{nm} (.clk(clk_{fc}), .rst_n(rn_{fc}), {conns},", f"    {io});"]
    for j, x in enumerate(xs):
        L += [f"  // broadcast window {x['array']}[*] @0x{x['lo']:08x} (+0x{x['win']:x}: MASK_LO/HI) -> {x['count']} unicast writes, one response",
              f"  fc_bcast #(.RQW({W}), .N({x['count']}), .LO(32'h{x['lo']:08x}), .WIN({x['win']}), .STR(32'h{x['stride']:x}), .PE0(32'h{x['pe0']:08x}), .AW({M['aw']}))"
              f" u_bc_{nm}_{x['array']} (.clk(clk_{fc}), .rst_n(rn_{fc}),",
              f"    .u_req_valid({e}_qv[{j}]), .u_req_ready({e}_qr[{j}]), .u_req_data({e}_qd[{j}]), .u_resp_valid({e}_sv[{j}]), .u_resp_ready({e}_sr[{j}]), .u_resp_data({e}_sd[{j}]),",
              f"    .d_req_valid({e}_qv[{j + 1}]), .d_req_ready({e}_qr[{j + 1}]), .d_req_data({e}_qd[{j + 1}]), .d_resp_valid({e}_sv[{j + 1}]), .d_resp_ready({e}_sr[{j + 1}]), .d_resp_data({e}_sd[{j + 1}]));"]
    norm = (f"(m_resp_data[{i}][33:32] == 2'b01) ? {{m_resp_data[{i}][34], 2'b10, 32'd0}} : m_resp_data[{i}];   // leaf timeout -> SLVERR"
            if M.get("fault") else f"m_resp_data[{i}];")
    L += [f"  assign {cv} = {e}_qv[{J}]; assign {e}_qr[{J}] = {cr}; assign {cd} = {e}_qd[{J}];",
          f"  assign {e}_sv[{J}] = m_resp_valid[{i}]; assign m_resp_ready[{i}] = {e}_sr[{J}]; assign {e}_sd[{J}] = {norm}",
          f"  assign m_we[{i}] = m_req_data[{i}][68]; assign m_addr[{i}] = m_req_data[{i}][67:36];"]
    return L


def decls(M, grouped):
    """Declarations that must precede the decode / core (header region)."""
    N = len(M["masters"])
    L = []
    if M.get("security_stage"):
        L.append(f"  logic [TW-1:0] m_tgt_d [0:N-1]; logic [1:0] m_code_d [0:N-1]; logic [N-1:0] m_sdeny;   // decode result before the security stage")
        if grouped:
            L.append("  logic [PW-1:0] m_path_d [0:N-1];")
    if M.get("firewall"):
        nb = len(M["firewall"]["bits"])
        L.append(f"  logic [{nb - 1}:0] fw_wlock, fw_rlock; logic [(1<<TW)-1:0] fw_wl_t, fw_rl_t;")
    if any((m.get("security") or {}).get("on_deny", "slverr") != "slverr" for m in M["masters"]):
        L.append("  logic [1:0] m_dcode [0:N-1];   // on_deny: denial code per master at the error leaf")
    if M.get("fault"):
        L.append("  logic [N-1:0] flt_v, flt_w; logic [32*N-1:0] flt_a;")
    del N
    return L


def deny_map(L, M):
    """on_deny: the error leaf answers with m_dcode (per master) instead of the raw decode code."""
    if not any((m.get("security") or {}).get("on_deny", "slverr") != "slverr" for m in M["masters"]):
        return L
    return [x.replace("30'd0, m_code[i], 32'd0", "30'd0, m_dcode[i], 32'd0") for x in L]


def tail_lines(M, grouped):
    """Security stage, on_deny codes, firewall vectors, fault events (+ a stand-alone fault latch without a CSR block)."""
    T, N = len(M["blocks"]), len(M["masters"])
    fc = M["fabric_clock"]
    L = []
    fw = M.get("firewall")
    if fw:
        tw = max(1, T.bit_length())
        for nmv, src in (("fw_wl_t", "fw_wlock"), ("fw_rl_t", "fw_rlock")):
            bits = []
            for t in range((1 << tw) - 1, -1, -1):
                k = fw["bits"].get(M["blocks"][t]["name"]) if t < T else None
                bits.append(f"{src}[{k}]" if k is not None else "1'b0")
            L.append(f"  assign {nmv} = {{{', '.join(bits)}}};")
    if M.get("security_stage"):
        ep = None
        if grouped:
            from .hier import _path_val
            ep = _path_val(M["_hier"]["paths"][T])
        lay = (M.get("bundle") or {}).get("layout") or {}
        for i, m in enumerate(M["masters"]):
            s = m.get("security") or {}
            terms = []
            consts = []
            if s.get("prot_ports"):
                pl = lay["prot"][0]
                ns, pv = f"m_req_data[{i}][{pl + 1}]", f"m_req_data[{i}][{pl}]"
            else:
                ns, pv = ("1'b0" if s.get("secure", False) else "1'b1"), ("1'b1" if s.get("privileged", False) else "1'b0")
            for key, nm, cond in (("secure_targets", "SEC", ns), ("privileged_targets", "PRIV", f"!{pv}" if not pv.startswith("1'b") else ("1'b0" if pv == "1'b1" else "1'b1"))):
                ts = s.get(key) or []
                if ts and cond != "1'b0":
                    v = sum(1 << t for t in ts)
                    tw = max(1, T.bit_length())
                    consts.append(f"  localparam logic [{(1 << tw) - 1}:0] {nm}_{i} = {1 << tw}'h{v:x};")
                    terms.append(f"({nm}_{i}[m_tgt_d[{i}]]" + ("" if cond == "1'b1" else f" && {cond}") + ")")
            if fw and not s.get("firewall_exempt"):
                terms.append(f"(m_we[{i}] ? fw_wl_t[m_tgt_d[{i}]] : fw_rl_t[m_tgt_d[{i}]])")
            hi = ""
            if lay.get("addr_hi"):
                a0 = lay["addr_hi"][0]
                hi = f"(m_req_data[{i}][{a0 + 31}:{a0}] != 32'h{s.get('addr_hi', 0) & 0xFFFFFFFF:08x})"
                terms.append(hi)
            L += [f"  // master {m['name']} security (MM-2): " + ", ".join(x for x in (
                      f"secure-only targets {s.get('secure_targets')}" if s.get("secure_targets") else "",
                      f"privileged-only targets {s.get('privileged_targets')}" if s.get("privileged_targets") else "",
                      "AxPROT ports" if s.get("prot_ports") else f"static prot (secure={s.get('secure', True)}, privileged={s.get('privileged', True)})",
                      "firewall locks" if fw and not s.get("firewall_exempt") else ("firewall-exempt" if fw else ""),
                      "64-bit aperture check" if hi else "") if x)] + consts
            L.append(f"  assign m_sdeny[{i}] = {' || '.join(terms) or chr(49) + chr(39) + 'b0'};")
            L.append(f"  assign m_tgt[{i}] = m_sdeny[{i}] ? TW'({T}) : m_tgt_d[{i}];")
            L.append(f"  assign m_code[{i}] = m_sdeny[{i}] ? " + (f"({hi} ? 2'b11 : 2'b10)" if hi else "2'b10") + f" : m_code_d[{i}];")
            if grouped:
                L.append(f"  assign m_path[{i}] = m_sdeny[{i}] ? PW'({ep}) : m_path_d[{i}];")
    if any((m.get("security") or {}).get("on_deny", "slverr") != "slverr" for m in M["masters"]):
        for i, m in enumerate(M["masters"]):
            od = (m.get("security") or {}).get("on_deny", "slverr")
            ex = {"slverr": f"m_code[{i}]", "decerr": f"(m_code[{i}] == 2'b00) ? 2'b00 : 2'b11", "raz_wi": "2'b00"}[od]
            L.append(f"  assign m_dcode[{i}] = {ex};   // {m['name']}: on_deny {od}")
    if M.get("fault"):
        for i in range(N):
            L.append(f"  assign flt_v[{i}] = m_resp_valid[{i}] && m_resp_ready[{i}] && (m_resp_data[{i}][33:32] == 2'b01); "
                     f"assign flt_w[{i}] = m_resp_data[{i}][34]; assign flt_a[{32 * i + 31}:{32 * i}] = m_resp_data[{i}][31:0];")
        if not M["fault"]["block"]:
            L += ["  // fault capture without a CSR block: status ports only",
                  "  logic flt_nc_rr, flt_nc_rv; logic [34:0] flt_nc_rd;",
                  f"  fc_fault_cap #(.N(N)) u_fault (.clk(clk_{fc}), .rst_n(rn_{fc}), .req_valid(1'b0), .req_ready(flt_nc_rr), .req_data(69'd0),",
                  "    .resp_valid(flt_nc_rv), .resp_ready(1'b1), .resp_data(flt_nc_rd), .ev_valid(flt_v), .ev_write(flt_w), .ev_addr(flt_a),",
                  "    .fault_irq(fault_irq), .fault_valid(fault_valid), .fault_master(fault_master), .fault_write(fault_write), .fault_addr(fault_addr));"]
    return L


def top_ports(M):
    if not M.get("fault"):
        return []
    return [("output", 1, "fault_irq"), ("output", 1, "fault_valid"), ("output", 8, "fault_master"), ("output", 1, "fault_write"), ("output", 32, "fault_addr")]


def instance(M, b, io):
    nm, k = b["name"], b["kind"]
    if k == "firewall":
        nb = len(M["firewall"]["bits"])
        return [f"  // runtime firewall (lock-until-reset): {nb} lockable block(s): {', '.join(M['firewall']['bits'])}",
                f"  fc_firewall #(.NB({nb})) u_fw_{nm} ({io},", "    .wlock(fw_wlock), .rlock(fw_rlock));"]
    return ["  // fault capture (FAB-7): first leaf timeout {master, write, address}, overflow, count, fault_irq",
            f"  fc_fault_cap #(.N(N)) u_fc_{nm} ({io},",
            "    .ev_valid(flt_v), .ev_write(flt_w), .ev_addr(flt_a), .fault_irq(fault_irq), .fault_valid(fault_valid), .fault_master(fault_master),",
            "    .fault_write(fault_write), .fault_addr(fault_addr));"]


def wrap_timeout(L, at, b, qa):
    """Insert fc_leaf_timeout between the leaf queue (lines before 'at') and the leaf (lines from 'at')."""
    import re
    to = b.get("timeout_cycles")
    if not to:
        return L
    nm = b["name"]
    body = [re.sub(rf"\b{nm}_(lv|lr|ld|bv|br|bd)\b", lambda x: f"{nm}_t{x.group(1)}", s) for s in L[at:]]
    W = [f"  // FAB-7 leaf timeout: {to} {b['clock']} cycles -> SLVERR (+ fault capture); late responses are drained",
         f"  logic {nm}_tlv, {nm}_tlr, {nm}_tbv, {nm}_tbr; logic [68:0] {nm}_tld; logic [34:0] {nm}_tbd;",
         f"  fc_leaf_timeout #(.TO({to}), .AW({max(2, qa)}), .BASE(32'h{b['base']:08x})) u_to_{nm} (.clk({nm}_clk), .rst_n({nm}_trst_n), .dom_rst_n(1'b1),",
         f"    .u_req_valid({nm}_lv), .u_req_ready({nm}_lr), .u_req_data({nm}_ld), .u_resp_valid({nm}_bv), .u_resp_ready({nm}_br), .u_resp_data({nm}_bd),",
         f"    .d_req_valid({nm}_tlv), .d_req_ready({nm}_tlr), .d_req_data({nm}_tld), .d_resp_valid({nm}_tbv), .d_resp_ready({nm}_tbr), .d_resp_data({nm}_tbd));"]
    return L[:at] + W + body


def needs_lib(M):
    return bool(M.get("p7a_edge") or M.get("firewall") or M.get("fault") or any(b.get("timeout_cycles") for b in M["blocks"]))


# ------------------------------------------------------------------ software outputs
def _vb(m):
    out = {}
    for v in m["map"]:
        out.setdefault(v["block"], v["view_base"])
    return out


def header_lines(M, m, g):
    L = []
    vb = _vb(m)
    sec = m.get("security") or {}
    if sec:
        L += ["", "/* ---- Phase 7A: security (MM-2) ---- */", f"#define {g}_ON_DENY_{sec['on_deny'].upper()} 1u  /* denied accesses: {sec['on_deny']} */"]
        for b in M["blocks"]:
            if b["name"] in vb:
                n = f"{g}_{b['name'].upper()}"
                if b["name"] in [M["blocks"][t]["name"] for t in sec.get("secure_targets", [])]:
                    L.append(f"#define {n}_REQUIRE_SECURE 1u")
                if b["name"] in [M["blocks"][t]["name"] for t in sec.get("privileged_targets", [])]:
                    L.append(f"#define {n}_REQUIRE_PRIVILEGED 1u")
    fw = M.get("firewall")
    if fw and fw["block"] in vb:
        base = vb[fw["block"]]
        L += ["", "/* ---- Phase 7A: runtime firewall (write-1-to-set, cleared only by reset) ---- */",
              f"#define {g}_FW_WLOCK_ADDR 0x{base:08x}u", f"#define {g}_FW_RLOCK_ADDR 0x{base + 4:08x}u"]
        for n, k in fw["bits"].items():
            L.append(f"#define {g}_FW_BIT_{n.upper()} (1u << {k})")
        L.append(f"static inline void {g.lower()}_fw_lock(uint32_t wbits, uint32_t rbits) {{ *(volatile uint32_t *)(uintptr_t){g}_FW_WLOCK_ADDR = wbits; "
                 f"*(volatile uint32_t *)(uintptr_t){g}_FW_RLOCK_ADDR = rbits; }}")
    flt = M.get("fault")
    if flt and flt["block"] and flt["block"] in vb:
        base = vb[flt["block"]]
        L += ["", "/* ---- Phase 7A: fault capture (leaf timeouts, FAB-7) ---- */",
              f"#define {g}_FAULT_STATUS_ADDR 0x{base:08x}u  /* [0] VALID w1c [1] OVERFLOW w1c [2] WRITE [15:8] MASTER */",
              f"#define {g}_FAULT_ADDR_ADDR 0x{base + 4:08x}u", f"#define {g}_FAULT_COUNT_ADDR 0x{base + 8:08x}u"]
        for k, mm in enumerate(M["masters"]):
            L.append(f"#define {g}_FAULT_MASTER_{mm['name'].upper()} {k}u")
    for x in m.get("bcast", []):
        n = f"{g}_{x['array'].upper()}"
        L += ["", f"/* ---- Phase 7A: {x['array']}[0..{x['count'] - 1}] broadcast window: one write -> every enabled instance ---- */",
              f"#define {n}_BCAST_BASE 0x{x['lo']:08x}u", f"#define {n}_BCAST_ADDR(off) ({n}_BCAST_BASE + (uint32_t)(off))",
              f"#define {n}_BCAST_MASK_LO_ADDR 0x{x['lo'] + x['win']:08x}u"]
        if x["count"] > 32:
            L.append(f"#define {n}_BCAST_MASK_HI_ADDR 0x{x['lo'] + x['win'] + 4:08x}u")
        L += [f"#define {n}_BCAST_ALL 0x{(1 << x['count']) - 1:x}ULL",
              f"static inline void {n.lower()}_bcast_write(uint32_t off, uint32_t v) {{ *(volatile uint32_t *)(uintptr_t){n}_BCAST_ADDR(off) = v; }}",
              f"static inline void {n.lower()}_bcast_mask(uint64_t m) {{ *(volatile uint32_t *)(uintptr_t){n}_BCAST_MASK_LO_ADDR = (uint32_t)m;"
              + (f" *(volatile uint32_t *)(uintptr_t){n}_BCAST_MASK_HI_ADDR = (uint32_t)(m >> 32);" if x["count"] > 32 else "") + " }"]
    for b in M["blocks"]:
        if b["name"] in vb and b.get("shadow_commit") and b.get("array", {}).get("index", 0) == 0:
            from .csrgen import shadow_regs
            shn, cr, cm = shadow_regs(b)
            n = f"{g}_{b['family'].upper()}"
            L += ["", f"/* ---- Phase 7A REG-8: {b['family']} shadow registers {sorted(shn)} go live together on {b['shadow_commit']} ---- */",
                  f"#define {n}_SHADOW_COMMIT_OFFSET 0x{next(r['offset'] for r in b['registers'] if r['name'] == cr):x}u",
                  f"#define {n}_SHADOW_COMMIT_VALUE 0x{cm & -cm:08x}u"]
    if any(b.get("timeout_cycles") and b["name"] in vb for b in M["blocks"]):
        L += ["", "/* ---- Phase 7A: leaf timeouts (an expired access returns SLVERR; see FAULT_* ) ---- */"]
        for b in M["blocks"]:
            if b.get("timeout_cycles") and b["name"] in vb:
                L.append(f"#define {g}_{b['name'].upper()}_TIMEOUT_CYCLES {b['timeout_cycles']}u")
    return L


def python_lines(M, m):
    L = []
    xs = m.get("bcast", [])
    if xs:
        L += ["", "# ---- Phase 7A: broadcast windows (one write reaches every enabled array instance) ----",
              "BROADCAST = {" + ", ".join(f"{x['array']!r}: {{'base': 0x{x['lo']:08x}, 'mask_lo': 0x{x['lo'] + x['win']:08x}, 'mask_hi': 0x{x['lo'] + x['win'] + 4:08x}, "
                                          f"'count': {x['count']}, 'stride': 0x{x['stride']:x}}}" for x in xs) + "}",
              "", "",
              "async def bcast_write(bus, array, off, value):",
              '    """One bus write; the fabric fans it out to every enabled instance and returns one (OR-ed) response."""',
              "    await bus.write(BROADCAST[array]['base'] + off, value & 0xFFFFFFFF)",
              "", "",
              "async def bcast_mask(bus, array, mask):",
              '    """Select the instances a broadcast reaches (bit k = instance k); per master, reset all-ones."""',
              "    b = BROADCAST[array]",
              "    await bus.write(b['mask_lo'], mask & 0xFFFFFFFF)",
              "    if b['count'] > 32:",
              "        await bus.write(b['mask_hi'], (mask >> 32) & 0xFFFFFFFF)"]
    sec = m.get("security")
    if sec:
        L += ["", f"ON_DENY = {sec['on_deny']!r}  # Phase 7A: slverr | decerr | raz_wi (reads 0, writes dropped)"]
    if M.get("fault") and M["fault"]["block"]:
        L += [f"FAULT_MASTERS = {[x['name'] for x in M['masters']]!r}"]
    return L


def markdown_lines(M, m):
    L = []
    sec = m.get("security")
    rows = []
    if sec:
        rows.append(f"| denied accesses (on_deny) | {sec['on_deny']} |")
        rows.append(f"| AxPROT | {'ports (awprot/arprot)' if sec['prot_ports'] else 'static: secure=' + str(sec['secure']) + ', privileged=' + str(sec['privileged'])} |")
        if sec.get("secure_targets"):
            rows.append(f"| secure-only blocks | {', '.join(M['blocks'][t]['name'] for t in sec['secure_targets'])} |")
        if sec.get("privileged_targets"):
            rows.append(f"| privileged-only blocks | {', '.join(M['blocks'][t]['name'] for t in sec['privileged_targets'])} |")
    if M.get("firewall"):
        rows.append(f"| firewall ({M['firewall']['block']}) | lockable: {', '.join(M['firewall']['bits'])}{' (this master is exempt)' if (sec or {}).get('firewall_exempt') else ''} |")
    if M.get("bundle"):
        bd = M["bundle"]
        rows.append(f"| master bundle | {bd['rqw']} bits: addr {bd['addr_width']}, id {bd['id_width']}, user {bd['user_width']}, prot 3, size 3 |")
    for b in M["blocks"]:
        if b.get("timeout_cycles") and any(v["block"] == b["name"] for v in m["map"]):
            rows.append(f"| timeout {b['name']} | {b['timeout_cycles']} {b['clock']} cycles -> SLVERR + fault capture |")
    for x in m.get("bcast", []):
        rows.append(f"| broadcast {x['array']}[0..{x['count'] - 1}] | write 0x{x['lo']:08x}+off (mask at 0x{x['lo'] + x['win']:08x}); reads SLVERR |")
    if rows:
        L += ["", "## Phase 7A: security, timeouts, broadcast", "", "| feature | this view |", "|---|---|"] + rows
    return L


def explain(M):
    ex = []
    for m in M["masters"]:
        s = m.get("security")
        if s:
            ex.append({"item": f"security.{m['name']}", "kind": "security", "value": s["on_deny"],
                       "binding": "masters.%s.on_deny / security_prot" % m["name"],
                       "reason": f"post-decode security stage: {len(s['secure_targets'])} secure-only, {len(s['privileged_targets'])} privileged-only target(s); "
                                 + ("AxPROT from ports" if s["prot_ports"] else "static prot") + f"; denials answered {s['on_deny']}"})
        for x in m.get("bcast", []):
            ex.append({"item": f"broadcast.{m['name']}.{x['array']}", "kind": "structure", "value": x["count"], "binding": f"{x['array']}.broadcast",
                       "reason": f"fc_bcast expands one write at 0x{x['lo']:x} into {x['count']} unicast writes (1/cycle) through the normal decode; +1 cycle on this master's other requests"})
    for b in M["blocks"]:
        if b.get("timeout_cycles"):
            ex.append({"item": f"timeout.{b['name']}", "kind": "safety", "value": b["timeout_cycles"], "binding": f"{b['family']}.timeout_cycles",
                       "reason": f"fc_leaf_timeout: no response in {b['timeout_cycles']} {b['clock']} cycles -> SLVERR, fault captured, late response drained"})
    return ex
