"""'fabric query' (AGT-4): structured answers about a compiled SoC fabric for agents."""
from .socout import registers, reg_perm


def _m(r, name):
    return next((m for m in r["model"]["masters"] if m["name"] == name), None)


def query(r, what, master=None, block=None, addr=None):
    M, perf = r["model"], r["perf"]
    B = {b["name"]: b for b in M["blocks"]}
    if what == "blocks":
        rows = [{k: b[k] for k in ("name", "family", "base", "span", "regs", "clock", "power_domain", "async", "frozen")} | {"link_stages": b.get("link_stages", 0), "rdl": b.get("rdl")}
                for b in M["blocks"] if not block or b["name"] == block or b["family"] == block]
        return {"ok": True, "what": what, "count": len(rows), "blocks": rows}
    if what == "masters":
        return {"ok": True, "what": what, "masters": [{k: m[k] for k in ("name", "bus", "ot_depth", "priority", "base_offset")} | {"ot_auto": bool(m.get("ot_auto")), "intervals": len(m["map"])} for m in M["masters"]]}
    if what == "registers":
        if not block or block not in B:
            return {"ok": False, "error": "registers needs --block NAME (an instance name)", "known": sorted(B)[:20]}
        b = B[block]
        m = _m(r, master) if master else None
        regs = []
        for x in registers(b):
            row = dict(x, abs=b["base"] + x["offset"])
            if m:
                vb = next((v["view_base"] for v in m["map"] if v["block"] == block), None)
                row["view_addr"] = None if vb is None else vb + x["offset"]
                row["perm"] = reg_perm(m, b, x["offset"]) or "NONE"
            regs.append(row)
        return {"ok": True, "what": what, "block": block, "source": b.get("rdl", "generic"), "registers": regs}
    if what == "reach":
        out = {}
        for m in M["masters"]:
            if master and m["name"] != master:
                continue
            if block:
                ivs = [v for v in m["map"] if v["block"] == block or B[v["block"]]["family"] == block]
                out[m["name"]] = [{"lo": v["lo"], "hi": v["hi"], "perm": v["perm"], "block": v["block"]} for v in ivs]
            else:
                out[m["name"]] = sorted({v["block"] for v in m["map"]}, key=lambda n: B[n]["base"])
        return {"ok": True, "what": what, "reach": out}
    if what == "paths":
        ps = [p for p in perf["paths"] if (not master or p["master"] == master) and (not block or p["block"] == block or B[p["block"]]["family"] == block)]
        return {"ok": True, "what": what, "count": len(ps), "paths": ps}
    if what == "bottleneck":
        return {"ok": True, "what": what, "bottleneck": perf["bottleneck"], "resources": dict(sorted(perf["resources"].items(), key=lambda kv: -kv[1]["utilisation"])[:5])}
    if what == "addr":
        m = _m(r, master)
        if m is None or addr is None:
            return {"ok": False, "error": "addr needs --master and --addr"}
        a = int(addr, 0)
        for v in m["map"]:
            if v["lo"] <= a < v["hi"]:
                b = B[v["block"]]
                off = a - v["view_base"]
                reg = next((x for x in registers(b) if x["offset"] == off), None)
                return {"ok": True, "what": what, "master": master, "addr": a, "block": b["name"], "offset": off, "perm": v["perm"],
                        "register": reg["name"] if reg else None, "response": "OKAY (perm permitting)" if reg else "SLVERR (no register at offset)"}
        return {"ok": True, "what": what, "master": master, "addr": a, "block": None, "response": "DECERR (unmapped in this view)"}
    return {"ok": False, "error": f"unknown query '{what}'"}
