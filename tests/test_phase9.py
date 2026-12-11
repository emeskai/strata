"""Phase 9: real-SoC hierarchical splitters. Partition-boundary CDC + power isolation + timeout (once per partition),
stamp-once tile partitions (ONE shared splitter module, N instances), partitions: composed with Phase 7A security /
ordering: strict / dft, findings FC916-FC923, perf model, viewer, SDC, Verilator -Wall, Icarus, SHA-256 goldens."""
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
SOC9 = ROOT / "examples/soc9/soc9.fab.yaml"
SPLITS = ["misc", "sub", "tile", "top_split"]


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _write(r, d):
    for k, v in r["files"].items():
        p = d / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    return d


def _build(tmp_path, spec=SOC9, sub="o"):
    r = soc.build(spec)
    assert r["ok"], [(f.code, f.message) for f in r["findings"] if f.severity == "error"]
    return r, _write(r, tmp_path / sub)


def _edit(tmp_path, edit, emit=False):
    raw = yaml.safe_load(SOC9.read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw, sort_keys=False))
    r = soc.build(p, emit=emit)
    return r, {f.code: f.severity for f in r["findings"]}


def _part(raw, name):
    return next(c for c in raw["partitions"]["children"] if c["name"] == name)


def test_soc9_builds_clean():
    r = soc.build(SOC9)
    assert r["ok"] and r["findings"] == []
    assert sorted(k for k in r["files"] if "_split_" in k) == [f"rtl/soc9_split_{n}.sv" for n in SPLITS]
    assert "rtl/fc_p9_lib.sv" in r["files"] and "rtl/fc_p7a_lib.sv" in r["files"] and "rtl/fc_p7b_lib.sv" in r["files"]


def test_schema_keys(tmp_path):
    for k, v in (("clock", 5), ("timeout_cycles", 1), ("count", 1), ("power_domain", 3)):
        _, c = _edit(tmp_path, lambda r: _part(r, "sub").update({k: v}))
        assert "FC001" in c, (k, c)


def test_stamp_once_single_shared_module():
    r = soc.build(SOC9)
    fab = r["files"]["rtl/soc9_fabric.sv"]
    assert len(re.findall(r"^  soc9_split_tile u_split_tile_\d \(", fab, re.M)) == 4
    tile = r["files"]["rtl/soc9_split_tile.sv"]
    assert tile.count("module soc9_split_tile (") == 1 and "dn_tile_ctrl_req_valid" in tile and "dn_tile_dma_req_valid" in tile
    assert "{1'b0, a} < 33'h000000100" in tile and "a >= 32'h00000100 && {1'b0, a} < 33'h000000200" in tile   # tile-relative decode
    assert "0x0020" not in tile.split("module", 1)[1]   # no absolute tile base inside the shared module
    top = r["files"]["rtl/soc9_split_top_split.sv"]
    for i in range(4):
        assert f"a - 32'h0020{i}000" in top   # the parent subtracts each tile base
    M = r["model"]
    nodes = [n for n in M["partitions"]["nodes"] if n.get("stamp")]
    assert [n["name"] for n in nodes] == [f"tile_{i}" for i in range(4)] and {n["file"] for n in nodes} == {"rtl/soc9_split_tile.sv"}
    man = json.loads(r["files"]["manifest.json"])
    assert sum(1 for s in man["_splitters"] if s["module"] == "soc9_split_tile") == 4


def test_partition_boundary_once():
    r = soc.build(SOC9)
    fab = r["files"]["rtl/soc9_fabric.sv"]
    assert fab.count("u_p9cdcq_sub") == 1 and fab.count("u_p9cdcs_sub") == 1 and fab.count("u_p9iso_sub") == 1 and fab.count("u_p9to_sub") == 1
    assert "u_cdcq_sub_ctrl" not in fab and "u_iso_sub_ctrl" not in fab and "u_iso_sub_dma" not in fab   # no per-leaf CDC / isolation
    assert "soc9_split_sub u_split_sub (.clk(clk_slow), .rst_n(p9rn_sub)" in fab
    assert "assign sub_ctrl_crst_n = p9rn_sub;" in fab and "u_q_sub_ctrl (.clk(sub_ctrl_clk)" in fab
    assert "output logic sub_timeout_irq" in fab and "fc_rst_sync_t u_p9rst_sub (.test_mode(test_mode)" in fab
    M = r["model"]
    B = {b["name"]: b for b in M["blocks"]}
    assert B["sub_ctrl"]["clock"] == "slow" and not B["sub_ctrl"]["async"] and B["sub_ctrl"]["power_domain"] == "psub"
    assert M["crossings"] == [] and M["partitions"]["crossings"] == [{"partition": "sub", "from": "core", "to": "slow", "kind": "async_gray_fifo", "sync_stages": 2}]
    sdc = r["files"]["constraints/soc9.sdc"]
    assert "set_max_delay -datapath_only 5.0000 -from [get_cells -hier *u_p9cdcq_sub*mem*] -to [get_clocks slow]" in sdc


