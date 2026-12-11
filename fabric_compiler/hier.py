"""Phase 6: grouped 2 GHz hierarchy for the multi-master SoC core (ported from the Phase 1 grouped hub).

The flat core decodes every master view against every interval in one cycle, arbitrates with a (T+1)-way
target-ready mux and returns responses through a (T+1):1 mux; on soc64 (65 leaves) those segments miss 2 GHz
(FC403). The grouped core instead:

  master adapter -> L1 decode (bucket + array index) -> fc_skid -> L2 decode (target inside the bucket) -> fc_skid
  -> N-way arbiter (no per-target ready: the root's input is a flop) -> <=4-ary fc_tnode tree -> leaf queues,
  responses back up the same tree, every node boundary a flop-direct fc_skid.

Leaves (blocks, plus the local error responder) are packed into <= 4-leaf groups in address order; a composite
array instance (pe[i]: its sub-blocks) never straddles groups. Groups are combined 4 at a time into a balanced
tree, so every leaf has the same depth.

Two-level decode. L1 compares the address against a few coarse buckets: one per address-contiguous run of group
intervals, plus one per block array (composite pe[0..N-1] or a count: N block) whose per-instance view is uniform
for that master. For an array bucket L1 also extracts the instance index: a bit slice for a power-of-two stride,
an exact multiply-by-reciprocal (as in fc_mem_coalesce) for any other stride. L2 then decodes the common
sub-block layout inside the instance (shared by all instances) and looks the target up from (index, sub-block).
Permissions (RW/RO/WO/NONE -> SLVERR) and unmapped holes (DECERR) are resolved in L2, exactly as in the flat core.
"""
import math

from . import socsize

K = 4  # max leaves per group and children per node (Phase 1 max_group_leaves)
PERM_RD = {"RW": True, "RO": True, "WO": False, "NONE": False}
PERM_WR = {"RW": True, "RO": False, "WO": True, "NONE": False}


def _clog2(n):
    return max(1, (n - 1).bit_length())


def flat_segments(M, cal):
    N, T = len(M["masters"]), len(M["blocks"]) + 1
    segs = {f"decode.{m['name']}": ("decode", len(m["map"])) for m in M["masters"]}
    segs["arbiter"] = ("arbiter", (N, T))
    segs["resp_mux"] = ("resp_mux", T)
    return {k: (kind, n, socsize.seg_delay(kind, n, cal)) for k, (kind, n) in segs.items()}


