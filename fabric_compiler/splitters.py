"""Phase 8: explicit physical hierarchy (partitions:) and standalone per-partition splitter RTL.

The spec declares the hierarchy tree directly (partitions:). Every partition node becomes its own self-contained module
rtl/<chip>_split_<name>.sv with one upstream slave port (up_*) and one downstream master port per immediate child
(dn_<child>_*), so a physical team can drop the splitter straight into its own partition. Each splitter decodes only
its immediate children's apertures [base, end); an address that matches none of them is answered locally with DECERR
(pslverr on an APB4 boundary). Responses return in order (order FIFO, at most 'ot' in flight); pipe_stages register
slices sit on the request input and the response output, so every partition boundary is registered.

The stitched <chip>_fabric.sv keeps the master front-ends, view/permission checks (RO/WO/NONE -> SLVERR, blocks
outside a master's view -> DECERR) and the arbiter; everything a master is allowed to send (including addresses that
hit no block) goes into the root splitter, which routes it down the declared tree.
"""
from .findings import Finding

BUS = ("fc", "apb4", "axi4lite")
FC_S = [("input", 1, "req_valid"), ("output", 1, "req_ready"), ("input", 69, "req_data"),
        ("output", 1, "resp_valid"), ("input", 1, "resp_ready"), ("output", 35, "resp_data")]
UNSUPPORTED = "partitions: composes with the Phase 7A master edge, ordering: strict and dft; it does not support soft_reset, Q-channel or hierarchy: grouped"


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def slave_ports(bus):
    """Ports of a slave (upstream) boundary of this protocol: (dir, width, name)."""
    from .soc import BUSES
    if bus == "fc":
        return FC_S
    return BUSES["apb4" if bus == "apb4" else "axi4-lite"]["ports"]


def master_ports(bus):
    flip = {"input": "output", "output": "input"}
    return [(flip[d], w, n) for d, w, n in slave_ports(bus)]


def _decl(d, w, n):
    return f"  {d:6s} logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{n}"


def _rng(a, lo, hi):
    hi_t = f"{{1'b0, {a}}} < 33'h{hi:09x}" if hi < (1 << 32) else ""
    lo_t = f"{a} >= 32'h{lo:08x}" if lo else ""
    return " && ".join(x for x in (lo_t, hi_t) if x) or "1'b1"


def elaborate(raw, M, fs):
    P = raw.get("partitions")
    if P is None:
        return
    why = []
    if M.get("soft_reset"):
        why.append("soft_reset")
    if any(p.get("qchannel") for p in M["power_domains"].values()):
        why.append("Q-channel")
    if raw.get("hierarchy") == "grouped":
        why.append("hierarchy: grouped")
    if why:
        fs.append(_f("FC916", "/partitions", f"partitions: not supported together with {', '.join(why)}", UNSUPPORTED))
        return
    dbus = raw.get("partition_bus", "fc")
    root = P if isinstance(P, dict) else {"name": "top_split", "children": P}
    B = M["blocks"]
    byname = {}
    for b in B:
        for k in {b["name"], b["family"], (b.get("array") or {}).get("name")} - {None}:
            byname.setdefault(k, []).append(b)
    tot = max(1, sum(m["ot_depth"] for m in M["masters"]))
    nodes, names, owner = [], set(), {}

    def walk(n, parent, depth, path, origin, at):
        nm = n["name"]
        if nm in names:
            fs.append(_f("FC911", at, f"duplicate partition name '{nm}'", "Give every partition a unique name."))
            return None
        names.add(nm)
        node = {"name": nm, "module": f"{M['chip']}_split_{nm}", "file": f"rtl/{M['chip']}_split_{nm}.sv", "parent": parent,
                "depth": depth, "bus": n.get("bus", dbus), "pipe_stages": n.get("pipe_stages", 1), "ot": n.get("ot", tot),
                "relative_addr": bool(n.get("relative_addr", False)), "origin": origin, "path": path + [nm], "children": []}
        for k9 in P9_KEYS:   # Phase 9 (only present when used: Phase 8 IR stays identical)
            if k9 in n:
                node[k9] = n[k9]
        nodes.append(node)
        kids = []
        for j, c in enumerate(n["children"]):
            cat = f"{at}/children/{j}"
            if isinstance(c, dict) and c.get("count"):   # Phase 9 stamp-once tile partition
                for sub in stamp(c, nm, depth + 1, node["path"], cat):
                    kids.append({"kind": "partition", "name": sub["name"], "base": sub["base"], "end": sub["end"], "stamp": True})
                continue
            if isinstance(c, str):
                bs = byname.get(c)
                if not bs:
                    fs.append(_f("FC910", cat, f"partition '{nm}' references unknown block '{c}'", "Use a block (instance, family or array) name from blocks:."))
                    continue
                for b in bs:
                    if b["name"] in owner:
                        fs.append(_f("FC911", cat, f"block '{b['name']}' assigned to both '{owner[b['name']]}' and '{nm}'", "Assign each block to exactly one partition."))
                        continue
                    owner[b["name"]] = nm
                    kids.append({"kind": "block", "name": b["name"], "base": b["base"], "end": b["base"] + b["span"]})
                    b["partition"] = nm
            else:
                # the child's origin: a relative_addr splitter subtracts the child's base when forwarding
                sub = walk(c, nm, depth + 1, node["path"], None, cat)
                if sub is not None:
                    kids.append({"kind": "partition", "name": sub["name"], "base": sub["base"], "end": sub["end"]})
        kids.sort(key=lambda k: k["base"])
        for a, b2 in zip(kids, kids[1:]):
            if a["end"] > b2["base"]:
                fs.append(_f("FC912", at, f"partition '{nm}': children '{a['name']}' and '{b2['name']}' overlap", "Move one of them or split differently."))
        lo = min((k["base"] for k in kids), default=0)
        hi = max((k["end"] for k in kids), default=0)
        if "base" in n or "size" in n:
            base = n.get("base", lo)
            end = base + n["size"] if "size" in n else hi
            for k in kids:
                if k["base"] < base or k["end"] > end:
                    fs.append(_f("FC913", at, f"partition '{nm}': child '{k['name']}' [0x{k['base']:x}, 0x{k['end']:x}) outside [0x{base:x}, 0x{end:x})",
                                 "Grow base/size or move the child."))
            lo, hi = base, end
        if len(kids) == 1:
            fs.append(_f("FC915", at, f"partition '{nm}' has a single child (degenerate splitter)", "Merge it into its parent or add children.", "warning"))
        node.update(base=lo, end=hi, children=kids)
        return node

    def stamp(n, parent, depth, path, at):
        """count: N -> N instances of ONE shared splitter module; instance i owns the i-th instance of every child."""
        nm, N = n["name"], n["count"]
        if nm in names:
            fs.append(_f("FC911", at, f"duplicate partition name '{nm}'", "Give every partition a unique name."))
            return []
        names.add(nm)
        groups = []
        for c in n["children"]:
            if not isinstance(c, str):
                fs.append(_f("FC922", at, f"stamp partition '{nm}' holds a nested partition", "A count: partition holds only block / array names."))
                return []
            bs = sorted(byname.get(c, []), key=lambda b: b["base"])
            if not bs:
                fs.append(_f("FC910", at, f"partition '{nm}' references unknown block '{c}'", "Use a block (instance, family or array) name from blocks:."))
                return []
            if len(bs) % N:
                fs.append(_f("FC922", at, f"stamp partition '{nm}': '{c}' has {len(bs)} instance(s), not a multiple of count {N}", "Match count to the array size."))
                return []
            per = len(bs) // N
            groups.append([bs[i * per:(i + 1) * per] for i in range(N)])
        inst = [[b for g in groups for b in g[i]] for i in range(N)]
        rel0 = None
        out = []
        for i, bl in enumerate(inst):
            bl = sorted(bl, key=lambda b: b["base"])
            lo = min(b["base"] for b in bl)
            rel = [(b["family"], b["base"] - lo, b["span"]) for b in bl]
            if rel0 is None:
                rel0 = rel
                ext = max(o + sp for _, o, sp in rel)
                size = n.get("size") or (1 << max(0, (ext - 1).bit_length()))
            elif rel != rel0:
                fs.append(_f("FC922", at, f"stamp partition '{nm}': instance {i} layout differs from instance 0 (one shared module needs identical tiles)",
                             "Use one array stride for every child."))
                return []
            iname = f"{nm}_{i}"
            names.add(iname)
            node = {"name": iname, "module": f"{M['chip']}_split_{nm}", "file": f"rtl/{M['chip']}_split_{nm}.sv", "parent": parent,
                    "depth": depth, "bus": n.get("bus", dbus), "pipe_stages": n.get("pipe_stages", 1), "ot": n.get("ot", tot),
                    "relative_addr": False, "origin": None, "path": path + [iname], "children": [],
                    "stamp": {"template": nm, "index": i, "count": N, "size": size}}
            for k9 in P9_KEYS:
                if k9 in n:
                    node[k9] = n[k9]
            kids = []
            for b in bl:
                if b["name"] in owner:
                    fs.append(_f("FC911", at, f"block '{b['name']}' assigned to both '{owner[b['name']]}' and '{iname}'", "Assign each block to exactly one partition."))
                    continue
                owner[b["name"]] = iname
                b["partition"] = iname
                kids.append({"kind": "block", "name": b["name"], "base": b["base"], "end": b["base"] + b["span"], "port": b["family"]})
            node.update(base=lo, end=lo + size, children=kids)
            nodes.append(node)
            out.append(node)
        return out

    walk(root, None, 1, [], 0, "/partitions")
    missing = [b["name"] for b in B if b["name"] not in owner]
    if missing:
        fs.append(_f("FC914", "/partitions", f"{len(missing)} block(s) not covered by partitions: {', '.join(missing[:8])}{' ...' if len(missing) > 8 else ''}",
                     "Add every block to exactly one partition."))
    if any(f.severity == "error" and f.code.startswith("FC91") and f.code != "FC915" for f in fs):
        return
    N = {n["name"]: n for n in nodes}
    for n in nodes:   # address origins (what the splitter sees as address 0)
        if n["parent"] is None:
            n["origin"] = 0
        p = n
        for k in n["children"]:
            k["origin"] = k["base"] if (p["relative_addr"] or k.get("stamp")) else p["origin"]
            k["dec_base"], k["dec_end"] = k["base"] - p["origin"], k["end"] - p["origin"]
            if k["kind"] == "partition":
                N[k["name"]]["origin"] = k["origin"]
    for n in nodes:
        for k in n["children"]:
            if k["kind"] == "block":
                b = next(x for x in B if x["name"] == k["name"])
                b["split_path"] = n["path"]
                b["split_origin"] = k["origin"]
    M["partitions"] = {"root": root["name"], "bus_default": dbus, "address_forwarding": "full (relative_addr per partition)",
                       "nodes": nodes}
    if any(any(k in n for k in P9_KEYS) or n.get("stamp") for n in nodes):
        if not domains(raw, M, fs):
            M.pop("partitions")
            return
    H = M.get("hierarchy") or {}
    M["hierarchy"] = {**{k: H[k] for k in ("requested", "flat_worst_ps", "usable_ps") if k in H}, "mode": "partitioned"}
    M.pop("_hier", None)
    for b in B:
        b.pop("tree_depth", None)


