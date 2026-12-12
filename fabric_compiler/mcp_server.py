"""MCP server (AGT-5): 'fabric mcp' speaks the Model Context Protocol over stdio (JSON-RPC 2.0,
one JSON message per line). Zero third-party dependencies.

Every tool runs the same code path as the CLI with --json (cli.main in-process, stdout captured), so an
agent gets exactly the JSON the CLI prints: same keys, same finding codes, same ok flag.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

from . import VERSION

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "strata", "title": "Strata", "version": VERSION}

_S = {"type": "string"}
_SETS = {"type": "array", "items": {"type": "string"}, "description": "spec overrides KEY=VALUE, e.g. masters.cpu.ot_depth=4 (same as --set)"}
_SPEC = {"type": "string", "description": "path to a *.fab.yaml spec (SoC fabric) or Phase 0 spec"}
_VAR = {"type": "string", "description": "variant overlay name declared in the spec"}


def _tool(name, title, desc, props, required, ro=True):
    return {"name": name, "title": title, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": required, "additionalProperties": False},
            "annotations": {"readOnlyHint": ro, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False}}


TOOLS = [
    _tool("fabric_validate", "Validate a spec", "Schema + semantic checks (overlap, reachability, frozen, power, CDC). Returns {ok, findings[]} with stable codes, JSON-pointer paths and fixes.",
          {"spec": _SPEC, "variant": _VAR, "set": _SETS}, ["spec"]),
    _tool("fabric_compile", "Compile a fabric", "Generate RTL, SVA, SDC, C headers, Python/cocotb models, docs, IR, perf, explain, viewer.html, topology.dot/.mmd. Use dry_run to see what would be written without touching disk.",
          {"spec": _SPEC, "out": {"type": "string", "description": "output directory (required unless dry_run)"}, "dry_run": {"type": "boolean"}, "variant": _VAR,
           "allow_override": {"type": "boolean", "description": "permit changes to frozen items; recorded in IR and diff"}, "baseline": {"type": "string", "description": "previous ir.json; frozen items must match"},
           "set": _SETS, "lint": {"type": "boolean", "description": "run verilator lint on the emitted RTL"}}, ["spec"], ro=False),
    _tool("fabric_query", "Query the compiled model", "Answer questions without emitting RTL: blocks, registers, reach, paths, bottleneck, addr decode, masters.",
          {"spec": _SPEC, "what": {"type": "string", "enum": ["blocks", "registers", "reach", "paths", "bottleneck", "addr", "masters"]}, "master": _S, "block": _S,
           "addr": {"type": "string", "description": "for what=addr: address in the master's view, e.g. 0x1004"}, "variant": _VAR, "set": _SETS}, ["spec"]),
    _tool("fabric_perf", "Performance model / what-if", "Pre-RTL performance model: per-path mean/p99, OT occupancy, HOL, CDC penalty, boot time, bottleneck. With sweep (or what_if=true) it recompiles per value and returns deltas vs the base spec.",
          {"spec": _SPEC, "sweep": {"type": "array", "items": _S, "description": "KEY=V1,V2,... e.g. masters.dma.ot_depth=2,4,8"}, "what_if": {"type": "boolean"}, "variant": _VAR, "set": _SETS}, ["spec"]),
    _tool("fabric_diff", "Semantic diff", "Semantic diff of two compiles. a/b are ir.json files or specs (specs are compiled in memory). Set review=true for the classified ABI/reachability/power/perf/frozen review.",
          {"a": _S, "b": _S, "review": {"type": "boolean"}, "variant_a": _VAR, "variant_b": _VAR}, ["a", "b"]),
    _tool("fabric_explain", "Explain decisions", "Why each OT depth, pipeline stage, link stage, bridge, CDC and the bottleneck, citing the binding constraint.",
          {"spec": _SPEC, "item": {"type": "string", "description": "prefix filter: ot_depth, link.tile, cdc, pipeline, bridge, bottleneck, boot"}, "variant": _VAR, "set": _SETS}, ["spec"]),
    _tool("fabric_rdl_import", "Import SystemRDL", "SystemRDL 2.0 -> schema-valid register definitions for a fabric block.",
          {"rdl": {"type": "string", "description": "path to .rdl"}, "top": {"type": "string", "description": "addrmap to elaborate"}}, ["rdl"]),
    _tool("fabric_schema", "JSON Schema", "The published JSON Schema for SoC fabric specs (soc=true, default) or Phase 0 specs.", {"soc": {"type": "boolean"}}, []),
    _tool("fabric_variants", "List variants", "Variant overlays declared in a spec with their descriptions.", {"spec": _SPEC}, ["spec"]),
    _tool("fabric_export_viewer", "Export offline viewer", "Write the self-contained offline HTML viewer (topology, address maps, perf heatmap, power, what-if/diff) plus optional DOT/Mermaid. No network access needed to open it.",
          {"spec": _SPEC, "out": {"type": "string", "description": "output .html path"}, "compare": {"type": "string", "description": "other spec or ir.json to diff against"},
           "compare_variant": _VAR, "variant": _VAR, "dot": _S, "mermaid": _S, "sweep": {"type": "array", "items": _S}, "set": _SETS}, ["spec", "out"], ro=False),
]
TOOL_NAMES = [t["name"] for t in TOOLS]


class ToolError(Exception):
    pass


def _cli(argv):
    from . import cli
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = cli.main(argv)
        except SystemExit as e:  # argparse errors
            rc = e.code if isinstance(e.code, int) else 2
    out = buf.getvalue().strip()
    try:
        return (json.loads(out) if out else None), rc
    except json.JSONDecodeError:
        raise ToolError(f"CLI did not return JSON (exit {rc}): {out[:300]}")


def _common(a, argv):
    if a.get("variant"):
        argv += ["--variant", a["variant"]]
    for s in a.get("set") or []:
        argv += ["--set", s]
    return argv


def _is_soc(spec):
    from .cli import _is_soc
    return _is_soc(spec)


def _need(a, *keys):
    for k in keys:
        if not a.get(k):
            raise ToolError(f"missing required argument '{k}'")
    if "spec" in keys and not Path(a["spec"]).exists():
        raise ToolError(f"spec not found: {a['spec']}")


def _ir_path(p, variant, tmp):
    if str(p).endswith(".json"):
        return p
    from .soc import build
    r = build(p, (), variant, False, None, emit=False)
    if r.get("model") is None:
        raise ToolError(f"{p} does not elaborate: " + "; ".join(f"{f.code} {f.message}" for f in r["findings"])[:400])
    q = Path(tmp, Path(p).name + (f".{variant}" if variant else "") + ".ir.json")
    q.write_text(json.dumps(r["model"], indent=2, sort_keys=True, default=str) + "\n")
    return str(q)


def _roots():
    """Folders the server may write into: FC_MCP_ROOT (os.pathsep-separated), else the current directory."""
    raw = os.environ.get("FC_MCP_ROOT")
    parts = [p for p in raw.split(os.pathsep) if p] if raw else [os.getcwd()]
    return [Path(p).expanduser().resolve() for p in parts]


def check_out_path(value, what="out"):
    """Return value when it resolves inside an allowed root, else raise ToolError (path traversal guard)."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ToolError(f"'{what}' must be a non-empty path string")
    p = Path(value).expanduser()
    if ".." in p.parts:
        raise ToolError(f"'{what}' path {value!r} contains '..': path traversal is not allowed")
    r = p.resolve()
    roots = _roots()
    if not any(r.is_relative_to(root) for root in roots):
        raise ToolError(f"'{what}' path {value!r} is outside the allowed folder(s) {[str(x) for x in roots]}; "
                        "set FC_MCP_ROOT to allow another folder")
    return value


