"""Phase 3: the Phase 1 calibrated ASIC sizing model applied to the Phase 2 SoC fabric.

Uses the same ASAP7 calibration as asic.py (t_seq/t_gate/t_fo/wire_ps_per_um/margin/ff_area),
so a multi-master SoC spec gets:
  * logic-depth checks per fabric segment (per-master view decode, shared arbiter, response mux),
  * distance-driven link register slices per block (physical.distance_um), inserted into the RTL,
  * a flop-count area estimate checked against physical.area_budget_um2 (FC402),
and an explain entry for every decision that names the binding constraint.
Model numbers are inputs to sizing, never reported as measurements.
"""
import math

from .asic import ASAP7_DEFAULTS
from .findings import Finding


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def calibration(M):
    cal = dict(ASAP7_DEFAULTS)
    cal.update((M.get("physical") or {}).get("calibration", {}))
    return cal


def _lg(n, base=2):
    return 0 if n <= 1 else math.ceil(math.log(n, base) - 1e-9)


def seg_delay(kind, n, cal):
    """Structural delay (ps) of one flop-to-flop fabric segment of size n."""
    g, fo, seq = cal["t_gate_ps"], cal["t_fo_ps"], cal["t_seq_ps"]
    if kind == "decode":        # 32-bit range compare (~5 levels) + priority over n intervals + target encode
        return seq + g * (5 + _lg(max(2, n)) + 1)
    if kind == "decode_l1":     # Phase 6 grouped L1: parallel 32-bit range compares (~5 levels) + none detect;
        k, npen = n             # non-power-of-2 array stride: +1 level when the base is 2^tz-aligned (narrow subtract + tiny
        return seq + g * (5 + _lg(max(2, k), 4) + 1 + int(npen))   # constant-multiply ROM in parallel with the compare), else +3
    if kind == "decode_l2":     # Phase 6 grouped L2: leaf offset (mask when aligned, else subtract; <= ~5 levels) in parallel with the one-hot AND-OR select
        niv, cnt = n             # intervals: subtract || 2 gates per 4:1 select level; array: narrow sub compare (3) + index ROM
        arr = 3 + _lg(cnt, 4) + 1 if cnt else 0
        return seq + g * (max(5, 2 * _lg(max(2, niv), 4), arr) + 2)   # + final OR merge / skid input mux
    if kind == "arbiter":       # n-way grant (2 levels per doubling) + broadcast of the grant/target select
        return seq + g * 2 * _lg(max(2, n[0])) + fo * _lg(n[1])
    if kind == "resp_mux":      # (T+1):1 AND-OR mux tree (2 gates per 4:1 level) + select fan-out
        return seq + g * 2 * _lg(n, 4) + fo * _lg(n)
    raise ValueError(kind)


def max_fit(kind, usable, cal, lo=2, hi=4096):
    best = None
    for n in range(lo, hi):
        if seg_delay(kind, n, cal) <= usable:
            best = n
        else:
            break
    return best