def files(M):
    if not M.get("partitions"):
        return {}
    out = {}
    for n in M["partitions"]["nodes"]:
        out.setdefault(n["file"], (lambda n=n: emit_splitter(M, n)))
    return out


def per_master_root(M, n):
    """Wave 3: an fc root splitter fed by several masters returns responses per master (own response channel each)."""
    return n["parent"] is None and n["bus"] == "fc" and len(M["masters"]) > 1 and not n.get("stamp") and not n.get("boundary")


def _mm_ports(M):
    NM = len(M["masters"])
    MW = max(1, (NM - 1).bit_length())
    return [("input", 1, "req_valid"), ("output", 1, "req_ready"), ("input", 69, "req_data"), ("input", MW, "req_mid"),
            ("output", NM, "resp_valid"), ("input", NM, "resp_ready"), ("output", 35 * NM, "resp_data")]


def emit_root_mm(M, n):
    """Root splitter with per-master response return: per-master order FIFOs {we, child}, per-child owner FIFOs (master),
    one response channel (and register slices) per master. A hung child holds only the masters waiting on it."""
    from .soc import VER
    nm, kids = n["module"], n["children"]
    NC, P, OT = len(kids), n["pipe_stages"], n["ot"]
    NM = len(M["masters"])
    MW = max(1, (NM - 1).bit_length())
    SW, CW, OAW = max(1, NC.bit_length()), max(1, OT.bit_length()), max(1, (OT - 1).bit_length())
    ports = ["  input  logic clk", "  input  logic rst_n"] + [_decl(d, w, f"up_{s}") for d, w, s in _mm_ports(M)]
    for k in kids:
        kb = "fc" if k["kind"] == "block" else _node(M, k["name"])["bus"]
        ports += [_decl(d, w, f"dn_{k['name']}_{s}") for d, w, s in master_ports(kb)]
    W = 69 + MW
    L = [f"// Generated by {VER} (Phase 8, Wave 3 per-master return). Do not edit; edit the spec and regenerate.",
         f"// Root splitter for partition '{n['name']}': aperture [0x{n['base']:08x}, 0x{n['end']:08x}), upstream fc from {NM} masters",
         f"// (up_req_mid = master index), {NC} child port(s), pipe_stages {P}, ot {OT}. Responses return in order PER MASTER on",
         "// up_resp_*[i]: a child that does not answer holds only the masters with a request at that child.",
         f"module {nm} (", ",\n".join(ports), ");",
         f"  localparam int NC = {NC};", f"  localparam int OT = {OT};",
         f"  logic [{P}:0] pq_v, pq_r; logic [{W - 1}:0] pq_d [0:{P}];",
         "  assign pq_v[0] = up_req_valid; assign up_req_ready = pq_r[0]; assign pq_d[0] = {up_req_mid, up_req_data};"]
    for j in range(P):
        L += [f"  fc_fifo #(.W({W}), .AW(1)) u_pq{j} (.clk(clk), .rst_n(rst_n), .in_valid(pq_v[{j}]), .in_ready(pq_r[{j}]), .in_data(pq_d[{j}]),",
              f"    .out_valid(pq_v[{j + 1}]), .out_ready(pq_r[{j + 1}]), .out_data(pq_d[{j + 1}]));"]
    L += [f"  logic [31:0] a; logic [MW_:0] mid; logic [{SW - 1}:0] sel; logic [{CW - 1}:0] cnt, npop; logic can, rdy, acc, own_ok;".replace("MW_", str(MW - 1)),
          f"  logic [{NM - 1}:0] om_ir, om_v, om_pop, rs_v, psr; logic [{SW}:0] om_q [0:{NM - 1}]; logic [34:0] rs_d [0:{NM - 1}];",
          f"  logic [{NC - 1}:0] ow_ir, ow_v; logic [{MW - 1}:0] ow_q [0:{NC - 1}];"]
    for c, k in enumerate(kids):
        L.append(f"  logic c{c}_qv, c{c}_qr, c{c}_sv, c{c}_sr; logic [68:0] c{c}_qd; logic [34:0] c{c}_sd;   // -> {k['name']}")
    L += [f"  assign a = pq_d[{P}][67:36]; assign mid = pq_d[{P}][{W - 1}:69];",
          "  always_comb begin", f"    sel = {SW}'(NC);   // local hole -> DECERR"]
    for c, k in enumerate(kids):
        L.append(f"    {'if' if c == 0 else 'else if'} ({_rng('a', k['dec_base'], k['dec_end'])}) sel = {SW}'({c});   // {k['kind']} {k['name']}")
    L += ["  end", "  always_comb begin", f"    rdy = (sel == {SW}'(NC)); own_ok = 1'b1;"]
    for c, k in enumerate(kids):
        L.append(f"    if (sel == {SW}'({c})) begin rdy = c{c}_qr; own_ok = ow_ir[{c}]; end")
    L += ["  end",
          f"  assign can = (cnt < {CW}'(OT)) && om_ir[mid] && own_ok;",
          f"  assign pq_r[{P}] = can && rdy;", f"  assign acc = pq_v[{P}] && pq_r[{P}];",
          "  always_comb begin", "    npop = '0;", f"    for (int i = 0; i < {NM}; i++) npop = npop + {CW}'(om_pop[i]);", "  end",
          "  always_ff @(posedge clk or negedge rst_n) begin", "    if (!rst_n) cnt <= '0;", f"    else cnt <= cnt + {CW}'(acc) - npop;", "  end"]
    for i in range(NM):
        L += [f"  fc_fifo #(.W({SW + 1}), .AW({OAW})) u_om{i} (.clk(clk), .rst_n(rst_n), .in_valid(acc && mid == {MW}'({i})), .in_ready(om_ir[{i}]), .in_data({{pq_d[{P}][68], sel}}),",
              f"    .out_valid(om_v[{i}]), .out_ready(om_pop[{i}]), .out_data(om_q[{i}]));"]
    for c, k in enumerate(kids):
        if k["kind"] == "partition" and (n["relative_addr"] or k.get("stamp")):
            dd = f"{{pq_d[{P}][68], a - 32'h{k['dec_base']:08x}, pq_d[{P}][35:0]}}"
        else:
            dd = f"pq_d[{P}][68:0]"
        L += [f"  fc_fifo #(.W({MW}), .AW({OAW})) u_ow{c} (.clk(clk), .rst_n(rst_n), .in_valid(acc && sel == {SW}'({c})), .in_ready(ow_ir[{c}]), .in_data(mid),",
              f"    .out_valid(ow_v[{c}]), .out_ready(c{c}_sv && c{c}_sr), .out_data(ow_q[{c}]));",
              f"  assign c{c}_qv = pq_v[{P}] && can && (sel == {SW}'({c})); assign c{c}_qd = {dd};"]
    L += ["  always_comb begin", f"    for (int i = 0; i < {NM}; i++) begin",
          f"      rs_v[i] = om_v[i] && (om_q[i][{SW - 1}:0] == {SW}'(NC)); rs_d[i] = {{om_q[i][{SW}], 2'b11, 32'd0}};"]
    for c, k in enumerate(kids):
        L.append(f"      if (om_q[i][{SW - 1}:0] == {SW}'({c})) begin rs_v[i] = om_v[i] && c{c}_sv && ow_v[{c}] && (ow_q[{c}] == {MW}'(i)); rs_d[i] = c{c}_sd; end")
    L += ["      om_pop[i] = rs_v[i] && psr[i];", "    end"]
    for c, k in enumerate(kids):
        L += [f"    c{c}_sr = 1'b0;",
              f"    for (int i = 0; i < {NM}; i++) if (om_v[i] && om_q[i][{SW - 1}:0] == {SW}'({c}) && ow_v[{c}] && ow_q[{c}] == {MW}'(i)) c{c}_sr = psr[i];"]
    L.append("  end")
    for i in range(NM):
        L += [f"  logic [{P}:0] ps{i}_v, ps{i}_r; logic [34:0] ps{i}_d [0:{P}];   // master {i} response slices",
              f"  assign ps{i}_v[{P}] = rs_v[{i}]; assign ps{i}_d[{P}] = rs_d[{i}]; assign psr[{i}] = ps{i}_r[{P}];",
              f"  assign up_resp_valid[{i}] = ps{i}_v[0]; assign ps{i}_r[0] = up_resp_ready[{i}]; assign up_resp_data[{35 * i + 34}:{35 * i}] = ps{i}_d[0];"]
        for j in range(P):
            L += [f"  fc_fifo #(.W(35), .AW(1)) u_ps{i}_{j} (.clk(clk), .rst_n(rst_n), .in_valid(ps{i}_v[{j + 1}]), .in_ready(ps{i}_r[{j + 1}]), .in_data(ps{i}_d[{j + 1}]),",
                  f"    .out_valid(ps{i}_v[{j}]), .out_ready(ps{i}_r[{j}]), .out_data(ps{i}_d[{j}]));"]
    L += _child_links(M, n, kids, OAW)
    L.append("endmodule")
    return "\n".join(L) + "\n"


