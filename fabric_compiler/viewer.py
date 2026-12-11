"""Offline HTML viewer (VIS-1..VIS-10) plus Graphviz DOT / Mermaid exports (VIS-8).

The viewer is ONE self-contained HTML file: inline CSS, inline vanilla JS and the compiled model
(IR, perf, explain, findings, semantic diffs) embedded as JSON. It makes no network requests, loads
no fonts, scripts or stylesheets, and works from file:// so private register maps never leave the
machine. Output is deterministic: same inputs and tool version -> byte-identical files (AGT-6).
"""
import json
import re
import time
from pathlib import Path

from . import VERSION

TEMPLATE = Path(__file__).with_name("viewer_template.html")
SVG_NS = "http://www.w3.org/2000/svg"  # XML namespace identifier for createElementNS, never fetched

# Anything that could make the browser reach the network or load an outside resource.
_EXTERNAL = [
    (re.compile(r"<script[^>]*\bsrc\s*=", re.I), "script src"),
    (re.compile(r"<link\b[^>]*\bhref\s*=", re.I), "link href"),
    (re.compile(r"<(img|iframe|embed|object|source|audio|video)\b[^>]*\b(src|data)\s*=", re.I), "embedded resource"),
    (re.compile(r"@import", re.I), "css @import"),
    (re.compile(r"url\(\s*['\"]?(https?:|//)", re.I), "css url()"),
    (re.compile(r"\bfetch\s*\(", re.I), "fetch()"),
    (re.compile(r"XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts", re.I), "network API"),
    (re.compile(r"(https?:)?//[a-z0-9.-]+\.[a-z]{2,}/", re.I), "URL"),
]


def external_refs(html):
    """List every external reference / network call in the viewer HTML (VIS-1). Must be empty."""
    body = html.replace(SVG_NS, "")
    out = []
    for rx, kind in _EXTERNAL:
        for m in rx.finditer(body):
            out.append({"kind": kind, "at": m.start(), "text": body[max(0, m.start() - 20):m.end() + 40]})
    return out


# ---------------------------------------------------------------- model digests

def families(M):
    """Collapse instance arrays (tile0..tileN-1) into one family record (VIS-10)."""
    fam = {}
    for b in M["blocks"]:
        f = fam.get(b["family"])
        if f is None:
            f = fam[b["family"]] = {"name": b["family"], "instances": [], "base": b["base"], "span": b["span"], "clock": b["clock"],
                                    "power_domain": b["power_domain"], "async": b["async"], "frozen": b["frozen"],
                                    "regs": b["regs"], "rdl": b.get("rdl"), "link_stages": 0}
            for k in ("kind", "memory", "size", "csr_module", "id_rom", "irq", "pmu", "perfmon", "block_ot"):   # Phase 5A/5B
                if b.get(k):
                    f[k] = b[k]
            if b.get("array"):
                f["array"] = {k: b["array"][k] for k in ("name", "sub", "offset", "stride", "count", "base")}
        f["instances"].append({"name": b["name"], "base": b["base"], "link_stages": b.get("link_stages", 0)})
        f["link_stages"] = max(f["link_stages"], b.get("link_stages", 0))
        f["frozen"] = f["frozen"] or b["frozen"]
    for f in fam.values():
        f["count"] = len(f["instances"])
        f["stride"] = f["instances"][1]["base"] - f["instances"][0]["base"] if f["count"] > 1 else 0
        f["base"] = min(i["base"] for i in f["instances"])
        x = [c for c in M.get("crossings", []) if c["block"] in {i["name"] for i in f["instances"]}]
        f["cdc"] = x[0] if x else None
        pd = M["power_domains"].get(f["power_domain"], {})
        f["isolation"] = pd.get("iso_mode") if pd.get("switchable") else None
    return list(fam.values())


def _perm_summary(perms):
    perms = sorted(set(perms))
    return perms[0] if len(perms) == 1 else "+".join(perms)


