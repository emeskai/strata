"""Phase 7C: per-block soft (warm) reset with drain-before-reset + REG-7 warm-sticky fields, SECDED memory wiring and SRAM
sleep pins (fc_mem_core + fc_sram_ecc). Schema, findings FC904-FC907,
generated CSR warm reset, C header, Verilator -Wall, Icarus end-to-end sim, and no change for specs that do not opt in."""
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
SOC7C = ROOT / "examples/soc7c/soc7c.fab.yaml"


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _build(tmp_path, spec=SOC7C):
    r = soc.build(spec)
    assert r["ok"], [(f.code, f.message) for f in r["findings"] if f.severity == "error"]
    d = tmp_path / "o"
    for k, v in r["files"].items():
        p = d / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    return r, d


def _codes(tmp_path, edit):
    raw = yaml.safe_load(SOC7C.read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw, sort_keys=False))
    r = soc.build(p, emit=False)
    return r, {f.code: f.severity for f in r["findings"]}


def test_soc7c_builds_clean():
    r = soc.build(SOC7C)
    assert r["ok"] and not r["findings"]
    assert "rtl/fc_p7c_lib.sv" in r["files"]
    assert r["model"]["soft_reset"] == {"ctrl": "soft_rst", "blocks": ["sr"]}


def test_csr_warm_reset_skips_sticky(tmp_path):
    r, _ = _build(tmp_path)
    csr = r["files"]["rtl/soc7c_sr_csr.sv"]
    assert "input logic warm_rst_n" in csr
    warm = csr.split("if (!warm_rst_n) begin")[1].split("end")[0]
    assert "r_CFG[15:0] <= 16'h3;" in warm
    assert "r_CFG[31:16]" not in warm and "r_STICKY" not in warm   # warm_sticky field / register


def test_fabric_wiring(tmp_path):
    r, _ = _build(tmp_path)
    f = r["files"]["rtl/soc7c_fabric.sv"]
    assert "fc_soft_rst_ctrl u_srst_sr" in f and ".test_mode(test_mode)" in f
    assert ".warm_rst_n(sr_wrst_n)" in f
    hdr = f.split(");", 1)[0]
    assert "soft_rst_" not in hdr   # control block's hw ports stay internal
    assert "soft_rst_STATUS_BUSY_hw_wdata = {sr_srbusy}" in f


def test_header_helpers(tmp_path):
    r, _ = _build(tmp_path)
    h = r["files"]["include/soc7c_cpu.h"]
    assert "#define SOC7C_CPU_SOFT_RST_SR_BIT (1u << 0)" in h
    assert "#define SOC7C_CPU_SOFT_RST_SR_DONE (1u << 16)" in h
    assert "SOC7C_CPU_SR_CFG_KEEP_WARM_STICKY 1u" in h and "SOC7C_CPU_SR_STICKY_VALUE_WARM_STICKY 1u" in h


def test_no_dft_ties_test_mode(tmp_path):
    r, _ = _codes(tmp_path, lambda raw: raw.pop("dft"))
    r = soc.build(tmp_path / "s.fab.yaml")
    assert r["ok"] and ".test_mode(1'b0)" in r["files"]["rtl/soc7c_fabric.sv"]


def test_fc904_sticky_without_soft_reset(tmp_path):
    def e(raw):
        raw["blocks"][0]["soft_reset"] = False
    _, c = _codes(tmp_path, e)
    assert c.get("FC904") == "warning"


def test_fc905_missing_ctrl(tmp_path):
    _, c = _codes(tmp_path, lambda raw: raw.pop("soft_reset_ctrl"))
    assert c.get("FC905") == "error"


def test_fc905_async_block(tmp_path):
    def e(raw):
        raw["clocks"]["slow"] = {"freq": "100 MHz", "group": "slow"}
        raw["blocks"][0]["clock"] = "slow"
    _, c = _codes(tmp_path, e)
    assert c.get("FC905") == "error"


def test_schema_rejects_bad_type(tmp_path):
    def e(raw):
        raw["blocks"][0]["soft_reset"] = "yes"
    _, c = _codes(tmp_path, e)
    assert c.get("FC001") == "error"


