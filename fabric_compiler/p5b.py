"""Phase 5B: interrupts (IRQ-1..4), PMU counters (PMU-1/2), fabric performance monitors (PERF-9),
Q-channel quiescence (PWR-5), the pre-RTL wake-latency check (PWR-6) and per-block queue sizing.

The CSR-bearing controllers are blocks with kind irq / pmu / perfmon: they sit behind an fc_ext_region inside
the generated fabric, so the per-master views, permissions, OT, CDC and isolation apply to them unchanged.
"""
from .findings import Finding

KINDS = ("irq", "pmu", "perfmon")
IRQ_REGS = [("RAW", 0x0, "RO"), ("STATUS", 0x4, "W1C"), ("ENABLE", 0x8, "RW"), ("SET", 0xC, "W1S"), ("PENDING", 0x10, "RO"),
            ("GROUP", 0x14, "RO"), ("OUT", 0x18, "RO"), ("INFO", 0x1C, "RO")]
PMU_REGS = [("CTRL", 0x0, "RW"), ("OVF", 0x4, "W1C"), ("OVF_EN", 0x8, "RW"), ("INFO", 0xC, "RO")]
PMU_CNT = [("EVSEL", 0x0, "RW"), ("CNT_LO", 0x4, "RW"), ("CNT_HI", 0x8, "RW")]
PM_REGS = [("TXN", 0x0), ("STALL", 0x4), ("PEAK_OT", 0x8), ("MAX_LAT", 0xC)]


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def fabric_events(M):
    """Built-in PMU events the fabric wires directly: per-master request accept / stall / response."""
    out = []
    for i, m in enumerate(M["masters"]):
        out += [(f"fabric.{m['name']}.req", f"m_req_valid[{i}] && m_req_ready[{i}]"),
                (f"fabric.{m['name']}.stall", f"m_req_valid[{i}] && !m_req_ready[{i}]"),
                (f"fabric.{m['name']}.resp", f"m_resp_valid[{i}] && m_resp_ready[{i}]")]
    return out


def _route_masks(srcs, outs):
    route = []
    for o in outs:
        msk = 0
        for k, s in enumerate(srcs):
            if o in s.get("outputs", outs[:1]):
                msk |= 1 << k
        route.append(msk)
    return route


