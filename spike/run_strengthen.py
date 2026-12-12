#!/usr/bin/env python3
"""Strengthened Phase 0 spike, per spike/PREREGISTERED_CRITERIA.md. The compiler is frozen; this is tooling.

  run_strengthen.py characterize --example B            # no-cuts at 50 MHz, seeds 1-5 -> targets
  run_strengthen.py retune --example A --seeds 1-5      # regen vs hand, per seed
  run_strengthen.py evaluate --example A                # criteria C1-C5
  run_strengthen.py hier                                # hierarchy-change leg (no implementation)
"""
import argparse
import difflib
import json
import re
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "spike"))
from fabric_compiler.model import elaborate  # noqa: E402
from fabric_compiler.sizing import DEFAULT_CAL, calibrate, cut_names  # noqa: E402
from fabric_compiler.spec import load_spec  # noqa: E402
from pnr import run as pnr_run  # noqa: E402

EX = {"A": ROOT / "examples/acc16/acc16.fab.yaml", "B": ROOT / "examples/acc64h/acc64h.fab.yaml"}
WORK = ROOT / "spike/work2"
OUT = ROOT / "spike/results"
FAB = [str(ROOT / "bin/fabric")]
SEM = threading.Semaphore(4)
LOCK = threading.Lock()


def log(m):
    with LOCK:
        print(time.strftime("%H:%M:%S"), m, flush=True)


def impl_cfg(ex):
    return json.loads((EX[ex].parent / "impl.json").read_text())


def fab(*a):
    t = time.perf_counter()
    p = subprocess.run(FAB + list(a), capture_output=True, text=True)
    try:
        j = json.loads(p.stdout)
    except json.JSONDecodeError:
        j = {"raw": p.stdout[-1500:], "stderr": p.stderr[-1500:]}
    return p.returncode, j, time.perf_counter() - t


def pins_arg(c):
    return "constraints.pins={" + ", ".join(f"{k}: {'true' if v else 'false'}" for k, v in sorted(c.items())) + "}"


def model_for(ex, sets=()):
    raw, _ = load_spec(EX[ex], list(sets))
    return elaborate(raw)[0]


def implement(ex, d, sets, F, seed, cal=None):
    args = ["compile", str(EX[ex]), "-o", str(d), "--json"] + [x for s in sets for x in ("--set", s)]
    if cal:
        args += ["--calibration", str(cal)]
    rc, j, dt = fab(*args)
    codes = [f["code"] for f in j.get("findings", [])]
    rec = {"compile_s": round(dt, 3), "codes": codes, "cuts": j.get("cuts")}
    if "FC201" in codes:
        return rec, None
    if rc != 0 and "FC202" not in codes and "FC301" not in codes:
        rec["error"] = j
        return rec, None
    with SEM:
        r = pnr_run(d, F, seed, impl_cfg(ex))
    rec["impl_s"] = round((r.get("synth_s") or 0) + (r.get("pnr_s") or 0), 1)
    rec["cached"] = bool(r.get("cached"))
    rec["pnr"] = {k: r.get(k) for k in ("fmax_mhz", "pass", "critical", "util", "timeout", "error")}
    return rec, r


def regen_would_change(attempts, last):
    """True unless the next attempt would compile the same cuts as an earlier one (identical RTL)."""
    seen = [json.dumps(a.get("cuts"), sort_keys=True) for a in attempts[:-1]]
    return json.dumps(last.get("cuts"), sort_keys=True) not in seen or len(attempts) == 1


def flow_regen(ex, seed, targets):
    cal = dict(DEFAULT_CAL)
    out = []
    for F in targets:
        rec = {"target": F, "attempts": []}
        for it in range(1, 5):
            cp = WORK / ex / "regen" / f"s{seed}" / f"cal_{F}_{it}.json"
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(cal))
            a, r = implement(ex, WORK / ex / "regen" / f"s{seed}" / f"{F}_{it}", [f"constraints.freq.core={F}MHz"], F, seed, cp)
            rec["attempts"].append(a)
            if r is None:
                rec["result"] = "refused" if "FC201" in a["codes"] else "error"
                break
            if r.get("fmax_mhz"):
                cal = calibrate(cal, model_for(ex, [f"constraints.freq.core={F}MHz"]), a["cuts"], r)
            if r.get("pass"):
                rec["result"] = "closed"
                break
            # Bug fix (SPIKE_RESULTS_v2): a failed run that taught the model nothing used to be
            # retried with byte-identical RTL up to 4 times. Stop instead of re-running it.
            if not r.get("fmax_mhz") or not regen_would_change(rec["attempts"], a):
                rec["result"] = "error" if not r.get("fmax_mhz") else "stuck"
                break
        else:
            rec["result"] = "gave_up"
        log(f"{ex} s{seed} regen {F}: {rec['result']} after {len(rec['attempts'])} attempt(s)")
        out.append(rec)
    return out


