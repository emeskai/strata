"""Phase 8: explicit physical hierarchy (partitions:) + standalone per-partition splitter RTL.
Schema, findings FC910-FC916, splitter emission and boundary ports (fc / apb4 / axi4lite), IR / manifest / viewer /
DOT / Mermaid / perf-model hop latency, Verilator -Wall on the stitched fabric and on every splitter by itself,
Icarus stitched + standalone sims, and SHA-256 byte-identical output for every pre-Phase-8 example."""
import copy
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc, socperf, viewer

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "tests/sim"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
SOC8 = ROOT / "examples/soc8/soc8.fab.yaml"
SOC8B = ROOT / "examples/soc8/soc8_bus.fab.yaml"
SPLITS = ["hier_a", "hier_b", "hier_c", "hier_c_sub", "top_split"]


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _build(tmp_path, spec=SOC8, sub="o"):
    r = soc.build(spec)
    assert r["ok"], [(f.code, f.message) for f in r["findings"] if f.severity == "error"]
    d = tmp_path / sub
    for k, v in r["files"].items():
        p = d / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    return r, d


def _codes(tmp_path, edit, base=SOC8):
    raw = yaml.safe_load(base.read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw, sort_keys=False))
    r = soc.build(p, emit=False)
    return r, {f.code: f.severity for f in r["findings"]}


def test_soc8_builds():
    r = soc.build(SOC8)
    assert r["ok"]
    assert [(f.code, f.severity) for f in r["findings"]] == [("FC915", "warning")]   # hier_c -> hier_c_sub is a 1-child splitter
    assert r["model"]["hierarchy"]["mode"] == "partitioned"
    assert sorted(k for k in r["files"] if "_split_" in k) == [f"rtl/soc8_split_{n}.sv" for n in SPLITS]
    assert "rtl/fc_p8_lib.sv" in r["files"]


def test_tree_apertures_and_paths():
    M = soc.build(SOC8, emit=False)["model"]
    N = {n["name"]: n for n in M["partitions"]["nodes"]}
    assert (N["top_split"]["base"], N["top_split"]["end"]) == (0x100000, 0x310000)
    assert (N["hier_a"]["base"], N["hier_a"]["end"]) == (0x100000, 0x100200)   # auto-derived
    assert (N["hier_b"]["base"], N["hier_b"]["end"]) == (0x200000, 0x201000)   # explicit
    assert (N["hier_c_sub"]["base"], N["hier_c_sub"]["end"]) == (0x300000, 0x300200)
    assert [n["depth"] for n in M["partitions"]["nodes"]] == [1, 2, 2, 2, 3]
    B = {b["name"]: b for b in M["blocks"]}
    assert B["ctrl_a"]["split_path"] == ["top_split", "hier_a"]
    assert B["dma_c"]["split_path"] == ["top_split", "hier_c", "hier_c_sub"]


def test_implicit_root_list_and_depth4(tmp_path):
    def ed(raw):
        raw["partitions"] = [{"name": "p1", "children": ["ctrl_a", "dma_a"]},
                             {"name": "p2", "children": [{"name": "p3", "children": [{"name": "p4", "children": ["ctrl_b", "dma_b", "ctrl_c", "dma_c"]}]}]}]
    r, c = _codes(tmp_path, ed)
    assert r["ok"], c
    N = {n["name"]: n for n in r["model"]["partitions"]["nodes"]}
    assert r["model"]["partitions"]["root"] == "top_split" and N["p4"]["depth"] == 4


@pytest.mark.parametrize("edit,code", [
    (lambda r: r["partitions"]["children"][0]["children"].append("nope"), "FC910"),
    (lambda r: r["partitions"]["children"][1]["children"].append("ctrl_a"), "FC911"),
    (lambda r: r["partitions"]["children"][1].update(name="hier_a"), "FC911"),
    (lambda r: r["partitions"]["children"][1].update(base=0x100000, size=0x200000), "FC912"),
    (lambda r: r["partitions"]["children"][1].update(size=0x100), "FC913"),
    (lambda r: r["partitions"]["children"][0]["children"].remove("dma_a"), "FC914"),
    (lambda r: r.update(hierarchy="grouped"), "FC916"),
])
def test_findings(tmp_path, edit, code):
    r, c = _codes(tmp_path, edit)
    assert c.get(code) == "error" and not r["ok"], c


