"""Phase 3 pre-RTL performance and bottleneck model for the SoC fabric (VIS-4, AGT-4, AGT-7).

Structural, analytic model (no simulation):
  * unloaded latency per (master, block) path = sum of named pipeline components, each in its own
    clock (fabric or block), including link slices from sizing and gray-FIFO CDC crossings
    (request: write 1 fabric cycle + 2-flop sync, the read overlapping APB setup; response: write
    1 block cycle + 2-flop sync + read 1 fabric cycle). Checked against Icarus on soc4: 7 core
    cycles synchronous (exact), 27 modelled vs 26-27 measured through the 500 MHz CDC;
  * queueing at shared resources (the fabric arbiter: 1 grant per fabric cycle; each block's APB
    leaf: 2 block cycles per access) with M/D/1 mean wait and an M/M/1 tail bound for p99
    (conservative for deterministic service);
  * head-of-line blocking from in-order return: a response waits behind earlier in-flight responses
    from slower targets. With one shared return order (single master, grouped tree, AXI4-Lite root
    splitter) every master's traffic counts. With per-master return (Wave 3: flat core and fc root
    splitter with N > 1 masters) only the master's own in-flight traffic counts; cross-master waits
    stay only as queueing at shared targets (leaf service), which the leaf terms already model;
  * OT occupancy by Little's law, capped by each master's OT depth (OT-bound throughput);
  * boot-sequence time (one write per register by the boot master, pipelined up to its OT);
  * the binding bottleneck: the component with the highest utilisation, or, when unloaded,
    the slowest path and its dominant component.
Traffic is offered per master in 'traffic' (rate_mops, read_frac, targets weights).
"""
import math

from .findings import Finding

APB_CYCLES = 2


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def nregs(b):
    return len(b["registers"]) if b.get("registers") else b["regs"]


def path_components(M, b):
    fc = M["fabric_clock"]
    Tf, Tb = M["clocks"][fc]["period_ps"], M["clocks"][b["clock"]]["period_ps"]
    k = b.get("link_stages", 0)
    C = [("master_adapter", 1, fc, Tf), ("decode_arbitrate", 1, fc, Tf)]
    if b.get("split_path"):   # Phase 8: splitter hops of the declared partition tree
        from . import splitters
        C += splitters.perf_components(M, b, fc, Tf, "req")
    if b.get("tree_depth"):   # Phase 6 grouped core: L1 + L2 decode registers, one request skid per tree level
        C += [("hier_decode", 2, fc, Tf), ("tree_req", b["tree_depth"], fc, Tf)]
    if k:
        C.append(("link_req", k, fc, Tf))
    ss = _sync_stages(M, b)
    if b.get("sync_ratio"):   # Phase 7B synchronous ratio bridge: toggle handshake, <= 1 slow cycle each way
        C += [("ratio_bridge_req", 1, b["clock"], Tb)]
    elif b["async"]:
        # the read side of the request FIFO overlaps the APB setup phase (checked in tests/sim/tb_soc4_latency.sv)
        C += [("cdc_req_write", 1, fc, Tf), ("cdc_req_sync", ss, b["clock"], Tb)]
    else:
        C.append(("req_queue", 1, fc, Tf))
    C.append(("apb_leaf", APB_CYCLES, b["clock"], Tb))
    rl = (b.get("memory") or {}).get("read_latency", 1)
    if rl > 1:   # Phase 7B: multi-cycle SRAM macro read (a read miss waits rl cycles for mem_rvalid)
        C.append(("sram_read_latency", rl - 1, b["clock"], Tb))
    if b.get("sync_ratio"):
        C += [("ratio_bridge_resp", 2, fc, Tf)]
    elif b["async"]:
        C += [("cdc_resp_write", 1, b["clock"], Tb), ("cdc_resp_sync", ss, fc, Tf), ("cdc_resp_read", 1, fc, Tf)]
    else:
        C.append(("resp_queue", 1, fc, Tf))
    if k:
        C.append(("link_resp", k, fc, Tf))
    if b.get("tree_depth"):
        C.append(("tree_resp", b["tree_depth"], fc, Tf))
    if b.get("split_path"):
        C += splitters.perf_components(M, b, fc, Tf, "resp")
    C.append(("in_order_return", 1, fc, Tf))
    if b.get("p9_dom"):   # Phase 9: the leaf queues of a partition-domain leaf run on the partition clock
        C = [(n, c, b["clock"], Tb) if n in ("req_queue", "resp_queue") else (n, c, ck, T) for n, c, ck, T in C]
    return [{"name": n, "cycles": c, "clock": ck, "ps": round(c * T, 3)} for n, c, ck, T in C]


