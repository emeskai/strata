"""Pre-RTL analytical performance model (spike subset of PERF-1..8).

Unloaded latency in cycles, measured from the master asserting VALID to the
response handshake at the master, on the generated structure:
  boundary slice (request + response)  2
  APB bridge (setup, access, capture)  3
  response handshake edge              1
  decode_reg                          +1
  port_slice                          +2 (request + response)
The fabric is single-outstanding per direction in the spike, so a dependent
sequence costs the sum of its access latencies.
"""
from .findings import Finding
from .model import expand_target

BASE_CYCLES = 6
SEQ_GAP_CYCLES = 0


def path_latency(cuts, group):
    parts = {"boundary_slice": 2, "apb_bridge": 3, "handshake": 1,
             "decode_reg": cuts["decode_reg"], "port_slice": 2 * cuts[f"port_slice.{group}"]}
    return sum(parts.values()), parts


def analyze(model, sizing):
    cuts = sizing.cuts
    f = model.freq_hz
    res = {"freq_mhz": f / 1e6, "paths": [], "profiles": {}, "budgets": [], "findings": []}
    for g in model.groups:
        lat, parts = path_latency(cuts, g.name)
        res["paths"].append({"path": f"{model.master} -> {g.name}", "leaves": [l.name for l in g.leaves],
                             "read_cycles": lat, "write_cycles": lat, "read_ns": round(lat / f * 1e9, 2),
                             "breakdown": parts, "max_outstanding": 1, "throughput_per_cycle": round(1 / lat, 4)})
    for m, profs in model.traffic.items():
        for pn, prof in profs.items():
            cyc, share, n = 0, {}, 0
            for step in prof["sequence"]:
                for leaf, _reg in expand_target(model, next(iter(step.values()))):
                    lat, parts = path_latency(cuts, leaf.group)
                    cyc += lat + SEQ_GAP_CYCLES
                    n += 1
                    for k, v in parts.items():
                        share[k] = share.get(k, 0) + v
            top = max(share, key=share.get)
            knob = {"apb_bridge": "APB leaf access (setup+access+capture) dominates; the knob is the leaf protocol or allowing >1 outstanding transaction (OT depth), not pipelining. Both are open MVP decisions.",
                    "port_slice": f"port slices dominate; lowering constraints.freq.{model.clock} would remove them.",
                    "boundary_slice": "master-side boundary register dominates; it is outside the fabric.",
                    "decode_reg": "the decode register dominates; lower the frequency target to drop it.",
                    "handshake": "handshake overhead dominates; issue accesses with more outstanding transactions."}[top]
            res["profiles"][f"{m}.{pn}"] = {"accesses": n, "cycles": cyc, "us": round(cyc / f * 1e6, 4),
                                            "cycle_share": share, "bottleneck": top, "suggestion": knob}
    for j, b in enumerate(model.budgets):
        p = res["profiles"].get(b["profile"])
        if p is None:
            continue
        ok = p["us"] < b["limit_us"]
        res["budgets"].append({"name": b["name"], "profile": b["profile"], "limit_us": b["limit_us"], "predicted_us": p["us"],
                               "margin_us": round(b["limit_us"] - p["us"], 4), "pass": ok, "bottleneck": p["bottleneck"]})
        if not ok:
            res["findings"].append(Finding("FC301", "error", f"/budgets/{j}/limit_us",
                                           f"budget {b['name']} violated: predicted {p['us']} us >= limit {b['limit_us']} us (bottleneck: {p['bottleneck']})",
                                           p["suggestion"]))
    return res
