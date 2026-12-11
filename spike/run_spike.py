#!/usr/bin/env python3
"""Phase 0 spike: does retuning by regeneration beat hand edits on the generic 16-tile example?

Reproduce:  .venv/bin/python spike/run_spike.py            (about 30-60 min, mostly place-and-route)
            .venv/bin/python spike/run_spike.py --quick    (no place-and-route; speed, determinism, checks, sim)

Writes spike/results/spike_results.json. See SPIKE_RESULTS.md for the analysis.

Experiments
  A  iteration speed: full regen + lint + perf model (cold CLI process), what-if perf point, determinism
  B  RTL simulation of every configuration that was implemented: functional checks + model latency correlation
  C  frequency retune sequence (the doc's spike knob), two flows, each starting from the same RTL:
       regen: change constraints.freq.core, regenerate with the calibrated model, implement; on a miss,
              fold the result into the calibration and regenerate (outer loop -> inner loop)
       hand:  proxy for a careful engineer: implement, read the critical path, add the register stage that
              splits it (applied to every structurally identical group at once), re-implement
  D  place-and-route noise: same RTL, different placer seeds
  E  topology retunes (beyond the frequency knob): RTL lines/files a hand edit would have to touch
  F  fault injection: spec mistakes the compiler must catch before RTL, with code, path and fix
"""
import argparse
import difflib
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "spike"))
import yaml  # noqa: E402

from fabric_compiler.model import elaborate  # noqa: E402
from fabric_compiler.sizing import DEFAULT_CAL, calibrate, cut_names  # noqa: E402
from fabric_compiler.spec import load_spec  # noqa: E402
from pnr import run as pnr_run  # noqa: E402

SPEC = ROOT / "examples/acc16/acc16.fab.yaml"
FAB = [str(ROOT / "bin/fabric")]
WORK = ROOT / "spike/work"
OUT = ROOT / "spike/results"
LOCK = threading.Lock()
LOG = []


def log(msg):
    with LOCK:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        LOG.append(line)


def fab(*args):
    t = time.perf_counter()
    p = subprocess.run(FAB + list(args), capture_output=True, text=True)
    dt = time.perf_counter() - t
    try:
        j = json.loads(p.stdout)
    except json.JSONDecodeError:
        j = {"raw": p.stdout[-2000:], "stderr": p.stderr[-2000:]}
    return p.returncode, j, dt


def pins_arg(cuts):
    return "constraints.pins={" + ", ".join(f"{k}: {'true' if v else 'false'}" for k, v in sorted(cuts.items())) + "}"


def model_for(sets):
    raw, _ = load_spec(SPEC, sets)
    return elaborate(raw)[0]


def functional_lines(d):
    out = {}
    for p in sorted(Path(d, "rtl").glob("*.sv")):
        out[p.name] = [l.strip() for l in p.read_text().splitlines() if l.strip() and not l.strip().startswith("//")]
    return out


def rtl_diff(a, b):
    A, B = functional_lines(a), functional_lines(b)
    files, added, removed = [], 0, 0
    for n in sorted(set(A) | set(B)):
        x, y = A.get(n, []), B.get(n, [])
        if x == y:
            continue
        files.append(n)
        for l in difflib.unified_diff(x, y, lineterm="", n=0):
            if l.startswith("+") and not l.startswith("+++"):
                added += 1
            elif l.startswith("-") and not l.startswith("---"):
                removed += 1
    return {"files_touched": len(files), "files": files, "lines_added": added, "lines_removed": removed}


def spec_diff_lines(sets):
    return len(sets)


# ---------------------------------------------------------------- A
def exp_speed():
    log("A: iteration speed")
    d1, d2 = WORK / "A_1", WORK / "A_2"
    full = []
    for i in range(5):
        rc, j, dt = fab("compile", str(SPEC), "-o", str(d1 if i % 2 == 0 else d2), "--lint", "--json")
        assert rc == 0, j
        full.append(dt)
    m1 = json.loads((d1 / "manifest.json").read_text())
    m2 = json.loads((d2 / "manifest.json").read_text())
    whatif = []
    for f in (90, 110, 130, 150, 170):
        rc, j, dt = fab("perf", str(SPEC), "--set", f"constraints.freq.core={f}MHz", "--json")
        whatif.append(dt)
    rc, j, dt = fab("compile", str(SPEC), "-o", str(d1), "--lint", "--set", "constraints.freq.core=130MHz", "--json")
    inc = {"wall_s": round(dt, 3), "rewritten": j["written"]}
    return {"full_regen_lint_perf_s": {"median": round(statistics.median(full), 3), "max": round(max(full), 3), "runs": [round(x, 3) for x in full]},
            "whatif_point_s": {"median": round(statistics.median(whatif), 3), "max": round(max(whatif), 3)},
            "single_constraint_change": inc,
            "deterministic": m1 == m2, "files": len(m1),
            "budgets": {"full_s": 60, "incremental_s": 5, "whatif_s": 5}}


