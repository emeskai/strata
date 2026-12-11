"""ASIC target profile (ASAP7 7 nm predictive PDK): 2 GHz-class pipelining.

The FPGA/spike profile (sizing.py + emit.py) picks among three cut points from a
LUT-level model. At 500 ps on an ASIC the fabric has to be built differently, so
this profile generates a different structure from the same spec:

  hub       registered decode at the master: the address decode result is a flop,
            and DECERR is answered locally (FAB-7) without touching the fabric.
  req tree  request distribution tree of fc_skid nodes with fan-out K (fanin), each
            node carrying the one-hot group select; no flat G-way broadcast/ready OR.
  resp tree read-data / write-response collection tree of registered K:1 merge
            nodes (fc_skid after a K-input valid-gated OR), instead of a flat G:1 mux.
  links     per-group multi-hop wire pipelining: N_g fc_skid stages on every
            channel, N_g derived from the hub-to-group Manhattan distance in the
            floorplan and the per-cycle wire reach at the target period.
  leaves    leaf read data and the one-hot write target registered in the APB setup
            phase (RD_REG=1, WR_REG=1): 0 extra cycles.

Every stage is a full valid/ready skid buffer, so no combinational valid or ready
path spans more than one hop. Unloaded latency is exact by construction:
  read/write cycles = BASE_CYCLES (6) + 1 (hub decode) + 2*L (trees) + 2*N_g (links)
and is checked against RTL simulation in the tests.

Delay constants below are uncalibrated first-order ASAP7 defaults (TT corner);
the OpenROAD backend measures the real numbers and calibrate_asic() folds them
back. They are inputs to sizing, never reported as measurements.
"""
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .emit import AXI_S, HDR, LIB, _conn, _ports, emit_c_header, emit_group, emit_leaf, emit_synth_top, emit_tb, report_md
from .findings import Finding
from .perf import BASE_CYCLES

ASIC_LIB = Path(__file__).parent / "rtl_lib" / "fc_asic_lib.sv"

ASAP7_DEFAULTS = {
    # Calibrated 2026-12-11 from the OpenROAD/OpenSTA ASAP7 TT runs in spike/results/asic
    # (acc16 + acc64h critical paths: 30-40 ps per loaded gate stage, 68-80 ps clk->Q,
    # ~25-35 ps per doubling of a broadcast enable's fan-out once buffered). Inputs to sizing,
    # never reported as measurements. wire_ps_per_um is replaced by the link bench fit when
    # spike/results/asic/link_bench*.json exists (see calibrate_wire()).
    "pdk": "asap7 TT, calibrated from OpenROAD runs 2026-12-11",
    "t_seq_ps": 80.0,        # clk->q + setup of a DFFHQN
    "t_gate_ps": 35.0,       # one loaded gate level (was 18: ~2x optimistic)
    "t_fo_ps": 35.0,         # per doubling of fan-out of a broadcast select/enable (acc64h: ~150 ps of repeaters on one wide enable)
    "wire_ps_per_um": 0.74,  # fit from spike/asic_link_bench.py (ideal clock): 333 um/hop +17 ps, 400 um/hop -19 ps at 500 ps -> ~370 um/cycle (was 0.55)
    "margin": 0.85,          # fraction of the period the model may use (OCV/CTS/route margin)
    "ff_area_um2": 0.29,     # DFFHQNx1 footprint
    "comb_area_per_ff": 0.9, # combinational area per flop in fabric logic (ratio)
    "max_util": 0.70,        # placement utilization the area check allows
    "max_group_leaves": 4,   # APB group fan-out cap (acc64h 8-leaf groups were the spike_all critical path)
    "samples": [],
}


@dataclass
class AsicPlan:
    period_ps: float
    fanin: int
    levels: int
    hops: dict
    dist_um: dict
    reach_um: float
    feasible: bool
    area_est_um2: float
    flops: int
    findings: list = field(default_factory=list)
    explain: list = field(default_factory=list)
    parent: dict = field(default_factory=dict)


def tree_levels(n, k):
    return max(1, math.ceil(math.log(n, k) - 1e-9)) if n > 1 else 1