def flow_hand(ex, seed, targets):
    model = model_for(ex)
    cuts = {k: 0 for k in cut_names(model)}
    nl = {g.name: len(g.leaves) for g in model.groups}
    out = []
    for F in targets:
        rec = {"target": F, "attempts": []}
        for it in range(1, 7):
            a, r = implement(ex, WORK / ex / "hand" / f"s{seed}" / f"{F}_{it}", [f"constraints.freq.core={F}MHz", pins_arg(cuts)], F, seed)
            rec["attempts"].append(a)
            if r is None:
                rec["result"] = "error"
                break
            if r.get("pass"):
                rec["result"] = "closed"
                break
            cut = (r.get("critical") or {}).get("cut")
            if not cut or cuts.get(cut):
                rec["result"] = "stuck"
                break
            if "." in cut:
                kind, g = cut.split(".")
                for h, n in nl.items():
                    if n == nl[g]:
                        cuts[f"{kind}.{h}"] = 1
            else:
                cuts[cut] = 1
        else:
            rec["result"] = "gave_up"
        log(f"{ex} s{seed} hand  {F}: {rec['result']} after {len(rec['attempts'])} attempt(s)")
        out.append(rec)
    return out


def seeds_arg(s):
    a, _, b = s.partition("-")
    return list(range(int(a), int(b or a) + 1))


def characterize(ex, seeds):
    model = model_for(ex)
    none = {k: 0 for k in cut_names(model)}

    def one(s):
        a, r = implement(ex, WORK / ex / "char" / f"s{s}", ["constraints.freq.core=50MHz", pins_arg(none)], 50, s)
        log(f"{ex} char s{s}: fmax {r and r.get('fmax_mhz')}")
        return {"seed": s, "fmax_mhz": r and r.get("fmax_mhz"), "impl_s": a.get("impl_s"), "critical": r and (r.get("critical") or {}).get("segment")}

    with ThreadPoolExecutor(len(seeds)) as e:
        rows = list(e.map(one, seeds))
    f0 = statistics.median(r["fmax_mhz"] for r in rows)
    targets = [round(f0 * m) for m in (0.85, 1.0, 1.1, 1.2, 1.35)]
    (OUT / f"v2_{ex}_targets.json").write_text(json.dumps({"rows": rows, "f0_mhz": f0, "targets": targets}, indent=2) + "\n")
    log(f"{ex}: f0 {f0} -> targets {targets}")


def retune(ex, seeds):
    if ex == "A":
        targets = [80, 100, 105, 110, 120]
    else:
        targets = json.loads((OUT / f"v2_{ex}_targets.json").read_text())["targets"]
    jobs = [(f, s) for s in seeds for f in ("regen", "hand")]
    with ThreadPoolExecutor(len(jobs)) as e:
        res = list(e.map(lambda j: (j, (flow_regen if j[0] == "regen" else flow_hand)(ex, j[1], targets)), jobs))
    data = {"example": ex, "targets": targets, "seeds": seeds, "flows": {f"{f}_s{s}": v for (f, s), v in res}}
    p = OUT / f"v2_{ex}_retune.json"
    old = json.loads(p.read_text()) if p.exists() else {"flows": {}}
    old["flows"].update(data["flows"])
    data["flows"] = dict(sorted(old["flows"].items()))
    data["seeds"] = sorted({int(k.split("_s")[1]) for k in data["flows"]})
    p.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def per_seed(recs):
    t = sum(a.get("impl_s", 0) + a["compile_s"] for r in recs for a in r["attempts"])
    runs = sum(1 for r in recs for a in r["attempts"] if "impl_s" in a)
    closed = [r["target"] for r in recs if r["result"] == "closed"]
    first = [r["target"] for r in recs if r["result"] == "closed" and len(r["attempts"]) == 1]
    refused = [r["target"] for r in recs if r["result"] == "refused"]
    return {"impl_time_s": round(t, 1), "runs": runs, "closed": closed, "first_try": first, "refused": refused}