def reach(M):
    """master -> family -> permission summary ('NONE' when unreachable)."""
    fam_of = {b["name"]: b["family"] for b in M["blocks"]}
    fams = sorted({b["family"] for b in M["blocks"]}, key=lambda f: [b["family"] for b in M["blocks"]].index(f))
    out = {}
    for m in M["masters"]:
        acc = {}
        for v in m["map"]:
            acc.setdefault(fam_of.get(v["block"], v["block"]), []).append(v["perm"])
        out[m["name"]] = {f: (_perm_summary(acc[f]) if f in acc else "NONE") for f in fams}
    return out


def _regs(b):
    from .socout import registers
    return registers(b)


def _slim_ir(M):
    ir = json.loads(json.dumps(M, default=str))
    for b in ir["blocks"]:
        if isinstance(b.get("registers"), list):
            b["registers"] = len(b["registers"])
    return ir


# ---------------------------------------------------------------- semantic review (AGT-10 / VIS-7)

_PERM_RANK = {"NONE": 0, "RO": 1, "WO": 1, "RW": 2}


def semantic_review(a, b, ma=None, mb=None, label_a="A", label_b="B"):
    """Meaning-level diff of two IRs: ABI, reachability, power, perf and frozen overrides, each change classed."""
    from .soc import soc_diff
    from .socwhatif import _delta
    raw = soc_diff(a, b)
    A = {x["name"]: x for x in a.get("blocks", [])}
    B = {x["name"]: x for x in b.get("blocks", [])}
    abi = []
    for n in sorted(set(A) - set(B)):
        abi.append({"block": n, "change": "removed", "detail": f"was at 0x{A[n]['base']:x}", "breaking": True})
    for n in sorted(set(B) - set(A)):
        abi.append({"block": n, "change": "added", "detail": f"at 0x{B[n]['base']:x}", "breaking": False})
    for n in sorted(set(A) & set(B)):
        x, y = A[n], B[n]
        if x["base"] != y["base"]:
            abi.append({"block": n, "change": "moved", "detail": f"0x{x['base']:x} -> 0x{y['base']:x}", "breaking": True, "frozen": bool(x.get("frozen"))})
        if x["span"] != y["span"]:
            abi.append({"block": n, "change": "resized", "detail": f"span 0x{x['span']:x} -> 0x{y['span']:x}", "breaking": y["span"] < x["span"]})
        ra = {r["name"]: r for r in _regs(x)}
        rb = {r["name"]: r for r in _regs(y)}
        for r in sorted(set(ra) - set(rb)):
            abi.append({"block": n, "change": "register removed", "detail": r, "breaking": True})
        for r in sorted(set(rb) - set(ra)):
            abi.append({"block": n, "change": "register added", "detail": r, "breaking": False})
        for r in sorted(set(ra) & set(rb)):
            for k in ("offset", "reset", "fields"):
                if ra[r].get(k) != rb[r].get(k):
                    abi.append({"block": n, "change": f"register {k} changed", "detail": r, "breaking": k != "reset"})
        if x.get("clock") != y.get("clock"):
            abi.append({"block": n, "change": "clock moved", "detail": f"{x.get('clock')} -> {y.get('clock')}", "breaking": False})
    ra_, rb_ = reach(a), reach(b)
    reachability = []
    for m in sorted(set(ra_) | set(rb_)):
        fa, fb = ra_.get(m, {}), rb_.get(m, {})
        for f in sorted(set(fa) | set(fb)):
            p, q = fa.get(f, "NONE"), fb.get(f, "NONE")
            if p != q:
                kind = "widened" if _PERM_RANK.get(q, 1) > _PERM_RANK.get(p, 1) else "narrowed" if _PERM_RANK.get(q, 1) < _PERM_RANK.get(p, 1) else "changed"
                reachability.append({"master": m, "block": f, "from": p, "to": q, "kind": kind,
                                     "note": "new access path: security review" if kind == "widened" else "software that used this access breaks" if kind == "narrowed" else "access type changed"})
        if m in ra_ and m in rb_:
            ma_ = next(x for x in a["masters"] if x["name"] == m)
            mb_ = next(x for x in b["masters"] if x["name"] == m)
            if ma_.get("base_offset") != mb_.get("base_offset"):
                reachability.append({"master": m, "block": "*", "from": hex(ma_.get("base_offset", 0)), "to": hex(mb_.get("base_offset", 0)),
                                     "kind": "rebased", "note": "every address in this view moves"})
    power = []
    pa, pb = a.get("power_domains", {}), b.get("power_domains", {})
    for d in sorted(set(pa) | set(pb)):
        if pa.get(d) != pb.get(d):
            if d not in pb or d not in pa:
                power.append({"domain": d, "change": "removed" if d not in pb else "added"})
            else:
                for k in sorted(set(pa[d]) | set(pb[d])):
                    if pa[d].get(k) != pb[d].get(k):
                        power.append({"domain": d, "change": k, "from": pa[d].get(k), "to": pb[d].get(k)})
    for n in sorted(set(A) & set(B)):
        if A[n].get("power_domain") != B[n].get("power_domain"):
            power.append({"domain": B[n].get("power_domain"), "change": "block moved domain", "block": n, "from": A[n].get("power_domain"), "to": B[n].get("power_domain")})
    frozen = [c for c in raw["changes"] if c.get("frozen") or c["op"] == "override"]
    perf = {"a": ma, "b": mb, "delta": _delta(ma, mb) if ma and mb else None}
    return {"a": label_a, "b": label_b, "changes": raw["changes"], "summary": raw["summary"], "abi": abi, "reachability": reachability,
            "power": power, "frozen_overrides": frozen, "perf": perf,
            "counts": {"changes": len(raw["changes"]), "abi_breaking": sum(1 for x in abi if x["breaking"]), "reach_widened": sum(1 for x in reachability if x["kind"] == "widened"),
                       "power": len(power), "frozen_overrides": len(frozen)}}


