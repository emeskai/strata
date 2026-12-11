"""Phase 3 full-chip benchmark: RDL import + validate + sizing + perf model + RTL + C headers +
Python/cocotb model + SVA + SDC + Markdown + JSON IR + write + Verilator lint, timed end to end.

Usage: .venv/bin/python -m spike.bench_phase3 [spec] [--runs N] [--json]
"""
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fabric_compiler import soc  # noqa: E402
from fabric_compiler.cli import soc_lint  # noqa: E402
from fabric_compiler.emit import write_all  # noqa: E402


def run_once(spec, out):
    out = Path(out)
    t = {}
    t0 = time.perf_counter()
    r = soc.build(spec)                       # RDL import, validate, elaborate, sizing, perf, explain, all emitters
    t["build_s"] = time.perf_counter() - t0
    if not r["ok"]:
        return {"ok": False, "findings": [f.to_dict() for f in r["findings"]]}
    t1 = time.perf_counter()
    write_all(r["files"], out)
    t["write_s"] = time.perf_counter() - t1
    t2 = time.perf_counter()
    lr = soc_lint(out, f"{r['model']['chip']}_fabric")
    t["lint_s"] = time.perf_counter() - t2
    total = time.perf_counter() - t0
    man = r["files"]["manifest.json"]
    M = r["model"]
    return {"ok": True, "total_s": round(total, 3), "phases_s": {k: round(v, 3) for k, v in t.items()}, "lint": lr,
            "files": len(r["files"]), "bytes": sum(len(v.encode()) for v in r["files"].values()),
            "rtl_lines": r["files"][f"rtl/{M['chip']}_fabric.sv"].count("\n"),
            "blocks": len(M["blocks"]), "masters": len(M["masters"]), "registers": sum(len(b.get("registers") or []) or b["regs"] for b in M["blocks"]),
            "manifest_sha256": hashlib.sha256(man.encode()).hexdigest()}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    spec = next((a for a in argv if a.endswith(".yaml")), str(ROOT / "examples/soc64/soc64.fab.yaml"))
    runs = int(argv[argv.index("--runs") + 1]) if "--runs" in argv else 3
    res = []
    tmp = Path(tempfile.mkdtemp(prefix="fc_bench3_"))
    try:
        for i in range(runs):
            res.append(run_once(spec, tmp / f"r{i}"))
        same = len({x.get("manifest_sha256") for x in res}) == 1
        trees = [{p.relative_to(tmp / f"r{i}").as_posix(): p.read_bytes() for p in sorted((tmp / f"r{i}").rglob("*")) if p.is_file()} for i in range(runs)]
        byte_identical = all(tr == trees[0] for tr in trees)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out = {"spec": str(Path(spec).relative_to(ROOT)) if Path(spec).is_relative_to(ROOT) else spec, "runs": res,
           "total_s": [x.get("total_s") for x in res], "max_total_s": max(x.get("total_s", 1e9) for x in res),
           "deterministic_manifest": same, "byte_identical_trees": byte_identical}
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if all(x["ok"] for x in res) and same and byte_identical else 1


if __name__ == "__main__":
    sys.exit(main())