def elaborate(raw, model, fs):
    """Attach interrupt / PMU / perf-monitor config to their blocks, Q-channel + wake data to power domains, run PWR-6,
    and size per-block queues (block_ot, default min(4, global order depth))."""
    blocks = {b["name"]: b for b in model["blocks"]}
    fc = model["fabric_clock"]
    glob = model["order_depth"]
    dflt = raw.get("block_ot", min(4, glob))
    for b in model["blocks"]:
        bo = b.pop("_block_ot", None) or dflt
        b["block_ot"] = max(1, min(int(bo), glob))
        b["queue_aw"] = max(1, (b["block_ot"] - 1).bit_length())

    def _ctl(key, kind):
        cfg = raw.get(key)
        if not cfg:
            return None, None
        if cfg is True:
            cfg = {}
        name = cfg.get("block") or next((b["name"] for b in model["blocks"] if b.get("kind") == kind), None)
        if name not in blocks or blocks[name].get("kind") != kind:
            fs.append(_f("FC610", f"/{key}/block", f"{key} needs a block of kind '{kind}' (got {name!r})",
                         f"Add a block with kind: {kind} and name it in {key}.block."))
            return None, None
        b = blocks[name]
        if b["clock"] != fc:
            fs.append(_f("FC611", f"/{key}/block", f"{kind} block '{name}' must run on the fabric clock '{fc}'", "Put it on the fabric clock."))
        return cfg, b

    cfg, b = _ctl("interrupts", "irq")
    if b is not None:
        srcs = cfg.get("sources", [])
        outs = cfg.get("outputs", ["irq"])
        groups = sorted({s.get("group", "default") for s in srcs}) or ["default"]
        if not 1 <= len(srcs) <= 32:
            fs.append(_f("FC612", "/interrupts/sources", f"{len(srcs)} interrupt sources; one aggregator takes 1..32", "Split into several irq blocks."))
        names = [s["name"] for s in srcs]
        if len(set(names)) != len(names):
            fs.append(_f("FC613", "/interrupts/sources", "duplicate interrupt source names", "Rename them."))
        for s in srcs:
            for o in s.get("outputs", outs[:1]):
                if o not in outs:
                    fs.append(_f("FC614", f"/interrupts/sources/{s['name']}", f"unknown output line '{o}'", f"Known: {outs}"))
        edge = sum(1 << k for k, s in enumerate(srcs) if s.get("type", "level") == "edge")
        low = sum(1 << k for k, s in enumerate(srcs) if s.get("polarity", "high") == "low")
        gm = [sum(1 << k for k, s in enumerate(srcs) if s.get("group", "default") == g) for g in groups]
        b["irq"] = {"sources": [{"name": s["name"], "bit": k, "type": s.get("type", "level"), "polarity": s.get("polarity", "high"),
                                 "group": s.get("group", "default"), "priority": s.get("priority", 0), "outputs": s.get("outputs", outs[:1])}
                                for k, s in enumerate(srcs)],
                    "outputs": outs, "groups": groups, "edge_mask": edge, "actlow_mask": low, "route": _route_masks(srcs, outs), "group_masks": gm,
                    "registers": [{"name": n, "offset": o, "access": a} for n, o, a in IRQ_REGS]}
    cfg, b = _ctl("pmu", "pmu")
    if b is not None:
        evs = cfg.get("events", [])
        nc = cfg.get("counters", 4)
        if not 1 <= nc <= 8 or not 1 <= len(evs) <= 64:
            fs.append(_f("FC615", "/pmu", f"pmu: {nc} counters / {len(evs)} events (1..8 counters, 1..64 events)", "Adjust counters/events."))
        known = dict(fabric_events(model))
        b["pmu"] = {"counters": nc, "events": [{"name": e, "id": k, "source": "fabric" if e in known else "input"} for k, e in enumerate(evs)],
                    "width_bits": 64, "registers": [{"name": n, "offset": o, "access": a} for n, o, a in PMU_REGS]
                    + [{"name": f"{n}{c}", "offset": 0x10 + 0x10 * c + o, "access": a} for c in range(nc) for n, o, a in PMU_CNT]}
    cfg, b = _ctl("perf_monitors", "perfmon")
    if b is not None:
        N = len(model["masters"])
        D = 1
        while D < max(m["ot_depth"] for m in model["masters"]):
            D <<= 1
        b["perfmon"] = {"masters": [m["name"] for m in model["masters"]], "ts_depth": max(2, D),
                        "registers": [{"name": f"{m['name'].upper()}_{n}", "offset": 0x10 * i + o, "access": "RO"} for i, m in enumerate(model["masters"]) for n, o in PM_REGS]
                        + [{"name": "CTRL", "offset": 0x10 * N, "access": "WO"}, {"name": "CYCLES", "offset": 0x10 * N + 4, "access": "RO"},
                           {"name": "INFO", "offset": 0x10 * N + 8, "access": "RO"}]}
        if 0x10 * N + 12 > b["span"]:
            fs.append(_f("FC616", "/perf_monitors", f"perfmon block span 0x{b['span']:x} too small for {N} masters", f"Set size >= 0x{0x10 * N + 12:x}."))
    for n, p in sorted(raw.get("power_domains", {}).items()):
        pd = model["power_domains"][n]
        if p.get("qchannel"):
            if not pd["switchable"]:
                fs.append(_f("FC617", f"/power_domains/{n}/qchannel", f"Q-channel on non-switchable domain '{n}'", "Make it switchable or drop qchannel."))
            else:
                pd["qchannel"] = True
        if "wake_latency_ns" in p:
            pd["wake_latency_ns"] = p["wake_latency_ns"]
    wake = []
    rawm = {x["name"]: x for x in raw["masters"]}
    for m in model["masters"]:
        lim = rawm.get(m["name"], {}).get("max_wake_latency_ns")
        if lim is None:
            continue
        m["max_wake_latency_ns"] = lim
        seen = set()
        for v in m["map"]:
            pdn = blocks[v["block"]]["power_domain"]
            pd = model["power_domains"][pdn]
            if pdn in seen or not pd["switchable"] or "wake_latency_ns" not in pd:
                continue
            seen.add(pdn)
            ok = pd["wake_latency_ns"] <= lim
            wake.append({"master": m["name"], "domain": pdn, "wake_latency_ns": pd["wake_latency_ns"], "max_wake_latency_ns": lim, "ok": ok})
            if not ok:
                fs.append(_f("FC620", f"/masters/{m['name']}/max_wake_latency_ns",
                             f"master {m['name']} reaches power domain '{pdn}' whose wake latency {pd['wake_latency_ns']} ns exceeds its budget {lim} ns",
                             f"Raise max_wake_latency_ns, lower power_domains.{pdn}.wake_latency_ns, or keep '{pdn}' powered."))
    if wake:
        model["wake_checks"] = wake