def _sync_stages(M, b):
    return next((x.get("sync_stages", 2) for x in M.get("crossings", []) if x["block"] == b["name"]), 2)


def cdc_penalty(M, b):
    fc = M["fabric_clock"]
    Tf, Tb = M["clocks"][fc]["period_ps"], M["clocks"][b["clock"]]["period_ps"]
    if b.get("sync_ratio"):   # Phase 7B: request waits <= 1 slow edge; response 2 fast cycles (toggle seen + output register)
        return {"kind": "sync_ratio_bridge", "req": {"src_cycles": 0, "src_clock": fc, "dst_cycles": 1, "dst_clock": b["clock"], "ps": round(Tb, 3)},
                "resp": {"src_cycles": 0, "src_clock": b["clock"], "dst_cycles": 2, "dst_clock": fc, "ps": round(2 * Tf, 3)},
                "total_ps": round(Tb + 2 * Tf, 3)}
    ss = _sync_stages(M, b)
    if ss != 2:
        return {"req": {"src_cycles": 1, "src_clock": fc, "dst_cycles": ss, "dst_clock": b["clock"], "ps": round(Tf + ss * Tb, 3)},
                "resp": {"src_cycles": 1, "src_clock": b["clock"], "dst_cycles": ss + 1, "dst_clock": fc, "ps": round(Tb + (ss + 1) * Tf, 3)},
                "total_ps": round((ss + 2) * Tf + (ss + 1) * Tb, 3)}
    return {"req": {"src_cycles": 1, "src_clock": fc, "dst_cycles": 2, "dst_clock": b["clock"], "ps": round(Tf + 2 * Tb, 3)},
            "resp": {"src_cycles": 1, "src_clock": b["clock"], "dst_cycles": 3, "dst_clock": fc, "ps": round(Tb + 3 * Tf, 3)},
            "total_ps": round(4 * Tf + 3 * Tb, 3)}


def _targets(M, m):
    reach = sorted({v["block"] for v in m["map"]}, key=lambda n: [b["name"] for b in M["blocks"]].index(n))
    tr = m.get("traffic") or {}
    w = tr.get("targets")
    fam = {b["name"]: b["family"] for b in M["blocks"]}
    if not w:
        return {n: 1.0 / len(reach) for n in reach} if reach else {}
    raw = {}
    for n in reach:
        x = w.get(n, w.get(fam[n], 0))
        if x and fam[n] in w and n not in w:
            x = x / sum(1 for r in reach if fam[r] == fam[n])   # family weight is shared by its instances
        if x:
            raw[n] = x
    s = sum(raw.values()) or 1.0
    return {n: v / s for n, v in raw.items()}


def per_master_return(M):
    """True when responses return in order per master (Wave 3), not in one shared order."""
    if len(M["masters"]) < 2 or (M.get("hierarchy") or {}).get("mode") == "grouped":
        return False
    if M.get("partitions"):
        from .splitters import per_master_root, _node
        return per_master_root(M, _node(M, M["partitions"]["root"]))
    return True


def _mmd1(lam, s):
    rho = lam * s
    if rho >= 1:
        return rho, math.inf, math.inf
    wq = rho * s / (2 * (1 - rho)) if rho > 0 else 0.0
    mu = 1.0 / s
    p99 = math.log(100 * rho) / (mu - lam) if rho > 0.01 else 0.0
    return rho, wq, max(0.0, p99)


def _r(x, n=3):
    return None if x is None else ("inf" if x == math.inf else round(x, n))