def test_soc7c_lint_clean(tmp_path):
    _need("verilator")
    _, d = _build(tmp_path)
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "soc7c_fabric"] + [str(x) for x in sorted((d / "rtl").glob("*.sv"))], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-3000:]


def test_p7c_lib_lint():
    _need("verilator")
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "fc_soft_rst_ctrl", str(LIB / "fc_p7c_lib.sv")], capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-3000:]


def test_soc7c_soft_reset_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / "tb_soc7c.sv")] + [str(s) for s in sorted((d / "rtl").glob("*.sv"))], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout
    m = re.search(r"SR checks=(\d+) errors=(\d+)", out)
    assert m and (int(m.group(1)), int(m.group(2))) == (20, 0), out[-3000:]
    dm = re.search(r"request->warm_rst_n (\d+) cycles \(controller DRAIN (\d+) cycles, EXT stalled (\d+)", out)
    assert dm and int(dm.group(2)) >= int(dm.group(3))


@pytest.mark.parametrize("spec", ["examples/soc4/soc4.fab.yaml", "examples/soc7a/soc7a.fab.yaml", "examples/soc7b/soc7b.fab.yaml"])
def test_no_phase7c_without_opt_in(spec):
    r = soc.build(ROOT / spec)
    assert r["ok"]
    assert "rtl/fc_p7c_lib.sv" not in r["files"] and "soft_reset" not in r["model"]
    for k, v in r["files"].items():
        if k.endswith((".sv", ".h")) and not k.startswith("rtl/fc_"):
            assert "Phase 7C" not in v and "warm_rst_n" not in v, k



# ---------------------------------------------------------------- Phase 7C memories: ECC wiring + sleep pins
def test_mem_core_ports_and_header(tmp_path):
    r, _ = _build(tmp_path)
    f = r["files"]["rtl/soc7c_fabric.sv"]
    hdr = f.split(");", 1)[0]
    assert "output logic [77:0] emem_mem_wdata" in hdr and "input  logic [77:0] emem_mem_rdata" in hdr
    assert "emem_mem_rvalid" not in hdr   # fixed-latency macro: rvalid generated by fc_sram_ecc
    for p in ("emem_sbe_irq", "emem_dbe_irq", "emem_mem_ls", "emem_mem_dslp", "emem_mem_sd"):
        assert f"output logic {p}" in hdr
    assert "fc_mem_core #(" in f and "fc_sram_ecc #(.WIDTH(64), .IW(4), .RL(2), .ECC(1'b1))" in f
    assert "rtl/fc_p7b_lib.sv" in r["files"]
    h = r["files"]["include/soc7c_cpu.h"]
    for k in ("ECC_INJ_ADDR 0x00010084u", "SBE_COUNT_ADDR 0x00010088u", "ECC_STATUS_ADDR 0x0001008cu", "MEM_PWR_ADDR 0x00010090u"):
        assert f"SOC7C_CPU_EMEM_{k}" in h
    g = next(b for b in r["model"]["blocks"] if b["name"] == "emem")["memory"]
    assert g["ecc"] == "secded" and g["sleep_pins"] and g["read_latency"] == 2


def test_read_latency_alone_keeps_7b_pins():
    r = soc.build(ROOT / "examples/soc7b/soc7b.fab.yaml")
    f = r["files"]["rtl/soc7b_fabric.sv"]
    assert "input  logic wmem_mem_rvalid" in f and "fc_mem_coalesce #(" in f and "fc_mem_core" not in f


def test_fc906_ecc_with_rmw(tmp_path):
    def e(raw):
        raw["memories"][0]["coalescing"] = {"commit_policy": "always_rmw"}
    _, c = _codes(tmp_path, e)
    assert c.get("FC906") == "error"


@pytest.mark.parametrize("pt", ["1r1w", "2rw"])
def test_fc907_dual_port_needs_hw_port(tmp_path, pt):
    def e(raw):
        raw["memories"][0]["port_type"] = pt
    _, c = _codes(tmp_path, e)
    assert c.get("FC907") == "error"