def merge_levels(k):
    """Gate levels of a K-input valid-gated OR merge feeding a skid (AND + OR tree + enable mux)."""
    return 1 + math.ceil(math.log2(max(k, 2))) + 1


def merge_ps(cal, k):
    """Modelled delay of one registered K:1 merge / 1:K select node (after the launching flop)."""
    return cal["t_gate_ps"] * merge_levels(k) + cal.get("t_fo_ps", 0.0) * math.log2(max(k, 2))


def max_fanin(cal, period_ps):
    budget = period_ps * cal["margin"] - cal["t_seq_ps"]
    k = 2
    while k < 64 and merge_ps(cal, k * 2) <= budget:
        k *= 2
    return k


def split_groups(model, max_leaves):
    """Split groups wider than max_leaves into sub-groups of <= max_leaves leaves, each with
    its own APB bridge and its own port on the hub tree. Address map, leaves and behaviour are
    unchanged; only the bridge fan-out (decode compare -> wide psel/enable) shrinks.
    Returns (new_model, {subgroup: parent})."""
    import copy
    from .model import aligned_blocks
    if not max_leaves or all(len(g.leaves) <= max_leaves for g in model.groups):
        return model, {}
    m = copy.deepcopy(model)
    parent, groups = {}, []
    for g in m.groups:
        if len(g.leaves) <= max_leaves:
            groups.append(g)
            continue
        n = math.ceil(len(g.leaves) / max_leaves)
        per = math.ceil(len(g.leaves) / n)
        ls = sorted(g.leaves, key=lambda l: l.base)
        for i in range(n):
            chunk = ls[i * per:(i + 1) * per]
            sg = type(g)(name=f"{g.name}_p{i}", leaves=chunk, ranges=[])
            for l in chunk:
                l.group = sg.name
            runs = []
            for l in chunk:
                if runs and runs[-1][1] == l.base:
                    runs[-1][1] = l.base + l.size
                else:
                    runs.append([l.base, l.base + l.size])
            for lo, hi in runs:
                sg.ranges += aligned_blocks(lo, hi)
            parent[sg.name] = g.name
            groups.append(sg)
    m.groups = groups
    byname = {l.name: l for g in groups for l in g.leaves}
    m.leaves = [byname.get(l.name, l) for l in m.leaves]
    return m, parent


def load_floorplan(path):
    if not path:
        return None
    return json.loads(Path(path).read_text())