def explain(M):
    ex = []
    for w in M.get("wake_checks", []):
        ex.append({"item": f"wake.{w['master']}.{w['domain']}", "kind": "power", "value": w["wake_latency_ns"],
                   "binding": f"masters.{w['master']}.max_wake_latency_ns = {w['max_wake_latency_ns']}",
                   "reason": f"domain {w['domain']} wakes in {w['wake_latency_ns']} ns {'<=' if w['ok'] else '>'} budget {w['max_wake_latency_ns']} ns"
                             + ("" if w["ok"] else " (FC620)")})
    for n, pd in sorted(M["power_domains"].items()):
        if pd.get("qchannel"):
            ex.append({"item": f"qchannel.{n}", "kind": "power", "value": "fc_qchannel", "binding": f"power_domains.{n}.qchannel",
                       "reason": f"Q-channel on {n}: denies quiescence while requests are in flight / waiting / qactive, accepts once drained; "
                                 "new requests are held (not errored) while stopped and assert qactive"})
    ex.append({"item": "block_queues", "kind": "ot_depth", "value": sorted({b['block_ot'] for b in M['blocks']}),
               "binding": "block_ot (default min(4, global order depth))",
               "reason": f"per-block request/response queues are sized to per-block OT demand instead of the global order depth {M['order_depth']}"})
    return ex


def block_ports(b):
    k = b.get("kind")
    if k == "irq" and b.get("irq"):
        c = b["irq"]
        return [("input", len(c["sources"]), "irq_src"), ("output", len(c["outputs"]), "irq"), ("output", len(c["groups"]), "irq_group")]
    if k == "pmu" and b.get("pmu"):
        n = sum(1 for e in b["pmu"]["events"] if e["source"] == "input")
        return ([("input", n, "pmu_ev")] if n else []) + [("output", 1, "pmu_ovf_irq")]
    return []


def instance(M, b, AW, io):
    nm, k = b["name"], b["kind"]
    x = f"{nm}_x"
    L = [f"  logic {x}_req_valid, {x}_req_ready, {x}_req_write, {x}_resp_valid, {x}_resp_ready, {x}_resp_err;",
         f"  logic [31:0] {x}_req_addr, {x}_req_wdata, {x}_resp_rdata; logic [3:0] {x}_req_wstrb;",
         f"  fc_ext_region #(.AW({AW})) u_ext_{nm} ({io},",
         f"    .ext_req_valid({x}_req_valid), .ext_req_ready({x}_req_ready), .ext_req_write({x}_req_write), .ext_req_addr({x}_req_addr),",
         f"    .ext_req_wdata({x}_req_wdata), .ext_req_wstrb({x}_req_wstrb), .ext_resp_valid({x}_resp_valid), .ext_resp_ready({x}_resp_ready),",
         f"    .ext_resp_rdata({x}_resp_rdata), .ext_resp_err({x}_resp_err));"]
    rp = (f".clk({nm}_clk), .rst_n({nm}_trst_n), .rq_valid({x}_req_valid), .rq_ready({x}_req_ready), .rq_write({x}_req_write), .rq_addr({x}_req_addr), "
          f".rq_wdata({x}_req_wdata), .rs_valid({x}_resp_valid), .rs_ready({x}_resp_ready), .rs_rdata({x}_resp_rdata), .rs_err({x}_resp_err)")
    if k == "irq":
        c = b["irq"]
        n, no, ng = len(c["sources"]), len(c["outputs"]), len(c["groups"])
        route = "{" + ", ".join(f"32'h{v:08x}" for v in reversed(c["route"])) + "}"
        grp = "{" + ", ".join(f"32'h{v:08x}" for v in reversed(c["group_masks"])) + "}"
        L += [f"  // interrupt aggregator: {n} sources -> {no} output line(s), {ng} group(s); edge mask 0x{c['edge_mask']:x}, active-low mask 0x{c['actlow_mask']:x}",
              f"  fc_irq_agg #(.N({n}), .NOUT({no}), .NG({ng}), .EDGE(32'h{c['edge_mask']:08x}), .ACTLOW(32'h{c['actlow_mask']:08x}), .ROUTE({route}), .GROUP({grp})) u_irq_{nm} (",
              f"    {rp},", f"    .src({nm}_irq_src), .irq({nm}_irq), .irq_group({nm}_irq_group));"]
    elif k == "pmu":
        c = b["pmu"]
        fe = dict(fabric_events(M))
        bits, ki = [], 0
        nin = sum(1 for e in c["events"] if e["source"] == "input")
        for e in c["events"]:
            if e["source"] == "fabric":
                bits.append(f"({fe[e['name']]})")
            else:
                bits.append(f"{nm}_pmu_ev[{ki}]" if nin > 1 else f"{nm}_pmu_ev")
                ki += 1
        L += [f"  // PMU: {c['counters']} x 64-bit counters over {len(bits)} events",
              f"  logic [{len(bits) - 1}:0] {nm}_evs; assign {nm}_evs = {{{', '.join(reversed(bits))}}};",
              f"  fc_pmu #(.NC({c['counters']}), .NEV({len(bits)})) u_pmu_{nm} ({rp},", f"    .ev({nm}_evs), .ovf_irq({nm}_pmu_ovf_irq));"]
    else:
        c = b["perfmon"]
        L += ["  // fabric performance monitor: per-master transactions, stall cycles, peak OT, max latency",
              f"  fc_perf_mon #(.N(N), .D({c['ts_depth']})) u_pm_{nm} ({rp},",
              "    .req_valid(m_req_valid), .req_ready(m_req_ready), .resp_valid(m_resp_valid), .resp_ready(m_resp_ready));"]
    return L


