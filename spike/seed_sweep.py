#!/usr/bin/env python3
"""Placer-seed sweep: does the cut configuration move fmax by more than place-and-route noise?

usage: .venv/bin/python spike/seed_sweep.py [--seeds 1,2,3,4,5] [--target 100] [--jobs 4]
Writes spike/results/seed_sweep.json.
"""
import argparse
import json
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "spike"))
from run_spike import WORK, OUT, cut_names, implement, model_for, pins_arg  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1,2,3,4,5")
    ap.add_argument("--target", type=int, default=100)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    seeds = [int(s) for s in a.seeds.split(",")]
    none = {k: 0 for k in cut_names(model_for([]))}
    configs = {"no_cuts": none,
               "leaf_rdreg_only": dict(none, **{k: 1 for k in none if k.startswith("leaf_rdreg")}),
               "all_cuts": {k: 1 for k in none}}
    jobs = [(n, c, s) for n, c in configs.items() for s in seeds]

    def one(job):
        n, c, s = job
        rec, r = implement(WORK / f"sweep/{n}_s{s}", [f"constraints.freq.core={a.target}MHz", pins_arg(c)], a.target, seed=s)
        print(n, s, r.get("fmax_mhz"), flush=True)
        return {"config": n, "seed": s, "fmax_mhz": r.get("fmax_mhz"), "pnr_s": r.get("pnr_s"),
                "critical": (r.get("critical") or {}).get("segment"), "util": r.get("util")}

    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(one, jobs))
    summary = {}
    for n in configs:
        f = [r["fmax_mhz"] for r in rows if r["config"] == n and r["fmax_mhz"]]
        summary[n] = {"n": len(f), "min": min(f), "median": statistics.median(f), "max": max(f),
                      "mean": round(statistics.mean(f), 2), "stdev": round(statistics.pstdev(f), 2),
                      f"pass_at_{a.target}": sum(x >= a.target for x in f)}
    (OUT / "seed_sweep.json").write_text(json.dumps({"target_mhz": a.target, "rows": rows, "summary": summary}, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