def analyze(M, sz=None):
    fc = M["fabric_clock"]
    Tf = M["clocks"][fc]["period_ps"]
    B = {b["name"]: b for b in M["blocks"]}
    L0 = {n: sum(c["ps"] for c in path_components(M, b)) for n, b in B.items()}
    # offered load (per ps)
    lam = {}
    for m in M["masters"]:
        rate = (m.get("traffic") or {}).get("rate_mops", 0) * 1e-6   # Mops -> per ps
        for n, f in _targets(M, m).items():
            lam[(m["name"], n)] = rate * f
    res = {"arbiter": {"service_ps": Tf, "lam": sum(lam.values()), "desc": f"shared arbiter, 1 grant per {fc} cycle"}}
    for n, b in B.items():
        rl = (b.get("memory") or {}).get("read_latency", 1)   # Phase 7B: multi-cycle SRAM read holds the single-port window
        res[f"leaf:{n}"] = {"service_ps": (APB_CYCLES + rl - 1) * M["clocks"][b["clock"]]["period_ps"],
                            "lam": sum(v for (mm, bb), v in lam.items() if bb == n),
                            "desc": f"{n} {M['leaf_bus']} leaf, {APB_CYCLES} {b['clock']} cycles/access"}
        g = b.get("memory") or {}
        if "hw_load" in g:   # Phase 7C: SW/HW SRAM port contention (1rw: HW takes hw_load of the only port; 1r1w: only same-direction ops collide)
            pt = g.get("port_type", "1rw")
            eff = {"1rw": g["hw_load"], "1r1w": g["hw_load"] / 2, "2rw": 0.0}[pt]
            r_ = res[f"leaf:{n}"]
            r_["service_ps"] = r_["service_ps"] / (1 - eff)
            r_["sram_ports"] = {"port_type": pt, "hw_load": g["hw_load"], "sw_port_share_lost": round(eff, 4)}
            r_["desc"] += f"; SRAM {pt}, HW load {g['hw_load']:g} -> SW service x{1 / (1 - eff):.3f}"
    for r in res.values():
        r["rho"], r["wq"], r["wq99"] = _mmd1(r["lam"], r["service_ps"])
    Lam = sum(lam.values())
    inflight = sum(v * L0[b] for (m, b), v in lam.items())
    p_busy = min(1.0, inflight)
    share = {n: sum(v for (m, b), v in lam.items() if b == n) / Lam for n in B} if Lam else {}
    findings, paths, masters = [], [], {}
    pm = per_master_return(M)
    for m in M["masters"]:
        rows = []
        if pm:   # Wave 3: HOL only from this master's own in-flight responses
            lm = {b: v for (mn, b), v in lam.items() if mn == m["name"]}
            Lm = sum(lm.values())
            p_busy = min(1.0, sum(v * L0[b] for b, v in lm.items()))
            share = {n: lm.get(n, 0) / Lm for n in B} if Lm else {}
        for n in sorted({v["block"] for v in m["map"]}, key=lambda x: B[x]["base"]):
            b = B[n]
            hol = sum(share.get(j, 0) * max(0.0, L0[j] - L0[n]) for j in B) * p_busy
            slower = [j for j in B if share.get(j, 0) >= 0.01 and L0[j] > L0[n]]
            hol99 = max((L0[j] - L0[n] for j in slower), default=0.0) if p_busy >= 0.01 else 0.0
            ra, rl = res["arbiter"], res[f"leaf:{n}"]
            mean = L0[n] + ra["wq"] + rl["wq"] + hol
            p99 = L0[n] + ra["wq99"] + rl["wq99"] + hol99
            worst_hol = max(slower, key=lambda j: share.get(j, 0) * (L0[j] - L0[n]), default=None)
            row = {"master": m["name"], "block": n, "unloaded_ps": round(L0[n], 3), "unloaded_fabric_cycles": round(L0[n] / Tf, 2),
                   "mean_ps": _r(mean), "p99_ps": _r(p99), "hol_mean_ps": round(hol, 3), "hol_p99_ps": round(hol99, 3),
                   "hol_blocker": worst_hol, "offered_mops": round(lam.get((m["name"], n), 0) * 1e6, 3),
                   "components": path_components(M, b)}
            if b["async"]:
                row["cdc_penalty"] = cdc_penalty(M, b)
            rows.append(row)
            paths.append(row)
        offered = sum(lam.get((m["name"], r["block"]), 0) for r in rows)
        lat = sum(lam.get((m["name"], r["block"]), 0) * (r["mean_ps"] if r["mean_ps"] != "inf" else math.inf) for r in rows) / offered if offered else (
            sum(r["unloaded_ps"] for r in rows) / len(rows) if rows else 0)
        occ = offered * lat if offered else 0.0
        cap = m["ot_depth"] / lat if lat and lat != math.inf else 0.0
        thr = min(offered, cap) if offered else 0.0
        masters[m["name"]] = {"ot_depth": m["ot_depth"], "offered_mops": round(offered * 1e6, 3), "achieved_mops": _r(thr * 1e6),
                              "ot_occupancy_mean": _r(min(occ, m["ot_depth"])), "ot_utilisation": _r(min(occ / m["ot_depth"], 1e9) if occ != math.inf else math.inf),
                              "ot_bound": bool(offered and occ > m["ot_depth"]), "mean_latency_ps": _r(lat),
                              "max_mops_at_ot": _r(cap * 1e6),
                              "p99_worst_ps": max((r["p99_ps"] for r in rows if r["offered_mops"] or not offered), key=lambda x: math.inf if x == "inf" else x, default=0),
                              "p99_scope": "paths with offered traffic" if offered else "all reachable paths (no traffic given)"}
        if masters[m["name"]]["ot_bound"]:
            findings.append(_f("FC503", f"/masters/{m['name']}/ot_depth", f"master {m['name']}: offered {offered * 1e6:.1f} Mops needs ~{occ:.1f} outstanding but ot_depth={m['ot_depth']} "
                               f"(max {cap * 1e6:.1f} Mops)", "Raise ot_depth (or set ot_depth: auto) or lower the offered rate.", "warning"))
    for k, r in sorted(res.items()):
        if r["rho"] >= 1:
            findings.append(_f("FC502", f"/fabric/{k}", f"{k} saturated: utilisation {r['rho']:.2f} >= 1 ({r['desc']})",
                               "Spread traffic, raise the block clock, or add a parallel path.", "warning"))
    boot = boot_time(M, L0, res)
    from . import p7a
    findings += p7a.perf_findings(M, L0)
    # bottleneck
    cand = [(r["rho"], k, f"{r['desc']}: capacity {1e6 / r['service_ps']:.1f} Mops, offered {r['lam'] * 1e6:.1f} Mops") for k, r in res.items()]
    for n, x in masters.items():
        if x["offered_mops"]:
            u = x["ot_utilisation"] if x["ot_utilisation"] != "inf" else math.inf
            cand.append((u, f"master:{n}.ot_depth", f"OT depth {x['ot_depth']} vs Little's-law need {x['ot_occupancy_mean']} at {x['offered_mops']} Mops"))
    sat = [c for c in cand[:len(res)] if c[0] >= 1]
    # a saturated shared resource is the root cause; OT-bound masters behind it are symptoms
    u, comp, why = max(sat or cand, key=lambda c: (c[0], c[1]))
    if u >= 0.05:
        bott = {"kind": "throughput", "component": comp, "utilisation": _r(u), "constraint": why}
    else:
        worst = max(paths, key=lambda p: (p["unloaded_ps"], p["block"]))
        dom = max(worst["components"], key=lambda c: c["ps"])
        bott = {"kind": "latency", "component": f"path:{worst['master']}->{worst['block']}", "utilisation": _r(u),
                "constraint": f"unloaded {worst['unloaded_ps']:.0f} ps; dominant component {dom['name']} = {dom['cycles']} {dom['clock']} cycles ({dom['ps']:.0f} ps)"}
    bud = M.get("perf_budgets") or {}
    if "boot_us" in bud and boot["time_us"] > bud["boot_us"]:
        findings.append(_f("FC501", "/perf_budgets/boot_us", f"boot sequence {boot['time_us']:.3f} us > budget {bud['boot_us']} us (bound by {boot['bound_by']})",
                           "Raise the boot master's OT depth, shorten slow paths, or raise the budget."))
    for mn, ns in sorted((bud.get("p99_ns") or {}).items()):
        if mn in masters:
            w = masters[mn]["p99_worst_ps"]
            if w == "inf" or w > ns * 1000:
                findings.append(_f("FC501", f"/perf_budgets/p99_ns/{mn}", f"master {mn} worst p99 {w} ps > budget {ns} ns", "Reduce load or path latency on the slow path."))
    return {"model": "analytic: structural latency + M/D/1 mean / M/M/1-bound p99 + in-order HOL" + (" (per master)" if per_master_return(M) else "") + " + Little's law",
            "fabric_period_ps": Tf, "masters": masters, "paths": paths,
            "resources": {k: {"utilisation": _r(r["rho"], 4), "mean_wait_ps": _r(r["wq"]), "p99_wait_ps": _r(r["wq99"]),
                              "offered_mops": round(r["lam"] * 1e6, 3), "capacity_mops": round(1e6 / r["service_ps"], 3), "desc": r["desc"]}
                          for k, r in sorted(res.items())},
            "inflight_mean": round(inflight, 4), "boot": boot, "bottleneck": bott, "findings": findings}