def qchannel_ports(M):
    out = []
    used = {b["power_domain"] for b in M["blocks"]}
    for n, pd in sorted(M["power_domains"].items()):
        if pd.get("qchannel") and n in used:
            out += [("input", 1, f"qreqn_{n}"), ("output", 1, f"qacceptn_{n}"), ("output", 1, f"qdeny_{n}"), ("output", 1, f"qactive_{n}"),
                    ("input", 1, f"qdev_active_{n}")]
    return out


def qchannel_logic(M):
    """Per Q-channel domain: in-flight counter, wake request, controller. Defines q_hold_<pd>."""
    L, fc = [], M["fabric_clock"]
    for n, pd in sorted(M["power_domains"].items()):
        ts = [t for t, b in enumerate(M["blocks"]) if b["power_domain"] == n]
        if not pd.get("qchannel") or not ts:
            continue
        ins = " || ".join(f"(t_in_valid[{t}] && t_in_ready[{t}])" for t in ts)
        if (M.get("hierarchy") or {}).get("mode") == "grouped":   # Phase 6: in flight from the grant (requests inside the tree count)
            ins = "any_gnt && (" + " || ".join(f"sel_tgt == TW'({t})" for t in ts) + ")"
        outs = " || ".join(f"(t_resp_valid[{t}] && t_resp_ready[{t}])" for t in ts)
        tg = " || ".join(f"(m_tgt[i] == TW'({t}))" for t in ts)
        d1w = []
        if (M.get("hierarchy") or {}).get("mode") == "grouped":   # Phase 6: a request still in the 2-stage decode can wake/deny
            from . import hier
            reach = hier.may_reach(M, ts)
            if any(reach):
                d1w = [f"    if ({' || '.join(f'm0_valid[{i}] || d1_valid[{i}]' for i, x in enumerate(reach) if x)}) q_wake_{n} = 1'b1;   // in the 2-stage decode"]
        L += [f"  // Q-channel (PWR-5) for power domain {n}: {len(ts)} block(s)",
              f"  logic q_wake_{n}, q_in_{n}, q_out_{n}; logic [7:0] q_inflt_{n};",
              f"  assign q_in_{n} = {ins}; assign q_out_{n} = {outs};",
              "  always_comb begin", f"    q_wake_{n} = 1'b0;", f"    for (int i = 0; i < N; i++) if (m_req_valid[i] && ({tg})) q_wake_{n} = 1'b1;"] + d1w + ["  end",
              f"  always_ff @(posedge clk_{fc} or negedge rn_{fc}) if (!rn_{fc}) q_inflt_{n} <= '0; else q_inflt_{n} <= q_inflt_{n} + 8'(q_in_{n}) - 8'(q_out_{n});",
              f"  fc_qchannel u_qch_{n} (.clk(clk_{fc}), .rst_n(rn_{fc}), .qreqn(qreqn_{n}), .qacceptn(qacceptn_{n}), .qdeny(qdeny_{n}), .qactive(qactive_{n}),",
              f"    .busy(q_inflt_{n} != 8'd0), .wake_req(q_wake_{n}), .dev_active(qdev_active_{n}), .hold(q_hold_{n}));"]
    return L


