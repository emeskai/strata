"""Re-time placed+CTS'd designs (final.def) with reg-to-reg paths separated from IO paths.

The 2 GHz runs constrain IO with 0 ps external delay against an ideal clock, while the
internal clock is propagated (CTS insertion delay ~280 ps on acc16, ~450-500 ps on acc64h).
That makes flop->output-port paths fail by roughly the insertion delay even though they are
a single flop and a few buffers. This script reloads each final.def, re-runs global routing
for parasitics and reports the worst reg->reg path separately. Numbers are written to the
result JSON under 'reg2reg' (the original numbers are kept untouched).
"""
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fabric_compiler.backends import openroad as o  # noqa: E402


def one(res_path):
    res = json.loads(res_path.read_text())
    if "reg2reg" in res:
        return res_path.name, res["reg2reg"]
    wd = ROOT / "spike/work_asic" / res["example"] / res["variant"] / "pnr"
    if not (wd / "final.def").exists() or not (wd / "result.json").exists() or json.loads((wd / "result.json").read_text()).get("rtl_hash", res["rtl_hash"]) != res["rtl_hash"]:
        pass
    P = o.ASAP7
    L = [f"read_lef {P}/lef/asap7_tech_1x_201209.lef", f"read_lef {P}/lef/asap7sc7p5t_28_R_1x_220121a.lef"]
    L += [f"read_liberty {l}" for l in o.libs()]
    L += [f"read_def {wd}/final.def", f"create_clock -name clk -period {res['period_ps']} [get_ports clk]", "set_propagated_clock [all_clocks]",
          f"source {P}/setRC.tcl", "set_routing_layers -signal M2-M7 -clock M2-M7", "global_route -allow_congestion", "estimate_parasitics -global_routing",
          "puts @@R2R_BEGIN", "report_checks -from [all_registers -clock_pins] -to [all_registers -data_pins] -path_delay max -digits 2", "puts @@R2R_END", "exit"]
    (wd / "reg2reg.tcl").write_text("\n".join(L) + "\n")
    p = subprocess.run([o.OPENROAD, "-no_init", "-exit", str(wd / "reg2reg.tcl")], capture_output=True, text=True, timeout=1800)
    log = p.stdout + p.stderr
    rep = log.split("@@R2R_BEGIN")[-1].split("@@R2R_END")[0] if "@@R2R_BEGIN" in log else ""
    m = re.findall(r"(-?[\d.]+)\s+slack \((MET|VIOLATED)\)", rep)
    if not m:
        return res_path.name, {"error": log[-500:]}
    slack = float(m[-1][0])
    r2r = {"worst_slack_ps": slack, "wns_ps": min(0.0, slack), "achieved_period_ps": round(res["period_ps"] - slack, 2),
           "fmax_mhz": round(1e6 / (res["period_ps"] - slack), 1), "met": slack >= 0, "report": rep.strip()[:5000],
           "note": "reg->reg only, re-timed from final.def with fresh global-route parasitics"}
    res["reg2reg"] = r2r
    res_path.write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    return res_path.name, r2r


if __name__ == "__main__":
    names = sys.argv[1:]
    files = [p for p in sorted((ROOT / "spike/results/asic").glob("*.json")) if not p.name.endswith(".error.json")
             and (not names or any(n in p.name for n in names))]
    with ThreadPoolExecutor(6) as ex:
        for name, r in ex.map(one, files):
            print(name, {k: v for k, v in r.items() if k not in ("report",)} if "error" not in r else r["error"][-300:], flush=True)