def boot_time(M, L0, res):
    """Boot writes by the boot master. Phase 7A: when it has a broadcast window on an array (and boot.broadcast is not
    false), identical per-instance config is one broadcast write per register of instance 0: the expander issues
    count unicast writes back to back (1 per fabric cycle) and the master waits for the merged response, so the
    master-side interval is max(count fabric cycles, leaf service, (path + count cycles) / OT). The unicast figure
    is reported next to it."""
    out = _boot(M, L0, res, False)
    bt = M.get("boot") or {}
    m = next((x for x in M["masters"] if x["name"] == out["master"]), None)
    if m is not None and m.get("bcast") and bt.get("broadcast", True):
        b = _boot(M, L0, res, True)
        b.update({"unicast_writes": out["writes"], "unicast_time_us": out["time_us"],
                  "broadcast_speedup": round(out["time_ps"] / b["time_ps"], 2) if b["time_ps"] else None,
                  "master_transactions_saved": out["writes"] - b["writes"]})
        return b
    return out


def _boot(M, L0, res, bc):
    bt = M.get("boot") or {}
    mname = bt.get("master", M["masters"][0]["name"] if M["masters"] else None)
    m = next((x for x in M["masters"] if x["name"] == mname), None)
    if m is None:
        return {"master": mname, "writes": 0, "time_us": 0.0, "bound_by": "no boot master"}
    writable = {v["block"] for v in m["map"] if v["perm"] in ("RW", "WO")}
    sel = bt.get("blocks")
    Tf = M["clocks"][M["fabric_clock"]]["period_ps"]
    t, writes, bound = 0.0, 0, {}
    first = None
    arr = {x["array"]: x for x in (m.get("bcast") or [])} if bc else {}
    BA = M.get("broadcast") or {}
    for b in M["blocks"]:
        if b["name"] not in writable or (sel and b["name"] not in sel and b["family"] not in sel):
            continue
        n = nregs(b)
        iv = {"fabric_cycle": Tf, "leaf_service": res[f"leaf:{b['name']}"]["service_ps"], "ot_window": L0[b["name"]] / m["ot_depth"]}
        an = (b.get("array") or {}).get("name") or (b["family"] if b["family"] in arr else None)
        if an in arr:
            x = arr[an]
            k = (b.get("array") or {}).get("index", (b["base"] - BA[an]["base"]) // x["stride"])
            if k:
                continue   # covered by the broadcast write to instance 0's registers
            cnt = x["count"]
            iv = {"broadcast_issue": cnt * Tf, "leaf_service": iv["leaf_service"], "ot_window": (L0[b["name"]] + (cnt + 1) * Tf) / m["ot_depth"]}
        k = max(iv, key=iv.get)
        bound[k] = bound.get(k, 0) + n * iv[k]
        t += n * iv[k]
        writes += n
        first = L0[b["name"]] if first is None else first
    t += (first or 0)
    r = {"master": mname, "ot_depth": m["ot_depth"], "writes": writes, "time_ps": round(t, 1), "time_us": round(t / 1e6, 4),
         "bound_by": max(bound, key=bound.get) if bound else "none", "breakdown_ps": {k: round(v, 1) for k, v in sorted(bound.items())}}
    if bc:
        r["broadcast_arrays"] = sorted(arr)
    return r


def auto_ot(M, perf, maxot):
    """OT depth that sustains each auto master's offered rate: ceil(rate x mean latency) + 1, clipped to the bus limit."""
    out = {}
    for m in M["masters"]:
        if not m.get("ot_auto"):
            continue
        x = perf["masters"][m["name"]]
        lat = x["mean_latency_ps"] if x["mean_latency_ps"] != "inf" else 0
        need = math.ceil(x["offered_mops"] * 1e-6 * lat) + 1 if x["offered_mops"] else 1
        out[m["name"]] = {"value": max(1, min(need, maxot[m["bus"]])), "need": need, "lat_ps": lat, "mops": x["offered_mops"], "limit": maxot[m["bus"]]}
    return out


def explain(M, sz, perf, auto=None):
    ex = list(sz["explain"])
    from . import hier
    ex += hier.explain(M)
    auto = auto or {}
    from .soc import BUSES, LEAF_BUSES
    for m in M["masters"]:
        x = perf["masters"][m["name"]]
        lim = BUSES[m["bus"]]["max_ot"]
        if m["name"] in auto:
            a = auto[m["name"]]
            bind = f"{m['bus']} max_ot {lim}" if a["need"] > lim else "bandwidth-delay product (offered rate x mean latency) + 1"
            why = f"auto: {a['mops']} Mops x {a['lat_ps']:.0f} ps = {a['mops'] * 1e-6 * a['lat_ps']:.2f} in flight -> {a['need']}" + (f", clipped to {lim}" if a["need"] > lim else "")
        elif lim == 1:
            bind, why = f"{m['bus']} max_ot 1", f"{m['bus']} has no outstanding-transaction support; depth is 1 by protocol"
        else:
            need = x["ot_occupancy_mean"]
            bind = "spec ot_depth (agent-written)" + (" - OT-bound (FC503)" if x["ot_bound"] else "")
            why = (f"spec sets {m['ot_depth']}; Little's law needs {need} at {x['offered_mops']} Mops x {x['mean_latency_ps']} ps; "
                   f"max sustainable {x['max_mops_at_ot']} Mops")
        ex.append({"item": f"ot_depth.{m['name']}", "kind": "ot_depth", "value": m["ot_depth"], "binding": bind, "reason": why})
        ex.append({"item": f"bridge.master.{m['name']}", "kind": "bridge", "value": BUSES[m["bus"]]["module"], "binding": f"masters.{m['name']}.bus = {m['bus']}",
                   "reason": f"{m['bus']} slave adapter converts the master's protocol to the internal valid/ready request with OT {m['ot_depth']}"})
    ex.append({"item": "order_fifo", "kind": "ot_depth", "value": M["order_depth"], "binding": "sum of master OT depths rounded up to a power of two",
               "reason": f"sum OT = {sum(m['ot_depth'] for m in M['masters'])}; the in-order return FIFO must hold every outstanding grant -> {M['order_depth']}"})
    fams = {}
    for b in M["blocks"]:
        fams.setdefault((b["family"], b["clock"], b["power_domain"], b["async"]), []).append(b)
    for (fam, clk, pd, asy), bs in sorted(fams.items()):
        ex.append({"item": f"bridge.leaf.{fam}", "kind": "bridge", "value": LEAF_BUSES[M["leaf_bus"]]["module"], "binding": f"leaf_bus = {M['leaf_bus']}",
                   "reason": f"{len(bs)} block(s) reached through a {M['leaf_bus']} master adapter in clock {clk}"})
        if asy:
            p = cdc_penalty(M, bs[0])
            ex.append({"item": f"cdc.{fam}", "kind": "cdc", "value": f"async_gray_fifo depth {M['order_depth']}",
                       "binding": f"clock '{clk}' group '{M['clocks'][clk]['group']}' != fabric group '{M['clocks'][M['fabric_clock']]['group']}'",
                       "reason": f"asynchronous groups need a gray-code FIFO; depth = order FIFO depth so the crossing never stalls the in-order return; "
                                 f"penalty req {p['req']['src_cycles']} {p['req']['src_clock']} + {p['req']['dst_cycles']} {p['req']['dst_clock']} cycles, "
                                 f"resp {p['resp']['src_cycles']} {p['resp']['src_clock']} + {p['resp']['dst_cycles']} {p['resp']['dst_clock']} cycles = {p['total_ps']:.0f} ps"})
        if M["power_domains"][pd]["switchable"]:
            ex.append({"item": f"bridge.iso.{fam}", "kind": "bridge", "value": f"fc_iso ({M['power_domains'][pd]['iso_mode']})",
                       "binding": f"power_domain {pd} is switchable", "reason": "requests to a powered-off domain are answered locally (error or safe value), never forwarded"})
    b = perf["bottleneck"]
    ex.append({"item": "bottleneck", "kind": "bottleneck", "value": b["component"], "binding": b["constraint"],
               "reason": f"{b['kind']}-bound: highest utilisation {b['utilisation']}" if b["kind"] == "throughput" else f"no shared resource above 5% load; slowest path {b['constraint']}"})
    ex.append({"item": "boot", "kind": "perf", "value": perf["boot"]["time_us"], "binding": f"bound by {perf['boot']['bound_by']}",
               "reason": f"{perf['boot']['writes']} writes by {perf['boot']['master']} (OT {perf['boot'].get('ot_depth')})"})
    return ex