def _child_links(M, n, kids, OAW):
    L = []
    for c, k in enumerate(kids):
        kb = "fc" if k["kind"] == "block" else _node(M, k["name"])["bus"]
        p = f"dn_{k['name']}"
        if kb == "fc":
            L += [f"  assign {p}_req_valid = c{c}_qv; assign c{c}_qr = {p}_req_ready; assign {p}_req_data = c{c}_qd;",
                  f"  assign c{c}_sv = {p}_resp_valid; assign {p}_resp_ready = c{c}_sr; assign c{c}_sd = {p}_resp_data;"]
        elif kb == "apb4":
            L += [f"  fc_bus_apb4_m u_dn_{k['name']} (.clk(clk), .rst_n(rst_n), .req_valid(c{c}_qv), .req_ready(c{c}_qr), .req_data(c{c}_qd),",
                  f"    .resp_valid(c{c}_sv), .resp_ready(c{c}_sr), .resp_data(c{c}_sd),",
                  "    " + ", ".join(f".{s}({p}_{s})" for _, _, s in slave_ports("apb4")) + ");"]
        else:
            L += [f"  fc_p8_axil_m #(.OAW({OAW})) u_dn_{k['name']} (.clk(clk), .rst_n(rst_n), .req_valid(c{c}_qv), .req_ready(c{c}_qr), .req_data(c{c}_qd),",
                  f"    .resp_valid(c{c}_sv), .resp_ready(c{c}_sr), .resp_data(c{c}_sd),",
                  "    " + ", ".join(f".m_{s}({p}_{s})" for _, _, s in slave_ports("axi4lite")) + ");"]
    return L


