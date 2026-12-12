"""CLI. Every command takes --json and prints one JSON object (AGT-4)."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import VERSION
from .emit import render, write_all
from .findings import Finding, has_errors
from .model import elaborate
from .perf import analyze
from .sizing import DEFAULT_CAL, infeasible_finding, marginal_finding, size
from .spec import SCHEMA, load_spec


def load_cal(path):
    if not path:
        return dict(DEFAULT_CAL)
    return json.loads(Path(path).read_text())


def build(spec_path, sets=(), cal_path=None, rtl=True, target="fpga-ecp5", floorplan=None, fanin=None):
    t = {}
    t0 = time.perf_counter()
    raw, findings = load_spec(spec_path, sets)
    t["load_validate_s"] = time.perf_counter() - t0
    res = {"ok": False, "findings": findings, "timing": t}
    if raw is None or has_errors(findings):
        return res
    t1 = time.perf_counter()
    model, f2 = elaborate(raw)
    findings += f2
    t["elaborate_check_s"] = time.perf_counter() - t1
    if has_errors(findings):
        return res
    if target == "asic-asap7":
        return _build_asic(res, model, findings, t, cal_path, floorplan, fanin, rtl)
    cal = load_cal(cal_path)
    t2 = time.perf_counter()
    sz = size(model, cal)
    if not sz.feasible:
        findings.append(marginal_finding(model, cal, sz) if sz.marginal else infeasible_finding(model, cal, sz))
    t["size_s"] = time.perf_counter() - t2
    t3 = time.perf_counter()
    perf = analyze(model, sz)
    findings += perf.pop("findings")
    t["perf_model_s"] = time.perf_counter() - t3
    t4 = time.perf_counter()
    files = render(model, sz, perf, VERSION, rtl=rtl)
    t["render_s"] = time.perf_counter() - t4
    res.update(model=model, sizing=sz, perf=perf, files=files, calibration=cal, ok=not has_errors(findings))
    return res


def _build_asic(res, model, findings, t, cal_path, floorplan, fanin, rtl):
    from types import SimpleNamespace
    from . import asic
    cal = json.loads(Path(cal_path).read_text()) if cal_path else None
    t2 = time.perf_counter()
    cal_full = dict(asic.ASAP7_DEFAULTS, **(cal or {}))
    model, parent = asic.split_groups(model, cal_full["max_group_leaves"])
    pl = asic.plan(model, 1e12 / model.freq_hz, asic.load_floorplan(floorplan), fanin, cal, parent)
    findings += pl.findings
    t["size_s"] = time.perf_counter() - t2
    perf = asic.analyze_asic(model, pl)
    findings += perf.pop("findings")
    cuts = {"fanin": pl.fanin, "tree_levels": pl.levels, **{f"link.{k}": v for k, v in pl.hops.items()}}
    sz = SimpleNamespace(cuts=cuts, explain=pl.explain, feasible=pl.feasible, plan=pl,
                         worst={"path": "n/a (asic profile: measured by OpenROAD)", "area_est_um2": pl.area_est_um2})
    files = asic.render_asic(model, pl, perf, VERSION) if rtl else {}
    res.update(model=model, sizing=sz, perf=perf, files=files, calibration=cal, ok=not has_errors(findings))
    return res


def _eda(tool):
    """Path of an external EDA tool (FC_<TOOL>, then FC_EDA_BIN folders, then PATH), or None."""
    from . import tools
    return tools.find(tool)


def _lint_skipped(tool="verilator"):
    """Well-formed lint result for a machine without the tool: nothing ran, nothing failed."""
    msg = f"{tool} not found: lint skipped (set FC_EDA_BIN or put {tool} on PATH)"
    return {"ran": False, "skipped": True, "ok": False, "exit": None, "reason": f"{tool} not found", "messages": [msg], "count": 0}


def lint(outdir, top):
    v = _eda("verilator")
    if not v:
        return _lint_skipped()
    rtl = sorted(str(p) for p in Path(outdir, "rtl").glob("*.sv"))
    lib = [p for p in rtl if p.endswith("fc_lib.sv")]
    rest = [p for p in rtl if not p.endswith("fc_lib.sv")]
    p = subprocess.run([v, "--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM", "-Wno-PINCONNECTEMPTY",
                        "--top-module", top] + lib + rest, capture_output=True, text=True)
    warns = [l for l in p.stderr.splitlines() if l.startswith("%Warning") or l.startswith("%Error")]
    return {"ran": True, "skipped": False, "ok": p.returncode == 0 and not warns, "exit": p.returncode, "messages": warns[:50], "count": len(warns)}


def _emit(args, payload, human):
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
    else:
        print(human)


def _fd(fs):
    return [f.to_dict() for f in fs]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fabric", description="Strata: register and control fabric compiler")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "compile", "explain", "perf"):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--set", action="append", default=[], help="override a spec value, e.g. constraints.freq.core=150MHz")
        p.add_argument("--calibration", help="calibration JSON from the outer loop (place-and-route)")
        p.add_argument("--json", action="store_true")
        p.add_argument("--target", default="fpga-ecp5", choices=["fpga-ecp5", "asic-asap7"], help="implementation profile")
        p.add_argument("--floorplan", help="asic: floorplan JSON (hub/group coordinates in um, fabric_area_budget_um2)")
        p.add_argument("--fanin", type=int, default=None, help="asic: request/response tree fan-in (default: chosen from the period)")
        if name == "compile":
            p.add_argument("-o", "--out", required=True)
            p.add_argument("--lint", action="store_true", help="run verilator lint on the emitted RTL")
            p.add_argument("--dry-run", action="store_true", help="compile and report what would be written; touch nothing")
        if name == "explain":
            p.add_argument("--cut", help="only this cut point")
    p = sub.add_parser("verify", help="check soc9 transactions against an independent register oracle")
    p.add_argument("spec")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("schema")
    p.add_argument("--json", action="store_true", help="(output is always JSON)")
    p.add_argument("--soc", action="store_true", help="the SoC fabric schema instead of the Phase 0 spec schema")
    p = sub.add_parser("rdl-import", help="SystemRDL 2.0 -> schema-valid register definitions for a fabric block")
    p.add_argument("rdl")
    p.add_argument("--top", help="addrmap to elaborate")
    p.add_argument("--json", action="store_true", help="JSON instead of YAML")
    for name in ("query", "variants"):
        p = sub.add_parser(name, help="SoC fabric " + name)
        p.add_argument("spec")
        p.add_argument("--json", action="store_true")
        p.add_argument("--variant")
        p.add_argument("--set", action="append", default=[])
        if name == "query":
            _query_args(p)
    p = sub.add_parser("viewer", help="self-contained offline HTML viewer (+ DOT/Mermaid) for a SoC fabric spec")
    p.add_argument("spec")
    p.add_argument("-o", "--out", required=True, help="output .html")
    p.add_argument("--compare", help="other spec or ir.json: embed side-by-side deltas + semantic diff")
    p.add_argument("--compare-variant", help="compare the base spec against this declared variant")
    p.add_argument("--variant")
    p.add_argument("--set", action="append", default=[])
    p.add_argument("--allow-override", action="store_true")
    p.add_argument("--sweep", action="append", default=[], help="embed a what-if sweep KEY=V1,V2,...")
    p.add_argument("--no-variants", action="store_true", help="do not embed the spec's declared variants")
    p.add_argument("--dot", help="also write Graphviz DOT")
    p.add_argument("--mermaid", help="also write Mermaid flowchart")
    p.add_argument("--json", action="store_true")
    sub.add_parser("mcp", help="MCP server over stdio (JSON-RPC 2.0), same JSON results as --json")
    p = sub.add_parser("diff")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("soc", help="Phase 2 SoC fabric: multi-master, OT, CDC, power, variants")
    p.add_argument("action", choices=["validate", "compile", "diff", "schema", "variants", "perf", "what-if", "explain", "query"])
    p.add_argument("spec", nargs="?")
    p.add_argument("other", nargs="?", help="diff: second IR")
    p.add_argument("-o", "--out")
    p.add_argument("--variant")
    p.add_argument("--allow-override", action="store_true", help="permit changes to frozen items (recorded in the IR/diff)")
    p.add_argument("--baseline", help="previous ir.json; frozen items must be unchanged")
    p.add_argument("--set", action="append", default=[])
    p.add_argument("--lint", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="compile: report what would be written; touch nothing")
    p.add_argument("--sweep", action="append", default=[], help="perf/what-if: KEY=V1,V2,... e.g. masters.host.ot_depth=1,2,4,8")
    p.add_argument("--item", help="explain: only items starting with this (e.g. ot_depth, link.tile, cdc)")
    _query_args(p)
    args = ap.parse_args(argv)
    if args.cmd == "verify":
        from .verify import verify
        result = verify(args.spec, args.seed)
        _emit(args, result, json.dumps(result))
        return 0 if result["ok"] else 1
    if args.cmd == "mcp":
        from .mcp_server import serve
        return serve()
    if args.cmd == "viewer":
        from .viewer import build_viewer
        res = build_viewer(args.spec, args.out, args.compare, args.compare_variant, args.variant, args.set, args.allow_override,
                           args.dot, args.mermaid, args.sweep, not args.no_variants)
        _emit(args, res, (f"OK: {res['out']} ({res['bytes']} bytes, {len(res['external_refs'])} external refs, compares={res['compares']})"
                          if res["ok"] else "FAILED: " + "; ".join(f"{f['code']} {f['message']}" for f in res["findings"])))
        return 0 if res["ok"] and not res["external_refs"] else 1
    if args.cmd == "soc":
        return soc_main(args)
    if args.cmd == "rdl-import":
        return rdl_main(args)
    if args.cmd in ("query", "variants"):
        args.action = args.cmd
        for k, v in (("other", None), ("out", None), ("allow_override", False), ("baseline", None), ("lint", False), ("dry_run", False), ("sweep", []), ("item", None)):
            setattr(args, k, getattr(args, k, v))
        if args.cmd == "variants":
            for k in ("what", "master", "block", "addr"):
                setattr(args, k, None)
        return soc_main(args)
    if args.cmd == "schema" and args.soc:
        from . import soc
        print(json.dumps(soc.SCHEMA, indent=2))
        return 0
    if args.cmd in ("validate", "compile", "explain", "perf") and _is_soc(args.spec):
        return soc_main(_soc_args(args))

    if args.cmd == "schema":
        print(json.dumps(SCHEMA, indent=2))
        return 0
    if args.cmd == "diff":
        from .diff import semantic_diff
        A, B2 = json.loads(Path(args.a).read_text()), json.loads(Path(args.b).read_text())
        if "masters" in A and "fabric_clock" in A:
            from .soc import soc_diff
            d = soc_diff(A, B2)
            _emit(args, d, "\n".join(d["summary"]) or "no semantic changes")
            return 0
        d = semantic_diff(A, B2)
        _emit(args, d, "\n".join(d["summary"]))
        return 0

    t0 = time.perf_counter()
    r = build(args.spec, args.set, args.calibration, rtl=(args.cmd == "compile"), target=args.target, floorplan=args.floorplan, fanin=args.fanin)
    fs = r["findings"]
    if args.cmd == "validate" or "sizing" not in r:
        ok = not has_errors(fs)
        _emit(args, {"ok": ok, "findings": _fd(fs), "timing": r["timing"]},
              "OK" if ok else "\n".join(f"{f.code} {f.path}: {f.message} -- fix: {f.fix}" for f in fs))
        return 0 if ok else 1
    sz, perf = r["sizing"], r["perf"]
    if args.cmd == "explain":
        ex = [e for e in sz.explain if not args.cut or e["cut"] == args.cut]
        _emit(args, {"ok": r["ok"], "freq_mhz": r["model"].freq_hz / 1e6, "cuts": ex, "worst_path": sz.worst, "findings": _fd(fs)},
              "\n".join(f"{e['cut']} = {e['value']}  [{e['binding']}]  {e['reason']}" for e in ex))
        return 0 if r["ok"] else 1
    if args.cmd == "perf":
        r["timing"]["total_s"] = time.perf_counter() - t0
        _emit(args, {"ok": r["ok"], "cuts": sz.cuts, "perf": perf, "findings": _fd(fs), "timing": r["timing"]},
              json.dumps(perf["profiles"], indent=1) + "\n" + "\n".join(f"{f.code}: {f.message}" for f in fs))
        return 0 if r["ok"] else 1
    if args.dry_run:
        _emit(args, {"ok": r["ok"], "dry_run": True, "out": args.out, "would_write": _would_write(r["files"], args.out), "cuts": sz.cuts,
                     "findings": _fd(fs), "timing": r["timing"]}, f"dry run: {len(r['files'])} files would be generated in {args.out}; nothing written")
        return 0 if r["ok"] else 1
    t5 = time.perf_counter()
    written, manifest = write_all(r["files"], args.out)
    r["timing"]["write_s"] = time.perf_counter() - t5
    lr = None
    if args.lint:
        t6 = time.perf_counter()
        lr = lint(args.out, f"{r['model'].chip}_synth_top")
        r["timing"]["lint_s"] = time.perf_counter() - t6
        if lr.get("ran") and lr["exit"] != 0:
            fs.append(Finding("FC401", "error", "", f"verilator lint failed: {lr['messages'][:3]}", "Generator bug: report it with the spec."))
    r["timing"]["total_s"] = time.perf_counter() - t0
    ok = not has_errors(fs)
    _emit(args, {"ok": ok, "out": args.out, "files": sorted(r["files"]), "written": written, "cuts": sz.cuts,
                 "worst_path": sz.worst, "perf_budgets": perf["budgets"], "lint": lr, "findings": _fd(fs), "timing": r["timing"]},
          f"{'OK' if ok else 'FAILED'}: {len(r['files'])} files, {len(written)} rewritten, cuts={sz.cuts}, {r['timing']['total_s']:.3f}s")
    return 0 if ok else 1


def soc_lint(outdir, top):
    v = _eda("verilator")
    if not v:
        return _lint_skipped()
    files = sorted(str(p) for p in Path(outdir, "rtl").glob("*.sv")) + sorted(str(p) for p in Path(outdir, "sva").glob("*.sv"))
    p = subprocess.run([v, "--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM", "--top-module", top] + files,
                       capture_output=True, text=True)
    warns = [l for l in p.stderr.splitlines() if l.startswith("%Warning") or l.startswith("%Error")]
    return {"ran": True, "skipped": False, "ok": p.returncode == 0 and not warns, "exit": p.returncode, "messages": warns[:50], "count": len(warns)}


def soc_main(args):
    from . import soc
    if args.action == "schema":
        print(json.dumps(soc.SCHEMA, indent=2))
        return 0
    if args.action == "diff":
        d = soc.soc_diff(json.loads(Path(args.spec).read_text()), json.loads(Path(args.other).read_text()))
        _emit(args, d, "\n".join(d["summary"]) or "no semantic changes")
        return 0
    if args.action == "variants":
        import yaml
        raw = yaml.safe_load(Path(args.spec).read_text())
        vs = {k: v.get("description", "") for k, v in sorted(raw.get("variants", {}).items())}
        _emit(args, vs, "\n".join(f"{k}: {v}" for k, v in vs.items()))
        return 0
    if args.action in ("perf", "what-if") and (args.sweep or args.action == "what-if"):
        from .socwhatif import what_if
        res = what_if(args.spec, args.sweep, args.set, args.variant)
        _emit(args, res, "\n".join(res["summary"]))
        return 0 if res["ok"] else 1
    base = json.loads(Path(args.baseline).read_text()) if args.baseline else None
    t0 = time.perf_counter()
    r = soc.build(args.spec, args.set, args.variant, args.allow_override, base, emit=args.action == "compile",
                  cache_dir=args.out if args.action == "compile" and args.out and not args.dry_run and not getattr(args, "no_cache", False) else None)
    t_build = time.perf_counter() - t0
    fs = r["findings"]
    if args.action == "perf" and "perf" in r:
        _emit(args, {"ok": r["ok"], "perf": r["perf"], "sizing": {k: v for k, v in r["sizing"].items() if k not in ("explain", "findings")}, "findings": _fd(fs)},
              _perf_human(r["perf"]) + "\n" + "\n".join(f"{f.code}: {f.message}" for f in fs))
        return 0 if r["ok"] else 1
    if args.action == "explain" and "explain" in r:
        ex = [e for e in r["explain"] if not args.item or e["item"].startswith(args.item)]
        _emit(args, {"ok": r["ok"], "explain": ex, "findings": _fd(fs)}, "\n".join(f"{e['item']} = {e['value']}  [{e['binding']}]  {e['reason']}" for e in ex))
        return 0 if r["ok"] else 1
    if args.action == "query" and "model" in r and r["model"] is not None and "perf" in r:
        from .socquery import query
        q = query(r, args.what, args.master, args.block, args.addr)
        _emit(args, q, json.dumps(q, indent=1, default=str))
        return 0 if q.get("ok", True) else 1
    if args.action in ("validate", "perf", "explain", "query") or not r["ok"]:
        _emit(args, {"ok": r["ok"], "findings": _fd(fs)}, "OK" if r["ok"] else "\n".join(f"{f.code} {f.path}: {f.message} -- fix: {f.fix}" for f in fs))
        return 0 if r["ok"] else 1
    if args.dry_run:
        _emit(args, {"ok": True, "dry_run": True, "out": args.out, "would_write": _would_write(r["files"], args.out), "findings": _fd(fs),
                     "timing": {"build_s": round(t_build, 4)}}, f"dry run: {len(r['files'])} files would be generated in {args.out}; nothing written")
        return 0
    if not args.out:
        _emit(args, {"ok": False, "findings": [{"code": "FC002", "message": "compile needs -o/--out (or --dry-run)"}]}, "compile needs -o/--out (or --dry-run)")
        return 2
    written, _ = write_all(r["files"], args.out)
    bc = r.get("build_cache")
    if bc:
        soc.save_cache(args.out, bc)
    inc = {"rebuilt": len(bc["rebuilt"]), "cached": len(bc["cached"]), "rebuilt_artifacts": bc["rebuilt"]} if bc else None
    lr = soc_lint(args.out, f"{r['model']['chip']}_fabric") if args.lint else None
    ok = r["ok"] and not (lr and lr.get("ran") and lr["exit"] != 0)
    _emit(args, {"ok": ok, "out": args.out, "files": sorted(r["files"]), "written": written, "lint": lr,
                 "overrides": r["model"]["overrides"], "findings": _fd(fs), "bottleneck": r["perf"]["bottleneck"], "incremental": inc},
          f"{'OK' if ok else 'FAILED'}: {len(r['files'])} files, {len(written)} rewritten, overrides={len(r['model']['overrides'])}")
    return 0 if ok else 1


def _query_args(p):
    p.add_argument("--what", default="blocks", choices=["blocks", "registers", "reach", "paths", "bottleneck", "addr", "masters"])
    p.add_argument("--master")
    p.add_argument("--block")
    p.add_argument("--addr", help="addr: decode this address in --master's view")


def _is_soc(spec):
    import yaml
    try:
        raw = yaml.safe_load(Path(spec).read_text())
    except Exception:
        return False
    return isinstance(raw, dict) and "masters" in raw and "fabric_clock" in raw


def _soc_args(args):
    from types import SimpleNamespace
    return SimpleNamespace(action=args.cmd, spec=args.spec, other=None, out=getattr(args, "out", None), variant=None, allow_override=False,
                           baseline=None, set=args.set, lint=getattr(args, "lint", False), json=args.json, dry_run=getattr(args, "dry_run", False),
                           sweep=[], item=getattr(args, "cut", None), what="blocks", master=None, block=None, addr=None)


def _would_write(files, out):
    import hashlib
    res = []
    for k, v in sorted(files.items()):
        p = Path(out, k) if out else None
        state = "new" if not p or not p.exists() else ("unchanged" if p.read_text() == v else "changed")
        res.append({"path": k, "bytes": len(v.encode()), "sha256": hashlib.sha256(v.encode()).hexdigest()[:16], "state": state})
    return res


def _perf_human(perf):
    L = [f"bottleneck: {perf['bottleneck']['component']} ({perf['bottleneck']['kind']}): {perf['bottleneck']['constraint']}",
         f"boot: {perf['boot']['time_us']} us bound by {perf['boot']['bound_by']}"]
    for n, x in perf["masters"].items():
        L.append(f"{n}: offered {x['offered_mops']} Mops achieved {x['achieved_mops']} OT {x['ot_occupancy_mean']}/{x['ot_depth']} p99 worst {x['p99_worst_ps']} ps")
    return "\n".join(L)


def rdl_main(args):
    import yaml
    from .rdl import import_rdl
    from . import soc
    b, fs = import_rdl(args.rdl, args.top)
    if b is not None:
        import jsonschema
        reg_schema = soc.SCHEMA["$defs"]["register"]
        for r in b["registers"]:
            for e in jsonschema.Draft202012Validator(reg_schema).iter_errors(r):
                fs.append(Finding("FC706", "error", r["name"], f"imported register not schema-valid: {e.message}", "Report this importer bug.", ""))
    ok = b is not None and not has_errors(fs)
    out = {"ok": ok, "block": b, "findings": _fd(fs)}
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
    elif ok:
        print(yaml.safe_dump({"name": b["name"], "registers": b["registers"]}, sort_keys=False), end="")
    else:
        print("\n".join(f"{f.code} {f.path}: {f.message}" for f in fs))
    return 0 if ok else 1