def arrays(M):
    """Block arrays: composite pe[0..N-1] (sub-blocks share the instance index) and plain count: N families."""
    out = {}
    for t, b in enumerate(M["blocks"]):
        a = b.get("array")
        if a:
            A = out.setdefault(a["name"], {"name": a["name"], "base": a["base"], "stride": a["stride"], "count": a["count"], "inst": {}})
            A["inst"].setdefault(a["index"], {})[a["sub"]] = t
    fam = {}
    for t, b in enumerate(M["blocks"]):
        if not b.get("array") and b["family"] != b["name"]:
            fam.setdefault(b["family"], []).append(t)
    for f, ts in fam.items():
        bs = sorted(M["blocks"][t]["base"] for t in ts)
        st = {y - x for x, y in zip(bs, bs[1:])}
        if len(ts) < 2 or len(st) != 1:
            continue
        stride = st.pop()
        out[f] = {"name": f, "base": bs[0], "stride": stride, "count": len(ts),
                  "inst": {(M["blocks"][t]["base"] - bs[0]) // stride: {f: t} for t in ts}}
    for A in list(out.values()):
        if sorted(A["inst"]) != list(range(A["count"])):
            del out[A["name"]]   # an instance disabled by a variant: decode it as plain intervals
    return out


def _groups(M, arrs):
    T = len(M["blocks"])
    owner = {}
    for A in arrs.values():
        for k, subs in A["inst"].items():
            for t in subs.values():
                owner[t] = (A["name"], k)
    units = [{"cls": "one", "leaves": [T]}]   # the local error responder packs with the first single blocks
    for t in range(T):
        o = owner.get(t)
        if o and units[-1].get("pe") == o and len(units[-1]["leaves"]) < K:
            units[-1]["leaves"].append(t)
        else:
            units.append({"cls": o[0] if o else "one", "pe": o, "leaves": [t]})
    groups, cur, cls = [], [], None
    for u in units:
        if cur and (len(cur) + len(u["leaves"]) > K or u["cls"] != cls):
            groups.append(cur)
            cur = []
        cur = cur + u["leaves"]
        cls = u["cls"]
    if cur:
        groups.append(cur)
    return groups


def _tree(groups):
    level = [{"children": [("leaf", t) for t in g]} for g in groups]
    while len(level) > 1:
        n = math.ceil(len(level) / K)
        sizes = [len(level) // n + (1 if j < len(level) % n else 0) for j in range(n)]
        nxt, i = [], 0
        for sz in sizes:
            nxt.append({"children": [("node", c) for c in level[i:i + sz]]})
            i += sz
        level = nxt
    root = level[0]
    nodes, paths, depth = [], {}, 0
    frontier = [(root, [])]
    while frontier:
        nf = []
        for j, (nd, p) in enumerate(frontier):
            nd["name"], nd["depth"] = f"n{depth}_{j}", depth
            nodes.append(nd)
            for ci, (kind, c) in enumerate(nd["children"]):
                if kind == "leaf":
                    paths[c] = p + [ci]
                else:
                    nf.append((c, p + [ci]))
        frontier = nf
        depth += 1
    return root, nodes, paths, depth


def _path_val(p):
    return sum(c << (2 * d) for d, c in enumerate(p))


def _overlap(a, b):
    return a["lo"] < b["hi"] and b["lo"] < a["hi"]


class _Overlap(Exception):
    pass


def _master_buckets(M, m, gid, arrs):
    ivs = list(m["map"])
    off = m["base_offset"]
    used, buckets = set(), []
    for A in arrs.values():
        tg = {t for subs in A["inst"].values() for t in subs.values()}
        mine = [v for v in ivs if v["tgt"] in tg]
        if not mine:
            continue
        lo, hi = off + A["base"], off + A["base"] + A["count"] * A["stride"]
        if any(v["tgt"] not in tg and v["lo"] < hi and lo < v["hi"] for v in ivs):
            continue
        sub_of = {t: s for subs in A["inst"].values() for s, t in subs.items()}
        per = {}
        for v in mine:
            k = (M["blocks"][v["tgt"]]["base"] - A["base"]) // A["stride"]
            pb = lo + k * A["stride"]
            per.setdefault(k, []).append((v["lo"] - pb, v["hi"] - pb, v["perm"], sub_of[v["tgt"]], v["view_base"] - pb))
        lay = [sorted(per.get(k, [])) for k in range(A["count"])]
        if any(x != lay[0] for x in lay) or any(r[1] > A["stride"] for r in lay[0]):
            continue
        subs = lay[0]
        rom = [[A["inst"][k][s[3]] for s in subs] for k in range(A["count"])]
        buckets.append({"kind": "array", "lo": lo, "hi": hi, "array": A["name"], "stride": A["stride"], "count": A["count"],
                        "subs": subs, "rom": rom, "n": len(subs)})
        used |= {id(v) for v in mine}
    rest = [{"kind": "iv", "lo": v["lo"], "hi": v["hi"], "iv": v, "n": 1} for v in ivs if id(v) not in used]
    out = sorted(buckets + rest, key=lambda b: b["lo"])
    for a, b in zip(out, out[1:]):
        if _overlap(a, b):
            raise _Overlap(f"{m['name']}: windows at 0x{a['lo']:x} and 0x{b['lo']:x} overlap")
    return out


def plan(M, raw):
    """Choose flat / grouped (hierarchy: auto|flat|grouped; auto = grouped iff the flat core misses the fabric
    clock), and for grouped build the tree, leaf routes and per-master two-level decode plans."""
    cal = socsize.calibration(M)
    fc = M["fabric_clock"]
    per = M["clocks"][fc]["period_ps"]
    usable = per * cal["margin"]
    want = raw.get("hierarchy", "auto")
    flat = flat_segments(M, cal)
    worst = max(d for _, _, d in flat.values())
    mode = want if want != "auto" else ("grouped" if worst > usable else "flat")
    H = {"mode": mode, "requested": want, "flat_worst_ps": round(worst, 1), "usable_ps": round(usable, 1)}
    M["hierarchy"] = H
    if mode != "grouped":
        return
    arrs = arrays(M)
    groups = _groups(M, arrs)
    root, nodes, paths, depth = _tree(groups)
    gid = {t: g for g, ts in enumerate(groups) for t in ts}
    H.update({"max_leaves": K, "levels": depth, "path_bits": 2 * depth, "groups": [[(M["blocks"][t]["name"] if t < len(M["blocks"]) else "<err>") for t in g] for g in groups],
              "nodes": [{"name": n["name"], "depth": n["depth"], "children": len(n["children"])} for n in nodes],
              "arrays": {a: {"base": A["base"], "stride": A["stride"], "count": A["count"],
                             "index": "bit-slice" if A["stride"] & (A["stride"] - 1) == 0 else "reciprocal-multiply"} for a, A in sorted(arrs.items())},
              "decode": {}})
    P = M["_hier"] = {"root": root, "nodes": nodes, "paths": paths, "buckets": {}}
    try:
        allb = {m["name"]: _master_buckets(M, m, gid, arrs) for m in M["masters"]}
    except _Overlap as e:
        # Overlapping windows are reported as errors by the address-map checks (FC107 etc.); fall back to the
        # flat core so elaboration can finish and report them instead of crashing here.
        M["hierarchy"] = {**{k: H[k] for k in ("requested", "flat_worst_ps", "usable_ps")}, "mode": "flat", "fallback": str(e)}
        M.pop("_hier", None)
        return
    for m in M["masters"]:
        bks = allb[m["name"]]
        H["decode"][m["name"]] = {"l1_buckets": len(bks), "l2_max": max([sum(1 for b in bks if b["kind"] == "iv")] + [b["count"] for b in bks if b["kind"] == "array"] + [1]),
                                  "l2_iv": sum(1 for b in bks if b["kind"] == "iv"), "l2_arr": max([b["count"] for b in bks if b["kind"] == "array"] + [0]),
                                  "nonpow2": any(b["kind"] == "array" and b["stride"] & (b["stride"] - 1) for b in bks),
                                  # unaligned non-pow2 array base -> the index needs the wide subtract (model +3 levels instead of +1)
                                  "nonpow2_wide": any(b["kind"] == "array" and b["stride"] & (b["stride"] - 1) and b["lo"] % (b["stride"] & -b["stride"]) for b in bks),
                                  "buckets": [{"kind": b["kind"], "lo": b["lo"], "hi": b["hi"], "n": b["n"], **({"array": b["array"]} if b["kind"] == "array" else {})} for b in bks]}
        P["buckets"][m["name"]] = bks
    for t, b in enumerate(M["blocks"]):
        b["tree_depth"] = depth


def segments(M, cal):
    """Grouped-core flop-to-flop segments for the pre-RTL delay model (FC403)."""
    H = M["hierarchy"]
    N = len(M["masters"])
    segs = {}
    for m in M["masters"]:
        d = H["decode"][m["name"]]
        segs[f"decode.{m['name']}.l1"] = ("decode_l1", (d["l1_buckets"], (3 if d.get("nonpow2_wide") else 1) if d["nonpow2"] else 0))
        segs[f"decode.{m['name']}.l2"] = ("decode_l2", (d["l2_iv"], d["l2_arr"]))
    segs["arbiter"] = ("arbiter", (N, N))
    segs["tree_node"] = ("resp_mux", max(n["children"] for n in H["nodes"]))
    segs["resp_return"] = ("resp_mux", N)
    return {k: (kind, n, socsize.seg_delay(kind, n, cal)) for k, (kind, n) in segs.items()}


def explain(M):
    H = M["hierarchy"]
    ex = [{"item": "hierarchy.mode", "kind": "structure", "value": H["mode"], "binding": f"hierarchy: {H['requested']}",
           "reason": (f"flat core worst segment {H['flat_worst_ps']} ps vs {H['usable_ps']} ps usable"
                      + (" -> grouped <=4-leaf tree" if H["mode"] == "grouped" else " -> flat core kept (lower latency)"))}]
    if H["mode"] != "grouped":
        return ex
    ex.append({"item": "hierarchy.tree", "kind": "pipeline", "value": H["levels"], "binding": f"max {K} children per node",
               "reason": f"{len(H['groups'])} group(s) of <= {K} leaves -> {H['levels']} fc_tnode level(s); each adds 1 request + 1 response cycle"})
    for i, g in enumerate(H["groups"]):
        ex.append({"item": f"hierarchy.group.{i}", "kind": "structure", "value": len(g), "binding": "address order; array instances kept whole", "reason": ", ".join(g)})
    for a, A in H["arrays"].items():
        ex.append({"item": f"array.{a}", "kind": "decode", "value": A["index"], "binding": f"stride 0x{A['stride']:x} x {A['count']}",
                   "reason": f"L1 extracts the {a} instance index by {A['index']}; L2 decodes the common sub-block layout once for all {A['count']} instances"})
    for mn, d in H["decode"].items():
        ex.append({"item": f"decode.{mn}.l1", "kind": "pipeline", "value": d["l1_buckets"], "binding": "registered (fc_skid)",
                   "reason": f"{d['l1_buckets']} parallel range compare(s) (one per array, one per other interval) + array index: " + ", ".join(
                       (f"{b['array']}[] @0x{b['lo']:x}" if b["kind"] == "array" else f"0x{b['lo']:x}-0x{b['hi']:x}") for b in d["buckets"])})
        ex.append({"item": f"decode.{mn}.l2", "kind": "pipeline", "value": d["l2_max"], "binding": "registered (fc_skid)",
                   "reason": f"one-hot select over <= {d['l2_max']} candidates (intervals, or the array's instance ROM after the common sub-block compare), permission check, leaf offset (mask when aligned, else subtract), route lookup"})
    return ex


# ------------------------------------------------------------------ RTL
def _rng(sig, lo, hi, w=32):
    hi_t = f"{{1'b0, {sig}}} < {w + 1}'h{hi:x}" if hi < (1 << w) else ""
    lo_t = f"{sig} >= {w}'h{lo:x}" if lo else ""
    return " && ".join(x for x in (lo_t, hi_t) if x) or "1'b1"


def emit_core(M):
    """Lines that replace the flat decode / arbiter / order FIFO / response mux. Defines the same names the rest of
    the fabric (blocks, SVA, PMU, perf monitors, Q-channel) uses: m_req_valid/ready/data, m_we, m_addr, m_tgt,
    m_code, m_off, gnt, any_gnt, ord_in_ready, sel_tgt, t_in_valid/ready, t_in_data_g[], t_resp_*."""
    H = M["hierarchy"]
    fc, N, T, AW = M["fabric_clock"], len(M["masters"]), len(M["blocks"]), M["aw"]
    tw = max(1, T.bit_length())
    PW = H["path_bits"]
    P = M["_hier"]
    paths = P["paths"]
    clk, rn = f"clk_{fc}", f"rn_{fc}"
    ep = _path_val(paths[T])
    rq = (M.get("bundle") or {}).get("rqw", 69)        # Phase 7A: widened master bundle (sideband above bit 68)
    sd = "_d" if M.get("security_stage") else ""        # Phase 7A: the security stage follows the L2 register
    L = [f"  // ---- Phase 6 grouped core: 2-level decode, N-way arbiter, {H['levels']}-level <= {K}-ary fc_tnode tree ----",
         f"  localparam int PW = {PW};",
         f"  logic [N-1:0] m0_valid, m0_ready, d1_valid, d1_ready; logic [{rq - 1}:0] m0_data [0:N-1];",
         "  logic [PW-1:0] m_path [0:N-1];"]
    for i, m in enumerate(M["masters"]):
        bks = P["buckets"][m["name"]]
        NB = len(bks)
        p = f"m{i}"
        L += [f"  // master {m['name']}: L1 = {NB} parallel compare(s) + array index, L2 = one-hot select",
              f"  logic [{NB - 1 if NB else 0}:0] {p}_h; logic {p}_none; logic [31:0] {p}_a0;", f"  assign {p}_a0 = m0_data[{i}][67:36];"]
        extra = []   # (name, width) carried L1 -> L2
        L.append("  always_comb begin")
        L.append(f"    {p}_h = '0;")
        for j, b in enumerate(bks):
            L.append(f"    {p}_h[{j}] = {_rng(p + '_a0', b['lo'], b['hi'])};   // " + (f"{b['array']}[0..{b['count'] - 1}]" if b["kind"] == "array" else f"{b['iv']['block']} {b['iv']['perm']}"))
        L.append("  end")
        L.append(f"  assign {p}_none = " + (f"!(|{p}_h);" if NB else "1'b1;"))
        for j, b in enumerate(bks):
            if b["kind"] != "array":
                continue
            st, cnt = b["stride"], b["count"]
            iw = _clog2(cnt)
            rw = max(1, (cnt * st - 1).bit_length())
            b["_iw"], b["_rw"] = iw, rw
            L.append(f"  logic [31:0] {p}_r{j}; assign {p}_r{j} = {p}_a0 - 32'h{b['lo']:x};")
            if st & (st - 1) == 0:
                ls = st.bit_length() - 1
                L.append(f"  logic [{iw - 1}:0] {p}_x{j}; assign {p}_x{j} = {iw}'({p}_r{j} >> {ls});   // {b['array']}: pow2 stride -> bit slice")
            else:
                tz = (st & -st).bit_length() - 1
                kk = st >> tz
                nx = max(1, (cnt * kk).bit_length())
                sh = nx + (kk - 1).bit_length()
                mag = -(-(1 << sh) // kk)
                L += [f"  // {b['array']}: stride 0x{st:x} = {kk} x 2^{tz} -> exact multiply-by-reciprocal (MAG {mag}, S {sh})",
                      (f"  logic [{nx - 1}:0] {p}_n{j}; assign {p}_n{j} = {nx}'({p}_a0 >> {tz}) - {nx}'d{(b['lo'] >> tz) & ((1 << nx) - 1)};   // base 2^{tz}-aligned: narrow modular subtract\n"
                       f"  logic [63:0] {p}_q{j}; assign {p}_q{j} = (64'({p}_n{j}) * 64'd{mag}) >> {sh};" if b["lo"] % (1 << tz) == 0 else
                       f"  logic [63:0] {p}_q{j}; assign {p}_q{j} = ((64'({p}_r{j} >> {tz}) & 64'h{(1 << nx) - 1:x}) * 64'd{mag}) >> {sh};"),
                      f"  logic [{iw - 1}:0] {p}_x{j}; assign {p}_x{j} = {p}_q{j}[{iw - 1}:0];"]
            extra += [(f"{p}_x{j}", iw), (f"{p}_rl{j}", rw)]
            L.append(f"  logic [{rw - 1}:0] {p}_rl{j}; assign {p}_rl{j} = {p}_r{j}[{rw - 1}:0];")
        xw = sum(w for _, w in extra)
        WD1 = rq + max(NB, 1) + 1 + xw
        cat = ", ".join([f"m0_data[{i}]", f"{p}_h", f"{p}_none"] + [n for n, _ in extra])
        L += [f"  logic [{WD1 - 1}:0] {p}_d1;",
              f"  fc_skid #(.W({WD1})) u_d1_{m['name']} (.clk({clk}), .rst_n({rn}), .in_valid(m0_valid[{i}]), .in_ready(m0_ready[{i}]), .in_data({{{cat}}}),",
              f"    .out_valid(d1_valid[{i}]), .out_ready(d1_ready[{i}]), .out_data({p}_d1));",
              f"  logic [{rq - 1}:0] {p}_q; logic [{NB - 1 if NB else 0}:0] {p}_h1; logic {p}_none1; logic [31:0] {p}_a1;"]
        for n, w in extra:
            L.append(f"  logic [{w - 1}:0] {n}_1;")
        L.append(f"  assign {{{', '.join([p + '_q', p + '_h1', p + '_none1'] + [n + '_1' for n, _ in extra])}}} = {p}_d1;")
        L.append(f"  assign {p}_a1 = {p}_q[67:36];")
        # L2: every candidate is AND-gated by its registered one-hot hit bit and OR-merged (no priority chain)
        L += [f"  logic [TW-1:0] {p}_t; logic [1:0] {p}_c; logic [31:0] {p}_o; logic [PW-1:0] {p}_p;"]
        body = [f"    {p}_t = {p}_none1 ? TW'({T}) : '0; {p}_c = {p}_none1 ? 2'b11 : 2'b00; {p}_o = '0; {p}_p = {p}_none1 ? PW'({ep}) : '0;"]
        for j, b in enumerate(bks):
            if b["kind"] == "iv":
                v = b["iv"]
                ok_r, ok_w = PERM_RD[v["perm"]], PERM_WR[v["perm"]]
                allow = "1'b1" if ok_r and ok_w else f"!{p}_q[68]" if ok_r else f"{p}_q[68]" if ok_w else "1'b0"
                body += [f"    if ({p}_h1[{j}]) begin  // {v['block']} {v['perm']}",
                         f"      {p}_o = {p}_o | {off_expr(p + '_a1', v['view_base'], v['hi'])};",
                         f"      if ({allow}) begin {p}_t = {p}_t | TW'({v['tgt']}); {p}_p = {p}_p | PW'({_path_val(paths[v['tgt']])}); end",
                         f"      else begin {p}_t = {p}_t | TW'({T}); {p}_c = {p}_c | 2'b10; {p}_p = {p}_p | PW'({ep}); end",
                         "    end"]
                continue
            st, rw, iw = b["stride"], b["_rw"], b["_iw"]
            lw = max(1, (st - 1).bit_length())
            q = f"{p}b{j}"
            x1, rl1 = f"{p}_x{j}_1", f"{p}_rl{j}_1"
            if st & (st - 1) == 0:
                L.append(f"  logic [{lw - 1}:0] {q}_pr; assign {q}_pr = {rl1}[{lw - 1}:0];   // offset inside the {b['array']} instance")
            else:
                tz = (st & -st).bit_length() - 1
                kk = st >> tz
                lo_bits = f", {rl1}[{tz - 1}:0]" if tz else ""
                L.append(f"  logic [{lw - 1}:0] {q}_pr; assign {q}_pr = {lw}'({{{rw}'(({rl1} >> {tz}) - {rw}'({x1}) * {rw}'({kk})){lo_bits}}});   // rem = x - idx*K")
            # common sub-block layout (shared by every instance) and the (index, sub) -> target ROM
            L += [f"  logic [TW-1:0] {q}_t; logic [1:0] {q}_c; logic [31:0] {q}_o; logic [PW-1:0] {q}_p;", "  always_comb begin",
                  f"    {q}_t = TW'({T}); {q}_c = 2'b11; {q}_o = 32'd0; {q}_p = PW'({ep});"]
            first = True
            for (rlo, rhi, perm, sub, vb) in b["subs"]:
                ok_r, ok_w = PERM_RD[perm], PERM_WR[perm]
                allow = "1'b1" if ok_r and ok_w else f"!{p}_q[68]" if ok_r else f"{p}_q[68]" if ok_w else "1'b0"
                cond = " && ".join(x for x in ((f"{q}_pr >= {lw}'h{rlo:x}" if rlo else ""), (f"{{1'b0, {q}_pr}} < {lw + 1}'h{rhi:x}" if rhi < (1 << lw) else "")) if x) or "1'b1"
                sj = [x[3] for x in b["subs"]].index(sub)
                L += [f"    {'if' if first else 'else if'} ({cond}) begin  // {b['array']}[].{sub} {perm}",
                      f"      {q}_o = {off_expr(f'32{chr(39)}({q}_pr)', vb, rhi)};",
                      f"      if ({allow}) begin",
                      f"        {q}_c = 2'b00;",
                      f"        case ({x1})"]
                for k in range(b["count"]):
                    t = b["rom"][k][sj]
                    L.append(f"          {iw}'d{k}: begin {q}_t = TW'({t}); {q}_p = PW'({_path_val(paths[t])}); end")
                L += [f"          default: begin {q}_t = TW'({T}); {q}_c = 2'b11; end", "        endcase",
                      f"      end else {q}_c = 2'b10;", "    end"]
                first = False
            L.append("  end")
            body.append(f"    if ({p}_h1[{j}]) begin {p}_t = {p}_t | {q}_t; {p}_c = {p}_c | {q}_c; {p}_o = {p}_o | {q}_o; {p}_p = {p}_p | {q}_p; end")
        L += ["  always_comb begin"] + body + ["  end",
              f"  fc_skid #(.W({rq + 32 + tw + 2 + PW})) u_d2_{m['name']} (.clk({clk}), .rst_n({rn}), .in_valid(d1_valid[{i}]), .in_ready(d1_ready[{i}]),",
              f"    .in_data({{{p}_q, {p}_o, {p}_t, {p}_c, {p}_p}}), .out_valid(m_req_valid[{i}]), .out_ready(m_req_ready[{i}]),",
              f"    .out_data({{m_req_data[{i}], m_off[{i}], m_tgt{sd}[{i}], m_code{sd}[{i}], m_path{sd}[{i}]}}));"]
    # Q-channel holds are applied at the arbiter (requests already in the tree always complete)
    holds = []
    for n, pd in sorted(M["power_domains"].items()):
        ts = [t for t, b in enumerate(M["blocks"]) if b["power_domain"] == n]
        if pd.get("qchannel") and ts:
            holds.append(f"(q_hold_{n} && (" + " || ".join(f"m_tgt[i] == TW'({t})" for t in ts) + "))")
    hold = (" && !(" + " || ".join(holds) + ")") if holds else ""
    rp = P["root"]["name"]
    L += [f"  logic [{T}:0] t_in_valid, t_in_ready, t_resp_valid, t_resp_ready;",
          f"  logic [68:0] t_in_data_g [0:{T}]; logic [34:0] t_resp_data [0:{T}];",
          "  logic [N-1:0] arb_req, gnt; logic [7:0] gidx; logic ord_in_ready, ord_out_valid, any_gnt;",
          "  logic [7:0] ord_out; logic [7:0] hm; logic [TW-1:0] sel_tgt;",
          f"  logic tn_{rp}_iv, tn_{rp}_ir, tn_{rp}_orv, tn_{rp}_orr; logic [68:0] tn_{rp}_id; logic [PW-1:0] tn_{rp}_ip; logic [34:0] tn_{rp}_ord;",
          "  always_comb begin",
          f"    for (int i = 0; i < N; i++) arb_req[i] = m_req_valid[i] && tn_{rp}_ir && ord_in_ready{hold};",
          "  end",
          f"  fc_arb #(.N(N), .RR(1'b{1 if M['arbitration'] == 'round_robin' else 0})) u_arb (.clk({clk}), .rst_n({rn}), .req(arb_req), .adv(any_gnt), .gnt(gnt), .gidx(gidx));",
          "  assign any_gnt = |gnt;",
          "  assign m_req_ready = gnt;",
          "  always_comb begin",
          f"    sel_tgt = '0; tn_{rp}_id = '0; tn_{rp}_ip = '0;",
          "    for (int i = 0; i < N; i++) if (gnt[i]) begin",
          f"      sel_tgt = m_tgt[i]; tn_{rp}_ip = m_path[i];",
          f"      tn_{rp}_id = (m_tgt[i] == TW'({T})) ? {{m_we[i], 30'd0, m_code[i], 32'd0, 4'd0}} : {{m_we[i], m_off[i], m_req_data[i][35:0]}};",
          "    end",
          "  end",
          f"  assign tn_{rp}_iv = any_gnt;",
          f"  // issue-order FIFO {{master}}: the tree returns responses in grant order (depth {M['order_depth']})",
          f"  fc_fifo #(.W(8), .AW({AW})) u_order (.clk({clk}), .rst_n({rn}), .in_valid(any_gnt), .in_ready(ord_in_ready),",
          f"    .in_data(gidx), .out_valid(ord_out_valid), .out_ready(ord_out_valid && tn_{rp}_orv && m_resp_ready[hm[MW-1:0]]), .out_data(ord_out));",
          "  assign hm = ord_out;",
          "  always_comb begin",
          f"    for (int i = 0; i < N; i++) begin m_resp_valid[i] = ord_out_valid && tn_{rp}_orv && (hm == 8'(i)); m_resp_data[i] = tn_{rp}_ord; end",
          "  end",
          f"  assign tn_{rp}_orr = ord_out_valid && m_resp_ready[hm[MW-1:0]];",
          "  // local error responder (unmapped: DECERR, permission: SLVERR) is leaf " + str(T) + " of the tree",
          "  logic [2:0] err_q;   // error leaf keeps only {we, code} (Phase 6: no 69-bit storage / wide read mux)",
          f"  fc_fifo #(.W(3), .AW({AW})) u_err (.clk({clk}), .rst_n({rn}), .in_valid(t_in_valid[{T}]), .in_ready(t_in_ready[{T}]),",
          f"    .in_data({{t_in_data_g[{T}][68], t_in_data_g[{T}][37:36]}}),",
          f"    .out_valid(t_resp_valid[{T}]), .out_ready(t_resp_ready[{T}]), .out_data(err_q));",
          f"  assign t_resp_data[{T}] = {{err_q, 32'd0}};"]
    # tree nodes
    for nd in P["nodes"]:
        n, k = nd["name"], len(nd["children"])
        if nd is not P["root"]:
            L.append(f"  logic tn_{n}_iv, tn_{n}_ir, tn_{n}_orv, tn_{n}_orr; logic [68:0] tn_{n}_id; logic [PW-1:0] tn_{n}_ip; logic [34:0] tn_{n}_ord;")
        L.append(f"  logic [{k - 1}:0] tn_{n}_cv, tn_{n}_cr, tn_{n}_crv, tn_{n}_crr; logic [68:0] tn_{n}_cd; logic [PW-1:0] tn_{n}_cp; logic [{35 * k - 1}:0] tn_{n}_crd;")
    for nd in P["nodes"]:
        n, k = nd["name"], len(nd["children"])
        L += [f"  fc_tnode #(.K({k}), .PW(PW), .LO({2 * nd['depth']}), .AW({AW})) u_tn_{n} (.clk({clk}), .rst_n({rn}),",
              f"    .in_valid(tn_{n}_iv), .in_ready(tn_{n}_ir), .in_data(tn_{n}_id), .in_path(tn_{n}_ip),",
              f"    .c_valid(tn_{n}_cv), .c_ready(tn_{n}_cr), .c_data(tn_{n}_cd), .c_path(tn_{n}_cp),",
              f"    .c_rvalid(tn_{n}_crv), .c_rready(tn_{n}_crr), .c_rdata(tn_{n}_crd), .out_rvalid(tn_{n}_orv), .out_rready(tn_{n}_orr), .out_rdata(tn_{n}_ord));"]
        for ci, (kind, c) in enumerate(nd["children"]):
            if kind == "node":
                x = c["name"]
                L.append(f"  assign tn_{x}_iv = tn_{n}_cv[{ci}]; assign tn_{n}_cr[{ci}] = tn_{x}_ir; assign tn_{x}_id = tn_{n}_cd; assign tn_{x}_ip = tn_{n}_cp;"
                         f" assign tn_{n}_crv[{ci}] = tn_{x}_orv; assign tn_{x}_orr = tn_{n}_crr[{ci}]; assign tn_{n}_crd[{35 * ci + 34}:{35 * ci}] = tn_{x}_ord;")
            else:
                t = c
                nm = M["blocks"][t]["name"] if t < T else "err"
                L.append(f"  assign t_in_valid[{t}] = tn_{n}_cv[{ci}]; assign tn_{n}_cr[{ci}] = t_in_ready[{t}]; assign t_in_data_g[{t}] = tn_{n}_cd;"
                         f" assign tn_{n}_crv[{ci}] = t_resp_valid[{t}]; assign t_resp_ready[{t}] = tn_{n}_crr[{ci}]; assign tn_{n}_crd[{35 * ci + 34}:{35 * ci}] = t_resp_data[{t}];  // leaf {nm}")
    return L


def may_reach(M, ts):
    """Per master (index order): can any of its decode buckets reach one of targets ts? (Q-channel wake from the
    grouped decode pipeline.)"""
    P, ts, out = M["_hier"], set(ts), []
    for m in M["masters"]:
        hit = False
        for b in P["buckets"][m["name"]]:
            if b["kind"] == "iv":
                hit |= b["iv"]["tgt"] in ts
            else:
                hit |= any(t in ts for row in b["rom"] for t in row)
        out.append(hit)
    return out


def off_expr(a, vb, hi):
    """Leaf offset a - vb for addresses in [vb, hi). When vb is aligned to the power of two P >= hi - vb this is a
    plain mask a & (P-1) (no borrow chain); otherwise a constant subtract."""
    span = max(1, hi - vb)
    P = 1 << (span - 1).bit_length()
    if vb % P == 0:
        return f"({a} & 32'h{P - 1:08x})"
    return f"({a} - 32'h{vb:08x})"
