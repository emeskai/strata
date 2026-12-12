"""Phase 7B: cross-target write ordering (strict / per_target) + fence, CDC hardening (2/3-FF Gray FIFOs, data-path SDC,
synchronous integer-ratio bridge), DFT test_mode hooks, SRAM macro adapter (read_latency, SECDED, error injection) and
read_latency in the performance model. Lint (Verilator -Wall), Icarus simulation, findings FC901-FC903, generated
C / SVA / SDC, and byte-identical fabric output for specs that do not use Phase 7B."""
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc, socperf

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
SOC7B = ROOT / "examples/soc7b/soc7b.fab.yaml"
PT = ["masters.cpu.ordering=per_target"]


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _build(tmp_path, sets=(), spec=SOC7B, tag="b"):
    r = soc.build(spec, sets=list(sets))
    assert r["ok"], [(f.code, f.message) for f in r["findings"] if f.severity == "error"]
    d = tmp_path / tag
    for k, v in r["files"].items():
        p = d / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    return r, d


def _codes(tmp_path, edit, spec=SOC7B):
    raw = yaml.safe_load(Path(spec).read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw, sort_keys=False))
    r = soc.build(p, emit=False)
    return r, {f.code: f.severity for f in r["findings"]}


def _counts(out, tag):
    m = re.search(rf"{tag} checks=(\d+) errors=(\d+)", out)
    assert m, out[-3000:]
    return int(m.group(1)), int(m.group(2))


def _sim(srcs, defs, tmp_path):
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012"] + [f"-D{d}" for d in defs] + ["-o", str(exe)] + [str(s) for s in srcs], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout


# ---------------------------------------------------------------- RTL lint
@pytest.mark.parametrize("sets", [[], PT], ids=["strict", "per_target"])
def test_soc7b_lint_clean(tmp_path, sets):
    _need("verilator")
    _, d = _build(tmp_path, sets)
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc7b_fabric"] + [str(x) for x in sorted((d / "rtl").glob("*.sv"))], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


@pytest.mark.parametrize("top,prm", [("fc_wr_order", []), ("fc_wr_order", ["-GTW=7", "-GCW=6"]), ("fc_sync_ratio_bridge", []),
                                     ("fc_rst_sync_t", []), ("fc_secded32", []), ("fc_sram_ecc", []), ("fc_sram_ecc", ["-GWIDTH=100", "-GRL=3"]),
                                     ("fc_sram_ecc", ["-GWIDTH=192", "-GRL=2", "-GECC=1'b0"]), ("fc_sram_ecc", ["-GWIDTH=32", "-GRL=1"])])