def plan(model, period_ps, floorplan=None, fanin=None, cal=None, parent=None):
    cal = dict(ASAP7_DEFAULTS, **(cal or {}))
    parent = parent or {}
    G = len(model.groups)
    findings, explain = [], []
    for sg, pg in sorted(parent.items()):
        explain.append({"cut": f"group.split.{sg}", "value": len(model.group(sg).leaves), "binding": "max_group_leaves",
                        "reason": f"{pg} has more than {cal['max_group_leaves']} leaves; {sg} gets its own bridge and hub port"})
    kmax = max_fanin(cal, period_ps)
    if fanin is None:
        # selective: fewest levels the period allows, then the narrowest node that still achieves it
        lmin = tree_levels(G, kmax)
        k = next(kk for kk in range(2, kmax + 1) if tree_levels(G, kk) == lmin) if G > 1 else 2
        explain.append({"cut": "tree.fanin", "value": k, "binding": "constraints.freq (auto)", "reason":
                        f"{G} ports: {lmin} level(s) is the minimum at <= {kmax}:1 per node ({merge_ps(cal, kmax):.0f} ps); "
                        f"{k}:1 is the narrowest node giving {lmin} level(s) ({cal['t_seq_ps'] + merge_ps(cal, k):.0f} ps of {period_ps * cal['margin']:.0f} ps)"})
    elif max(2, min(int(fanin), kmax)) < fanin:
        k = max(2, min(int(fanin), kmax))
        explain.append({"cut": "tree.fanin", "value": k, "binding": "constraints.freq", "reason":
                        f"requested fan-in {fanin} but a {fanin}:1 merge is {merge_levels(fanin)} gate levels; only {kmax}:1 fits {period_ps:.0f} ps"})
    else:
        k = max(2, int(fanin))
        explain.append({"cut": "tree.fanin", "value": k, "binding": "target.fanin", "reason":
                        f"{k}:1 registered merge = {merge_levels(k)} gate levels ~ {cal['t_seq_ps'] + merge_ps(cal, k):.0f} ps <= {period_ps * cal['margin']:.0f} ps budget"})
    L = tree_levels(G, k)
    explain.append({"cut": "tree.levels", "value": L, "binding": "structure", "reason": f"{G} groups at fan-in {k} -> {L} registered level(s) each way"})
    # per-cycle wire reach after one flop and the merge/decode logic at each end
    reach = max(1.0, (period_ps * cal["margin"] - cal["t_seq_ps"] - 2 * cal["t_gate_ps"]) / cal["wire_ps_per_um"])
    hops, dist = {}, {}
    fp_groups = (floorplan or {}).get("groups", {})
    hub = (floorplan or {}).get("hub", [0.0, 0.0])
    for g in model.groups:
        fpn = g.name if g.name in fp_groups else parent.get(g.name)
        if fpn in fp_groups:
            x, y = fp_groups[fpn]
            d = abs(x - hub[0]) + abs(y - hub[1])
        else:
            d = 0.0
            if floorplan:
                findings.append(Finding("FC410", "warning", f"/floorplan/groups/{g.name}",
                                        f"group {g.name} has no floorplan coordinate; assuming it sits at the hub (0 link stages)",
                                        f"Add groups.{g.name}: [x_um, y_um] to the floorplan file."))
        dist[g.name] = round(d, 1)
        hops[g.name] = max(0, math.ceil(d / reach) - 1)
        explain.append({"cut": f"link.{g.name}", "value": hops[g.name], "binding": "floorplan distance",
                        "reason": f"hub->{g.name} {d:.0f} um, reach {reach:.0f} um/cycle at {period_ps:.0f} ps -> {hops[g.name]} extra stage(s) each way"})
    flops = asic_flops(model, k, L, hops)
    area = flops * cal["ff_area_um2"] * (1 + cal["comb_area_per_ff"])
    ok = True
    budget = (floorplan or {}).get("fabric_area_budget_um2")
    if budget:
        cap = budget * cal["max_util"]
        explain.append({"cut": "area", "value": round(area, 1), "binding": "floorplan.fabric_area_budget_um2",
                        "reason": f"estimated {area:.0f} um2 vs {cap:.0f} um2 placeable ({budget} um2 at {cal['max_util']:.0%} utilization)"})
        if area > cap:
            ok = False
            findings.append(Finding("FC402", "error", "/floorplan/fabric_area_budget_um2",
                                    f"pipelining for {1e6 / period_ps:.0f} MHz needs ~{area:.0f} um2 of fabric cells but only {cap:.0f} um2 is placeable; "
                                    "the result would not place (seen on the FPGA spike, B seed 3)",
                                    "Raise the area budget, lower the frequency, raise fanin, or move groups closer to the hub."))
    return AsicPlan(period_ps, k, L, hops, dist, round(reach, 1), ok, round(area, 1), flops, findings, explain, parent)


def asic_flops(model, k, L, hops):
    G = len(model.groups)
    skid = lambda w: 2 * (w + 1)
    hub = model.aw + G + model.aw + G + model.dw + 4 + 8
    nodes = sum(math.ceil(G / k ** i) for i in range(1, L + 1))
    tree = nodes * (skid(k + G + 32) + skid(k + G + 68) + skid(34) + skid(2))
    links = sum(n * (skid(32) + skid(68) + skid(34) + skid(2)) for n in hops.values())
    leaves = sum(len(g.leaves) * (model.dw + 1) for g in model.groups)
    return hub + tree + links + leaves


GROUP_PORT_CYCLES = 1  # request-side elastic buffer at every group port (see emit_asic_fabric)


def read_latency(plan_, group):
    return BASE_CYCLES + 1 + 2 * plan_.levels + 2 * plan_.hops[group] + GROUP_PORT_CYCLES