def emit_splitter(M, n):
    from .soc import VER
    if per_master_root(M, n):
        return emit_root_mm(M, n)
    if n.get("stamp"):   # Phase 9: one shared module; describe the template, not instance i
        st = n["stamp"]
        n = {**n, "name": st["template"], "base": 0, "end": st["size"], "parent": n["parent"], "stamp": st,
             "children": [{**k, "name": k["port"], "base": k["dec_base"], "end": k["dec_end"]} for k in n["children"]]}
    nm, kids = n["module"], n["children"]
    NC, P = len(kids), n["pipe_stages"]
    OT = n["ot"]
    SW = max(1, NC.bit_length())
    CW = max(1, OT.bit_length())
    OAW = max(1, (OT - 1).bit_length())
    ports = ["  input  logic clk", "  input  logic rst_n"]
    ports += [_decl(d, w, f"up_{s}") for d, w, s in slave_ports(n["bus"])]
    for k in kids:
        kb = "fc" if k["kind"] == "block" else _node(M, k["name"])["bus"]
        ports += [_decl(d, w, f"dn_{k['name']}_{s}") for d, w, s in master_ports(kb)]
    L = [f"// Generated by {VER} (Phase 8). Do not edit; edit the spec and regenerate.",
         f"// Standalone splitter for partition '{n['name']}' (depth {n['depth']}, parent {n['parent'] or 'fabric'}): aperture [0x{n['base']:08x}, 0x{n['end']:08x}),",
         f"// upstream {n['bus']}, {NC} child port(s), pipe_stages {P}, ot {OT}, {'relative' if n['relative_addr'] else 'full'} address forwarding.",
         "// Decodes only its immediate children; no child matches -> local DECERR. Needs only fc_soc_lib.sv (+ fc_p8_lib.sv).",
         *([f"// Phase 9 stamp-once: ONE module instantiated {n['stamp']['count']} times; the parent subtracts each tile base, so this decodes tile-relative offsets."]
           if n.get("stamp") else []),
         f"module {nm} (", ",\n".join(ports), ");",
         f"  localparam int NC = {NC};",
         f"  localparam int OT = {OT};",
         "  logic u_qv, u_qr, u_sv, u_sr; logic [68:0] u_qd; logic [34:0] u_sd;"]
    if n["bus"] == "fc":
        L += ["  assign u_qv = up_req_valid; assign up_req_ready = u_qr; assign u_qd = up_req_data;",
              "  assign up_resp_valid = u_sv; assign u_sr = up_resp_ready; assign up_resp_data = u_sd;"]
    else:
        mod = "fc_bus_apb4_s #(.OT(1))" if n["bus"] == "apb4" else f"fc_bus_axi4lite_s #(.OT({min(OT, 64)}))"
        L += [f"  {mod} u_up (.clk(clk), .rst_n(rst_n), " + ", ".join(f".s_{s}(up_{s})" for _, _, s in slave_ports(n["bus"])) + ",",
              "    .req_valid(u_qv), .req_ready(u_qr), .req_data(u_qd), .resp_valid(u_sv), .resp_ready(u_sr), .resp_data(u_sd));"]
    L += [f"  // {P} register slice(s) each way at the partition boundary",
          f"  logic [{P}:0] pq_v, pq_r, ps_v, ps_r; logic [68:0] pq_d [0:{P}]; logic [34:0] ps_d [0:{P}];",
          "  assign pq_v[0] = u_qv; assign u_qr = pq_r[0]; assign pq_d[0] = u_qd;",
          "  assign u_sv = ps_v[0]; assign ps_r[0] = u_sr; assign u_sd = ps_d[0];"]
    for j in range(P):
        L += [f"  fc_fifo #(.W(69), .AW(1)) u_pq{j} (.clk(clk), .rst_n(rst_n), .in_valid(pq_v[{j}]), .in_ready(pq_r[{j}]), .in_data(pq_d[{j}]),",
              f"    .out_valid(pq_v[{j + 1}]), .out_ready(pq_r[{j + 1}]), .out_data(pq_d[{j + 1}]));",
              f"  fc_fifo #(.W(35), .AW(1)) u_ps{j} (.clk(clk), .rst_n(rst_n), .in_valid(ps_v[{j + 1}]), .in_ready(ps_r[{j + 1}]), .in_data(ps_d[{j + 1}]),",
              f"    .out_valid(ps_v[{j}]), .out_ready(ps_r[{j}]), .out_data(ps_d[{j}]));"]
    L += [f"  logic [31:0] a; logic [{SW - 1}:0] sel, head; logic [{CW - 1}:0] cnt; logic can, rdy, acc, o_ir, o_ov, o_pop, hwe;",
          f"  logic [{SW}:0] o_q; logic rs_v; logic [34:0] rs_d;",
          f"  assign a = pq_d[{P}][67:36];",
          "  // direct hierarchical decode: immediate children only",
          "  always_comb begin",
          f"    sel = {SW}'(NC);   // local hole -> DECERR"]
    for c, k in enumerate(kids):
        L.append(f"    {'if' if c == 0 else 'else if'} ({_rng('a', k['dec_base'], k['dec_end'])}) sel = {SW}'({c});   // {k['kind']} {k['name']} [0x{k['base']:08x}, 0x{k['end']:08x})")
    L += ["  end",
          f"  assign can = (cnt < {CW}'(OT)) && o_ir;"]
    L.append("  always_comb begin")
    L.append(f"    rdy = (sel == {SW}'(NC));")
    for c, k in enumerate(kids):
        L.append(f"    if (sel == {SW}'({c})) rdy = c{c}_qr;")
    L.append("  end")
    # child bundles (declared before use by the always_comb above is fine in SV, but keep declarations first)
    decl = []
    for c, k in enumerate(kids):
        decl.append(f"  logic c{c}_qv, c{c}_qr, c{c}_sv, c{c}_sr; logic [68:0] c{c}_qd; logic [34:0] c{c}_sd;   // -> {k['name']}")
    L[L.index(f"  logic [{SW}:0] o_q; logic rs_v; logic [34:0] rs_d;") + 1:L.index(f"  logic [{SW}:0] o_q; logic rs_v; logic [34:0] rs_d;") + 1] = decl
    L += [f"  assign pq_r[{P}] = can && rdy;",
          f"  assign acc = pq_v[{P}] && pq_r[{P}];",
          f"  fc_fifo #(.W({SW + 1}), .AW({OAW})) u_order (.clk(clk), .rst_n(rst_n), .in_valid(acc), .in_ready(o_ir), .in_data({{pq_d[{P}][68], sel}}),",
          "    .out_valid(o_ov), .out_ready(o_pop), .out_data(o_q));",
          f"  assign head = o_q[{SW - 1}:0]; assign hwe = o_q[{SW}];",
          "  always_ff @(posedge clk or negedge rst_n) begin",
          "    if (!rst_n) cnt <= '0;",
          f"    else cnt <= cnt + {CW}'(acc) - {CW}'(o_pop);",
          "  end"]
    for c, k in enumerate(kids):
        if k["kind"] == "partition" and (n["relative_addr"] or k.get("stamp")):
            dd = f"{{pq_d[{P}][68], a - 32'h{k['dec_base']:08x}, pq_d[{P}][35:0]}}"
        else:
            dd = f"pq_d[{P}]"
        L += [f"  assign c{c}_qv = pq_v[{P}] && can && (sel == {SW}'({c})); assign c{c}_qd = {dd};",
              f"  assign c{c}_sr = o_ov && (head == {SW}'({c})) && ps_r[{P}];"]
    L += ["  // in-order response return; a hole answers DECERR from the order FIFO head without touching any child",
          "  always_comb begin",
          f"    rs_v = o_ov && (head == {SW}'(NC)); rs_d = {{hwe, 2'b11, 32'd0}};"]
    for c, k in enumerate(kids):
        L.append(f"    if (head == {SW}'({c})) begin rs_v = o_ov && c{c}_sv; rs_d = c{c}_sd; end")
    L += ["  end", f"  assign ps_v[{P}] = rs_v; assign ps_d[{P}] = rs_d; assign o_pop = rs_v && ps_r[{P}];"]
    for c, k in enumerate(kids):
        kb = "fc" if k["kind"] == "block" else _node(M, k["name"])["bus"]
        p = f"dn_{k['name']}"
        if kb == "fc":
            L += [f"  assign {p}_req_valid = c{c}_qv; assign c{c}_qr = {p}_req_ready; assign {p}_req_data = c{c}_qd;",
                  f"  assign c{c}_sv = {p}_resp_valid; assign {p}_resp_ready = c{c}_sr; assign c{c}_sd = {p}_resp_data;"]
        elif kb == "apb4":
            L += [f"  fc_bus_apb4_m u_dn_{k['name']} (.clk(clk), .rst_n(rst_n), .req_valid(c{c}_qv), .req_ready(c{c}_qr), .req_data(c{c}_qd),",
                  f"    .resp_valid(c{c}_sv), .resp_ready(c{c}_sr), .resp_data(c{c}_sd),",
                  "    " + ", ".join(f".{s}({p}_{s})" for _, _, s in slave_ports("apb4")) + ");"]
        else:
            L += [f"  fc_p8_axil_m #(.OAW({OAW})) u_dn_{k['name']} (.clk(clk), .rst_n(rst_n), .req_valid(c{c}_qv), .req_ready(c{c}_qr), .req_data(c{c}_qd),",
                  f"    .resp_valid(c{c}_sv), .resp_ready(c{c}_sr), .resp_data(c{c}_sd),",
                  "    " + ", ".join(f".m_{s}({p}_{s})" for _, _, s in slave_ports("axi4lite")) + ");"]
    L.append("endmodule")
    return "\n".join(L) + "\n"


def _node(M, name):
    return next(x for x in M["partitions"]["nodes"] if x["name"] == name)


def _wire_decls(pfx, bus):
    return ["  " + " ".join(f"logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{pfx}_{s};" for _, w, s in slave_ports(bus))]