def size(M):
    cal = calibration(M)
    fc = M["fabric_clock"]
    per = M["clocks"][fc]["period_ps"]
    usable = per * cal["margin"]
    fs, ex = [], []
    N, T = len(M["masters"]), len(M["blocks"]) + 1
    segs = {}
    grouped = (M.get("hierarchy") or {}).get("mode") == "grouped"
    if grouped:   # Phase 6: 2-level registered decode, N-way arbiter into a flop, <=4-ary tree nodes
        from . import hier
        segs = hier.segments(M, cal)
    else:
        for m in M["masters"]:
            segs[f"decode.{m['name']}"] = ("decode", len(m["map"]), seg_delay("decode", len(m["map"]), cal))
        segs["arbiter"] = ("arbiter", (N, T), seg_delay("arbiter", (N, T), cal))
        segs["resp_mux"] = ("resp_mux", T, seg_delay("resp_mux", T, cal))
    seg_out = {}
    for name, (kind, n, d) in sorted(segs.items()):
        slack = round(usable - d, 1)
        seg_out[name] = {"delay_ps": round(d, 1), "usable_ps": round(usable, 1), "slack_ps": slack}
        if d <= usable:
            ex.append({"item": f"pipeline.{name}", "kind": "pipeline", "value": 0, "binding": f"period {per} ps x margin {cal['margin']}",
                       "reason": f"{kind} of size {n} is {d:.0f} ps model delay <= {usable:.0f} ps usable: no extra stage needed"})
            continue
        need = math.ceil((d - cal["t_seq_ps"]) / (usable - cal["t_seq_ps"])) - 1
        fit = max_fit(kind if kind != "arbiter" else "resp_mux", usable, cal) if not kind.startswith("decode") else None
        fix = (f"Split the fabric into groups of <= {fit} targets per level (Phase 1 grouped hierarchy) or lower the fabric clock."
               if fit else "Split the view into fewer intervals (coarser regions) or lower the fabric clock.")
        seg_out[name]["stages_needed"] = need
        if grouped:
            fix = "Lower the fabric clock or coarsen the view (fewer regions per bucket)."
        fs.append(_f("FC403", f"/fabric/{name}", f"{name}: {kind} of size {n} needs ~{d:.0f} ps > {usable:.0f} ps usable at {1e6 / per:.0f} MHz "
                     f"({need} extra stage(s)); the {'grouped' if grouped else 'flat'} SoC core does not pipeline this segment", fix, "warning"))
        ex.append({"item": f"pipeline.{name}", "kind": "pipeline", "value": need, "binding": f"period {per} ps x margin {cal['margin']} (t_gate {cal['t_gate_ps']} ps)",
                   "reason": f"{kind} of size {n}: {d:.0f} ps model delay > {usable:.0f} ps usable; FC403 raised. {fix}"})
    # distance-driven link slices (inserted into the RTL)
    dist = (M.get("physical") or {}).get("distance_um", {})
    hop_budget = usable - cal["t_seq_ps"]
    links, seen = {}, set()
    for b in M["blocks"]:
        d_um = dist.get(b["name"], dist.get(b["family"], 0))
        if not d_um:
            continue
        hops = max(1, math.ceil(d_um * cal["wire_ps_per_um"] / hop_budget))
        k = hops - 1
        if k:
            b["link_stages"] = k
            links[b["name"]] = k
        key = (b["family"], d_um)
        if key not in seen:
            seen.add(key)
            ex.append({"item": f"link.{b['family']}", "kind": "pipeline", "value": k, "binding": f"wire {cal['wire_ps_per_um']} ps/um x {d_um} um vs {hop_budget:.0f} ps per hop",
                       "reason": f"{d_um} um of wire is {d_um * cal['wire_ps_per_um']:.0f} ps; {hops} hop(s) of <= {hop_budget / cal['wire_ps_per_um']:.0f} um "
                                 f"-> {k} register slice(s) each way on {b['family']} ({'all instances' if b['family'] != b['name'] else 'one block'})"})
    # area (flop count x calibrated footprint)
    D = M["order_depth"]
    flops = 0
    for b in M["blocks"]:
        Db = 1 << b.get("queue_aw", (D - 1).bit_length())   # Phase 5B: per-block queue depth (block_ot), not the global order depth
        f = (69 + 35) * Db + 32 * b["regs"] + 2 * (69 + 35) * b.get("link_stages", 0)
        if b["async"]:
            f += 4 * 2 * (max(2, b.get("queue_aw", M["aw"])) + 1)   # gray pointers + 2-flop synchronizers, both FIFOs
        flops += f
    for m in M["masters"]:
        flops += 69 + 35 + 8 * m["ot_depth"]
    tw = max(1, len(M["blocks"]).bit_length())
    flops += (8 + tw) * D + 69 * D
    if grouped:   # 2 decode skids per master + per node: request skid, response skid, order FIFO
        H = M["hierarchy"]
        flops += sum(2 * (2 * (69 + 32 + tw + 2 + H["path_bits"])) for _ in M["masters"])
        flops += sum(2 * (69 + H["path_bits"]) + 2 * 35 + D * 2 for _ in H["nodes"])
    area = flops * cal["ff_area_um2"] * (1 + cal["comb_area_per_ff"])
    budget = (M.get("physical") or {}).get("area_budget_um2")
    ex.append({"item": "area", "kind": "area", "value": round(area, 1), "binding": "physical.area_budget_um2" if budget else "none (no budget given)",
               "reason": f"{flops} flops x {cal['ff_area_um2']} um2 x (1 + {cal['comb_area_per_ff']} comb/ff) = {area:.0f} um2"
                         + (f" vs budget {budget} um2" if budget else "")})
    if budget and area > budget:
        fs.append(_f("FC402", "/physical/area_budget_um2", f"estimated fabric area {area:.0f} um2 exceeds budget {budget} um2",
                     "Lower OT depths (FIFO depth = sum of OT), shorten links, or raise the budget."))
    return {"period_ps": per, "usable_ps": round(usable, 1), "segments": seg_out, "link_stages": links, "flops": flops,
            "area_um2": round(area, 1), "area_budget_um2": budget, "explain": ex, "findings": fs,
            "calibration": {k: cal[k] for k in ("pdk", "t_seq_ps", "t_gate_ps", "t_fo_ps", "wire_ps_per_um", "margin", "ff_area_um2", "comb_area_per_ff")}}