# ---------------------------------------------------------------- bundle + HTML

def _metrics(r):
    from .socwhatif import _metrics as m
    return m(r)


def bundle(r, label, compares=(), sweep=None):
    """Everything the viewer shows, as plain JSON. r is a soc.build() result."""
    M = r["model"]
    fams = families(M)
    regs = {}
    for f in fams:
        b = next(x for x in M["blocks"] if x["name"] == f["instances"][0]["name"])
        regs[f["name"]] = _regs(b)
    perf = {k: v for k, v in r["perf"].items() if k != "findings"}
    sizing = {k: v for k, v in r["sizing"].items() if k not in ("explain", "findings")}
    return {"tool": {"name": "fabric-compiler", "version": VERSION}, "label": label, "ir": _slim_ir(M), "families": fams, "registers": regs,
            "reach": reach(M), "perf": perf, "sizing": sizing, "explain": r["explain"],
            "findings": [f.to_dict() for f in r["findings"]], "compares": list(compares), "sweep": sweep}


def _ir_of(r):
    return json.loads(json.dumps(r["model"], default=str))


def variant_compares(spec, r, sets=()):
    """Base vs every declared variant (VIS-5/VIS-7 inside one file)."""
    import yaml
    from .soc import build
    raw = yaml.safe_load(Path(spec).read_text()) or {}
    out = []
    for v, body in sorted((raw.get("variants") or {}).items()):
        rv = build(spec, sets, v, False, None, emit=False)
        item = {"name": f"variant:{v}", "description": (body or {}).get("description", ""), "ok": rv["ok"],
                "findings": [f.to_dict() for f in rv["findings"] if f.severity == "error"]}
        if rv.get("model") is not None and "perf" in rv:
            item["review"] = semantic_review(_ir_of(r), _ir_of(rv), _metrics(r), _metrics(rv), r["model"]["chip"], v)
        out.append(item)
    return out


def render_html(data):
    js = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    js = js.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    t = TEMPLATE.read_text()
    title = f"{data['ir']['chip']}{' / ' + data['ir']['variant'] if data['ir'].get('variant') else ''} fabric viewer"
    out = t.replace("__TITLE__", title).replace("__DATA__", js)
    from .splitters import inject_viewer   # Phase 8: partition tree tab (only when partitions: is used)
    return inject_viewer(out, data)