_OUT_KEYS = ("out", "dot", "mermaid")   # arguments that name files or folders the server writes


def call_tool(name, a):
    """Run one tool; returns (payload, rc). payload is exactly what 'fabric ... --json' prints."""
    a = a or {}
    if name in ("fabric_compile", "fabric_export_viewer"):
        for k in _OUT_KEYS:
            if a.get(k):
                check_out_path(a[k], k)
    if name == "fabric_validate":
        _need(a, "spec")
        return _cli(_common(a, ["soc", "validate", a["spec"], "--json"]) if _is_soc(a["spec"]) else ["validate", a["spec"], "--json"] + sum((["--set", s] for s in a.get("set") or []), []))
    if name == "fabric_compile":
        _need(a, "spec")
        if not _is_soc(a["spec"]):
            argv = ["compile", a["spec"], "--json", "-o", a.get("out") or "/dev/null/unused"] + (["--dry-run"] if a.get("dry_run") else []) + (["--lint"] if a.get("lint") else [])
            return _cli(argv + sum((["--set", s] for s in a.get("set") or []), []))
        argv = ["soc", "compile", a["spec"], "--json"]
        if a.get("out"):
            argv += ["-o", a["out"]]
        for flag, key in (("--dry-run", "dry_run"), ("--allow-override", "allow_override"), ("--lint", "lint")):
            if a.get(key):
                argv.append(flag)
        if a.get("baseline"):
            argv += ["--baseline", a["baseline"]]
        return _cli(_common(a, argv))
    if name == "fabric_query":
        _need(a, "spec")
        argv = ["query", a["spec"], "--json", "--what", a.get("what") or "blocks"]
        for k in ("master", "block", "addr"):
            if a.get(k):
                argv += [f"--{k}", str(a[k])]
        return _cli(_common(a, argv))
    if name == "fabric_perf":
        _need(a, "spec")
        argv = ["soc", "what-if" if a.get("what_if") and not a.get("sweep") else "perf", a["spec"], "--json"]
        for s in a.get("sweep") or []:
            argv += ["--sweep", s]
        return _cli(_common(a, argv))
    if name == "fabric_diff":
        _need(a, "a", "b")
        with tempfile.TemporaryDirectory() as tmp:
            pa, pb = _ir_path(a["a"], a.get("variant_a"), tmp), _ir_path(a["b"], a.get("variant_b"), tmp)
            if a.get("review"):
                from .viewer import semantic_review
                A, B = json.loads(Path(pa).read_text()), json.loads(Path(pb).read_text())
                return semantic_review(A, B, None, None, Path(a["a"]).name, Path(a["b"]).name), 0
            return _cli(["diff", pa, pb, "--json"])
    if name == "fabric_explain":
        _need(a, "spec")
        argv = ["soc", "explain", a["spec"], "--json"] if _is_soc(a["spec"]) else ["explain", a["spec"], "--json"]
        if a.get("item"):
            argv += ["--item" if _is_soc(a["spec"]) else "--cut", a["item"]]
        return _cli(_common(a, argv) if _is_soc(a["spec"]) else argv)
    if name == "fabric_rdl_import":
        _need(a, "rdl")
        return _cli(["rdl-import", a["rdl"], "--json"] + (["--top", a["top"]] if a.get("top") else []))
    if name == "fabric_schema":
        return _cli(["schema", "--json"] + (["--soc"] if a.get("soc", True) else []))
    if name == "fabric_variants":
        _need(a, "spec")
        return _cli(["variants", a["spec"], "--json"])
    if name == "fabric_export_viewer":
        _need(a, "spec", "out")
        argv = ["viewer", a["spec"], "-o", a["out"], "--json"]
        for k in ("compare", "compare_variant", "variant", "dot", "mermaid"):
            if a.get(k):
                argv += ["--" + k.replace("_", "-"), a[k]]
        for s in a.get("sweep") or []:
            argv += ["--sweep", s]
        for s in a.get("set") or []:
            argv += ["--set", s]
        return _cli(argv)
    raise KeyError(name)