def _tree(G, k, L):
    """Nodes per level, bottom-up: level 1 covers groups; each node = (lo, hi) group range and child list."""
    levels = []
    items = [(g, g + 1, None) for g in range(G)]  # leaf "children" are group ports
    for lvl in range(1, L + 1):
        nodes = []
        for i in range(0, len(items), k):
            ch = items[i:i + k]
            nodes.append((ch[0][0], ch[-1][1], ch))
        levels.append(nodes)
        items = nodes
    return levels


def emit_hub(model, p, ver):
    G = len(model.groups)
    k, L = p.fanin, p.levels
    m = f"{model.chip}_{model.master}_hub"
    lv = _tree(G, k, L)
    O = [HDR.format(ver=ver), f"// ASIC hub for master '{model.master}': registered decode, {k}-ary request/response trees ({L} level(s)), {G} group ports.",
         "// Every tree node is an fc_skid: no combinational valid/ready path crosses a level.",
         f"module {m} (", "  input  logic clk,", "  input  logic rst_n,", _ports(AXI_S) + ",",
         f"  output logic [{G - 1}:0] g_ar_valid, input logic [{G - 1}:0] g_ar_ready, output logic [{G * 32 - 1}:0] g_ar_data,",
         f"  output logic [{G - 1}:0] g_wq_valid, input logic [{G - 1}:0] g_wq_ready, output logic [{G * 68 - 1}:0] g_wq_data,",
         f"  input  logic [{G - 1}:0] g_r_valid, output logic [{G - 1}:0] g_r_ready, input logic [{G * 34 - 1}:0] g_r_data,",
         f"  input  logic [{G - 1}:0] g_b_valid, output logic [{G - 1}:0] g_b_ready, input logic [{G * 2 - 1}:0] g_b_data",
         ");", f"  function automatic logic [{G - 1}:0] decode(input logic [31:0] a);", "    decode = '0;"]
    for gi, g in enumerate(model.groups):
        for base, size in g.ranges:
            mask = ((1 << model.aw) - 1) & ~(size - 1)
            O.append(f"    if ((a & 32'h{mask:08x}) == 32'h{base:08x}) decode[{gi}] = 1'b1; // {g.name}")
    O += ["  endfunction",
          "  // ---- read issue: one outstanding; decode is registered ----",
          "  logic rd_busy, rd_dec, ar_pend;", "  logic [31:0] ar_a;", f"  logic [{G - 1}:0] ar_h;",
          "  logic root_ar_ready, root_r_valid, root_r_ready;", "  logic [33:0] root_r_data;",
          "  assign s_arready = !rd_busy;",
          "  always_ff @(posedge clk or negedge rst_n) begin",
          "    if (!rst_n) begin rd_busy <= 1'b0; rd_dec <= 1'b0; ar_pend <= 1'b0; end",
          "    else if (!rd_busy) begin if (s_arvalid) begin rd_busy <= 1'b1; rd_dec <= ~|decode(s_araddr); ar_pend <= |decode(s_araddr); end end",
          "    else begin if (ar_pend && root_ar_ready) ar_pend <= 1'b0; if (s_rvalid && s_rready) rd_busy <= 1'b0; end",
          "  end",
          "  // capture enables depend on the busy flop only (s_*valid from the boundary slice fanned out to",
          "  // 100+ capture flops was the acc16 2 GHz path); the value is only used once busy is set",
          "  always_ff @(posedge clk) if (!rd_busy) begin ar_a <= s_araddr; ar_h <= decode(s_araddr); end",
          "  assign s_rvalid = rd_busy && !ar_pend && (rd_dec || root_r_valid);",
          "  assign s_rdata = rd_dec ? 32'h0 : root_r_data[31:0];",
          "  assign s_rresp = rd_dec ? 2'b11 : root_r_data[33:32];",
          "  assign root_r_ready = rd_busy && !rd_dec && s_rready;",
          "  // ---- write issue ----",
          "  logic wr_busy, wr_dec, wq_pend;", "  logic [67:0] wq_p;", f"  logic [{G - 1}:0] wq_h;",
          "  logic root_wq_ready, root_b_valid, root_b_ready;", "  logic [1:0] root_b_data;",
          "  assign s_awready = !wr_busy && s_awvalid && s_wvalid;", "  assign s_wready = s_awready;",
          "  always_ff @(posedge clk or negedge rst_n) begin",
          "    if (!rst_n) begin wr_busy <= 1'b0; wr_dec <= 1'b0; wq_pend <= 1'b0; end",
          "    else if (!wr_busy) begin if (s_awvalid && s_wvalid) begin wr_busy <= 1'b1; wr_dec <= ~|decode(s_awaddr); wq_pend <= |decode(s_awaddr); end end",
          "    else begin if (wq_pend && root_wq_ready) wq_pend <= 1'b0; if (s_bvalid && s_bready) wr_busy <= 1'b0; end",
          "  end",
          "  always_ff @(posedge clk) if (!wr_busy) begin wq_p <= {s_awaddr, s_wstrb, s_wdata}; wq_h <= decode(s_awaddr); end",
          "  assign s_bvalid = wr_busy && !wq_pend && (wr_dec || root_b_valid);",
          "  assign s_bresp = wr_dec ? 2'b11 : root_b_data;",
          "  assign root_b_ready = wr_busy && !wr_dec && s_bready;"]
    # request trees (top-down). Each node registers, next to the payload, one select bit per
    # child (the OR of that child's slice of the one-hot hit vector), computed on the node's
    # input side. The output side then needs only sel_q & valid / sel_q & ready: no
    # hit-range OR sits between a node's flops and its children (found on ASAP7: 115 ps).
    for ch, W, src_v, src_h, src_d, rdy in (("ar", 32, "ar_pend", "ar_h", "ar_a", "root_ar_ready"), ("wq", 68, "wq_pend", "wq_h", "wq_p", "root_wq_ready")):
        O.append(f"  // ---- {ch} request tree ----")
        for li in range(L, 0, -1):
            for ni, (lo, hi, kids) in enumerate(lv[li - 1]):
                n = f"{ch}_{li}_{ni}"
                nk = len(kids)
                PW = nk + G + W
                O.append(f"  logic {n}_iv, {n}_ir, {n}_ov, {n}_or; logic [{G + W - 1}:0] {n}_id; logic [{PW - 1}:0] {n}_od; logic [{nk - 1}:0] {n}_sel;")
                sel_in = ", ".join(f"|{n}_id[{W + chi - 1}:{W + clo}]" for (clo, chi, _) in reversed(kids))
                O.append(f"  fc_skid #(.W({PW})) u_{n} (.clk(clk), .rst_n(rst_n), .in_valid({n}_iv), .in_ready({n}_ir), .in_data({{{sel_in}, {n}_id}}), .out_valid({n}_ov), .out_ready({n}_or), .out_data({n}_od));")
                O.append(f"  assign {n}_sel = {n}_od[{PW - 1}:{G + W}];")
        top = f"{ch}_{L}_0"
        O.append(f"  assign {top}_iv = {src_v}; assign {top}_id = {{{src_h}, {src_d}}}; assign {rdy} = {top}_ir;")
        for li in range(L, 0, -1):
            for ni, (lo, hi, kids) in enumerate(lv[li - 1]):
                n = f"{ch}_{li}_{ni}"
                rd = []
                for ci, (clo, chi, _) in enumerate(kids):
                    sel = f"{n}_sel[{ci}]"
                    if li == 1:
                        O.append(f"  assign g_{ch}_valid[{clo}] = {n}_ov && {sel}; assign g_{ch}_data[{W * clo} +: {W}] = {n}_od[{W - 1}:0];")
                        rd.append(f"g_{ch}_ready[{clo}] && {sel}")
                    else:
                        c = f"{ch}_{li - 1}_{_index(lv[li - 2], clo)}"
                        O.append(f"  assign {c}_iv = {n}_ov && {sel}; assign {c}_id = {n}_od[{G + W - 1}:0];")
                        rd.append(f"{c}_ir && {sel}")
                O.append(f"  assign {n}_or = " + " || ".join(f"({x})" for x in rd) + ";")
    # response trees (bottom-up merge)
    for ch, W, root_v, root_d, root_r in (("r", 34, "root_r_valid", "root_r_data", "root_r_ready"), ("b", 2, "root_b_valid", "root_b_data", "root_b_ready")):
        O.append(f"  // ---- {ch} response tree ({k}:1 registered merges) ----")
        for li in range(1, L + 1):
            for ni, (lo, hi, kids) in enumerate(lv[li - 1]):
                n = f"{ch}_{li}_{ni}"
                O.append(f"  logic {n}_iv, {n}_ir, {n}_ov, {n}_or; logic [{W - 1}:0] {n}_id, {n}_od;")
                O.append(f"  fc_skid #(.W({W})) u_{n} (.clk(clk), .rst_n(rst_n), .in_valid({n}_iv), .in_ready({n}_ir), .in_data({n}_id), .out_valid({n}_ov), .out_ready({n}_or), .out_data({n}_od));")
                vs, ds = [], []
                for (clo, chi, _) in kids:
                    if li == 1:
                        v, d = f"g_{ch}_valid[{clo}]", f"g_{ch}_data[{W * clo} +: {W}]"
                        O.append(f"  assign g_{ch}_ready[{clo}] = {n}_ir;")
                    else:
                        c = f"{ch}_{li - 1}_{_index(lv[li - 2], clo)}"
                        v, d = f"{c}_ov", f"{c}_od"
                        O.append(f"  assign {c}_or = {n}_ir;")
                    vs.append(v)
                    ds.append(f"({{{W}{{{v}}}}} & {d})")
                O.append(f"  assign {n}_iv = " + " | ".join(vs) + ";  // one outstanding: at most one child valid")
                O.append(f"  assign {n}_id = " + " | ".join(ds) + ";")
        top = f"{ch}_{L}_0"
        O.append(f"  assign {root_v} = {top}_ov; assign {root_d} = {top}_od; assign {top}_or = {root_r};")
    O += ["endmodule", ""]
    return f"{m}.sv", "\n".join(O)