# ---------------------------------------------------------------- DOT / Mermaid (VIS-8)

NL = "\\n"  # DOT newline escape


def _id(s):
    return re.sub(r"[^A-Za-z0-9_]", "_", s)


def _fam_label(f):
    n = f"{f['name']}[0..{f['count'] - 1}]" if f["count"] > 1 else f["name"]
    bits = [n, f"0x{f['base']:x}" + (f" stride 0x{f['stride']:x}" if f["count"] > 1 else ""), f"clk {f['clock']}"]
    if f["frozen"]:
        bits.append("frozen")
    return bits


def to_dot(M):
    fams = families(M)
    fc = M["clocks"][M["fabric_clock"]]
    L = [f"digraph {_id(M['chip'])} {{", "  rankdir=LR;", '  graph [fontname="Helvetica", fontsize=11];',
         '  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10, fillcolor="#eef2ff"];',
         '  edge [fontname="Helvetica", fontsize=9];', '  subgraph cluster_masters { label="masters"; style=rounded;']
    for m in M["masters"]:
        L.append(f'    m_{_id(m["name"])} [label="{m["name"]}\\n{m["bus"]} OT {m["ot_depth"]}\\nview base 0x{m["base_offset"]:x}", fillcolor="#e0f2fe"];')
    L.append("  }")
    L.append(f'  fabric [label="fabric core\\n{fc["freq_mhz"]:g} MHz {M["arbitration"]}\\norder FIFO {M["order_depth"]}", shape=box3d, fillcolor="#fef3c7"];')
    pds = M["power_domains"]
    for d in sorted({f["power_domain"] for f in fams}):
        pd = pds.get(d, {"switchable": False})
        sw = pd.get("switchable")
        lab = f"{d} (switchable, iso={pd.get('iso_mode')})" if sw else f"{d} (always-on)"
        L.append(f'  subgraph cluster_pd_{_id(d)} {{ label="{lab}"; style="{"dashed" if sw else "rounded"}";')
        for f in [x for x in fams if x["power_domain"] == d]:
            L.append(f'    b_{_id(f["name"])} [label="{NL.join(_fam_label(f))}"{", shape=box3d" if f["count"] > 1 else ""}];')
        L.append("  }")
    for m in M["masters"]:
        L.append(f'  m_{_id(m["name"])} -> fabric;')
    if M.get("partitions"):   # Phase 8: fabric -> root splitter -> ... -> blocks (declared physical hierarchy)
        from .splitters import dot_lines
        L += dot_lines(M, _id)
        fams = []
    for f in fams:
        lab = []
        if f["link_stages"]:
            lab.append(f"{f['link_stages']} link stage(s)")
        if f["cdc"]:
            lab.append(f"CDC {f['cdc']['from']}->{f['cdc']['to']}")
        if f["isolation"]:
            lab.append(f"ISO {f['isolation']}")
        L.append(f'  fabric -> b_{_id(f["name"])}' + (f' [label="{NL.join(lab)}"]' if lab else "") + ";")
    L.append("}")
    return "\n".join(L) + "\n"


