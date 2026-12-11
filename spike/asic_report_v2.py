"""Tabulate the Phase-1 ASIC profile (asic2) iterations and the link bench from cached results."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R = ROOT / "spike/results/asic"


def short(n, k=70):
    return (n or "")[:k]


def main():
    rows = []
    for f in sorted(R.glob("acc*_asic2_*.json"), key=lambda p: p.stat().st_mtime):
        if f.name.endswith(".error.json"):
            continue
        r = json.loads(f.read_text())
        rr = r.get("reg2reg", {})
        rows.append((r["example"], f.stem.split("_")[-1], r["wns_ps"], r["tns_ps"], rr.get("worst_slack_ps"), rr.get("fmax_mhz"),
                     r.get("cell_area_um2"), r.get("utilization_pct"), r.get("max_read_cycles"), r["plan"]["fanin"], r["plan"]["levels"],
                     short(rr.get("start")), short(rr.get("end"))))
    print("| Example | RTL hash | all-paths WNS (ps) | all-paths TNS (ps) | reg->reg slack (ps) | reg->reg Fmax (MHz) | Area (um2) | Util % | Read lat (cyc) | fan-in | levels | reg->reg start | reg->reg end |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for x in rows:
        print("| " + " | ".join(str(v) for v in x) + " |")
    print()
    print("| Distance (um) | Link stages | Compiler plan | reg->reg slack, ideal clock (ps) | Fmax ideal (MHz) | reg->reg slack, propagated CTS clock (ps) | Area (um2) |")
    print("|---|---|---|---|---|---|---|")
    for f in sorted(R.glob("link_bench_*.json")):
        r = json.loads(f.read_text())
        if "error" in r:
            continue
        ri, rr = r.get("reg2reg_ideal_clock", {}), r.get("reg2reg", {})
        tag = f.stem.replace("link_bench_", "")
        print(f"| {r['distance_um']} | {r['link_stages']} | {r['planned'][0]} (reach {r['planned'][1]} um) [{tag}] | {ri.get('worst_slack_ps')} | {ri.get('fmax_mhz')} | {rr.get('worst_slack_ps')} | {r.get('cell_area_um2')} |")


if __name__ == "__main__":
    main()