def test_dual_port_pins(tmp_path):
    r, _ = _build(tmp_path)
    hdr = r["files"]["rtl/soc7c_fabric.sv"].split(");", 1)[0]
    for p in ("dmem_mem_wr_addr", "dmem_mem_rd_addr", "qmem_mem_a_addr", "qmem_mem_b_addr", "qmem_mem_b_rdata"):
        assert p in hdr
    assert "smem_mem_rvalid" in hdr and "dmem_mem_rvalid" not in hdr and "qmem_mem_a_rvalid" not in hdr
    f = r["files"]["rtl/soc7c_fabric.sv"]
    assert ".PT(1)) u_mem_dmem" in f and ".PT(2)) u_mem_qmem" in f and "u_sramb_qmem" in f


def test_perf_model_port_contention(tmp_path):
    def e(raw):
        for m in raw["memories"][1:]:
            m["hw_load"] = 0.5
    r, _ = _codes(tmp_path, e)
    r = soc.build(tmp_path / "s.fab.yaml")
    import json
    perf = json.loads(r["files"]["perf.json"])
    res = perf["resources"]
    assert "SW service x2.000" in res["leaf:smem"]["desc"] and "SW service x1.333" in res["leaf:dmem"]["desc"] and "x1.000" in res["leaf:qmem"]["desc"]
    s1, s2, s3 = (res[f"leaf:{n}"]["capacity_mops"] for n in ("qmem", "dmem", "smem"))
    assert s1 > s2 > s3   # SW capacity: 2RW > 1R1W > 1RW (HW takes half the 1RW port, a quarter of 1R1W)


def test_ecc_sleep_span_grows_only_when_needed():
    assert soc.block_span({"kind": "memory", "memory": {"entries": 30, "width_bits": 64}}) == 0x100
    assert soc.block_span({"kind": "memory", "memory": {"entries": 30, "width_bits": 64, "ecc": "secded"}}) == 0x200


@pytest.mark.parametrize("prm", [["-GECCW=1", "-GSLP=1"], ["-GECCW=0", "-GSLP=1", "-GWIDTH=32"], ["-GECCW=1", "-GHW_PORT=1", "-GATOM=1"],
                                 ["-GECCW=1", "-GSLP=1", "-GWIDTH=100", "-GSTRIDE=16", "-GPOLICY=1"],
                                 ["-GPT=1", "-GHW_PORT=1", "-GATOM=1"], ["-GPT=2", "-GHW_PORT=1", "-GATOM=1", "-GECCW=1", "-GSLP=1"],
                                 ["-GPT=1", "-GHW_PORT=1", "-GATOM=1", "-GHW_PRIO=2", "-GMSC=4", "-GWIDTH=100", "-GSTRIDE=16"]],
                         ids=["ecc_slp", "slp32", "ecc_hw", "w100_shadow", "1r1w", "2rw_ecc_slp", "1r1w_rr_w100"])
def test_mem_core_lint(prm):
    _need("verilator")
    srcs = [str(LIB / x) for x in ("fc_p7c_lib.sv", "fc_p5_lib.sv", "fc_asic_lib.sv", "fc_soc_lib.sv")]
    p = subprocess.run([_eda("verilator")] + LINT + prm + ["--top-module", "fc_mem_core"] + srcs, capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-3000:]


def test_soc7c_ecc_sleep_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / "tb_soc7c.sv")] + [str(s) for s in sorted((d / "rtl").glob("*.sv"))], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout
    m = re.search(r"MEM checks=(\d+) errors=(\d+)", out)
    assert m and (int(m.group(1)), int(m.group(2))) == (37, 0), out[-3000:]


def test_soc7c_dual_port_sim(tmp_path):
    _need("iverilog", "vvp")
    _, d = _build(tmp_path)
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / "tb_soc7c.sv")] + [str(s) for s in sorted((d / "rtl").glob("*.sv"))], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout
    m = re.search(r"DP checks=(\d+) errors=(\d+)", out)
    assert m and (int(m.group(1)), int(m.group(2))) == (27, 0), out[-3000:]
    assert "fc_mem_core:" not in out   # no port-collision / same-entry hazard assertion fired
    p = re.search(r"1RW (\d+) cycles, (\d+) dual-issue cycles; 1R1W (\d+) cycles, (\d+) dual-issue cycles; 2RW (\d+) cycles, (\d+) dual", out)
    c1, k1, c2, k2, c3, k3 = map(int, p.groups())
    assert k1 == 0 and k2 > 0 and k3 > 0 and c2 < c1 and c3 < c1