def to_mermaid(M):
    fams = families(M)
    fc = M["clocks"][M["fabric_clock"]]
    q = lambda s: s.replace('"', "'")
    L = ["flowchart LR", '  subgraph masters["masters"]']
    for m in M["masters"]:
        L.append(f'    m_{_id(m["name"])}["{q(m["name"])}<br/>{m["bus"]} OT {m["ot_depth"]}"]')
    L.append("  end")
    L.append(f'  fabric[["fabric core<br/>{fc["freq_mhz"]:g} MHz {M["arbitration"]}<br/>order FIFO {M["order_depth"]}"]]')
    pds = M["power_domains"]
    for d in sorted({f["power_domain"] for f in fams}):
        pd = pds.get(d, {"switchable": False})
        lab = f"{d} switchable iso={pd.get('iso_mode')}" if pd.get("switchable") else f"{d} always-on"
        L.append(f'  subgraph pd_{_id(d)}["{lab}"]')
        for f in [x for x in fams if x["power_domain"] == d]:
            L.append(f'    b_{_id(f["name"])}["{"<br/>".join(q(s) for s in _fam_label(f))}"]')
        L.append("  end")
    for m in M["masters"]:
        L.append(f"  m_{_id(m['name'])} --> fabric")
    if M.get("partitions"):
        from .splitters import mermaid_lines
        L += mermaid_lines(M, _id)
    for f in (fams if not M.get("partitions") else []):
        lab = []
        if f["link_stages"]:
            lab.append(f"{f['link_stages']} stg")
        if f["cdc"]:
            lab.append("CDC")
        if f["isolation"]:
            lab.append(f"ISO {f['isolation']}")
        L.append(f"  fabric -->{'|' + ' '.join(lab) + '|' if lab else ''} b_{_id(f['name'])}")
    for d in sorted({f["power_domain"] for f in fams}):
        if pds.get(d, {}).get("switchable"):
            L.append(f"  style pd_{_id(d)} stroke-dasharray: 5 5")
    return "\n".join(L) + "\n"


def compile_files(r, spec=None, sets=()):
    """Files 'fabric soc compile' adds: viewer.html, topology.dot, topology.mmd."""
    M = r["model"]
    comps = variant_compares(spec, r, sets) if spec and not M.get("variant") else []
    data = bundle(r, M["chip"] + (f" / {M['variant']}" if M.get("variant") else ""), comps)
    return {"viewer.html": render_html(data), "topology.dot": to_dot(M), "topology.mmd": to_mermaid(M)}


def build_viewer(spec, out, compare=None, compare_variant=None, variant=None, sets=(), allow_override=False, dot=None, mermaid=None,
                 sweep=(), include_variants=True):
    """'fabric viewer' / MCP fabric_export_viewer. Returns the CLI JSON result."""
    from .soc import build
    t0 = time.perf_counter()
    r = build(spec, sets, variant, allow_override, None, emit=False)
    if not r["ok"] or "perf" not in r:
        return {"ok": False, "findings": [f.to_dict() for f in r["findings"]]}
    comps = []
    if compare or compare_variant:
        if compare_variant:
            rb = build(spec, sets, compare_variant, allow_override, None, emit=False)
            lb = f"variant:{compare_variant}"
        elif str(compare).endswith(".json"):
            irb = json.loads(Path(compare).read_text())
            rb, lb = {"ok": True, "model": irb, "findings": []}, Path(compare).name
        else:
            rb = build(compare, sets, None, allow_override, None, emit=False)
            lb = Path(compare).name
        if rb.get("model") is None:
            return {"ok": False, "findings": [f.to_dict() for f in rb["findings"]], "error": "compare target did not elaborate"}
        mb = _metrics(rb) if "perf" in rb else None
        comps.append({"name": f"compare:{lb}", "description": f"{Path(spec).name} vs {lb}", "ok": rb["ok"],
                      "findings": [f.to_dict() for f in rb["findings"] if f.severity == "error"],
                      "review": semantic_review(_ir_of(r), _ir_of(rb), _metrics(r), mb, Path(spec).name, lb)})
    if include_variants and not variant:
        comps += variant_compares(spec, r, sets)
    sw = None
    if sweep:
        from .socwhatif import what_if
        sw = what_if(spec, list(sweep), sets, variant)
    M = r["model"]
    data = bundle(r, Path(spec).name + (f" / {variant}" if variant else ""), comps, sw)
    html = render_html(data)
    t_build = time.perf_counter() - t0
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(html)
    res = {"ok": True, "out": str(out), "bytes": len(html.encode()), "external_refs": external_refs(html), "compares": [c["name"] for c in comps],
           "families": len(data["families"]), "blocks": len(M["blocks"]), "masters": len(M["masters"]), "timing": {"build_s": round(t_build, 4)}}
    if dot:
        Path(dot).write_text(to_dot(M))
        res["dot"] = str(dot)
    if mermaid:
        Path(mermaid).write_text(to_mermaid(M))
        res["mermaid"] = str(mermaid)
    return res