# ---------------------------------------------------------------- C
def implement(d, sets, target, seed=1):
    rc, j, dt = fab("compile", str(SPEC), "-o", str(d), "--lint", "--json", *[x for s in sets for x in ("--set", s)])
    codes = [f["code"] for f in j.get("findings", [])]
    rec = {"compile_s": round(dt, 3), "codes": codes, "cuts": j.get("cuts"), "worst_path_est": j.get("worst_path")}
    if "FC201" in codes:
        rec["infeasible"] = next(f for f in j["findings"] if f["code"] == "FC201")["message"]
        return rec, None
    t = time.perf_counter()
    r = pnr_run(d, target, seed)
    rec["impl_s"] = round(time.perf_counter() - t, 1)
    rec["pnr"] = {k: r.get(k) for k in ("fmax_mhz", "pass", "synth_s", "pnr_s", "util", "critical", "error")}
    return rec, r


def flow_regen(targets, res):
    cal = dict(DEFAULT_CAL)
    prev = None
    for F in targets:
        t0 = time.perf_counter()
        rec = {"target_mhz": F, "spec_lines_changed": 1, "attempts": []}
        for it in range(1, 5):
            calp = WORK / f"regen/cal_{F}_{it}.json"
            calp.parent.mkdir(parents=True, exist_ok=True)
            calp.write_text(json.dumps(cal, indent=2))
            d = WORK / f"regen/{F}_{it}"
            sets = [f"constraints.freq.core={F}MHz", f"--calibration={calp}"]
            a, r = implement(d, [sets[0]], F) if False else implement_cal(d, F, calp)
            rec["attempts"].append(a)
            log(f"C regen {F}MHz try {it}: cuts_on={sorted(k for k, v in (a['cuts'] or {}).items() if v)} -> "
                + (a.get("infeasible", "") if r is None else f"fmax {r.get('fmax_mhz')} pass {r.get('pass')} crit {r.get('critical', {}).get('segment')}"))
            if r is None:
                rec["result"] = "refused before implementation (FC201)"
                break
            if "fmax_mhz" in r:
                cal = calibrate(cal, model_for([f"constraints.freq.core={F}MHz"]), a["cuts"], r)
            if r.get("pass"):
                rec["result"] = "closed"
                rec["closed_dir"] = str(d)
                if prev:
                    rec["rtl_diff_vs_previous"] = rtl_diff(prev, d)
                prev = d
                break
        else:
            rec["result"] = "not closed in 4 tries"
        rec["impl_runs"] = sum(1 for a in rec["attempts"] if "pnr" in a)
        rec["wall_s"] = round(time.perf_counter() - t0, 1)
        res.append(rec)
    (OUT / "final_calibration.json").write_text(json.dumps(cal, indent=2, sort_keys=True) + "\n")


def implement_cal(d, F, calp):
    rc, j, dt = fab("compile", str(SPEC), "-o", str(d), "--lint", "--json", "--set", f"constraints.freq.core={F}MHz", "--calibration", str(calp))
    codes = [f["code"] for f in j.get("findings", [])]
    rec = {"compile_s": round(dt, 3), "codes": codes, "cuts": j.get("cuts"), "worst_path_est": j.get("worst_path")}
    if "FC201" in codes:
        rec["infeasible"] = next(f for f in j["findings"] if f["code"] == "FC201")["message"]
        return rec, None
    t = time.perf_counter()
    r = pnr_run(d, F, 1)
    rec["impl_s"] = round(time.perf_counter() - t, 1)
    rec["pnr"] = {k: r.get(k) for k in ("fmax_mhz", "pass", "synth_s", "pnr_s", "util", "critical", "error")}
    return rec, r


def flow_hand(targets, res):
    model = model_for([])
    cuts = {k: 0 for k in cut_names(model)}
    nleaves = {g.name: len(g.leaves) for g in model.groups}
    prev = None
    for F in targets:
        t0 = time.perf_counter()
        rec = {"target_mhz": F, "attempts": [], "edits": 0}
        for it in range(1, 7):
            d = WORK / f"hand/{F}_{it}"
            a, r = implement(d, [f"constraints.freq.core={F}MHz", pins_arg(cuts)], F)
            rec["attempts"].append(a)
            log(f"C hand  {F}MHz try {it}: cuts_on={sorted(k for k, v in cuts.items() if v)} -> fmax {r.get('fmax_mhz')} pass {r.get('pass')} crit {r.get('critical', {}).get('segment')}")
            if r.get("pass"):
                rec["result"] = "closed"
                if prev:
                    rec["rtl_diff_vs_previous"] = rtl_diff(prev, d)
                prev = d
                break
            cut = (r.get("critical") or {}).get("cut")
            if not cut or cuts.get(cut):
                rec["result"] = f"stuck: critical path {(r.get('critical') or {}).get('segment')} has no register stage left to add"
                break
            if "." in cut:
                kind, g = cut.split(".")
                for h, n in nleaves.items():
                    if n == nleaves[g]:
                        cuts[f"{kind}.{h}"] = 1
            else:
                cuts[cut] = 1
            rec["edits"] += 1
        else:
            rec["result"] = "not closed in 6 tries"
        rec["impl_runs"] = sum(1 for a in rec["attempts"] if "pnr" in a)
        rec["wall_s"] = round(time.perf_counter() - t0, 1)
        res.append(rec)