def core_lines(M):
    """Stitched-wrapper core (replaces the flat core): master-edge permission check, arbiter, order FIFO, local error
    responder, root splitter link, every splitter instance and the leaf links (t_in_*/t_resp_* per block)."""
    from . import soc
    from .hier import off_expr
    fc, T = M["fabric_clock"], len(M["blocks"])
    PT = M["partitions"]
    L = [f"  // ---- Phase 8 partitioned core: {len(PT['nodes'])} standalone splitter(s), root {PT['root']} ----",
         f"  logic [{T - 1}:0] t_in_valid, t_in_ready, t_resp_valid, t_resp_ready; logic [68:0] t_in_data_g [0:{T - 1}]; logic [34:0] t_resp_data [0:{T - 1}];",
         "  logic [N-1:0] m_fwd, arb_req, gnt; logic [7:0] gidx; logic ord_in_ready, ord_out_valid, any_gnt, sel_fwd, hf;",
         "  logic [8:0] ord_out; logic [7:0] hm; logic [31:0] m_paddr [0:N-1];",
         "  logic r_qv, r_qr, r_sv, r_sr, e_qv, e_qr, e_sv, e_sr; logic [68:0] r_qd; logic [34:0] r_sd; logic [2:0] e_in, e_q;"]
    for i, m in enumerate(M["masters"]):
        off = m["base_offset"]
        seen = {v["block"] for v in m["map"]}
        other = [b for b in M["blocks"] if b["name"] not in seen]
        a = f"m_addr[{i}]"
        hit = " || ".join(f"({soc._rng(i, off + b['base'], off + b['base'] + b['span'])})" for b in other)
        hole = f"!({hit})" if hit else "1'b1"
        if off:
            hole = f"{a} >= 32'h{off:08x} && {hole}"
        if _secure_edge(M):   # Phase 9: with MM-2 security / on_deny every denial (holes included) answers at the edge
            L += [f"  // master {m['name']}: allowed requests go to the root splitter; holes and denials answer at the master edge (MM-2 / on_deny)",
                  f"  assign m_paddr[{i}] = {a}{' - 32%sh%08x' % (chr(39), off) if off else ''};",
                  f"  assign m_fwd[{i}] = (m_code[{i}] == 2'b00 && m_tgt[{i}] != TW'({T}));"]
            continue
        L += [f"  // master {m['name']}: allowed requests and address-space holes go to the root splitter; denials/outside-view answer locally",
              f"  assign m_paddr[{i}] = {a}{' - 32%sh%08x' % (chr(39), off) if off else ''};",
              f"  assign m_fwd[{i}] = (m_code[{i}] == 2'b00 && m_tgt[{i}] != TW'({T})) || (m_code[{i}] == 2'b11 && {hole});"]
    root = _node(M, PT["root"])
    mm = per_master_root(M, root)
    if mm:
        L[2:5] = ["  logic [N-1:0] m_fwd, arb_req, gnt; logic [7:0] gidx; logic ord_in_ready, any_gnt, sel_fwd;",
                  "  logic [31:0] m_paddr [0:N-1];",
                  "  logic r_qv, r_qr; logic [68:0] r_qd; logic [N-1:0] r_sv, r_sr; logic [34:0] r_sd [0:N-1];",
                  "  logic [N-1:0] e_ir, e_v, om_ir, om_v, om_q, om_pop; logic [2:0] e_in; logic [2:0] e_q [0:N-1];"]
        L += _pm_core_lines(M, fc)
    else:
     L += ["  always_comb begin",
          "    for (int i = 0; i < N; i++) arb_req[i] = m_req_valid[i] && ord_in_ready && (m_fwd[i] ? r_qr : e_qr);",
          "  end",
          f"  fc_arb #(.N(N), .RR(1'b{1 if M['arbitration'] == 'round_robin' else 0})) u_arb (.clk(clk_{fc}), .rst_n(rn_{fc}), .req(arb_req), .adv(any_gnt), .gnt(gnt), .gidx(gidx));",
          "  assign any_gnt = |gnt;",
          "  assign m_req_ready = gnt;",
          "  always_comb begin",
          "    sel_fwd = 1'b0; r_qd = '0; e_in = '0;",
          "    for (int i = 0; i < N; i++) if (gnt[i]) begin sel_fwd = m_fwd[i]; r_qd = {m_we[i], m_paddr[i], m_req_data[i][35:0]}; e_in = {m_we[i], " + ("m_dcode" if _on_deny(M) else "m_code") + "[i]}; end",
          "  end",
          "  assign r_qv = any_gnt && sel_fwd; assign e_qv = any_gnt && !sel_fwd;",
          f"  fc_fifo #(.W(9), .AW({M['aw']})) u_order (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(any_gnt), .in_ready(ord_in_ready), .in_data({{gidx, sel_fwd}}),",
          "    .out_valid(ord_out_valid), .out_ready(ord_out_valid && (hf ? r_sv : e_sv) && m_resp_ready[hm[MW-1:0]]), .out_data(ord_out));",
          "  assign hm = ord_out[8:1]; assign hf = ord_out[0];",
          "  always_comb begin",
          "    for (int i = 0; i < N; i++) begin m_resp_valid[i] = ord_out_valid && (hf ? r_sv : e_sv) && (hm == 8'(i)); m_resp_data[i] = hf ? r_sd : {e_q, 32'd0}; end",
          "  end",
          "  assign r_sr = ord_out_valid && hf && m_resp_ready[hm[MW-1:0]]; assign e_sr = ord_out_valid && !hf && m_resp_ready[hm[MW-1:0]];",
          f"  fc_fifo #(.W(3), .AW({M['aw']})) u_err (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(e_qv), .in_ready(e_qr), .in_data(e_in),",
          "    .out_valid(e_sv), .out_ready(e_sr), .out_data(e_q));"]
    nodes = PT["nodes"]
    for n in nodes:
        if per_master_root(M, n):
            L += ["  " + " ".join(f"logic {'[%d:0] ' % (w - 1) if w > 1 else ''}p8_{n['name']}_{s};" for _, w, s in _mm_ports(M))]
            continue
        L += _wire_decls(f"p8_{n['name']}", n["bus"])
    for n in nodes:
        for k in n["children"]:
            if k["kind"] == "block":
                L += _wire_decls(f"p8_{k['name']}", "fc")
    for n in nodes:
        if n.get("boundary"):
            L += boundary_lines(M, n)
    rp, OAW = f"p8_{root['name']}", max(1, (root["ot"] - 1).bit_length())
    if mm:
        L += [f"  assign {rp}_req_valid = r_qv; assign r_qr = {rp}_req_ready; assign {rp}_req_data = r_qd; assign {rp}_req_mid = gidx[MW-1:0];",
              f"  assign r_sv = {rp}_resp_valid; assign {rp}_resp_ready = r_sr;"]
        L += [f"  assign r_sd[{i}] = {rp}_resp_data[{35 * i + 34}:{35 * i}];" for i in range(len(M["masters"]))]
    elif root["bus"] == "fc":
        L += [f"  assign {rp}_req_valid = r_qv; assign r_qr = {rp}_req_ready; assign {rp}_req_data = r_qd;",
              f"  assign r_sv = {rp}_resp_valid; assign {rp}_resp_ready = r_sr; assign r_sd = {rp}_resp_data;"]
    elif root["bus"] == "apb4":
        L += [f"  fc_bus_apb4_m u_p8_root_apb (.clk(clk_{fc}), .rst_n(rn_{fc}), .req_valid(r_qv), .req_ready(r_qr), .req_data(r_qd), .resp_valid(r_sv), .resp_ready(r_sr), .resp_data(r_sd),",
              "    " + ", ".join(f".{s}({rp}_{s})" for _, _, s in slave_ports("apb4")) + ");"]
    else:
        L += [f"  fc_p8_axil_m #(.OAW({OAW})) u_p8_root_axil (.clk(clk_{fc}), .rst_n(rn_{fc}), .req_valid(r_qv), .req_ready(r_qr), .req_data(r_qd), .resp_valid(r_sv), .resp_ready(r_sr), .resp_data(r_sd),",
              "    " + ", ".join(f".m_{s}({rp}_{s})" for _, _, s in slave_ports("axi4lite")) + ");"]
    for n in nodes:
        c = [f".up_{s}(p8_{n['name']}_{s})" for _, _, s in (_mm_ports(M) if per_master_root(M, n) else slave_ports(n["bus"]))]
        if n.get("boundary"):   # Phase 9: the child side of the partition boundary
            c = [f".up_{s}(p9_{n['name']}_{s})" for _, _, s in slave_ports(n["bus"])]
        for k in n["children"]:
            kb = "fc" if k["kind"] == "block" else _node(M, k["name"])["bus"]
            c += [f".dn_{k.get('port', k['name'])}_{s}(p8_{k['name']}_{s})" for _, _, s in slave_ports(kb)]
        dc, dr = (n["dom_clk"], n["dom_rst"]) if "dom_clk" in n else (fc, f"rn_{fc}")
        L += [f"  // splitter {n['name']} (depth {n['depth']}): [0x{n['base']:08x}, 0x{n['end']:08x}) -> {', '.join(k['name'] for k in n['children'])}",
              f"  {n['module']} u_split_{n['name']} (.clk(clk_{dc}), .rst_n({dr}),", "    " + ", ".join(c) + ");"]
    for t, b in enumerate(M["blocks"]):
        p = f"p8_{b['name']}"
        vb = b["base"] - b["split_origin"]
        L += [f"  assign t_in_valid[{t}] = {p}_req_valid; assign {p}_req_ready = t_in_ready[{t}];",
              f"  assign t_in_data_g[{t}] = {{{p}_req_data[68], {off_expr(p + '_req_data[67:36]', vb, vb + b['span'])}, {p}_req_data[35:0]}};",
              f"  assign {p}_resp_valid = t_resp_valid[{t}]; assign t_resp_ready[{t}] = {p}_resp_ready; assign {p}_resp_data = t_resp_data[{t}];"]
    return L