def test_fc915_warning_and_schema(tmp_path):
    _, c = _codes(tmp_path, lambda r: None)
    assert c.get("FC915") == "warning"
    _, c = _codes(tmp_path, lambda r: r["partitions"]["children"][0].update(pipe_stages=9))
    assert "FC001" in c
    _, c = _codes(tmp_path, lambda r: r["partitions"]["children"][0].update(bus="ahb"))
    assert "FC001" in c


def test_splitter_decodes_only_immediate_children():
    r = soc.build(SOC8)
    top = r["files"]["rtl/soc8_split_top_split.sv"]
    assert "module soc8_split_top_split (" in top
    for k in ("hier_a", "hier_b", "hier_c"):
        assert f"dn_{k}_req_valid" in top
    assert "ctrl_a" not in top.split(");", 1)[1].replace("// ", "#")   # no leaf names below its children
    assert len(re.findall(r"sel = 2'\(\d\);", top)) == 3
    assert "32'h00200000 && {1'b0, a} < 33'h000201000" in top   # hier_b's explicit aperture
    assert "soc8_fabric" not in top and "soc8_split_" not in top.split("module soc8_split_top_split", 1)[1]


def test_bus_variant_ports():
    r = soc.build(SOC8B)
    assert r["ok"]
    hb, hc, top = (r["files"][f"rtl/soc8_split_{n}.sv"] for n in ("hier_b", "hier_c", "top_split"))
    assert "input  logic [31:0] up_paddr" in hb and "output logic up_pslverr" in hb and "fc_bus_apb4_s" in hb
    assert "input  logic [31:0] up_awaddr" in hc and "output logic [1:0] up_rresp" in hc and "fc_bus_axi4lite_s" in hc
    assert "output logic [31:0] dn_hier_b_paddr" in top and "fc_bus_apb4_m u_dn_hier_b" in top
    assert "output logic [31:0] dn_hier_c_araddr" in top and "fc_p8_axil_m" in top
    assert "a - 32'h00300000" in hc   # relative_addr: hier_c forwards child-relative addresses
    sub = r["files"]["rtl/soc8_split_hier_c_sub.sv"]
    assert "{1'b0, a} < 33'h000000100" in sub   # hier_c_sub decodes relative apertures


def test_ir_manifest_viewer_topology():
    r = soc.build(SOC8)
    ir = json.loads(r["files"]["ir.json"])
    assert ir["partitions"]["root"] == "top_split" and len(ir["partitions"]["nodes"]) == 5
    man = json.loads(r["files"]["manifest.json"])
    sp = {s["module"]: s for s in man["_splitters"]}
    assert sp["soc8_split_hier_c_sub"] == {"module": "soc8_split_hier_c_sub", "file": "rtl/soc8_split_hier_c_sub.sv", "parent": "hier_c",
                                           "children": ["ctrl_c", "dma_c"], "base": 0x300000, "end": 0x300200, "bus": "fc", "depth": 3,
                                           "pipe_stages": 1, "ot": 5}
    for f in sp.values():
        assert man[f["file"]] == hashlib.sha256(r["files"][f["file"]].encode()).hexdigest()
    html = r["files"]["viewer.html"]
    assert "t-partitions" in html and viewer.external_refs(html) == []
    dot, mmd = r["files"]["topology.dot"], r["files"]["topology.mmd"]
    assert "fabric -> s_top_split;" in dot and "s_hier_c -> s_hier_c_sub" in dot and "s_hier_c_sub -> b_ctrl_c" in dot
    assert "fabric --> s_top_split" in mmd and "s_hier_a --> b_dma_a" in mmd


