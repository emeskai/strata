"""Pipeline sizing from the frequency constraint (FAB-3), with explain records (AGT-7).

Model: every register-to-register path in the generated fabric is described by a
LUT-level count derived from structure (decode width, mux fan-in, register count).
Estimated delay = scale * (t0_ns + tlvl_ns * levels). The calibration (t0, tlvl,
scale) comes from the outer loop (place-and-route results), per doc section
"Compiler and tuning flow". The compiler picks the cheapest set of cut points,
in objective order (latency, then area), that meets the clock period.

Cut points (spike):
  decode_reg         register the group decode at the demux input  (+1 cycle per request)
  port_slice.<g>     AXI4-Lite register slice between demux and group g bridge (+2 cycles round trip)
  leaf_rdreg.<g>     register leaf read data during the APB setup phase in group g (+0 cycles, area only)
"""
import itertools
from dataclasses import dataclass, field

from .findings import Finding
from .units import log2i, log4ceil

DEFAULT_CAL = {"device": "ecp5 (uncalibrated defaults)", "t0_ns": 1.6, "tlvl_ns": 0.9, "scale": 1.0, "noise_frac": 0.08, "runs": []}
FLOOR_LEVELS = 3


@dataclass
class Path:
    name: str
    levels: int
    desc: str
    cuts: tuple  # cut points that would shorten/split this path


@dataclass
class Sizing:
    period_ns: float
    cuts: dict
    paths: list
    feasible: bool
    worst: dict
    marginal: bool = False
    explain: list = field(default_factory=list)


def _structure(model):
    G = len(model.groups)
    l_dec = 0
    for g in model.groups:
        cmp = max(log4ceil(model.aw - log2i(s)) for _, s in g.ranges)
        l_dec = max(l_dec, cmp + log4ceil(len(g.ranges)))
    per_g = {}
    for g in model.groups:
        l_leaf = max(log4ceil(log2i(model.blocks[l.block].size)) + log4ceil(len(model.blocks[l.block].regs)) for l in g.leaves)
        l_gdec = max(log4ceil(model.aw - log2i(l.size)) for l in g.leaves)
        per_g[g.name] = (l_leaf, l_gdec, len(g.leaves))
    return G, l_dec, per_g