def _index(nodes, lo):
    return next(i for i, (a, b, _) in enumerate(nodes) if a <= lo < b)


def emit_asic_fabric(model, p, ver):
    G = len(model.groups)
    m = f"{model.chip}_fabric"
    O = [HDR.format(ver=ver), f"// ASIC register fabric for '{model.chip}' (target period {p.period_ps:.0f} ps), master '{model.master}'.",
         f"module {m} (", "  input  logic clk,", "  input  logic rst_n,", _ports(AXI_S), ");",
         "  // ---- compiler-chosen ASIC pipelining (see explain.json) ----", f"  localparam int FANIN = {p.fanin};", f"  localparam int TREE_LEVELS = {p.levels};"]
    for g in model.groups:
        O.append(f"  localparam int LINK_{g.name.upper()} = {p.hops[g.name]}; // {p.dist_um[g.name]} um from hub")
    O += [f"  logic [{G - 1}:0] ar_v, ar_r, wq_v, wq_r, r_v, r_r, b_v, b_r;", f"  logic [{G * 32 - 1}:0] ar_d;", f"  logic [{G * 68 - 1}:0] wq_d;",
          f"  logic [{G * 34 - 1}:0] r_d;", f"  logic [{G * 2 - 1}:0] b_d;",
          f"  {model.chip}_{model.master}_hub u_hub (.clk(clk), .rst_n(rst_n), {_conn('s_', 's_')},",
          "    .g_ar_valid(ar_v), .g_ar_ready(ar_r), .g_ar_data(ar_d), .g_wq_valid(wq_v), .g_wq_ready(wq_r), .g_wq_data(wq_d),",
          "    .g_r_valid(r_v), .g_r_ready(r_r), .g_r_data(r_d), .g_b_valid(b_v), .g_b_ready(b_r), .g_b_data(b_d));"]
    for i, g in enumerate(model.groups):
        q = f"g{i}_"
        O.append(f"  // group {g.name}: leaves {', '.join(l.name for l in g.leaves)}")
        O.append(f"  logic {q}arv, {q}arr, {q}wqv, {q}wqr, {q}rv, {q}rr, {q}bv, {q}br; logic [31:0] {q}ard; logic [67:0] {q}wqd; logic [33:0] {q}rd; logic [1:0] {q}bd;")
        O.append(f"  fc_link #(.N(LINK_{g.name.upper()})) u_link_{g.name} (.clk(clk), .rst_n(rst_n),")
        O.append(f"    .ar_i_valid(ar_v[{i}]), .ar_i_ready(ar_r[{i}]), .ar_i_data(ar_d[{32 * i} +: 32]), .ar_o_valid({q}arv), .ar_o_ready({q}arr), .ar_o_data({q}ard),")
        O.append(f"    .wq_i_valid(wq_v[{i}]), .wq_i_ready(wq_r[{i}]), .wq_i_data(wq_d[{68 * i} +: 68]), .wq_o_valid({q}wqv), .wq_o_ready({q}wqr), .wq_o_data({q}wqd),")
        O.append(f"    .r_i_valid({q}rv), .r_i_ready({q}rr), .r_i_data({q}rd), .r_o_valid(r_v[{i}]), .r_o_ready(r_r[{i}]), .r_o_data(r_d[{34 * i} +: 34]),")
        O.append(f"    .b_i_valid({q}bv), .b_i_ready({q}br), .b_i_data({q}bd), .b_o_valid(b_v[{i}]), .b_o_ready(b_r[{i}]), .b_o_data(b_d[{2 * i} +: 2]));")
        O.append(f"  logic {q}awready, {q}wready; logic [31:0] {q}rdata; logic [1:0] {q}rresp;")
        # Request-side elastic buffer at the group port: the APB bridge's s_arready/s_awready are
        # combinational from bridge state, and on acc16 (OpenROAD, kept hierarchy) that ready ran
        # u_grp_*/u_bridge -> hub ready OR -> hub node pointer flop (-69 ps). One fc_skid per request
        # channel keeps every ready that reaches the hub flop-driven (+1 cycle).
        O.append(f"  logic {q}parv, {q}parr, {q}pwqv, {q}pwqr; logic [31:0] {q}pard; logic [67:0] {q}pwqd;")
        O.append(f"  fc_skid #(.W(32)) u_port_ar_{g.name} (.clk(clk), .rst_n(rst_n), .in_valid({q}arv), .in_ready({q}arr), .in_data({q}ard), .out_valid({q}parv), .out_ready({q}parr), .out_data({q}pard));")
        O.append(f"  fc_skid #(.W(68)) u_port_wq_{g.name} (.clk(clk), .rst_n(rst_n), .in_valid({q}wqv), .in_ready({q}wqr), .in_data({q}wqd), .out_valid({q}pwqv), .out_ready({q}pwqr), .out_data({q}pwqd));")
        O.append(f"  assign {q}pwqr = {q}awready;")
        O.append(f"  assign {q}rd = {{{q}rresp, {q}rdata}};")
        O.append(f"  {model.chip}_grp_{g.name} #(.RD_REG(1'b1), .WR_REG(1'b1)) u_grp_{g.name} (.clk(clk), .rst_n(rst_n),")
        O.append(f"    .s_awaddr({q}pwqd[67:36]), .s_awvalid({q}pwqv), .s_awready({q}awready), .s_wdata({q}pwqd[31:0]), .s_wstrb({q}pwqd[35:32]), .s_wvalid({q}pwqv), .s_wready({q}wready),")
        O.append(f"    .s_bresp({q}bd), .s_bvalid({q}bv), .s_bready({q}br), .s_araddr({q}pard), .s_arvalid({q}parv), .s_arready({q}parr),")
        O.append(f"    .s_rdata({q}rdata), .s_rresp({q}rresp), .s_rvalid({q}rv), .s_rready({q}rr));")
    O += ["endmodule", ""]
    return f"{m}.sv", "\n".join(O)