def _pm_core_lines(M, fc):
    """Wave 3 partitioned core: per-master order FIFOs (forwarded / local error) and per-master local-error FIFOs."""
    from .soc import RW_POLICY
    del RW_POLICY
    N, aw = len(M["masters"]), M["aw"]
    L = ["  always_comb begin",
         "    for (int i = 0; i < N; i++) arb_req[i] = m_req_valid[i] && om_ir[i] && (m_fwd[i] ? r_qr : e_ir[i]);",
         "  end",
         f"  fc_arb #(.N(N), .RR(1'b{1 if M['arbitration'] == 'round_robin' else 0})) u_arb (.clk(clk_{fc}), .rst_n(rn_{fc}), .req(arb_req), .adv(any_gnt), .gnt(gnt), .gidx(gidx));",
         "  assign any_gnt = |gnt;",
         "  assign m_req_ready = gnt;",
         "  assign ord_in_ready = &(om_ir | ~gnt);",
         "  always_comb begin",
         "    sel_fwd = 1'b0; r_qd = '0; e_in = '0;",
         "    for (int i = 0; i < N; i++) if (gnt[i]) begin sel_fwd = m_fwd[i]; r_qd = {m_we[i], m_paddr[i], m_req_data[i][35:0]}; e_in = {m_we[i], " + ("m_dcode" if _on_deny(M) else "m_code") + "[i]}; end",
         "  end",
         "  assign r_qv = any_gnt && sel_fwd;",
         "  // per-master response return (Wave 3): the root splitter answers each master on its own channel"]
    for i in range(N):
        L += [f"  fc_fifo #(.W(1), .AW({aw})) u_order_m{i} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(gnt[{i}]), .in_ready(om_ir[{i}]), .in_data(sel_fwd),",
              f"    .out_valid(om_v[{i}]), .out_ready(om_pop[{i}]), .out_data(om_q[{i}]));",
              f"  fc_fifo #(.W(3), .AW({aw})) u_err_m{i} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(gnt[{i}] && !sel_fwd), .in_ready(e_ir[{i}]), .in_data(e_in),",
              f"    .out_valid(e_v[{i}]), .out_ready(om_pop[{i}] && !om_q[{i}]), .out_data(e_q[{i}]));"]
    L += ["  always_comb begin",
          "    for (int i = 0; i < N; i++) begin",
          "      m_resp_valid[i] = om_v[i] && (om_q[i] ? r_sv[i] : e_v[i]); m_resp_data[i] = om_q[i] ? r_sd[i] : {e_q[i], 32'd0};",
          "      r_sr[i] = om_v[i] && om_q[i] && m_resp_ready[i]; om_pop[i] = m_resp_valid[i] && m_resp_ready[i];",
          "    end",
          "  end"]
    return L


def perf_components(M, b, fc, Tf, side):
    """Splitter hops on b's path (root first on the request side, leaf-most first on the response side)."""
    if not b.get("split_path"):
        return []
    out = []
    path = [_node(M, x) for x in b["split_path"]]
    if side == "resp":
        path = path[::-1]
    for n in path:
        if side == "req":
            out += p9_perf(M, n, side)
        if "dom_clk" in n:   # Phase 9: hops inside a partition clock domain
            fc, Tf = n["dom_clk"], M["clocks"][n["dom_clk"]]["period_ps"]
        if n["bus"] == "apb4":   # fc_bus_apb4_m SETUP/ACCESS + RESP on the parent side (measured in tb_soc8)
            out.append((f"apb_boundary_{side}.{n['name']}", 2 if side == "req" else 1, fc, Tf))
        elif n["bus"] == "axi4lite" and side == "req":   # fc_bus_axi4lite_s request queue
            out.append((f"axil_boundary_req.{n['name']}", 1, fc, Tf))
        if n["pipe_stages"]:
            out.append((f"split_{side}.{n['name']}", n["pipe_stages"], fc, Tf))
        if side == "resp":
            out += p9_perf(M, n, side)
    return out


def ir_section(M):
    return [{"module": n["module"], "file": n["file"], "parent": n["parent"], "children": [k["name"] for k in n["children"]],
             "base": n["base"], "end": n["end"], "bus": n["bus"], "depth": n["depth"], "pipe_stages": n["pipe_stages"], "ot": n["ot"]}
            for n in M["partitions"]["nodes"]]


def dot_lines(M, _id):
    L = []
    for n in M["partitions"]["nodes"]:
        L.append(f'  s_{_id(n["name"])} [label="{n["name"]}\\nsplitter depth {n["depth"]}\\n[0x{n["base"]:x}, 0x{n["end"]:x})\\n{n["bus"]} pipe {n["pipe_stages"]}", shape=trapezium, fillcolor="#dcfce7"];')
    L.append(f'  fabric -> s_{_id(M["partitions"]["root"])};')
    for n in M["partitions"]["nodes"]:
        for k in n["children"]:
            tgt = f"s_{_id(k['name'])}" if k["kind"] == "partition" else f"b_{_id(_fam(M, k['name']))}"
            L.append(f'  s_{_id(n["name"])} -> {tgt} [label="0x{k["base"]:x}"];')
    return L


def mermaid_lines(M, _id):
    L = []
    for n in M["partitions"]["nodes"]:
        L.append(f'  s_{_id(n["name"])}[/"{n["name"]}<br/>[0x{n["base"]:x}, 0x{n["end"]:x})<br/>{n["bus"]} pipe {n["pipe_stages"]}"\\]')
    L.append(f"  fabric --> s_{_id(M['partitions']['root'])}")
    for n in M["partitions"]["nodes"]:
        for k in n["children"]:
            tgt = f"s_{_id(k['name'])}" if k["kind"] == "partition" else f"b_{_id(_fam(M, k['name']))}"
            L.append(f"  s_{_id(n['name'])} --> {tgt}")
    return L


def _fam(M, bname):
    from .viewer import families
    for f in families(M):
        if any(i["name"] == bname for i in f["instances"]):
            return f["name"]
    return bname


VIEWER_JS = r"""
<script>
(function(){var PT=D.ir.partitions;if(!PT)return;
var sec=document.createElement('section');sec.className='tab';sec.id='t-partitions';document.querySelector('#t-diff').parentNode.appendChild(sec);
var btn=document.createElement('button');btn.id='tb-partitions';btn.textContent='Partitions';document.querySelector('#tabs').appendChild(btn);
btn.addEventListener('click',function(){document.querySelectorAll('.tab').forEach(function(t){t.classList.remove('on');});document.querySelectorAll('#tabs button').forEach(function(b){b.classList.remove('on');});sec.classList.add('on');btn.classList.add('on');});
var by={};PT.nodes.forEach(function(n){by[n.name]=n;});
function h(n){return '0x'+Number(n).toString(16).toUpperCase().padStart(8,'0');}
function box(n){var d=document.createElement('div');d.className='card p8node';d.style.cssText='margin:6px 0 6px 18px;border-left:3px solid #2f9e44;padding:6px 10px';
 var t=document.createElement('div');t.innerHTML='<b>'+n.name+'</b> <span class="mono small">'+n.module+'</span> &mdash; ['+h(n.base)+', '+h(n.end)+') &middot; '+n.bus+' &middot; pipe '+n.pipe_stages+' &middot; ot '+n.ot+' &middot; depth '+n.depth+' <span class="muted small">'+n.file+'</span>';d.appendChild(t);
 n.children.forEach(function(k){if(k.kind==='partition'){d.appendChild(box(by[k.name]));}else{var l=document.createElement('div');l.className='mono small';l.style.marginLeft='18px';l.textContent='block '+k.name+' ['+h(k.base)+', '+h(k.end)+')';d.appendChild(l);}});return d;}
var hd=document.createElement('h2');hd.textContent='Declared physical hierarchy ('+PT.nodes.length+' standalone splitters)';sec.appendChild(hd);sec.appendChild(box(by[PT.root]));})();
<\/script>
"""


