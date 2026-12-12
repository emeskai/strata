"""Phase 4: MCP server (AGT-5), offline HTML viewer (VIS-1..10), DOT/Mermaid (VIS-8), semantic review (AGT-10/VIS-7)."""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FAB = str(ROOT / "bin" / "fabric")
SOC4 = str(ROOT / "examples/soc4/soc4.fab.yaml")
SOC64 = str(ROOT / "examples/soc64/soc64.fab.yaml")

from fabric_compiler import viewer  # noqa: E402
from fabric_compiler.soc import build  # noqa: E402

NO_RDL = importlib.util.find_spec("systemrdl") is None


def _guard(obj):
    """Skip when a command needs SystemRDL (soc64, *_rdl specs, .rdl files) and systemrdl-compiler is missing.
    The CLI and MCP server run in a subprocess here, so the in-process patch in conftest.py does not reach them."""
    if NO_RDL and re.search(r"soc64|_rdl|\.rdl", json.dumps(obj)):
        pytest.skip("systemrdl-compiler is not installed")


def cli_json(*args):
    _guard(args)
    p = subprocess.run([FAB, *args, "--json"], capture_output=True, text=True, cwd=ROOT)
    return p.returncode, json.loads(p.stdout)


class MCP:
    def __init__(self):
        self.p = subprocess.Popen([FAB, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT)
        self.n = 0

    def raw(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def send(self, method, params=None, note=False):
        _guard(params)
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if note:
            self.p.stdin.write(json.dumps(msg) + "\n")
            self.p.stdin.flush()
            return None
        self.n += 1
        msg["id"] = self.n
        r = self.raw(json.dumps(msg))
        assert r["jsonrpc"] == "2.0" and r["id"] == self.n
        return r

    def call(self, name, **args):
        r = self.send("tools/call", {"name": name, "arguments": args})
        assert "result" in r, r
        return r["result"]

    def close(self):
        self.p.stdin.close()
        rc = self.p.wait(timeout=30)
        return rc


@pytest.fixture(scope="module")
def mcp():
    m = MCP()
    r = m.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}})
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert r["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert r["result"]["serverInfo"]["name"] == "strata"
    m.send("notifications/initialized", note=True)
    yield m
    assert m.close() == 0


EXPECTED_TOOLS = {"fabric_validate", "fabric_compile", "fabric_query", "fabric_perf", "fabric_diff", "fabric_explain", "fabric_rdl_import",
                  "fabric_schema", "fabric_variants", "fabric_export_viewer"}


def test_mcp_tools_list(mcp):
    tools = mcp.send("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED_TOOLS
    for t in tools:
        s = t["inputSchema"]
        assert s["type"] == "object" and set(s["required"]) <= set(s["properties"]) and t["description"]


def test_mcp_ping_and_protocol_errors(mcp):
    assert mcp.send("ping")["result"] == {}
    assert mcp.send("no/such")["error"]["code"] == -32601
    assert mcp.raw("{not json")["error"]["code"] == -32700
    assert mcp.raw(json.dumps({"id": 99, "method": "ping"}))["error"]["code"] == -32600
    assert mcp.send("tools/call", {"name": "nope", "arguments": {}})["error"]["code"] == -32602
    r = mcp.call("fabric_validate")
    assert r["isError"] and "spec" in r["content"][0]["text"]
    r = mcp.call("fabric_validate", spec="/nonexistent.fab.yaml")
    assert r["isError"]


def test_mcp_old_protocol_version_negotiated():
    m = MCP()
    r = m.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert r["result"]["protocolVersion"] == "2024-11-05"
    r = m.send("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert m.close() == 0


@pytest.mark.parametrize("spec", [SOC4, SOC64])
def test_mcp_same_json_as_cli(mcp, spec):
    pairs = [
        ("fabric_validate", {"spec": spec}, ["soc", "validate", spec]),
        ("fabric_query", {"spec": spec, "what": "reach"}, ["query", spec, "--what", "reach"]),
        ("fabric_query", {"spec": spec, "what": "bottleneck"}, ["query", spec, "--what", "bottleneck"]),
        ("fabric_explain", {"spec": spec, "item": "ot_depth"}, ["soc", "explain", spec, "--item", "ot_depth"]),
        ("fabric_perf", {"spec": spec}, ["soc", "perf", spec]),
        ("fabric_variants", {"spec": spec}, ["variants", spec]),
    ]
    for tool, args, argv in pairs:
        r = mcp.call(tool, **args)
        assert not r["isError"], (tool, r["content"][0]["text"][:300])
        _, cli = cli_json(*argv)
        assert r["structuredContent"] == cli, tool
        assert json.loads(r["content"][0]["text"]) == cli


def test_mcp_query_addr_and_perf_sweep(mcp):
    r = mcp.call("fabric_query", spec=SOC4, what="addr", master="mcu", addr="0x11004")["structuredContent"]
    _, cli = cli_json("query", SOC4, "--what", "addr", "--master", "mcu", "--addr", "0x11004")
    assert r == cli
    r = mcp.call("fabric_perf", spec=SOC64, sweep=["masters.dma.ot_depth=2,8"])["structuredContent"]
    assert [x["set"] for x in r["runs"]] == ["masters.dma.ot_depth=2", "masters.dma.ot_depth=8"]
    assert r["baseline"]["bottleneck"]
    r = mcp.call("fabric_perf", spec=SOC4, what_if=True)["structuredContent"]
    assert r["ok"] and "baseline" in r


def test_mcp_compile_dry_run_variant_override(mcp, tmp_path):
    r = mcp.call("fabric_compile", spec=SOC4, out=str(tmp_path / "o"), dry_run=True)["structuredContent"]
    assert r["ok"] and r["dry_run"] and not (tmp_path / "o").exists()
    paths = {w["path"] for w in r["would_write"]}
    assert {"viewer.html", "topology.dot", "topology.mmd", "ir.json"} <= paths
    bad = mcp.call("fabric_compile", spec=SOC4, out=str(tmp_path / "b"), variant="bad_secure_move")["structuredContent"]
    assert not bad["ok"] and any(f["code"].startswith("FC") for f in bad["findings"])
    ok = mcp.call("fabric_compile", spec=SOC4, out=str(tmp_path / "b"), variant="bad_secure_move", allow_override=True)["structuredContent"]
    assert ok["ok"] and ok["overrides"] and (tmp_path / "b" / "viewer.html").exists()
    r = mcp.call("fabric_compile", spec=SOC4, out=str(tmp_path / "c"), variant="lite")["structuredContent"]
    assert r["ok"] and "rtl/soc4_fabric.sv" in r["files"]


def test_mcp_diff_schema_rdl_viewer(mcp, tmp_path):
    d = mcp.call("fabric_diff", a=SOC4, b=SOC4, variant_b="lite")["structuredContent"]
    assert "removed block dsp" in d["summary"]
    rv = mcp.call("fabric_diff", a=SOC4, b=SOC4, variant_b="lite", review=True)["structuredContent"]
    assert rv["counts"]["abi_breaking"] >= 1 and any(x["block"] == "dsp" and x["change"] == "removed" for x in rv["abi"])
    s = mcp.call("fabric_schema")["structuredContent"]
    assert "masters" in s["properties"]
    rdl = sorted((ROOT / "examples/soc64/regs").glob("*.rdl"))[0]
    r = mcp.call("fabric_rdl_import", rdl=str(rdl))["structuredContent"]
    assert r["ok"] and r["block"]["registers"]
    out = tmp_path / "v.html"
    r = mcp.call("fabric_export_viewer", spec=SOC64, out=str(out), dot=str(tmp_path / "t.dot"), mermaid=str(tmp_path / "t.mmd"))["structuredContent"]
    assert r["ok"] and r["external_refs"] == [] and out.exists() and (tmp_path / "t.dot").exists()
    r = mcp.call("fabric_validate", spec=SOC4, set=["masters.host.ot_depth=0"])["structuredContent"]
    assert r["ok"] is False and r["findings"]


# ------------------------------------------------------------------ viewer

@pytest.fixture(scope="module")
def v64(tmp_path_factory):
    d = tmp_path_factory.mktemp("v64")
    t0 = time.perf_counter()
    rc, res = cli_json("viewer", SOC64, "-o", str(d / "v.html"), "--dot", str(d / "t.dot"), "--mermaid", str(d / "t.mmd"))
    res["_wall_s"] = time.perf_counter() - t0
    assert rc == 0, res
    return d, res


def test_viewer_soc64_fast_and_offline(v64):
    d, res = v64
    assert res["timing"]["build_s"] < 5.0 and res["_wall_s"] < 10.0  # VIS-10: generation, not just layout
    html = (d / "v.html").read_text()
    assert res["external_refs"] == [] == viewer.external_refs(html)
    assert not re.search(r"<script[^>]+src|<link[^>]+href|@import|\bfetch\(|https?://(?!www\.w3\.org/2000/svg)", html)
    assert "Content-Security-Policy" in html and "default-src 'none'" in html
    assert html.count("<script") == 2 and html.count("<style") == 1


def test_viewer_embeds_model_and_collapses_arrays(v64):
    d, _ = v64
    html = (d / "v.html").read_text()
    data = json.loads(re.search(r'<script type="application/json" id="fc-data">(.*?)</script>', html, re.S).group(1))
    fams = {f["name"]: f for f in data["families"]}
    assert fams["tilew"]["count"] == 32 and fams["tilee"]["count"] == 32 and len(fams) == 5
    assert data["ir"]["chip"] == "soc64" and len(data["ir"]["blocks"]) == 67
    assert set(data["reach"]) == {"cpu", "dma", "mcu", "debug"} and data["reach"]["dma"]["sysctrl"] == "NONE"
    assert data["reach"]["mcu"]["tilew"] == "RO" and data["reach"]["cpu"]["sysctrl"] == "RO+RW"
    assert data["perf"]["bottleneck"]["component"] and data["explain"] and data["registers"]["sysctrl"][0]["name"] == "CHIP_ID"
    assert any(c["name"] == "variant:half" for c in data["compares"])
    assert "var EXP={}" in html  # arrays collapsed by default
    for tab in ("Topology", "Address maps", "Performance", "Power domains", "What-if & diff"):
        assert tab in html


def test_viewer_deterministic(tmp_path):
    for i in (1, 2):
        assert cli_json("viewer", SOC4, "-o", str(tmp_path / f"{i}.html"))[0] == 0
    assert (tmp_path / "1.html").read_bytes() == (tmp_path / "2.html").read_bytes()


def test_viewer_compare_spec_ir_and_variant(tmp_path):
    r = build(SOC4, (), "lite", False, None, emit=True)
    (tmp_path / "lite_ir.json").write_text(r["files"]["ir.json"])
    rc, res = cli_json("viewer", SOC4, "-o", str(tmp_path / "a.html"), "--compare", str(tmp_path / "lite_ir.json"), "--no-variants")
    assert rc == 0 and res["compares"] == ["compare:lite_ir.json"]
    rc, res = cli_json("viewer", SOC4, "-o", str(tmp_path / "b.html"), "--compare-variant", "lite", "--sweep", "masters.host.ot_depth=1,8")
    assert rc == 0 and res["compares"][0] == "compare:variant:lite"
    html = (tmp_path / "b.html").read_text()
    data = json.loads(re.search(r'id="fc-data">(.*?)</script>', html, re.S).group(1))
    rv = data["compares"][0]["review"]
    assert rv["perf"]["delta"] is not None and rv["counts"]["abi_breaking"] >= 3
    assert any(x["change"] == "moved" and x["block"] == "dma" for x in rv["abi"])
    assert data["sweep"]["runs"][1]["set"] == "masters.host.ot_depth=8"
    rc, res = cli_json("viewer", SOC4, "-o", str(tmp_path / "c.html"), "--compare", SOC64, "--no-variants")
    assert rc == 0


def test_semantic_review_frozen_override_and_reach():
    a = build(SOC4, (), None, False, None, emit=False)
    b = build(SOC4, (), "bad_secure_move", True, None, emit=False)
    rv = viewer.semantic_review(a["model"], b["model"])
    assert any(c["op"] == "override" for c in rv["frozen_overrides"])
    assert any(x["block"] == "secure" and x["change"] == "moved" and x["frozen"] for x in rv["abi"])
    c = build(SOC4, ["masters.mcu.view.access.secure=RO"], None, False, None, emit=False)
    if c["ok"]:
        rv2 = viewer.semantic_review(a["model"], c["model"])
        assert any(x["master"] == "mcu" and x["block"] == "secure" and x["kind"] == "widened" for x in rv2["reachability"])


def test_external_refs_detector_catches_leaks():
    for bad in ['<script src="x.js"></script>', '<link rel="stylesheet" href="a.css">', "fetch('/x')", "@import 'a.css';",
                "https://cdn.example.com/x.js", '<img src="a.png">', "new WebSocket('ws://a')"]:
        assert viewer.external_refs(bad), bad
    assert viewer.external_refs("document.createElementNS('http://www.w3.org/2000/svg','g')") == []


def test_dot_and_mermaid(v64):
    d, _ = v64
    dot, mmd = (d / "t.dot").read_text(), (d / "t.mmd").read_text()
    assert dot.startswith("digraph soc64 {") and dot.rstrip().endswith("}") and dot.count("{") == dot.count("}")
    assert "tilew[0..31]" in dot and "cluster_pd_pd_east" in dot and "CDC core->periph" in dot and "5 link stage(s)" in dot
    assert mmd.startswith("flowchart LR") and mmd.count("subgraph") == mmd.count("\n  end") and "tilee[0..31]" in mmd
    for m in ("cpu", "dma", "mcu", "debug"):
        assert f"m_{m} -> fabric" in dot and f"m_{m} --> fabric" in mmd
    if shutil.which("dot"):
        assert subprocess.run(["dot", "-Tsvg", str(d / "t.dot")], capture_output=True).returncode == 0


def test_soc_compile_emits_viewer_and_diagrams(tmp_path):
    rc, res = cli_json("soc", "compile", SOC4, "-o", str(tmp_path / "o"))
    assert rc == 0
    for f in ("viewer.html", "topology.dot", "topology.mmd"):
        assert f in res["files"] and (tmp_path / "o" / f).exists()
    man = json.loads((tmp_path / "o" / "manifest.json").read_text())
    assert "viewer.html" in man
    assert viewer.external_refs((tmp_path / "o" / "viewer.html").read_text()) == []
    rc, res2 = cli_json("soc", "compile", SOC4, "-o", str(tmp_path / "o"))
    assert rc == 0 and res2["written"] == []  # idempotent: nothing rewritten


CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


@pytest.mark.skipif(not CHROME, reason="no headless browser on this machine")
@pytest.mark.parametrize("spec", [SOC4, SOC64])
def test_viewer_runs_in_headless_browser_without_errors(spec, tmp_path):
    out = tmp_path / "v.html"
    assert cli_json("viewer", spec, "-o", str(out))[0] == 0
    p = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=5000", "--dump-dom", f"file://{out}#selftest"],
                       capture_output=True, text=True, timeout=120)
    m = re.search(r'data-selftest="([^"]*)"', p.stdout)
    errs = re.search(r'<div id="fc-errors">([^<]*)', p.stdout)
    assert m and m.group(1).startswith("pass:"), (m and m.group(1), errs and errs.group(1))
    assert int(m.group(1).split(":")[1]) > 50 and not re.search(r'<body[^>]*data-errors', p.stdout)