def analyze_asic(model, p):
    from .model import expand_target
    f = 1e12 / p.period_ps
    res = {"freq_mhz": round(f / 1e6, 1), "paths": [], "profiles": {}, "budgets": [], "findings": []}
    for g in model.groups:
        lat = read_latency(p, g.name)
        parts = {"boundary_slice": 2, "apb_bridge": 3, "handshake": 1, "hub_decode": 1, "trees": 2 * p.levels, "links": 2 * p.hops[g.name], "group_port": GROUP_PORT_CYCLES}
        res["paths"].append({"path": f"{model.master} -> {g.name}", "leaves": [l.name for l in g.leaves], "read_cycles": lat, "write_cycles": lat,
                             "read_ns": round(lat * p.period_ps / 1e3, 3), "breakdown": parts, "max_outstanding": 1, "throughput_per_cycle": round(1 / lat, 4)})
    for m, profs in model.traffic.items():
        for pn, prof in profs.items():
            cyc, n, share = 0, 0, {}
            for step in prof["sequence"]:
                for leaf, _ in expand_target(model, next(iter(step.values()))):
                    cyc += read_latency(p, leaf.group)
                    n += 1
                    for kk, v in {"apb_bridge": 3, "trees": 2 * p.levels, "links": 2 * p.hops[leaf.group], "fixed": 4 + GROUP_PORT_CYCLES}.items():
                        share[kk] = share.get(kk, 0) + v
            top = max(share, key=share.get)
            res["profiles"][f"{m}.{pn}"] = {"accesses": n, "cycles": cyc, "us": round(cyc * p.period_ps / 1e6, 4), "cycle_share": share, "bottleneck": top,
                                            "suggestion": "single outstanding transaction: pipeline depth is paid per access; the knob is OT depth (open MVP decision)"}
    for j, b in enumerate(model.budgets):
        pr = res["profiles"].get(b["profile"])
        if pr is None:
            continue
        ok = pr["us"] < b["limit_us"]
        res["budgets"].append({"name": b["name"], "profile": b["profile"], "limit_us": b["limit_us"], "predicted_us": pr["us"],
                               "margin_us": round(b["limit_us"] - pr["us"], 4), "pass": ok, "bottleneck": pr["bottleneck"]})
        if not ok:
            res["findings"].append(Finding("FC301", "error", f"/budgets/{j}/limit_us", f"budget {b['name']} violated: predicted {pr['us']} us >= limit {b['limit_us']} us",
                                           pr["suggestion"]))
    return res