def test_ratio_partition(tmp_path):
    def ed(raw):
        raw["clocks"]["half"] = {"freq": "500 MHz", "group": "core", "ratio": 2}
        _part(raw, "misc")["clock"] = "half"
    r, c = _edit(tmp_path, ed, emit=True)
    assert r["ok"], c
    fab = r["files"]["rtl/soc9_fabric.sv"]
    assert fab.count("fc_sync_ratio_bridge u_p9srb_misc") == 1 and "u_split_misc (.clk(clk_half)" in fab
    if _eda("verilator"):
        d = _write(r, tmp_path / "rt")
        p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc9_fabric"] + sorted(str(x) for x in (d / "rtl").glob("*.sv")), capture_output=True, text=True)
        assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


@pytest.mark.parametrize("edit,code", [
    (lambda r: r["blocks"][0].update(clock="core"), "FC917"),
    (lambda r: (r["power_domains"].update(p2={"switchable": True}), r["blocks"][0].update(power_domain="p2")), "FC918"),
    (lambda r: _part(r, "sub").update(bus="apb4"), "FC919"),
    (lambda r: _part(r, "tile").update(count=3), "FC922"),
    (lambda r: _part(r, "sub").update(clock="nope"), "FC923"),
    (lambda r: r.update(hierarchy="grouped"), "FC916"),
])
def test_findings(tmp_path, edit, code):
    r, c = _edit(tmp_path, edit)
    assert c.get(code) == "error" and not r["ok"], c


def test_fc916_lifted_for_7a_7b():
    M = soc.build(SOC9, emit=False)["model"]
    assert M.get("security_stage") and M["masters"][0]["ordering"] == "strict" and M.get("dft") and M.get("partitions")


def test_perf_model_partition_cdc():
    M = soc.build(SOC9, emit=False)["model"]
    B = {b["name"]: b for b in M["blocks"]}
    names = [c["name"] for c in socperf.path_components(M, B["sub_ctrl"])]
    assert names.count("p9_cdc_req_sync.sub") == 1 and "cdc_req_sync" not in names
    tot = lambda n: sum(c["ps"] for c in socperf.path_components(M, B[n])) / 1000
    assert abs(tot("sub_ctrl") - 53) <= 3   # measured in tb_soc9 (LAT sub=53)
    assert tot("tile3_ctrl") == tot("cfg")


def test_viewer_and_ir():
    r = soc.build(SOC9)
    html = r["files"]["viewer.html"]
    assert "Phase 9 partition boundaries" in html and viewer.external_refs(html) == []
    ir = json.loads(r["files"]["ir.json"])
    assert ir["partitions"]["p9"] and any(n.get("boundary") for n in ir["partitions"]["nodes"])


def test_verilator_fabric_and_each_splitter(tmp_path):
    _need("verilator")
    _, d = _build(tmp_path)
    rtl = sorted(str(p) for p in (d / "rtl").glob("*.sv"))
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc9_fabric"] + rtl + [str(d / "sva/soc9_sva.sv")], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]
    for n in SPLITS:
        f = [str(d / "rtl/fc_soc_lib.sv"), str(d / "rtl/fc_p8_lib.sv"), str(d / f"rtl/soc9_split_{n}.sv")]
        p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", f"soc9_split_{n}"] + f, capture_output=True, text=True)
        assert p.returncode == 0 and "%Warning" not in p.stderr, (n, p.stderr[-2000:])


def test_soc9_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    exe = tmp_path / "sim.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / "tb_soc9.sv")] + sorted(str(x) for x in (d / "rtl").glob("*.sv")), capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-3000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=300).stdout
    assert "PASS 47/47" in out, out[-3000:]
    assert "LAT sub=53 cfg=10" in out


GOLD = json.loads((ROOT / "tests/golden_pre_phase9.json").read_text())


@pytest.mark.parametrize("spec", sorted(GOLD))
def test_pre_phase9_outputs_byte_identical(spec):
    r = soc.build(ROOT / spec)
    assert r["ok"]
    cur = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in r["files"].items()}
    assert cur == GOLD[spec]
    assert "fc_p9_lib" not in "".join(r["files"])
