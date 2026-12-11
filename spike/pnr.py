#!/usr/bin/env python3
"""Outer-loop implementation run for the spike: Yosys synth_ecp5 + nextpnr-ecp5 place-and-route.

Stand-in for Vivado (not installed on this machine). Writes <out>/pnr_result.json with the
achieved fmax, pass/fail at the target, runtime, and the critical path mapped to a fabric
segment and the cut point that would split it (used by the greedy hand-edit baseline).

usage: pnr.py OUTDIR TARGET_MHZ [--seed N]
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

EDA = os.environ.get("FC_EDA_BIN", "/workspace/eda/oss-cad-suite/bin")


def side(c, cuts, groups):
    """Which part of the fabric a flop belongs to. Yosys names flops after the net they drive,
    so a pass-through slice (STAGES=0) lends its port names to the neighbouring flops."""
    if not c.startswith("u_fabric."):
        return "bnd", None
    if c.startswith("u_fabric.u_demux.") or c.startswith("u_fabric.d_"):
        return "demux", None
    m = re.match(r"u_fabric[.]g([0-9]+)_", c)
    if m:
        return "grp", groups[int(m.group(1))]
    m = re.match(r"u_fabric[.]u_slice_([a-z0-9]+)[.](g_reg[.])?(s_|m_|u_)?", c)
    if m:
        g = m.group(1)
        if cuts.get(f"port_slice.{g}"):
            return "slice", g
        return ("demux", None) if m.group(3) == "s_" else ("grp", g)
    m = re.match(r"u_fabric[.]u_grp_([a-z0-9]+)[.](.*)", c)
    if m:
        g, rest = m.group(1), m.group(2)
        if rest.startswith("u_bridge.") or not (re.match(r"u_[a-z0-9_]+[.]", rest) or re.match(r"rd_[0-9]+_", rest)):
            return "grp", g
        return "leaf", g
    return "unknown", None


def classify(src, dst, cuts, groups):
    """Map a critical path to (segment, cut point that would split it or None)."""
    (ss, gs), (sd, gd) = side(src, cuts, groups), side(dst, cuts, groups)
    up = ("bnd", "demux")
    if ss == "leaf" and sd == "grp" and gs == gd:
        return f"apb_mux.{gs}", None
    if ss == "grp" and sd == "leaf" and gs == gd:
        if ".r_" in dst:
            return f"apb_wr.{gs}", None
        return (f"apb_leaf.{gs}", None) if cuts.get(f"leaf_rdreg.{gs}") else (f"apb_wr.{gs}", None)
    if ss == "grp" and sd == "grp" and gs == gd:
        if "paddr" in src and ("rdata" in dst or "err" in dst):
            return (f"apb_mux.{gs}", None) if cuts.get(f"leaf_rdreg.{gs}") else (f"apb.{gs}", f"leaf_rdreg.{gs}")
        return "bridge_fsm_floor", None
    if ss == "slice" and sd == "grp" and gs == gd:
        return f"slice_to_bridge.{gs}", None
    if ss in up and sd in ("grp", "slice"):
        if not cuts.get(f"port_slice.{gd}"):
            return f"req.{gd}", f"port_slice.{gd}"
        return f"req.{gd}", (None if cuts.get("decode_reg") else "decode_reg")
    if ss in ("grp", "slice", "leaf") and sd in up:
        return "demux.resp_mux", None
    if ss in up and sd in up:
        return "demux.ready_loop", (None if cuts.get("decode_reg") else "decode_reg")
    return "unclassified", None


CACHE = Path(__file__).resolve().parent / "cache"


def _rtl_key(out, mhz, seed, impl):
    import hashlib
    h = hashlib.sha256()
    for p in sorted((Path(out) / "rtl").glob("*.sv")):
        h.update(p.name.encode()); h.update(p.read_bytes())
    h.update(json.dumps([mhz, seed, impl], sort_keys=True).encode())
    return h.hexdigest()[:32]


def run(out, mhz, seed=1, impl=None, timeout_s=1800):
    """impl: {"device": "25k"|"45k"|"85k", "package": ..., "floorplan": {...}} (default 25k, no floorplan).
    Results are cached by (RTL bytes, target, seed, impl); a cached result keeps its measured times."""
    impl = impl or {"device": "25k", "package": "CABGA381"}
    out = Path(out)
    key = _rtl_key(out, mhz, seed, impl)
    CACHE.mkdir(exist_ok=True)
    cf = CACHE / f"{key}.json"
    if cf.exists():
        res = json.loads(cf.read_text())
        res["cached"] = True
        (out / "pnr_result.json").write_text(json.dumps(res, indent=2, sort_keys=True))
        return res
    res = _run(out, mhz, seed, impl, timeout_s)
    if "fmax_mhz" in res or res.get("timeout"):
        cf.write_text(json.dumps(res, indent=2, sort_keys=True))
    return res


def _run(out, mhz, seed, impl, timeout_s):
    env = dict(os.environ, PATH=EDA + ":" + os.environ.get("PATH", ""))
    rtl = sorted(str(p) for p in (out / "rtl").glob("*.sv"))
    rtl = [p for p in rtl if p.endswith("fc_lib.sv")] + [p for p in rtl if not p.endswith("fc_lib.sv")]
    top = next(p.stem for p in (out / "rtl").glob("*_synth_top.sv"))
    t0 = time.time()
    y = subprocess.run(["yosys", "-q", "-l", str(out / "yosys.log"), "-p",
                        f"read_verilog -sv {' '.join(rtl)}; synth_ecp5 -top {top} {(impl or {}).get('synth_flags', '')} -json {out / 'synth.json'}"],
                       env=env, capture_output=True, text=True)
    t1 = time.time()
    res = {"target_mhz": mhz, "seed": seed, "synth_s": round(t1 - t0, 1), "synth_exit": y.returncode}
    if y.returncode:
        res["error"] = y.stderr[-2000:]
        (out / "pnr_result.json").write_text(json.dumps(res, indent=2))
        return res
    cmd = ["nextpnr-ecp5", "--" + impl["device"], "--package", impl.get("package", "CABGA381"), "--json", str(out / "synth.json"),
           "--freq", str(mhz), "--seed", str(seed), "--report", str(out / "pnr.json"), "-l", str(out / "pnr.log"), "--quiet"]
    if impl.get("router"):
        cmd += ["--router", impl["router"]]
    if impl.get("floorplan"):
        fpf = out / "floorplan.json"
        fpf.write_text(json.dumps(impl["floorplan"]))
        env["FC_FLOORPLAN"] = str(fpf)
        cmd += ["--pre-place", str(Path(__file__).resolve().parent / "floorplan_preplace.py")]
    res["impl"] = {"device": impl["device"], "floorplan": bool(impl.get("floorplan"))}
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
        rc = p.returncode
        (out / "pnr.stdout").write_text(p.stdout[-20000:] + "\n--- stderr ---\n" + p.stderr[-20000:])
        ap = out / "floorplan.json.applied.json"
        if ap.exists():
            res["floorplan_applied"] = json.loads(ap.read_text())
    except subprocess.TimeoutExpired:
        res.update(pnr_s=float(timeout_s), timeout=True, fmax_mhz=0.0, **{"pass": False},
                   critical={"segment": "timeout", "cut": None, "delay_ns": None, "src": "", "dst": ""})
        (out / "pnr_result.json").write_text(json.dumps(res, indent=2, sort_keys=True))
        return res
    t2 = time.time()
    res.update(pnr_s=round(t2 - t1, 1), pnr_exit=rc)
    try:
        j = json.loads((out / "pnr.json").read_text())
    except Exception as e:  # noqa
        res["error"] = f"no report: {e}"
        (out / "pnr_result.json").write_text(json.dumps(res, indent=2))
        return res
    fm = next(iter(j["fmax"].values()))
    res["fmax_mhz"] = round(fm["achieved"], 2)
    res["pass"] = fm["achieved"] >= mhz
    u = j.get("utilization", {})
    res["util"] = {k: u[k]["used"] for k in ("TRELLIS_COMB", "TRELLIS_FF") if k in u}
    cp = j["critical_paths"][0]["path"]
    src, dst = cp[0]["from"]["cell"], cp[-1]["to"]["cell"]
    ir = json.loads((out / "ir.json").read_text())
    seg, cut = classify(src, dst, ir["pipeline"]["cuts"], [g["name"] for g in ir["groups"]])
    res["critical"] = {"src": src, "dst": dst, "delay_ns": round(sum(s["delay"] for s in cp), 3),
                       "logic_ns": round(sum(s["delay"] for s in cp if s["type"] == "logic"), 3),
                       "routing_ns": round(sum(s["delay"] for s in cp if s["type"] == "routing"), 3),
                       "segment": seg, "cut": cut}
    (out / "pnr_result.json").write_text(json.dumps(res, indent=2, sort_keys=True))
    for f in ("synth.json",):
        try:
            (out / f).unlink()
        except FileNotFoundError:
            pass
    return res


if __name__ == "__main__":
    seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 1
    impl = json.loads(Path(sys.argv[sys.argv.index("--impl") + 1]).read_text()) if "--impl" in sys.argv else None
    print(json.dumps(run(sys.argv[1], float(sys.argv[2]), seed, impl), indent=2, sort_keys=True))
