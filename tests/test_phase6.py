"""Phase 6: fc_mem_coalesce read/write conflict resolution, HW port + HW/SW priority, 2 GHz pipelining; grouped
2 GHz SoC core (<= 4-leaf groups, fc_tnode tree, two-level decode with composite arrays); rw_policy at the AXI
front-end; docs/schema keys."""
import json
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc
from fabric_compiler.emit import write_all
from fabric_compiler.cli import main

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
COAL = [str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_asic_lib.sv"), str(LIB / "fc_p5_lib.sv")]
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
SOC16G = ROOT / "examples/soc16g/soc16g.fab.yaml"
SOC64 = ROOT / "examples/soc64/soc64.fab.yaml"


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _sim(defs, tb, tmp_path, extra=()):
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012"] + [f"-D{d}" for d in defs] + ["-o", str(exe)] + COAL + list(extra) + [str(SIM / tb)],
                       capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout


# ---------------------------------------------------------------- coalescer RTL
@pytest.mark.parametrize("w,stride,entries", [(100, 16, 16), (192, 24, 12), (33, 8, 3), (520, 72, 5)])
@pytest.mark.parametrize("hw", [0, 1])
def test_coalescer_lint_wall_zero_warnings(w, stride, entries, hw):
    _need("verilator")
    for pol in (0, 1, 2, 3):
        for prio in ((0, 1, 2) if hw else (0,)):
            prm = [f"-GWIDTH={w}", f"-GSTRIDE={stride}", f"-GENTRIES={entries}", f"-GPOLICY={pol}", f"-GHW_PORT={hw}", f"-GHW_PRIO={prio}"]
            p = subprocess.run([_eda("verilator")] + LINT + prm + ["--top-module", "fc_mem_coalesce"] + COAL, capture_output=True, text=True)
            assert p.returncode == 0 and "%Warning" not in p.stderr, (prm, p.stderr[-1500:])


def test_coalescer_single_port_assertion_and_no_dual_issue():
    src = (LIB / "fc_p5_lib.sv").read_text()
    assert "if (mem_wr_en && mem_rd_en) $error(" in src
    assert "mem_wr_en <= xa_flush || xa_commit || xa_hwwr;" in src and "mem_rd_en <= xa_rd;" in src


@pytest.mark.parametrize("pol", [0, 1, 2, 3])
@pytest.mark.parametrize("rwp", [0, 1])
@pytest.mark.parametrize("w,s", [(100, 16), (192, 24)])
def test_sim_rw_conflict_stress(w, s, pol, rwp, tmp_path):
    """AXI front-end (OT 4, rw_policy) + coalescer + single-port SRAM vs a golden model: same-cycle AW+W+AR (same and
    different entries), RAW on a partial entry, WAR/cache update, rready/bready=0 backpressure, 2 x 120 random txns."""
    _need("iverilog", "vvp")
    out = _sim([f"W={w}", f"S={s}", f"POL={pol}", f"RWP={rwp}"], "tb_mem_rw.sv", tmp_path)
    assert "PASS: 457 checks" in out and "FAIL" not in out, out[-3000:]
    m = re.search(r"collisions=(\d+)", out)
    assert m is None or m.group(1) == "0"


@pytest.mark.parametrize("hwp", [0, 1, 2])
@pytest.mark.parametrize("w,s", [(100, 16), (192, 24)])
def test_sim_hw_sw_priority_stress(w, s, hwp, tmp_path):
    """HW port vs SW: priority rule checked on every contended cycle, flush-before-HW, HW-write cache invalidation,
    backpressure on both request and both response interfaces, golden scoreboard at the DUT service order."""
    _need("iverilog", "vvp")
    out = _sim([f"W={w}", f"S={s}", "POL=0", f"HWP={hwp}"], "tb_mem_hwsw.sv", tmp_path)
    m = re.search(r"PASS: (\d+) checks", out)
    assert m and int(m.group(1)) >= 300 and "FAIL" not in out, out[-3000:]


@pytest.mark.parametrize("pol", [1, 2, 3])
def test_sim_hw_sw_other_commit_policies(pol, tmp_path):
    _need("iverilog", "vvp")
    out = _sim(["W=100", "S=16", f"POL={pol}", "HWP=2"], "tb_mem_hwsw.sv", tmp_path)
    assert re.search(r"PASS: \d+ checks", out) and "FAIL" not in out, out[-3000:]


# ---------------------------------------------------------------- rw_policy / hw_port in the generator
def test_rw_policy_and_hw_port_emission():
    r = soc.build(SOC16G, emit=False)
    assert r["ok"], [str(f) for f in r["findings"]]
    rtl = soc.emit_fabric(r["model"])
    assert "fc_bus_axi4lite_s #(.OT(4), .RWP(0)) u_m_host" in rtl and "fc_bus_axi4lite_s #(.OT(4), .RWP(1)) u_m_dma" in rtl
    assert re.search(r"fc_mem_coalesce #\(\.WIDTH\(100\).*\.HW_PORT\(1'b1\), \.HW_PRIO\(2\), \.ATOM\(1'b1\)\)", rtl)   # Phase 7A atomicity default
    assert "input  logic wmem_hw_req_valid" in rtl and "output logic [99:0] wmem_hw_resp_rdata" in rtl
    assert "fc_mem_coalesce #(.WIDTH(64), .ENTRIES(4), .STRIDE(8), .POLICY(0), .CTRL_OFF(32)) u_mem_pe0_mem" in rtl and "pe0_mem_hw_nc_" in rtl
    hdr = rtl.split(");")[0]
    assert "pe0_mem_hw_req_valid" not in hdr


def test_schema_documents_new_keys_and_rejects_bad_values(tmp_path):
    sch = json.loads((ROOT / "fabric_compiler/soc_schema.json").read_text())
    txt = json.dumps(sch)
    for k in ("hierarchy", "rw_policy", "hw_port", "hw_sw_priority"):
        assert f'"{k}"' in txt
    assert set(sch["properties"]["hierarchy"]["enum"]) == {"auto", "flat", "grouped"}
    assert set(sch["properties"]["rw_policy"]["enum"]) == {"write_first", "read_first"}
    raw = yaml.safe_load(SOC16G.read_text())
    raw["memories"][0]["hw_sw_priority"] = "whoever"
    p = tmp_path / "bad.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    r = soc.build(p, emit=False)
    assert not r["ok"] and any(f.severity == "error" for f in r["findings"])


# ---------------------------------------------------------------- grouped hierarchy
def test_soc64_grouped_clears_fc403_with_explain_and_speed():
    t = time.time()
    r = soc.build(SOC64, emit=False)
    dt = time.time() - t
    H = r["model"]["hierarchy"]
    assert H["mode"] == "grouped" and H["requested"] == "auto" and H["levels"] == 4 and H["max_leaves"] == 4
    assert all(len(g) <= 4 for g in H["groups"])
    assert not [f for f in r["findings"] if f.code == "FC403"]
    assert dt < 5.0
    ex = {e["item"]: e for e in r["explain"]}
    for item in ("hierarchy.mode", "hierarchy.tree", "decode.cpu.l1", "decode.cpu.l2", "array.tilew"):
        assert item in ex, item
    assert ex["array.tilew"]["value"] in ("bit-slice", "reciprocal-multiply") or "bit-slice" in json.dumps(ex["array.tilew"])
    fl = soc.build(SOC64, sets=["hierarchy=flat"], emit=False)
    assert [f for f in fl["findings"] if f.code == "FC403"]


def test_soc16g_two_level_decode_plan():
    r = soc.build(SOC16G, emit=False)
    H = r["model"]["hierarchy"]
    assert H["mode"] == "grouped" and H["levels"] == 3
    assert H["arrays"]["pe"] == {"base": 0x10000, "stride": 0x300, "count": 4, "index": "reciprocal-multiply"}
    assert H["arrays"]["tile"]["index"] == "bit-slice"
    for g in H["groups"]:
        assert len(g) <= 4
    assert ["pe0_ctrl", "pe0_mem", "pe1_ctrl", "pe1_mem"] in H["groups"]   # PE instances kept whole
    host = H["decode"]["host"]
    assert host["l1_buckets"] == 7 and host["nonpow2"] and [b["kind"] for b in host["buckets"]].count("array") == 2
    assert not [f for f in r["findings"] if f.code == "FC403"]
    rtl = soc.emit_fabric(r["model"])
    assert "exact multiply-by-reciprocal" in rtl and "pow2 stride -> bit slice" in rtl and "fc_tnode #(" in rtl
    assert " / " not in "\n".join(l for l in rtl.splitlines() if "assign" in l and "//" not in l)


def test_overlapping_map_does_not_crash_grouped_planner(tmp_path):
    raw = yaml.safe_load(SOC16G.read_text())
    raw["blocks"][1]["base"] = 0x0000
    p = tmp_path / "ov.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    r = soc.build(p, emit=False)
    assert any(f.code == "FC107" for f in r["findings"])


def _build_sim(spec, sets, tb, tmp_path, defs=()):
    r = soc.build(spec, sets=sets)
    assert r["ok"]
    write_all(r["files"], tmp_path)
    src = sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv"))
    top = f"{r['model']['chip']}_fabric"
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", top] + src, capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012"] + list(defs) + ["-o", str(exe)] + src + [str(SIM / tb)], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return r, subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=900).stdout