def inject_viewer(html, data):
    if not (data.get("ir") or {}).get("partitions"):
        return html
    js = VIEWER_JS + (VIEWER_JS9 if data["ir"]["partitions"].get("p9") else "")
    i = html.rfind("</body>")
    return html[:i] + js + html[i:] if i >= 0 else html + js


# ------------------------------------------------------------------ Phase 9: partition boundaries, stamp-once tiles
P9_KEYS = ("clock", "power_domain", "timeout_cycles")


def _on_deny(M):
    return any((m.get("security") or {}).get("on_deny", "slverr") != "slverr" for m in M["masters"])


def _secure_edge(M):
    return bool(M.get("security_stage") or _on_deny(M))


def domains(raw, M, fs):
    """Resolve each partition's clock / power domain / timeout boundary and move its leaves into that domain."""
    from . import p7b
    fc, clocks, pds = M["fabric_clock"], M["clocks"], M["power_domains"]
    N = {n["name"]: n for n in M["partitions"]["nodes"]}
    B = {b["name"]: b for b in M["blocks"]}
    rawb = {rb["name"]: rb for rb in raw["blocks"]}
    cdc = raw.get("cdc")
    st = (cdc or {}).get("sync_stages", "auto") if cdc is not None else 2
    ok, X, moved = True, [], set()
    for n in M["partitions"]["nodes"]:   # pre-order: a parent is resolved before its children
        par = N[n["parent"]] if n["parent"] else None
        pc, pr, ppd = (par["dom_clk"], par["dom_rst"], par.get("dom_pd")) if par else (fc, f"rn_{fc}", None)
        at = f"/partitions/{n['name']}"
        c, pd = n.get("clock", pc), n.get("power_domain")
        if c not in clocks or (pd is not None and pd not in pds):
            fs.append(_f("FC923", at, f"partition '{n['name']}': unknown clock '{c}' or power domain '{pd}'", "Name a clock from clocks: and a domain from power_domains:."))
            ok = False
            continue
        if pd is not None and not pds[pd]["switchable"]:
            pd = None
        if pd and ppd and pd != ppd:
            fs.append(_f("FC918", at, f"partition '{n['name']}': power domain '{pd}' nested inside switchable '{ppd}'", "Nest only one switchable domain per path."))
            ok = False
        bnd = {}
        if c != pc:
            r = p7b.sync_ratio(raw, clocks, pc, c)
            if r:
                bnd["cdc"] = {"kind": "sync_ratio_bridge", "ratio": r}
            elif clocks[c]["group"] == clocks[pc]["group"]:
                fs.append(_f("FC923", at, f"partition '{n['name']}': clock '{c}' is synchronous to '{pc}' but has no ratio", "Put the clock in its own group or give it ratio: N."))
                ok = False
            else:
                hi = max(clocks[c]["freq_mhz"], clocks[pc]["freq_mhz"])
                bnd["cdc"] = {"kind": "async_gray_fifo", "sync_stages": (3 if hi >= 1500 else 2) if st == "auto" else st}
            if "cdc" in bnd:
                X.append({"partition": n["name"], "from": pc, "to": c, **bnd["cdc"]})
        if pd:
            bnd["power_domain"] = pd
        if n.get("timeout_cycles"):
            bnd["timeout_cycles"] = n["timeout_cycles"]
        if bnd and n["bus"] != "fc":
            fs.append(_f("FC919", at, f"partition '{n['name']}': clock / power_domain / timeout_cycles need an fc boundary (bus: {n['bus']})",
                         "Use bus: fc on this partition (APB4 / AXI4-Lite boundaries carry no CDC / isolation / timeout yet)."))
            ok = False
        n["dom_clk"], n["dom_pd"] = c, pd or ppd
        n["dom_rst"] = f"p9rn_{n['name']}" if (c != pc or pd) else pr
        if bnd:
            n.update(boundary=bnd, parent_clk=pc, parent_rst=pr)
        for k in n["children"]:
            if k["kind"] != "block":
                continue
            b, rb = B[k["name"]], rawb.get(B[k["name"]]["family"], {})
            if c != fc:
                if rb.get("clock", c) != c:
                    fs.append(_f("FC917", at, f"block '{b['name']}' (clock {rb['clock']}) sits in partition '{n['name']}' (clock {c})",
                                 "Drop the block clock (it inherits the partition clock) or move the block."))
                    ok = False
                b["clock"], b["async"] = c, False
                b.pop("sync_ratio", None)
                moved.add(b["name"])
            if n["dom_pd"]:
                if rb.get("power_domain", n["dom_pd"]) != n["dom_pd"]:
                    fs.append(_f("FC918", at, f"block '{b['name']}' (power domain {rb['power_domain']}) sits in partition '{n['name']}' (domain {n['dom_pd']})",
                                 "Drop the block power_domain (it inherits the partition domain) or move the block."))
                    ok = False
                b["power_domain"], b["p9_iso"] = n["dom_pd"], True
            if c != fc or n["dom_rst"] != f"rn_{fc}":
                b["p9_dom"] = {"clk": c, "rst": n["dom_rst"]}
    M["crossings"] = [x for x in M["crossings"] if x["block"] not in moved]
    M["partitions"]["crossings"] = X
    M["partitions"]["p9"] = True
    return ok