def _ok(i, result):
    return {"jsonrpc": "2.0", "id": i, "result": result}


def _err(i, code, msg, data=None):
    e = {"code": code, "message": msg}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": i, "error": e}


def handle(msg, state):
    """One JSON-RPC message -> response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    i, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    is_note = "id" not in msg
    if method == "initialize":
        v = params.get("protocolVersion")
        state["initialized"] = True
        return _ok(i, {"protocolVersion": v if v in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0], "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": SERVER_INFO,
                       "instructions": "Register/control fabric compiler. Validate with fabric_validate, iterate with fabric_perf/fabric_explain, compile with fabric_compile (dry_run first), review with fabric_diff review=true. Results are the same JSON as the CLI --json. See docs/AGENT_SKILL.md."})
    if method.startswith("notifications/"):
        return None
    if method == "ping":
        return _ok(i, {})
    if method == "tools/list":
        return _ok(i, {"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOL_NAMES:
            return _err(i, -32602, f"Unknown tool: {name}")
        if not isinstance(args, dict):
            return _err(i, -32602, "arguments must be an object")
        try:
            payload, rc = call_tool(name, args)
        except ToolError as e:
            return _ok(i, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        except Exception as e:  # report, never crash the server
            return _ok(i, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}\n" + traceback.format_exc(limit=3)}], "isError": True})
        text = json.dumps(payload, indent=2, sort_keys=True, default=str)
        res = {"content": [{"type": "text", "text": text}], "isError": False}
        if isinstance(payload, dict):
            res["structuredContent"] = json.loads(text)
        else:
            res["structuredContent"] = {"result": json.loads(text)}
        return _ok(i, res)
    if is_note:
        return None
    return _err(i, -32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    state = {}
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            resp = _err(None, -32700, f"Parse error: {e}")
        else:
            resp = handle(msg, state)
        if resp is not None:
            stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
            stdout.flush()
    return 0