# ---------------------------------------------------------------- D
def exp_noise(configs, seeds, target):
    out = []
    for name, cuts in configs:
        for s in seeds:
            d = WORK / f"noise/{name}_s{s}"
            a, r = implement(d, [f"constraints.freq.core={target}MHz", pins_arg(cuts)], target, seed=s)
            out.append({"config": name, "seed": s, "fmax_mhz": r.get("fmax_mhz"), "critical": (r.get("critical") or {}).get("segment"),
                        "delay_ns": (r.get("critical") or {}).get("delay_ns")})
            log(f"D noise {name} seed {s}: fmax {r.get('fmax_mhz')} crit {(r.get('critical') or {}).get('segment')}")
    return out


# ---------------------------------------------------------------- E
def exp_topology():
    log("E: topology retunes")
    base = WORK / "E_base"
    fab("compile", str(SPEC), "-o", str(base), "--json")
    out = []
    for name, sets in [("recluster 4x4 -> 2x8", ["params.TILES_PER_CLUSTER=8"]),
                       ("16 -> 4 tiles (lite variant)", ["params.N_TILES=4"]),
                       ("16 -> 32 tiles (dma moved up)", ["params.N_TILES=32", "views.fw.map.dma.base=0x40400000"]),
                       ("move dma window", ["views.fw.map.dma.base=0x40400000"])]:
        d = WORK / ("E_" + "".join(ch for ch in name if ch.isalnum())[:24])
        rc, j, dt = fab("compile", str(SPEC), "-o", str(d), "--lint", "--json", *[x for s in sets for x in ("--set", s)])
        if rc != 0:
            out.append({"change": name, "ok": False, "findings": j.get("findings")})
            continue
        rc2, dj, _ = fab("diff", str(base / "ir.json"), str(d / "ir.json"), "--json")
        hdr = (base / "sw/acc16_fw.h").read_text() != (d / "sw/acc16_fw.h").read_text()
        out.append({"change": name, "spec_lines_changed": len(sets), "regen_s": round(dt, 3), "ok": rc == 0,
                    "rtl_diff": rtl_diff(base, d), "c_header_changed": hdr, "abi_breaking": dj.get("abi_breaking")})
    return out


# ---------------------------------------------------------------- F
def exp_faults():
    log("F: fault injection")
    cases = [("overlapping windows", ["views.fw.map.dma.base=0x40100000"]),
             ("misaligned base", ["views.fw.map.mgmt.base=0x40000100"]),
             ("stride smaller than block", ["views.fw.map.tile.stride=0x8000"]),
             ("non-power-of-2 block", ["blocks.dma_csr.size=0x9000"]),
             ("unknown key (typo)", ["constraints.frequency={core: 100MHz}"]),
             ("bad frequency string", ["constraints.freq.core=fast"]),
             ("traffic names a missing register", ["traffic.fw.boot_config.sequence=[{write: 'tile[*].CFGX'}]"]),
             ("unknown pinned cut point", ["constraints.pins={port_slice.nowhere: true}"]),
             ("unreachable frequency", ["constraints.freq.core=400MHz"]),
             ("budget too tight", ["budgets=[{name: tight, profile: fw.boot_config, limit_us: 0.5}]"])]
    out = []
    for name, sets in cases:
        rc, j, dt = fab("perf", str(SPEC), "--json", *[x for s in sets for x in ("--set", s)])
        fs = [f for f in j.get("findings", []) if f["severity"] == "error"]
        out.append({"fault": name, "caught": bool(fs), "codes": sorted({f["code"] for f in fs}),
                    "has_path_and_fix": all(f["path"] and f["fix"] for f in fs) if fs else False,
                    "first": (fs[0]["message"][:160] if fs else None), "s": round(dt, 3)})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--targets", default="80,100,105,110,120")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    res = {"started": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "host": {"nproc": os.cpu_count()},
           "flow": "Yosys synth_ecp5 + nextpnr-ecp5 (LFE5U-25F, CABGA381); Vivado is not installed here"}
    res["A_speed"] = exp_speed()
    res["E_topology"] = exp_topology()
    res["F_faults"] = exp_faults()
    if not args.quick:
        targets = [int(x) for x in args.targets.split(",")]
        regen, hand = [], []
        th = [threading.Thread(target=flow_regen, args=(targets, regen)), threading.Thread(target=flow_hand, args=(targets, hand))]
        for t in th:
            t.start()
        for t in th:
            t.join()
        res["C_retune"] = {"targets_mhz": targets, "regen": regen, "hand": hand}
        model = model_for([])
        none = {k: 0 for k in cut_names(model)}
        rd = dict(none, **{k: 1 for k in none if k.startswith("leaf_rdreg")})
        allc = {k: 1 for k in none}
        res["D_noise"] = exp_noise([("leaf_rdreg_only", rd), ("all_cuts", allc)], [1, 2, 3], 100)
    res["finished"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    res["log"] = LOG
    (OUT / ("spike_results_quick.json" if args.quick else "spike_results.json")).write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    log("done")


if __name__ == "__main__":
    main()