def evaluate(ex, seeds):
    d = json.loads((OUT / f"v2_{ex}_retune.json").read_text())
    rows = []
    for s in seeds:
        rg, hd = per_seed(d["flows"][f"regen_s{s}"]), per_seed(d["flows"][f"hand_s{s}"])
        rows.append({"seed": s, "regen": rg, "hand": hd, "ratio": round(hd["impl_time_s"] / max(rg["impl_time_s"], 1e-9), 3)})
    n_pairs = len(seeds) * len(d["targets"])
    c1v = statistics.median(r["ratio"] for r in rows)
    c2v = sum(r["regen"]["impl_time_s"] < r["hand"]["impl_time_s"] for r in rows)
    rc, hc = sum(len(r["regen"]["closed"]) for r in rows), sum(len(r["hand"]["closed"]) for r in rows)
    worst = max(len(r["hand"]["closed"]) - len(r["regen"]["closed"]) for r in rows)
    first = sum(len(r["regen"]["first_try"]) for r in rows)
    false_ref = sum(len(set(r["regen"]["refused"]) & set(r["hand"]["closed"])) for r in rows)
    crit = {
        "C1_median_time_ratio": {"value": c1v, "need": ">= 2.0", "pass": c1v >= 2.0},
        "C2_regen_faster_seeds": {"value": f"{c2v}/{len(rows)}", "need": ">= 4/5", "pass": c2v >= 0.8 * len(rows)},
        "C3_targets_closed": {"value": f"regen {rc} vs hand {hc}; worst seed deficit {worst}", "need": "regen >= hand, no seed deficit >= 2", "pass": rc >= hc and worst < 2},
        "C4_first_try": {"value": f"{first}/{rc}" + (f" = {first / rc:.0%}" if rc else ""), "need": ">= 70%", "pass": rc > 0 and first / rc >= 0.7},
        "C5_false_refusals": {"value": f"{false_ref}/{n_pairs}", "need": "<= 10%", "pass": false_ref <= 0.1 * n_pairs},
    }
    ok = all(v["pass"] for v in crit.values())
    verdict = "PASS" if ok else ("FAIL" if not (crit["C1_median_time_ratio"]["pass"] and crit["C2_regen_faster_seeds"]["pass"]) else "AMBIGUOUS")
    fm = {}
    for flow in ("regen", "hand"):
        for F in d["targets"]:
            vals = []
            for s in seeds:
                rec = next(r for r in d["flows"][f"{flow}_s{s}"] if r["target"] == F)
                last = next((a for a in reversed(rec["attempts"]) if "pnr" in a), None)
                if last and last["pnr"]["fmax_mhz"] is not None:  # failed-placement runs have no fmax (report crash fix)
                    vals.append(last["pnr"]["fmax_mhz"])
            if vals:
                fm[f"{flow}@{F}"] = {"median": statistics.median(vals), "min": min(vals), "max": max(vals), "n": len(vals),
                                     "closed": sum(1 for s in seeds if next(r for r in d["flows"][f"{flow}_s{s}"] if r["target"] == F)["result"] == "closed")}
    summ = {"example": ex, "seeds": seeds, "targets": d["targets"], "per_seed": rows, "criteria": crit, "verdict": verdict, "final_fmax": fm,
            "regen_runs_total": sum(r["regen"]["runs"] for r in rows), "hand_runs_total": sum(r["hand"]["runs"] for r in rows),
            "regen_time_total_s": round(sum(r["regen"]["impl_time_s"] for r in rows), 1), "hand_time_total_s": round(sum(r["hand"]["impl_time_s"] for r in rows), 1)}
    tag = f"{seeds[0]}-{seeds[-1]}"
    (OUT / f"v2_{ex}_summary_s{tag}.json").write_text(json.dumps(summ, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"verdict": verdict, "criteria": crit}, indent=1))