def test_sim_soc16g_grouped_composite_array(tmp_path):
    _need("iverilog", "vvp", "verilator")
    _, out = _build_sim(SOC16G, [], "tb_soc16g.sv", tmp_path)
    assert "PASS: 122 checks" in out and "FAIL" not in out, out[-3000:]


@pytest.mark.parametrize("ex", ["soc4", "soc5", "soc6"])
def test_existing_soc_tbs_pass_unchanged_on_grouped_core(ex, tmp_path):
    """The hand-written soc4/5/6 TBs (permissions, DECERR/SLVERR, OT, CDC, isolation, Q-channel, IRQ, PMU, perf
    monitors, composite pe array, coalescing memory) pass unchanged with hierarchy=grouped."""
    _need("iverilog", "vvp", "verilator")
    spec = ROOT / f"examples/{ex}/{ex}.fab.yaml"
    defs = []
    if ex == "soc5":   # the Discovery ID hash covers the elaborated structure, so take it from the grouped build
        r0 = soc.build(spec, sets=["hierarchy=grouped"], emit=False)
        b = next(b for b in r0["model"]["blocks"] if b.get("id_rom"))
        ids = {x["name"]: x["reset"] for x in b["registers"]}
        defs = [f"-DIDH_LO=32'h{ids['HASH_LO']:08x}", f"-DIDH_HI=32'h{ids['HASH_HI']:08x}"]
    r, out = _build_sim(spec, ["hierarchy=grouped"], f"tb_{ex}.sv", tmp_path, defs)
    assert r["model"]["hierarchy"]["mode"] == "grouped"
    exp = {"soc4": "PASS: 330 checks", "soc5": "PASS: 79 checks", "soc6": "SOC6 checks=40 errors=0"}[ex]
    assert exp in out and "FAIL" not in out, out[-3000:]


