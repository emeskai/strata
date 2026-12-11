"""Phase 6 ASAP7 OpenROAD check (post-global-route, typical corner, 500 ps) of a whole generated SoC fabric:
examples/soc16g built grouped (default) and flat. A thin wrapper renames clk_core/rst_n_core to clk/rst_n (the
backend constrains port 'clk'); every other fabric port is a top-level port.
Usage: python spike/p6_or_soc.py [grouped|flat ...] -> spike/results/p6_or_soc.json"""
import json, re, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fabric_compiler import soc  # noqa: E402
from fabric_compiler.backends import openroad  # noqa: E402
from fabric_compiler.emit import write_all  # noqa: E402

W = ROOT / "spike/work_p6_or_soc"
SPEC = ROOT / "examples/soc16g/soc16g.fab.yaml"


def job(mode):
    wd = W / mode
    t = time.time()
    r = soc.build(SPEC, sets=[f"hierarchy={mode}"])
    bt = round(time.time() - t, 3)
    write_all(r["files"], wd / "gen")
    rtl = sorted(str(p) for p in (wd / "gen/rtl").glob("*.sv"))
    src = (wd / "gen/rtl/soc16g_fabric.sv").read_text()
    hdr = src[src.index("module soc16g_fabric ("):src.index(");", src.index("module soc16g_fabric ("))]
    ports = re.findall(r"^\s*(input|output)\s+logic\s*(\[[^\]]+\])?\s*(\w+)", hdr, re.M)
    decl, conn = [], []
    for d, w, n in ports:
        tn = {"clk_core": "clk", "rst_n_core": "rst_n"}.get(n, n)
        decl.append(f"  {d} logic {w or ''} {tn}")
        conn.append(f".{n}({tn})")
    top = wd / "top.sv"
    top.write_text("module p6_soc_top (\n" + ",\n".join(decl) + "\n);\n  soc16g_fabric u (" + ", ".join(conn) + ");\nendmodule\n")
    res = openroad.run(rtl + [str(top)], "p6_soc_top", 500, str(wd / "or"), util=0.5, detail_route=False, timeout=5400)
    res["build_s"] = bt
    res["hierarchy"] = r["model"]["hierarchy"].get("mode")
    res["levels"] = r["model"]["hierarchy"].get("levels")
    res["fc403"] = [f.path for f in r["findings"] if f.code == "FC403"]
    return mode, res


if __name__ == "__main__":
    names = sys.argv[1:] or ["grouped", "flat"]
    out_f = ROOT / "spike/results/p6_or_soc.json"
    out = json.loads(out_f.read_text()) if out_f.exists() else {}
    with ProcessPoolExecutor(len(names)) as ex:
        for name, res in ex.map(job, names):
            out[name] = res
            print(name, json.dumps({k: res.get(k) for k in ("wns_ps", "tns_ps", "fmax_mhz", "cell_area_um2", "synth_cells", "error")}, default=str), flush=True)
            out_f.write_text(json.dumps(out, indent=2, default=str) + "\n")
