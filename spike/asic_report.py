"""Tabulate cached OpenROAD/ASAP7 results (spike/results/asic/*.json) as markdown. Copies numbers verbatim."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
rows = [json.loads(p.read_text()) for p in sorted((ROOT / "spike/results/asic").glob("*.json")) if not p.name.endswith(".error.json")]
order = {"flat-prev": 0, "spike_all-prev": 1, "flat": 2, "spike_all": 3, "asic-v1": 4, "asic-v2": 5, "asic-v3": 6, "asic": 7}
rows.sort(key=lambda r: (r["example"], order.get(r["variant"], 9)))
print("| Example | Variant | Met 500 ps? | WNS (ps) | TNS (ps) | Worst slack (ps) | Achieved period (ps) | Fmax (MHz) | Cell area (um2) | Util (%) | Std cells (synth) | Max read latency (cycles) | Synth s | P&R s |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for r in rows:
    print(f"| {r['example']} | {r['variant']} | {'yes' if r['met'] else 'NO'} | {r['wns_ps']} | {r['tns_ps']} | {r['worst_slack_ps']} | {r['achieved_period_ps']} | {r['fmax_mhz']} | "
          f"{r.get('cell_area_um2')} | {r.get('utilization_pct')} | {r.get('synth_cells')} | {r['max_read_cycles']} | {r['synth_s']} | {r['pnr_s']} |")
print()
for r in rows:
    cp = r["critical_path"]
    print(f"### {r['example']} / {r['variant']}: critical path {cp['start']} -> {cp['end']} ({cp['cells']} cells)")
    print()
    print("~~~")
    print(cp.get("report", "")[:4000])
    print("~~~")
    print()