def test_soc64_grouped_lints_clean(tmp_path):
    _need("verilator")
    r = soc.build(SOC64)
    write_all(r["files"], tmp_path)
    src = sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv"))
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc64_fabric"] + src, capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


def test_grouped_perf_model_matches_sim(tmp_path):
    """Grouped core latency: model == sim on a synchronous block; through the 2 GHz -> 500 MHz CDC the model is an
    upper bound within one periph cycle (4 core cycles) of the measured value."""
    _need("iverilog", "vvp")
    r = soc.build(ROOT / "examples/soc4/soc4.fab.yaml", sets=["hierarchy=grouped"])
    write_all(r["files"], tmp_path)
    exe = tmp_path / "lat.vvp"
    subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe)] + sorted(str(x) for x in (tmp_path / "rtl").glob("*.sv")) + [str(SIM / "tb_soc4_latency.sv")],
                   check=True, capture_output=True)
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=120).stdout
    meas = {}
    for line in out.splitlines():
        if line.startswith("LAT "):
            _, blk, c = line.split()
            meas.setdefault(blk, []).append(int(c))
    P = {p["block"]: p for p in r["perf"]["paths"] if p["master"] == "host"}
    assert set(meas["ctrl"]) == {P["ctrl"]["unloaded_fabric_cycles"]} == {13}
    assert all(P["uart"]["unloaded_fabric_cycles"] - 4 <= c <= P["uart"]["unloaded_fabric_cycles"] for c in meas["uart"]), meas


def test_cli_explain_shows_grouped_stages(capsys):
    assert main(["soc", "explain", str(SOC16G), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    items = {e["item"] for e in out["explain"]}
    assert {"hierarchy.mode", "hierarchy.tree", "array.pe", "decode.host.l1", "decode.host.l2"} <= items