# ------------------------------------------------------------------ hierarchy leg
def flines(d):
    out = {}
    for p in sorted(Path(d, "rtl").glob("*.sv")):
        out[p.name] = [l.strip() for l in p.read_text().splitlines() if l.strip() and not l.strip().startswith("//")]
    return out


def hand_edit(a, b):
    A, B = flines(a), flines(b)
    raw, norm, files = 0, set(), []
    for n in sorted(set(A) | set(B)):
        x, y = A.get(n, []), B.get(n, [])
        if x == y:
            continue
        files.append(n)
        for l in difflib.unified_diff(x, y, lineterm="", n=0):
            if l[:1] in "+-" and not l.startswith(("+++", "---")):
                raw += 1
                norm.add(l[0] + re.sub(r"[0-9]+", "#", l[1:]))
    return {"files": len(files), "raw_lines": raw, "minimal_lines": len(norm)}


def hier():
    cases = {"A": [("re-cluster 4x4 -> 2x8", ["params.TILES_PER_CLUSTER=8"]),
                   ("16 -> 4 tiles", ["params.N_TILES=4"]),
                   ("16 -> 32 tiles (DMA moved up)", ["params.N_TILES=32", "views.fw.map.dma.base=0x40400000"]),
                   ("move DMA window", ["views.fw.map.dma.base=0x40400000"])],
             "B": [("re-cluster 8x8 -> 16x4", ["params.TILES_PER_CLUSTER=4"]),
                   ("64 -> 16 tiles", ["params.N_TILES=16"]),
                   ("64 -> 96 tiles", ["params.N_TILES=96"]),
                   ("move mgmt window", ["views.fw.map.mgmt.base=0x40008000"])]}
    out = []
    for ex, cs in cases.items():
        base = WORK / "hier" / ex / "base"
        fab("compile", str(EX[ex]), "-o", str(base), "--json")
        for name, sets in cs:
            d = WORK / "hier" / ex / re.sub(r"[^a-z0-9]+", "_", name.lower())
            rc, j, dt = fab("compile", str(EX[ex]), "-o", str(d), "--lint", "--json", *[x for s in sets for x in ("--set", s)])
            row = {"example": ex, "change": name, "spec_lines": len(sets), "ok": rc == 0, "regen_s": round(dt, 3)}
            if rc == 0:
                row.update(hand_edit(base, d))
                row["ratio_minimal"] = round(row["minimal_lines"] / len(sets), 1)
                row["sim"] = sim_ok(d)
            else:
                row["findings"] = j.get("findings")
            out.append(row)
            log(f"hier {ex} {name}: {row}")
    clear = all(r.get("ok") and r["ratio_minimal"] >= 10 for r in out)
    (OUT / "v2_hier.json").write_text(json.dumps({"rows": out, "clear_win": clear}, indent=2, sort_keys=True) + "\n")


def sim_ok(d):
    from fabric_compiler import tools
    iverilog, vvp = tools.find("iverilog") or "iverilog", tools.find("vvp") or "vvp"
    rtl = sorted(Path(d, "rtl").glob("*.sv"))
    rtl = [str(p) for p in rtl if p.name == "fc_lib.sv"] + [str(p) for p in rtl if p.name != "fc_lib.sv"]
    p = subprocess.run([iverilog, "-g2012", "-o", f"{d}/sim.vvp"] + rtl + [str(p) for p in Path(d, "tb").glob("*.sv")], capture_output=True, text=True)
    if p.returncode:
        return "compile error"
    o = subprocess.run([vvp, "-n", f"{d}/sim.vvp"], capture_output=True, text=True).stdout
    return "pass" if "TB_DONE errors=0" in o else "FAIL"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["characterize", "retune", "evaluate", "hier"])
    ap.add_argument("--example", default="A")
    ap.add_argument("--seeds", default="1-5")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    global SEM
    SEM = threading.Semaphore(a.jobs)
    OUT.mkdir(parents=True, exist_ok=True)
    s = seeds_arg(a.seeds)
    {"characterize": lambda: characterize(a.example, s), "retune": lambda: retune(a.example, s),
     "evaluate": lambda: evaluate(a.example, s), "hier": hier}[a.cmd]()


if __name__ == "__main__":
    main()