def hold_decls(M):
    return [f"  logic q_hold_{n};" for n, pd in sorted(M["power_domains"].items())
            if pd.get("qchannel") and any(b["power_domain"] == n for b in M["blocks"])]


# ---------------------------------------------------------------- software outputs
def header_lines(M, m, g):
    L = []
    for v in m["map"]:
        b = next(x for x in M["blocks"] if x["name"] == v["block"])
        if b.get("kind") not in KINDS or not b.get(b.get("kind")) or v["lo"] != v["view_base"]:
            continue
        n = f"{g}_{b['name'].upper()}"
        L += ["", f"/* Phase 5B {b['kind']} block {b['name']} */"]
        for r in b[b["kind"]]["registers"]:
            L.append(f"#define {n}_{r['name']}_ADDR 0x{v['view_base'] + r['offset']:08x}u  /* {r['access']} */")
        if b["kind"] == "irq":
            for s in b["irq"]["sources"]:
                L.append(f"#define {n}_IRQ_{s['name'].upper()} (1u << {s['bit']})  /* {s['type']}, active-{s['polarity']}, group {s['group']} */")
        if b["kind"] == "pmu":
            for e in b["pmu"]["events"]:
                L.append(f"#define {n}_EV_{e['name'].upper().replace('.', '_')} {e['id']}u")
            L += ["/* atomic 64-bit read: reading CNT_LO snapshots CNT_HI; read LO first, then HI */",
                  f"static inline unsigned long long {n.lower()}_read(unsigned c) {{",
                  f"  volatile unsigned *p = (volatile unsigned *)(0x{v['view_base'] + 0x14:08x}u + 0x10u * c);",
                  "  unsigned lo = p[0]; unsigned hi = p[1];", "  return ((unsigned long long)hi << 32) | lo;", "}"]
    for n, pd in sorted(M["power_domains"].items()):
        if "wake_latency_ns" in pd:
            L.append(f"#define {M['chip'].upper()}_PD_{n.upper()}_WAKE_NS {pd['wake_latency_ns']}u")
    return L


def python_lines(M, m):
    items = {}
    for v in m["map"]:
        b = next(x for x in M["blocks"] if x["name"] == v["block"])
        if b.get("kind") in KINDS and b.get(b["kind"]) and v["lo"] == v["view_base"]:
            items[b["name"]] = {"kind": b["kind"], "base": v["view_base"], "regs": {r["name"]: r["offset"] for r in b[b["kind"]]["registers"]},
                                **({"sources": {s["name"]: s["bit"] for s in b["irq"]["sources"]}} if b["kind"] == "irq" else {}),
                                **({"events": {e["name"]: e["id"] for e in b["pmu"]["events"]}} if b["kind"] == "pmu" else {})}
    if not items:
        return []
    return ["", "# ---- Phase 5B: interrupt / PMU / perf-monitor blocks ----", f"P5B = {items!r}", "", "",
            "def pmu_read64(read32, base, c):", "    \"\"\"Atomic 64-bit counter read: CNT_LO first (snapshots CNT_HI), then CNT_HI.\"\"\"",
            "    lo = read32(base + 0x14 + 0x10 * c)", "    hi = read32(base + 0x18 + 0x10 * c)", "    return (hi << 32) | lo", ""]