def boundary_lines(M, n):
    """ONE timeout -> isolation -> CDC chain at the partition boundary (parent side p8_<n>, child side p9_<n>)."""
    nm, bd = n["name"], n["boundary"]
    pc, pr, c, dr = n["parent_clk"], n["parent_rst"], n["dom_clk"], n["dom_rst"]
    pd = bd.get("power_domain")
    pdm = M["power_domains"].get(pd) if pd else None
    aw = max(2, (n["ot"] - 1).bit_length())
    # Wave 1: a boundary whose child domain resets on its own gets an fc_iso guard right in front of the crossing (the
    # power isolator doubles as it), so a reset of either side alone answers every request in flight locally.
    guard = bool(pd) or ("cdc" in bd and dr != pr)
    stages = (["to"] if "timeout_cycles" in bd else []) + (["iso"] if guard else []) + (["cdc"] if "cdc" in bd else [])
    K, q = len(stages), f"p9b_{nm}"
    desc = ", ".join(x for x in (f"timeout {bd['timeout_cycles']} {pc} cycles" if "timeout_cycles" in bd else "",
                                  f"isolation {pd} ({pdm['iso_mode']})" if pd else "",
                                  (f"{bd['cdc']['sync_stages']}-FF Gray CDC {pc} -> {c}" if bd["cdc"]["kind"] == "async_gray_fifo" else f"{bd['cdc']['ratio']}:1 ratio bridge {pc} -> {c}") if "cdc" in bd else "") if x)
    L = [f"  // ---- Phase 9 partition boundary {n['parent'] or 'fabric'} -> {nm}: {desc} (once for the whole partition) ----",
         f"  logic [{K}:0] {q}_qv, {q}_qr, {q}_sv, {q}_sr; logic [68:0] {q}_qd [0:{K}]; logic [34:0] {q}_sd [0:{K}];",
         "  " + " ".join(f"logic {'[%d:0] ' % (w - 1) if w > 1 else ''}p9_{nm}_{s};" for _, w, s in FC_S),
         f"  assign {q}_qv[0] = p8_{nm}_req_valid; assign p8_{nm}_req_ready = {q}_qr[0]; assign {q}_qd[0] = p8_{nm}_req_data;",
         f"  assign p8_{nm}_resp_valid = {q}_sv[0]; assign {q}_sr[0] = p8_{nm}_resp_ready; assign p8_{nm}_resp_data = {q}_sd[0];",
         f"  assign p9_{nm}_req_valid = {q}_qv[{K}]; assign {q}_qr[{K}] = p9_{nm}_req_ready; assign p9_{nm}_req_data = {q}_qd[{K}];",
         f"  assign {q}_sv[{K}] = p9_{nm}_resp_valid; assign p9_{nm}_resp_ready = {q}_sr[{K}]; assign {q}_sd[{K}] = p9_{nm}_resp_data;"]
    crst = pr
    arst = " && ".join([pr] + ([f"rn_{c}"] if c != pc else []) + ([f"pwr_on_{pd}"] if pd else []))
    if guard:   # both sides of the crossing see every reset (parent, child clock, power) -> no stale pointers or responses
        crst = f"p9crn_{nm}"
        L.append(f"  logic {crst}; fc_rst_sync u_p9crst_{nm} (.clk(clk_{pc}), .arst_n({arst}), .rst_n({crst}));")
    if dr != pr:
        L.append(f"  logic {dr}; fc_rst_sync u_p9rst_{nm} (.clk(clk_{c}), .arst_n({arst}), .rst_n({dr}));")
    if guard:   # ready level for the guard: synchronized pwr_on AND both crossing sides out of reset (child reset brought back)
        bk, bc = (dr, c) if dr != pr else (crst, pc)
        L += [f"  logic p9ok_{nm}, p9bk_{nm}, p9rdy_{nm}; fc_sync_2ff u_p9tok_{nm} (.clk(clk_{bc}), .rst_n({bk}), .d(1'b1), .q(p9ok_{nm}));",
              f"  fc_sync_2ff u_p9tbk_{nm} (.clk(clk_{pc}), .rst_n({crst}), .d(p9ok_{nm}), .q(p9bk_{nm}));"]
        if pd:
            L += [f"  logic p9pws_{nm}; fc_sync_2ff u_p9pws_{nm} (.clk(clk_{pc}), .rst_n({pr}), .d(pwr_on_{pd}), .q(p9pws_{nm}));",
                  f"  assign p9rdy_{nm} = p9pws_{nm} && p9bk_{nm};"]
        else:
            L.append(f"  assign p9rdy_{nm} = p9bk_{nm};")

    def io(j, a="u", b="d"):
        return (f".{a}_req_valid({q}_qv[{j}]), .{a}_req_ready({q}_qr[{j}]), .{a}_req_data({q}_qd[{j}]), .{a}_resp_valid({q}_sv[{j}]), .{a}_resp_ready({q}_sr[{j}]), .{a}_resp_data({q}_sd[{j}]),\n"
                f"    .{b}_req_valid({q}_qv[{j + 1}]), .{b}_req_ready({q}_qr[{j + 1}]), .{b}_req_data({q}_qd[{j + 1}]), .{b}_resp_valid({q}_sv[{j + 1}]), .{b}_resp_ready({q}_sr[{j + 1}]), .{b}_resp_data({q}_sd[{j + 1}])")
    for j, sname in enumerate(stages):
        if sname == "to":
            L.append(f"  fc_p9_part_timeout #(.TO({bd['timeout_cycles']}), .AW({aw})) u_p9to_{nm} (.clk(clk_{pc}), .rst_n({pr}), .dom_rst_n({'1' + chr(39) + 'b1' if guard else crst}),\n    {io(j)},\n    .to_irq({nm}_timeout_irq));")
        elif sname == "iso":
            md, sv = (1 if pdm["iso_mode"] == "value" else 0, pdm["iso_value"]) if pd else (0, 0)
            L.append(f"  fc_iso #(.AW({aw}), .MODE(1'b{md}), .SAFE(32'h{sv:08x})) u_p9iso_{nm} (.clk(clk_{pc}), .rst_n({pr}), .pwr_on(p9rdy_{nm}),\n    {io(j)});")
        elif bd["cdc"]["kind"] == "sync_ratio_bridge":
            L.append(f"  fc_sync_ratio_bridge u_p9srb_{nm} (.fclk(clk_{pc}), .frst_n({crst}), .sclk(clk_{c}), .srst_n({dr}),\n    {io(j, 'f', 's')});")
        else:
            ss = bd["cdc"]["sync_stages"]
            L += [f"  fc_cdc_fifo #(.SYNC({ss}), .W(69), .AW({aw})) u_p9cdcq_{nm} (.wclk(clk_{pc}), .wrst_n({crst}), .in_valid({q}_qv[{j}]), .in_ready({q}_qr[{j}]), .in_data({q}_qd[{j}]),",
                  f"    .rclk(clk_{c}), .rrst_n({dr}), .out_valid({q}_qv[{j + 1}]), .out_ready({q}_qr[{j + 1}]), .out_data({q}_qd[{j + 1}]));",
                  f"  fc_cdc_fifo #(.SYNC({ss}), .W(35), .AW({aw})) u_p9cdcs_{nm} (.wclk(clk_{c}), .wrst_n({dr}), .in_valid({q}_sv[{j + 1}]), .in_ready({q}_sr[{j + 1}]), .in_data({q}_sd[{j + 1}]),",
                  f"    .rclk(clk_{pc}), .rrst_n({crst}), .out_valid({q}_sv[{j}]), .out_ready({q}_sr[{j}]), .out_data({q}_sd[{j}]));"]
    return L


def top_ports(M):
    PT = M.get("partitions") or {}
    return [("output", 1, f"{n['name']}_timeout_irq") for n in PT.get("nodes", []) if "timeout_cycles" in (n.get("boundary") or {})]


def needs_p9_lib(M):
    return bool(top_ports(M))


def needs_p7b_lib(M):
    return any(x["kind"] == "sync_ratio_bridge" for x in (M.get("partitions") or {}).get("crossings", []))


def sdc_lines(M):
    from .soc import sdc_cdc_lines
    L = []
    for x in (M.get("partitions") or {}).get("crossings", []):
        f, t, p = M["clocks"][x["from"]], M["clocks"][x["to"]], x["partition"]
        if x["kind"] == "sync_ratio_bridge":
            L += [f"# partition {p}: synchronous {x['ratio']}:1 bridge at the partition boundary ({x['from']} -> {x['to']}); generate {x['to']} from {x['from']}:",
                  f"#   create_generated_clock -name {x['to']} -divide_by {x['ratio']} -source [get_ports clk_{x['from']}] [get_ports clk_{x['to']}]"]
            continue
        L.append(f"# partition {p}: ONE {x['sync_stages']}-FF Gray FIFO pair at the partition boundary ({x['from']} <-> {x['to']}); leaves inside need no CDC")
        L += sdc_cdc_lines(f"u_p9cdcq_{p}", f"u_p9cdcs_{p}", f"u_p9cdc*_{p}", f, t, x["from"], x["to"], f"u_p9tbk_{p}")
    return L


def p9_perf(M, n, side):
    """Boundary CDC cycles for node n (request: before its hop; response: after it)."""
    bd = n.get("boundary") or {}
    if "cdc" not in bd:
        return []
    pc, c = n["parent_clk"], n["dom_clk"]
    Tp, Tc = M["clocks"][pc]["period_ps"], M["clocks"][c]["period_ps"]
    x = bd["cdc"]
    if x["kind"] == "sync_ratio_bridge":
        return [(f"p9_ratio_req.{n['name']}", 1, c, Tc)] if side == "req" else [(f"p9_ratio_resp.{n['name']}", 2, pc, Tp)]
    ss = x["sync_stages"]
    if side == "req":
        return [(f"p9_cdc_req_write.{n['name']}", 1, pc, Tp), (f"p9_cdc_req_sync.{n['name']}", ss, c, Tc)]
    return [(f"p9_cdc_resp_write.{n['name']}", 1, c, Tc), (f"p9_cdc_resp_sync.{n['name']}", ss + 1, pc, Tp)]


VIEWER_JS9 = r"""
<script>
(function(){var PT=D.ir.partitions;if(!PT||!PT.p9)return;var sec=document.getElementById('t-partitions');if(!sec)return;
var h=document.createElement('h2');h.textContent='Phase 9 partition boundaries and stamp-once tiles';sec.appendChild(h);
var t=document.createElement('table');t.className='p9bnd';t.innerHTML='<tr><th>partition</th><th>module</th><th>clock</th><th>power domain</th><th>boundary</th></tr>';
PT.nodes.forEach(function(n){var b=n.boundary||{},x=[];if(b.timeout_cycles)x.push('timeout '+b.timeout_cycles);if(b.power_domain)x.push('isolation '+b.power_domain);
 if(b.cdc)x.push(b.cdc.kind==='sync_ratio_bridge'?('ratio '+b.cdc.ratio+':1'):(b.cdc.sync_stages+'-FF CDC'));if(n.stamp)x.push('stamp '+(n.stamp.index)+'/'+n.stamp.count);
 var r=document.createElement('tr');r.innerHTML='<td>'+n.name+'</td><td class="mono small">'+n.module+'</td><td>'+(n.dom_clk||'')+'</td><td>'+(n.dom_pd||'aon')+'</td><td>'+x.join(', ')+'</td>';t.appendChild(r);});
sec.appendChild(t);})();
<\/script>
"""

