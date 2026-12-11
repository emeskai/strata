"""Semantic diff of two compiled IRs (spike subset of AGT-10): structure, ABI, latency, budgets."""


def semantic_diff(a, b):
    out = {"pipeline": {}, "abi": {"added": [], "removed": [], "moved": []}, "latency": [], "budgets": [], "summary": []}
    ca, cb = a["pipeline"]["cuts"], b["pipeline"]["cuts"]
    for k in sorted(set(ca) | set(cb)):
        if ca.get(k) != cb.get(k):
            out["pipeline"][k] = [ca.get(k), cb.get(k)]
    ma = {x["leaf"]: x for x in a["address_map"]}
    mb = {x["leaf"]: x for x in b["address_map"]}
    out["abi"]["added"] = sorted(set(mb) - set(ma))
    out["abi"]["removed"] = sorted(set(ma) - set(mb))
    out["abi"]["moved"] = sorted(k for k in set(ma) & set(mb) if ma[k]["base"] != mb[k]["base"])
    for bn in sorted(set(a["blocks"]) | set(b["blocks"])):
        if a["blocks"].get(bn) != b["blocks"].get(bn):
            out["abi"].setdefault("blocks_changed", []).append(bn)
    pa = {p["path"]: p for p in a["perf"]["paths"]}
    pb = {p["path"]: p for p in b["perf"]["paths"]}
    for k in sorted(set(pa) | set(pb)):
        x, y = pa.get(k, {}), pb.get(k, {})
        if x.get("read_cycles") != y.get("read_cycles") or x.get("read_ns") != y.get("read_ns"):
            out["latency"].append({"path": k, "read_cycles": [x.get("read_cycles"), y.get("read_cycles")], "read_ns": [x.get("read_ns"), y.get("read_ns")]})
    ba = {x["name"]: x for x in a["perf"]["budgets"]}
    for y in b["perf"]["budgets"]:
        x = ba.get(y["name"], {})
        out["budgets"].append({"name": y["name"], "predicted_us": [x.get("predicted_us"), y["predicted_us"]], "pass": [x.get("pass"), y["pass"]]})
    breaking = bool(out["abi"]["removed"] or out["abi"]["moved"] or out["abi"].get("blocks_changed"))
    out["abi_breaking"] = breaking
    s = out["summary"]
    s.append(f"freq: {a['freq_mhz']} -> {b['freq_mhz']} MHz")
    s.append("pipeline: " + (", ".join(f"{k} {v[0]}->{v[1]}" for k, v in out["pipeline"].items()) or "unchanged"))
    s.append(f"software ABI: {'BREAKING' if breaking else 'compatible'} (added {len(out['abi']['added'])}, removed {len(out['abi']['removed'])}, moved {len(out['abi']['moved'])})")
    for l in out["latency"]:
        s.append(f"latency {l['path']}: {l['read_cycles'][0]} -> {l['read_cycles'][1]} cycles, {l['read_ns'][0]} -> {l['read_ns'][1]} ns")
    for x in out["budgets"]:
        s.append(f"budget {x['name']}: {x['predicted_us'][0]} -> {x['predicted_us'][1]} us, pass {x['pass'][0]} -> {x['pass'][1]}")
    return out
