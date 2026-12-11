"""Real ASAP7 OpenROAD validation at 2 GHz (500 ps): unpipelined vs pipelined.

Variants per example (same spec, same address map, same testbench behaviour):
  flat      FPGA/spike structure with every cut point off (the unpipelined baseline)
  spike_all FPGA/spike structure with every spike cut point on (previous best pipelining)
  asic      ASIC profile: registered decode, 4-ary skid trees, distance-driven links

Every result is parsed from OpenROAD/OpenSTA reports (fabric_compiler/backends/openroad.py)
and cached by RTL content hash under spike/results/asic/, so the script is resumable.
Usage: python spike/asic_pnr.py [acc16|acc64h ...] [--variants flat,asic] [--jobs N]
"""
import argparse
import hashlib
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fabric_compiler.backends import openroad  # noqa: E402
from fabric_compiler.cli import build  # noqa: E402
from fabric_compiler.emit import write_all  # noqa: E402
from fabric_compiler.sizing import cut_names  # noqa: E402

PERIOD_PS = 500
F = "constraints.freq.core=2000MHz"
OUT = ROOT / "spike/results/asic"
WORK = ROOT / "spike/work_asic"


def gen(ex, variant):
    spec = ROOT / f"examples/{ex}/{ex}.fab.yaml"
    if variant == "asic":
        r = build(spec, [F], target="asic-asap7", floorplan=ROOT / f"examples/{ex}/asic_floorplan.json", fanin=4)
    elif variant == "asic2":
        # Phase-1 ASIC profile: calibrated model, auto fan-in, groups split to <= 4 leaves,
        # FIFO-style elastic buffers; compact block (no floorplan -> 0 link stages, which is
        # what a fabric that fits in one cycle of wire reach should get)
        r = build(spec, [F], target="asic-asap7")
    else:
        m = build(spec, rtl=False)["model"]
        on = "true" if variant == "spike_all" else "false"
        pins = "constraints.pins={" + ", ".join(f"{k}: {on}" for k in cut_names(m)) + "}"
        r = build(spec, [F, pins], cal_path=None)
    d = WORK / ex / variant / "gen"
    write_all(r["files"], d)
    lat = {p["path"]: p["read_cycles"] for p in r["perf"]["paths"]}
    return r, d, lat


def job(ex, variant, util):
    t0 = time.time()
    r, d, lat = gen(ex, variant)
    rtl = sorted((d / "rtl").glob("*.sv"))
    h = hashlib.sha256(b"".join(p.read_bytes() for p in rtl) + f"{PERIOD_PS}{util}".encode()).hexdigest()[:16]
    cache = OUT / f"{ex}_{variant}_{h}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    top = f"{r['model'].chip}_synth_top"
    res = openroad.run(rtl, top, PERIOD_PS, WORK / ex / variant / "pnr", util=util, detail_route=False)
    res.update(example=ex, variant=variant, rtl_hash=h, latency_cycles=lat, max_read_cycles=max(lat.values()),
               compile_cuts=r["sizing"].cuts, wall_s=round(time.time() - t0, 1), tools=openroad.tool_versions())
    if variant.startswith("asic"):
        res["plan"] = {"fanin": r["sizing"].plan.fanin, "levels": r["sizing"].plan.levels, "hops": r["sizing"].plan.hops,
                       "area_est_um2": r["sizing"].plan.area_est_um2}
    OUT.mkdir(parents=True, exist_ok=True)
    if "error" not in res:
        cache.write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    else:
        (OUT / f"{ex}_{variant}_{h}.error.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("examples", nargs="*", default=["acc16", "acc64h"])
    ap.add_argument("--variants", default="flat,spike_all,asic")
    ap.add_argument("--util", type=float, default=0.5)
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    jobs = [(ex, v) for ex in a.examples for v in a.variants.split(",")]
    with ProcessPoolExecutor(a.jobs) as pool:
        futs = {pool.submit(job, ex, v, a.util): (ex, v) for ex, v in jobs}
        for f in futs:
            ex, v = futs[f]
            try:
                res = f.result()
            except Exception as e:  # report, never invent a number
                print(f"{ex} {v}: EXCEPTION {e}", flush=True)
                continue
            if "error" in res:
                print(f"{ex} {v}: ERROR {res['error'][-300:]}", flush=True)
            else:
                print(f"{ex} {v}: WNS {res['wns_ps']} ps TNS {res['tns_ps']} ps Fmax {res['fmax_mhz']} MHz area {res.get('cell_area_um2')} um2 "
                      f"util {res.get('utilization_pct')}% lat {res['max_read_cycles']} cyc pnr {res['pnr_s']} s", flush=True)


if __name__ == "__main__":
    main()