def test_perf_model_hops():
    M = soc.build(SOC8, emit=False)["model"]
    B = {b["name"]: b for b in M["blocks"]}
    cyc = lambda n: sum(c["cycles"] for c in socperf.path_components(M, B[n]))
    names = [c["name"] for c in socperf.path_components(M, B["ctrl_c"])]
    assert names.count("split_req.hier_c_sub") == 1 and "split_resp.top_split" in names
    assert cyc("ctrl_c") - cyc("ctrl_a") == 2 and cyc("ctrl_a") == cyc("dma_b")
    Mb = soc.build(SOC8B, emit=False)["model"]
    Bb = {b["name"]: b for b in Mb["blocks"]}
    cb = lambda n: sum(c["cycles"] for c in socperf.path_components(Mb, Bb[n]))
    assert cb("ctrl_b") - cb("ctrl_a") == 3 and cb("ctrl_c") - cb("ctrl_a") == 3   # matches tb_soc8 SOC8_BUS


@pytest.mark.parametrize("spec", [SOC8, SOC8B])
def test_verilator_fabric_and_each_splitter(tmp_path, spec):
    _need("verilator")
    _, d = _build(tmp_path, spec)
    rtl = sorted(str(p) for p in (d / "rtl").glob("*.sv"))
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc8_fabric"] + rtl + [str(d / "sva/soc8_sva.sv")], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]
    for n in SPLITS:   # each splitter alone: only fc_soc_lib.sv + fc_p8_lib.sv, no soc8_fabric.sv
        f = [str(d / "rtl/fc_soc_lib.sv"), str(d / "rtl/fc_p8_lib.sv"), str(d / f"rtl/soc8_split_{n}.sv")]
        p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", f"soc8_split_{n}"] + f, capture_output=True, text=True)
        assert p.returncode == 0 and "%Warning" not in p.stderr, (n, p.stderr[-2000:])


def _sim(tmp_path, tb, files, defines=()):
    exe = tmp_path / "sim.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", *[f"-D{x}" for x in defines], "-o", str(exe), str(SIM / tb)] + [str(s) for s in files], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-3000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=300).stdout
    return out


def test_soc8_stitched_sim(tmp_path):
    _need("iverilog", "vvp")
    r, d = _build(tmp_path)
    out = _sim(tmp_path, "tb_soc8.sv", sorted((d / "rtl").glob("*.sv")))
    assert "PASS 41/41" in out, out[-3000:]
    la, lb, lc = map(int, re.search(r"LAT ctrl_a=(\d+) ctrl_b=(\d+) ctrl_c=(\d+)", out).groups())
    assert (la, lb, lc) == (10, 10, 12)
    M = r["model"]
    B = {b["name"]: b for b in M["blocks"]}
    model = {n: sum(c["cycles"] for c in socperf.path_components(M, B[n])) for n in ("ctrl_a", "ctrl_c")}
    assert model["ctrl_c"] - model["ctrl_a"] == lc - la   # perf model hop delta == measured


def test_soc8_bus_stitched_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path, SOC8B)
    out = _sim(tmp_path, "tb_soc8.sv", sorted((d / "rtl").glob("*.sv")), ["SOC8_BUS"])
    assert "PASS 40/40" in out, out[-3000:]
    assert "LAT ctrl_a=10 ctrl_b=13 ctrl_c=13" in out


def test_standalone_splitter_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    _, db = _build(tmp_path, SOC8B, "b")
    out = _sim(tmp_path, "tb_split_standalone.sv", [d / "rtl/fc_soc_lib.sv", d / "rtl/fc_p8_lib.sv", d / "rtl/soc8_split_hier_a.sv", db / "rtl/soc8_split_hier_b.sv"])
    assert "PASS 9/9" in out, out[-3000:]


GOLD = json.loads((ROOT / "tests/golden_pre_phase8.json").read_text())


@pytest.mark.parametrize("spec", sorted(GOLD))
def test_pre_phase8_outputs_byte_identical(spec):
    r = soc.build(ROOT / spec)
    assert r["ok"]
    cur = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in r["files"].items()}
    assert cur == GOLD[spec]
    assert "partitions" not in r["model"] and not any("_split_" in k or "fc_p8" in k for k in r["files"])