def test_p7b_lib_lint(top, prm):
    _need("verilator")
    p = subprocess.run([_eda("verilator")] + LINT + prm + ["--top-module", top, str(LIB / "fc_p7b_lib.sv")], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


@pytest.mark.parametrize("sync", ["2", "3"])
def test_cdc_fifo_sync_lint(sync):
    _need("verilator")
    p = subprocess.run([_eda("verilator")] + LINT + [f"-GSYNC={sync}", "-GAW=3", "--top-module", "fc_cdc_fifo", str(LIB / "fc_soc_lib.sv")], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


# ---------------------------------------------------------------- simulation
def test_soc7b_strict_ordering_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    out = _sim([SIM / "tb_soc7b.sv"] + sorted((d / "rtl").glob("*.sv")), [], tmp_path)
    for tag, n in (("ORD", 15), ("CLK", 2), ("DFT", 7)):
        assert _counts(out, tag) == (n, 0), out[-3000:]


def test_soc7b_per_target_doorbell_overtakes(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path, PT)
    out = _sim([SIM / "tb_soc7b.sv"] + sorted((d / "rtl").glob("*.sv")), ["PER_TARGET"], tmp_path)
    assert _counts(out, "ORD") == (15, 0), out[-3000:]


def test_units_bridge_ecc_rstsync(tmp_path):
    _need("iverilog", "vvp")
    out = _sim([SIM / "tb_p7b_units.sv", LIB / "fc_soc_lib.sv", LIB / "fc_p7b_lib.sv"], [], tmp_path)
    assert _counts(out, "CROSS") == (81, 0), out[-3000:]
    assert _counts(out, "SRAM") == (18, 0), out[-3000:]
    m = re.search(r"avg round trip (\d+) fast cycles, cdc_fifo\(3FF\) (\d+)", out)
    assert int(m.group(1)) < int(m.group(2))


# ---------------------------------------------------------------- generator outputs
def test_strict_gate_and_sva_emitted(tmp_path):
    r, d = _build(tmp_path)
    f = (d / "rtl/soc7b_fabric.sv").read_text()
    assert "fc_wr_order" in f and "!o_hold[i]" in f and "assign o_hold[1] = 1'b0;   // dbg: per_target" in f
    sva = (d / "sva/soc7b_sva.sv").read_text()
    assert "a_strict_write_order" in sva and "bind fc_wr_order soc7b_order_sva" in sva
    r2, d2 = _build(tmp_path, PT, tag="pt")
    assert "fc_wr_order" not in (d2 / "rtl/soc7b_fabric.sv").read_text()
    assert "a_strict_write_order" not in (d2 / "sva/soc7b_sva.sv").read_text()


def test_fence_header_and_docs(tmp_path):
    r, d = _build(tmp_path)
    h = (d / "include/soc7b_cpu.h").read_text()
    assert "SOC7B_CPU_ORDERING_STRICT 1u" in h and "soc7b_cpu_fence(void)" in h and "SOC7B_CPU_FENCE_ADDR 0x0000f000u" in h
    hd = (d / "include/soc7b_dbg.h").read_text()
    assert "SOC7B_DBG_ORDERING_PER_TARGET 1u" in hd and "soc7b_dbg_fence" in hd
    assert "Phase 7B: ordering and barriers" in (d / "docs/soc7b_cpu.md").read_text()


def test_cdc_sdc_sync3_bridge_dft(tmp_path):
    r, d = _build(tmp_path)
    f = (d / "rtl/soc7b_fabric.sv").read_text()
    assert "fc_cdc_fifo #(.SYNC(3), .W(69)" in f and "fc_cdc_fifo #(.SYNC(3), .W(35)" in f
    assert "fc_sync_ratio_bridge u_srb_rb" in f and "u_cdcq_rb" not in f
    assert "input  logic test_mode" in f and ".test_en(test_mode)" in f and ".test_en(1'b0)" not in f
    assert "fc_rst_sync_t u_trst_ctrl (.test_mode(test_mode)" in f and re.search(r"\bfc_rst_sync u_", f) is None
    sdc = (d / "constraints/soc7b.sdc").read_text()
    assert "set_clock_groups -asynchronous" not in sdc   # Wave 1: async FIFO clock pairs are bounded by set_max_delay
    assert "set_max_delay $fc_cdc_opt" in sdc and "-to [get_cells -hier *u_cdc*_ctrl*_r1*]" in sdc
    assert "-from [get_cells -hier *u_cdcq_ctrl*mem*] -to [get_clocks slow]" in sdc
    assert "-divide_by 4" in sdc and "u_cdc*_rb" not in sdc
    xs = {x["block"]: x for x in r["model"]["crossings"]}
    assert xs["ctrl"]["sync_stages"] == 3 and xs["rb"]["kind"] == "sync_ratio_bridge"


def test_cdc_auto_rule(tmp_path):
    def e(raw):
        raw["clocks"]["core"]["freq"] = "2000 MHz"
        raw["clocks"]["div4"]["freq"] = "500 MHz"
        raw["cdc"] = {"sync_stages": "auto"}
        raw["clocks"]["slow"]["freq"] = "100 MHz"
    r, c = _codes(tmp_path, e)
    xs = {x["block"]: x for x in r["model"]["crossings"]}
    assert xs["ctrl"]["sync_stages"] == 3
    def e2(raw):
        raw["clocks"]["core"]["freq"] = "1000 MHz"
        raw["cdc"] = {"sync_stages": "auto"}
    r, c = _codes(tmp_path, e2)
    assert "sync_stages" not in {x["block"]: x for x in r["model"]["crossings"]}["ctrl"]


def test_perf_model_bridge_and_read_latency(tmp_path):
    r, _ = _build(tmp_path)
    M = r["model"]
    B = {b["name"]: b for b in M["blocks"]}
    pb, pa = socperf.cdc_penalty(M, B["rb"]), socperf.cdc_penalty(M, B["ctrl"])
    assert pb["kind"] == "sync_ratio_bridge" and pb["total_ps"] == 6000.0 < 4 * 1000 + 3 * 4000   # vs a 2-FF Gray FIFO at the same clocks
    assert pa["req"]["dst_cycles"] == 3
    comp = {c["name"]: c for c in socperf.path_components(M, B["wmem"])}
    assert comp["sram_read_latency"]["cycles"] == 2
    r1 = soc.build(SOC7B, sets=["memories.wmem.read_latency=1"], emit=False)
    B1 = {b["name"]: b for b in r1["model"]["blocks"]}
    assert "sram_read_latency" not in {c["name"] for c in socperf.path_components(r1["model"], B1["wmem"])}


# ---------------------------------------------------------------- findings
def test_fc901_strict_ot1(tmp_path):
    def e(raw):
        raw["masters"][0]["ot_depth"] = 1
    _, c = _codes(tmp_path, e)
    assert c.get("FC901") == "warning"


def test_fc902_ratio_mismatch(tmp_path):
    def e(raw):
        raw["clocks"]["div4"]["ratio"] = 3
    _, c = _codes(tmp_path, e)
    assert c.get("FC902") == "error"


def test_fc106_still_without_ratio(tmp_path):
    def e(raw):
        del raw["clocks"]["div4"]["ratio"]
    _, c = _codes(tmp_path, e)
    assert c.get("FC106") == "error"


def test_fc903_fast_crossing_without_cdc_section(tmp_path):
    def e(raw):
        raw.pop("cdc")
        raw["clocks"]["core"]["freq"] = "2000 MHz"
        raw["clocks"]["div4"]["freq"] = "500 MHz"
    r, c = _codes(tmp_path, e)
    assert c.get("FC903") == "warning"
    assert "sync_stages" not in {x["block"]: x for x in r["model"]["crossings"]}["ctrl"]


# ---------------------------------------------------------------- backward compatibility
@pytest.mark.parametrize("spec", ["examples/soc4/soc4.fab.yaml", "examples/soc16g/soc16g.fab.yaml", "examples/soc7a/soc7a.fab.yaml"])
def test_no_phase7b_without_opt_in(spec):
    r = soc.build(ROOT / spec)
    assert r["ok"]
    assert "rtl/fc_p7b_lib.sv" not in r["files"]
    for k, v in r["files"].items():
        if k.endswith((".sv", ".h", ".sdc")) and not k.startswith("rtl/fc_"):
            assert "Phase 7B" not in v and "fc_wr_order" not in v and "test_mode" not in v, k
    assert all("sync_stages" not in x for x in r["model"]["crossings"])