def render_asic(model, p, perf, ver):
    files = {"rtl/fc_lib.sv": LIB.read_text(), "rtl/fc_asic_lib.sv": ASIC_LIB.read_text()}
    for bn in sorted(model.blocks):
        n, t = emit_leaf(model, bn, ver)
        files["rtl/" + n] = t
    for g in model.groups:
        n, t = emit_group(model, g, ver, short_decode=True)
        files["rtl/" + n] = t
    for fn in (emit_hub, emit_asic_fabric):
        n, t = fn(model, p, ver)
        files["rtl/" + n] = t
    n, t = emit_synth_top(model, ver)
    files["rtl/" + n] = t
    n, t = emit_tb(model, ver)
    files["tb/" + n] = t
    n, t = emit_c_header(model, ver)
    files["sw/" + n] = t
    ir = {"target": "asic-asap7", "chip": model.chip, "master": model.master, "period_ps": p.period_ps,
          "pipeline": {"group_split": p.parent, "fanin": p.fanin, "tree_levels": p.levels, "links": p.hops, "dist_um": p.dist_um, "reach_um": p.reach_um,
                       "flops_est": p.flops, "area_est_um2": p.area_est_um2, "feasible": p.feasible}, "perf": perf}
    files["ir.json"] = json.dumps(ir, indent=2, sort_keys=True) + "\n"
    files["explain.json"] = json.dumps(p.explain, indent=2, sort_keys=True) + "\n"
    return files


def calibrate_asic(cal, measured):
    """Fold OpenROAD results into the ASIC delay model robustly: keep every sample and
    fit t_gate from the median (not the max) of per-run implied gate delay, so one
    unlucky run cannot make the model refuse targets (SPIKE_RESULTS_v2 seed-5 finding)."""
    cal = dict(ASAP7_DEFAULTS, **(cal or {}))
    s = list(cal.get("samples", [])) + [measured]
    implied = sorted((x["achieved_period_ps"] - cal["t_seq_ps"]) / max(1, x["levels"]) for x in s if x.get("levels"))
    if implied:
        mid = len(implied) // 2
        med = implied[mid] if len(implied) % 2 else (implied[mid - 1] + implied[mid]) / 2
        cal["t_gate_ps"] = round(med, 2)
    cal["samples"] = s
    return cal