def markdown_lines(M, m):
    L = []
    vis = {v["block"] for v in m["map"]}
    B = [b for b in M["blocks"] if b["name"] in vis]
    ext = [b for b in B if b.get("kind") == "external"]
    mem = [b for b in B if b.get("kind") == "memory"]
    arr = sorted({b["array"]["name"] for b in B if b.get("array")})
    if ext:
        L += ["", "## External register regions", "", "Requests leave the fabric on `<block>_ext_req_*` (valid/ready, write, addr, wdata, wstrb); "
              "responses return in order on `<block>_ext_resp_*` (rdata, err). No storage is generated.", ""]
        L += [f"- `{b['name']}` @ `0x{b['base']:08x}`, size `0x{b.get('size', b['span']):x}`" for b in ext]
    if mem:
        L += ["", "## Memory windows", "", "| block | entries | width (bits) | stride (B, 64-bit aligned) | commit policy |", "|---|---:|---:|---:|---|"]
        L += [f"| `{b['name']}` | {b['memory']['entries']} | {b['memory']['width_bits']} | {b['memory']['stride_bytes']} | {b['memory']['commit_policy']} |" for b in mem]
        L += ["", "Entry *i* sub-word *s* is at `base + i*stride + 4*s`; the control word (flush / staged index) follows the data."]
    if arr:
        L += ["", "## Composite arrays", ""]
        for a in arr:
            x = next(b["array"] for b in B if b.get("array", {}).get("name") == a)
            subs = sorted({(b["array"]["sub"], b["array"]["offset"]) for b in B if b.get("array", {}).get("name") == a}, key=lambda s: s[1])
            L.append(f"- `{a}[0..{x['count'] - 1}]`: element base `0x{x['base']:08x} + i*0x{x['stride']:x}`; sub-blocks "
                     + ", ".join(f"`{s}` (+0x{o:x})" for s, o in subs))
    if any(b.get("id_rom") for b in B):
        L += ["", "## Discovery ID ROM", "", "Read-only identification words (chip id, variant, spec hash) for software discovery."]
    enums, seen = [], set()
    for b in B:
        for r in b.get("registers", []):
            for f in r.get("fields", []):
                if f.get("enum") and (b["family"], r["name"], f["name"]) not in seen:
                    seen.add((b["family"], r["name"], f["name"]))
                    enums.append((b["family"], r["name"], f))
    if enums:
        L += ["", "## Enumerated fields", ""]
        L += [f"- `{fam}.{rn}.{f['name']}`: " + ", ".join(f"`{k}`={v}" for k, v in sorted(f["enum"].items(), key=lambda x: x[1])) for fam, rn, f in enums]
    for b in B:
        k = b.get("kind")
        if k not in KINDS or not b.get(k):
            continue
        title = {"irq": "Interrupt aggregator", "pmu": "PMU counters", "perfmon": "Fabric performance monitor"}[k]
        L += ["", f"## {title}: `{b['name']}`", "", "| register | offset | access |", "|---|---:|---|"]
        L += [f"| `{r['name']}` | `0x{r['offset']:x}` | {r['access']} |" for r in b[k]["registers"]]
        if k == "irq":
            L += ["", "| source | bit | type | polarity | group | outputs |", "|---|---:|---|---|---|---|"]
            L += [f"| `{s['name']}` | {s['bit']} | {s['type']} | active-{s['polarity']} | {s['group']} | {', '.join(s['outputs'])} |" for s in b["irq"]["sources"]]
            L += ["", "Edge sources latch in STATUS until written 1 (W1C); level sources follow the pin (W1C clears only a software set). "
                  "PENDING = STATUS & ENABLE drives the output lines and group rollups."]
        if k == "pmu":
            L += ["", "Events: " + ", ".join(f"{e['id']}=`{e['name']}` ({e['source']})" for e in b["pmu"]["events"]),
                  "", "Read CNT_LO before CNT_HI: the LO read snapshots HI, so the 64-bit value is atomic. CTRL.bit0=0 freezes all counters; "
                  "CTRL.bit1 clears them. OVF bits (W1C) & OVF_EN drive `pmu_ovf_irq`."]
    q = [(n, pd) for n, pd in sorted(M["power_domains"].items()) if pd.get("qchannel") or "wake_latency_ns" in pd]
    if q:
        L += ["", "## Power: Q-channel and wake latency", ""]
        for n, pd in q:
            L.append(f"- `{n}`: " + (f"Q-channel (`qreqn_{n}` / `qacceptn_{n}` / `qdeny_{n}` / `qactive_{n}`); " if pd.get("qchannel") else "")
                     + (f"wake latency {pd['wake_latency_ns']} ns" if "wake_latency_ns" in pd else ""))
        if m.get("max_wake_latency_ns") is not None:
            L.append(f"- master `{m['name']}` wake budget: {m['max_wake_latency_ns']} ns")
    return L