def paths_for(model, cuts):
    G, l_dec, per_g = _structure(model)
    # One-hot AND-OR mux / select-OR over n inputs in LUT4s: each first-level LUT takes two
    # (select, data) pairs, then an OR tree of fan-in 4.
    lor = lambda n: 1 + log4ceil((n + 1) // 2)
    D = cuts["decode_reg"]
    ps = [Path("bridge_fsm_floor", FLOOR_LEVELS, "bridge FSM / pipe-register control (not cuttable)", ())]
    if D:
        ps.append(Path("demux.decode_load", l_dec + 1, "master side -> group decode -> decode register", ()))
    ps.append(Path("demux.ready_loop", (0 if D else l_dec) + lor(G) + 1,
                   "decode + target ready OR-tree -> accept (rd_busy / input register)", ("decode_reg",)))
    ps.append(Path("demux.resp_mux", lor(G) + 1, "target response register -> response mux -> master side register", ()))
    for g in model.groups:
        S, A = cuts[f"port_slice.{g.name}"], cuts[f"leaf_rdreg.{g.name}"]
        l_leaf, l_gdec, nl = per_g[g.name]
        ps.append(Path(f"req.{g.name}", (0 if D else l_dec) + 1 + (1 if S else 2),
                       f"demux request -> {'port slice' if S else 'bridge accept'} ({g.name})", ("decode_reg", f"port_slice.{g.name}")))
        if S:
            ps.append(Path(f"slice_to_bridge.{g.name}", 2, f"port slice -> bridge accept ({g.name})", ()))
        ps.append(Path(f"apb_wr.{g.name}", log4ceil(max(log2i(model.blocks[l.block].size) for l in g.leaves)) + 2,
                       f"paddr/penable -> leaf write decode -> register enable ({g.name})", ()))
        if A:
            ps.append(Path(f"apb_leaf.{g.name}", l_leaf + 1, f"paddr -> leaf read mux -> leaf read register ({g.name})", ()))
            ps.append(Path(f"apb_mux.{g.name}", l_gdec + lor(nl) + 1, f"leaf read register -> group mux -> bridge capture ({g.name})", ()))
        else:
            ps.append(Path(f"apb.{g.name}", max(l_leaf, l_gdec) + lor(nl) + 1,
                           f"paddr -> leaf read mux -> group mux -> bridge capture ({g.name})", (f"leaf_rdreg.{g.name}",)))
    return ps


def path_class(p):
    """Calibration key: path kind without the group name, plus its level count."""
    base = p.name if p.name.startswith(("demux.", "bridge_")) else p.name.split(".")[0]
    return f"{base}@{p.levels}"


def model_ns(cal, levels):
    return cal["scale"] * (cal["t0_ns"] + cal["tlvl_ns"] * levels)


def est_ns(cal, levels, p=None):
    """Delay estimate. Outer-loop calibration per path class wins over the structural model:
    a class seen as the critical path has a measured delay; a class present in a run but not
    critical is bounded above by that run's critical delay."""
    m = model_ns(cal, levels)
    if p is None:
        return m
    c = cal.get("classes", {}).get(path_class(p))
    if not c:
        return m
    if c.get("measured_ns") is not None:
        return c["measured_ns"]
    return min(m, c["upper_ns"])


def area_flops(model, cuts):
    G = len(model.groups)
    a = 0
    if cuts["decode_reg"]:
        a += 2 * (model.aw + G) + model.dw + model.dw // 8 + 2
    for g in model.groups:
        if cuts[f"port_slice.{g.name}"]:
            a += 2 * model.aw + 2 * model.dw + model.dw // 8 + 4 + 5
        if cuts[f"leaf_rdreg.{g.name}"]:
            a += len(g.leaves) * (model.dw + 1)
    return a


def read_latency(cuts, group):
    from .perf import BASE_CYCLES
    return BASE_CYCLES + cuts["decode_reg"] + 2 * cuts[f"port_slice.{group}"]


def cut_names(model):
    return ["decode_reg"] + [f"port_slice.{g.name}" for g in model.groups] + [f"leaf_rdreg.{g.name}" for g in model.groups]


def size(model, cal, period_ns=None):
    period = period_ns if period_ns is not None else 1e9 / model.freq_hz
    pins = model.pins
    fits = lambda p: est_ns(cal, p.levels, p) <= period + 1e-9
    best = None
    for D in (0, 1):
        if "decode_reg" in pins and int(pins["decode_reg"]) != D:
            continue
        cuts = {"decode_reg": D}
        ok = True
        for g in model.groups:
            chosen = None
            opts = sorted(itertools.product((0, 1), (0, 1)), key=lambda sa: (2 * sa[0], sa[1]))
            for S, A in opts:
                ks, ka = f"port_slice.{g.name}", f"leaf_rdreg.{g.name}"
                if ks in pins and int(pins[ks]) != S or ka in pins and int(pins[ka]) != A:
                    continue
                trial = dict(cuts, **{k: 0 for k in cut_names(model) if k not in cuts})
                trial[ks], trial[ka] = S, A
                gp = [p for p in paths_for(model, trial) if p.name.endswith("." + g.name)]
                if all(fits(p) for p in gp):
                    chosen = (S, A)
                    break
            if chosen is None:
                ok = False
                chosen = (int(pins.get(f"port_slice.{g.name}", 1)), int(pins.get(f"leaf_rdreg.{g.name}", 1)))
            cuts[f"port_slice.{g.name}"], cuts[f"leaf_rdreg.{g.name}"] = chosen
        ps = paths_for(model, cuts)
        ok = ok and all(fits(p) for p in ps)
        lats = [read_latency(cuts, g.name) for g in model.groups]
        key = (0 if ok else 1, max(lats), sum(lats), area_flops(model, cuts)) if model.objective[:1] != ["area"] else \
              (0 if ok else 1, area_flops(model, cuts), max(lats), sum(lats))
        if not ok:
            key = (1, max(est_ns(cal, p.levels, p) for p in ps), 0, 0)
        if best is None or key < best[0]:
            best = (key, cuts, ps, ok)
    _, cuts, ps, ok = best
    w = max(ps, key=lambda p: est_ns(cal, p.levels, p))
    wd = est_ns(cal, w.levels, w)
    s = Sizing(period, cuts, ps, ok, {"path": w.name, "levels": w.levels, "est_ns": round(wd, 3)})
    # Within place-and-route noise of the period: not provably infeasible, so take the
    # configuration with the shortest worst path and let the outer loop decide.
    s.marginal = (not ok) and wd <= period * (1 + cal.get("noise_frac", 0.08))
    s.explain = _explain(model, cal, s)
    return s


def _explain(model, cal, s):
    out = []
    period = s.period_ns
    for k in cut_names(model):
        v = s.cuts[k]
        if k in model.pins:
            out.append({"cut": k, "value": v, "binding": f"constraints.pins.{k}", "reason": "pinned by hand (FAB-8); compiler did not choose it"})
            continue
        alt = dict(s.cuts)
        alt[k] = 1 - v
        mine = [p for p in s.paths if k in p.cuts or p.name.endswith(k.split(".", 1)[-1])]
        if v:
            without = [p for p in paths_for(model, alt) if k in p.cuts]
            bad = max(without, key=lambda p: est_ns(cal, p.levels, p)) if without else None
            reason = (f"without it, path {bad.name} ({bad.desc}) is {bad.levels} levels ~ {est_ns(cal, bad.levels, bad):.2f} ns > period {period:.2f} ns"
                      if bad else "needed to meet the period")
            out.append({"cut": k, "value": 1, "binding": f"constraints.freq.{model.clock}", "reason": reason})
        else:
            through = [p for p in s.paths if k in p.cuts]
            worst = max(through, key=lambda p: est_ns(cal, p.levels, p)) if through else None
            reason = (f"not needed: worst path it would cut, {worst.name}, is {worst.levels} levels ~ {est_ns(cal, worst.levels, worst):.2f} ns <= period {period:.2f} ns; adding it would cost "
                      + ("2 cycles of latency" if k.startswith("port_slice") else "1 cycle of latency" if k == "decode_reg" else "area only"))
            if worst is None:
                reason = "not needed: no path through this point"
            out.append({"cut": k, "value": 0, "binding": "constraints.objective: " + ",".join(model.objective), "reason": reason})
    return out


def marginal_finding(model, cal, s):
    return Finding("FC202", "warning", f"/constraints/freq/{model.clock}",
                   f"marginal at {1e3 / s.period_ns:.1f} MHz: worst path {s.worst['path']} estimated {s.worst['est_ns']} ns vs period {s.period_ns:.2f} ns, "
                   f"inside the {cal.get('noise_frac', 0.08):.0%} place-and-route noise band; every useful cut is enabled",
                   "Run implementation (outer loop) to confirm, or lower the target.")


def infeasible_finding(model, cal, s):
    w = max(s.paths, key=lambda p: est_ns(cal, p.levels, p))
    d = est_ns(cal, w.levels, w)
    return Finding("FC201", "error", f"/constraints/freq/{model.clock}",
                   f"cannot meet {1e3 / s.period_ns:.1f} MHz: path {w.name} ({w.desc}) is ~{d:.2f} ns even with every cut point enabled (period {s.period_ns:.2f} ns)",
                   f"Lower constraints.freq.{model.clock} to <= {int(1e3 / d)}MHz, or change the structure on this path (fewer registers per block, smaller groups).")


def calibrate(cal, model, cuts, pnr):
    """Fold one place-and-route result into the calibration (outer loop -> inner loop)."""
    cal = dict(cal)
    classes = {k: dict(v) for k, v in cal.get("classes", {}).items()}
    crit = pnr["critical"]["delay_ns"]
    seg = pnr["critical"]["segment"]
    ps = paths_for(model, cuts)
    # an unclassified critical path only gives upper bounds
    hit = next((p for p in ps if p.name == seg), None)
    for p in ps:
        k = path_class(p)
        c = classes.setdefault(k, {"measured_ns": None, "upper_ns": None})
        if p is hit:
            # Robust calibration (SPIKE_RESULTS_v2, seed 5): keep every sample and use the
            # median, so one unlucky placement seed cannot make the model refuse targets.
            c["samples"] = sorted(c.get("samples", ([c["measured_ns"]] if c["measured_ns"] else [])) + [crit])
            sm = c["samples"]
            mid = len(sm) // 2
            c["measured_ns"] = round(sm[mid] if len(sm) % 2 else (sm[mid - 1] + sm[mid]) / 2, 3)
        else:
            c["upper_ns"] = round(crit if c["upper_ns"] is None else min(c["upper_ns"], crit), 3) if c["upper_ns"] is None or crit < c["upper_ns"] else c["upper_ns"]
    cal["classes"] = dict(sorted(classes.items()))
    pts = [(int(k.split("@")[1]), v["measured_ns"]) for k, v in classes.items() if v["measured_ns"]]
    if len({l for l, _ in pts}) >= 2:
        n = len(pts)
        mx = sum(l for l, _ in pts) / n
        my = sum(d for _, d in pts) / n
        sxx = sum((l - mx) ** 2 for l, _ in pts)
        slope = max(0.2, sum((l - mx) * (d - my) for l, d in pts) / sxx)
        cal.update(t0_ns=round(my - slope * mx, 3), tlvl_ns=round(slope, 3), scale=1.0)
    elif pts:
        l, d = pts[0]
        cal["scale"] = round(d / (cal["t0_ns"] + cal["tlvl_ns"] * l), 3)
    cal.setdefault("runs", [])
    cal["runs"] = cal["runs"] + [{"target_mhz": pnr["target_mhz"], "fmax_mhz": pnr["fmax_mhz"], "segment": seg, "delay_ns": crit,
                                 "cuts_on": sorted(k for k, v in cuts.items() if v)}]
    cal["device"] = "ecp5-25k (calibrated from nextpnr runs)"
    return cal
