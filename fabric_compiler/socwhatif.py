"""'fabric soc perf --sweep' / 'fabric soc what-if' (VIS-4/AGT-4): sweep spec values, recompile the model
(no RTL emitted) and return structured deltas against the unmodified spec."""


def _metrics(r):
    if "perf" not in r:
        return {"ok": False, "findings": sorted({f.code for f in r["findings"]})}
    p, s = r["perf"], r["sizing"]
    num = lambda x: None if x == "inf" else x
    return {"ok": r["ok"], "findings": sorted({f.code for f in r["findings"]}),
            "bottleneck": p["bottleneck"]["component"], "bottleneck_utilisation": num(p["bottleneck"]["utilisation"]),
            "boot_us": p["boot"]["time_us"], "area_um2": s["area_um2"], "link_stages": sum(s["link_stages"].values()),
            "masters": {n: {"ot_depth": x["ot_depth"], "achieved_mops": num(x["achieved_mops"]), "mean_latency_ps": num(x["mean_latency_ps"]),
                            "p99_worst_ps": num(x["p99_worst_ps"]), "ot_occupancy": num(x["ot_occupancy_mean"]), "ot_bound": x["ot_bound"]}
                        for n, x in p["masters"].items()}}


def _delta(a, b):
    out = {}
    for k in ("boot_us", "area_um2", "link_stages", "bottleneck_utilisation"):
        if isinstance(a.get(k), (int, float)) and isinstance(b.get(k), (int, float)):
            out[k] = round(b[k] - a[k], 4)
    if a.get("bottleneck") != b.get("bottleneck"):
        out["bottleneck"] = {"from": a.get("bottleneck"), "to": b.get("bottleneck")}
    ms = {}
    for n in sorted(set(a.get("masters", {})) & set(b.get("masters", {}))):
        d = {}
        for k in ("achieved_mops", "mean_latency_ps", "p99_worst_ps", "ot_occupancy"):
            x, y = a["masters"][n][k], b["masters"][n][k]
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and round(y - x, 4):
                d[k] = round(y - x, 4)
            elif x != y:
                d[k] = {"from": x, "to": y}
        if d:
            ms[n] = d
    if ms:
        out["masters"] = ms
    return out


def what_if(spec, sweeps, sets=(), variant=None):
    from .soc import build
    base = _metrics(build(spec, sets, variant, emit=False))
    runs, summary = [], []
    for sw in sweeps:
        key, _, vals = sw.partition("=")
        for v in [x for x in vals.split(",") if x != ""]:
            m = _metrics(build(spec, list(sets) + [f"{key}={v}"], variant, emit=False))
            d = _delta(base, m)
            runs.append({"set": f"{key}={v}", "metrics": m, "delta": d})
            summary.append(f"{key}={v}: ok={m['ok']} bottleneck={m.get('bottleneck')} boot={m.get('boot_us')}us area={m.get('area_um2')} delta={d}")
    return {"ok": base["ok"], "baseline": base, "runs": runs, "summary": summary}
