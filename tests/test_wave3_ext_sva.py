"""Wave 3 part 2: APB4 / AXI4-Lite master ports for external blocks, and post-security checks that run in simulation."""
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from edatools import eda as _eda, need as _need
from fabric_compiler import soc
from fabric_compiler.emit import write_all

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "tests/sim"
W3 = SIM / "w3ext.fab.yaml"
SOC7A = ROOT / "examples/soc7a/soc7a.fab.yaml"
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]


def _w3(tmp_path):
    r = soc.build(str(W3))
    assert r["ok"], r["findings"]
    write_all(r["files"], tmp_path)
    return r


def test_ext_bus_schema_default_is_backward_compatible():
    r = soc.build(str(SOC7A))
    ext = next(b for b in r["model"]["blocks"] if b["name"] == "ext")
    assert "ext_bus" not in ext and "ext_ext_req_valid" in r["files"]["rtl/soc7a_fabric.sv"]


def test_ext_bus_ports_and_bridges(tmp_path):
    r = _w3(tmp_path)
    rtl = r["files"]["rtl/w3ext_fabric.sv"]
    for p in ("psel", "penable", "pwrite", "paddr", "pwdata", "pstrb", "prdata", "pready", "pslverr"):
        assert re.search(rf"logic (\[\d+:0\] )?apbx_ext_{p}\b", rtl), p
    for p in ("awaddr", "awprot", "awvalid", "awready", "wdata", "wstrb", "wvalid", "wready", "bresp", "bvalid", "bready",
              "araddr", "arprot", "arvalid", "arready", "rdata", "rresp", "rvalid", "rready"):
        assert re.search(rf"logic (\[\d+:0\] )?axix_ext_{p}\b", rtl), p
    assert "fc_bus_apb4_m u_ext_apbx" in rtl and "fc_p8_axil_m" in rtl and "rtl/fc_p8_lib.sv" in r["files"]
    assert "m_prot[i] ^ 3'b010" in rtl and "fc_leaf_timeout" in rtl


def test_axi_ext_size_limit(tmp_path):
    raw = yaml.safe_load(W3.read_text())
    raw["blocks"][2]["size"] = 1 << 30
    raw["blocks"][2]["base"] = 1 << 30
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    r = soc.build(str(p))
    assert not r["ok"] and any(f.code == "FC840" for f in r["findings"])


def test_ext_bus_lint_verilator_and_slang(tmp_path):
    _need("verilator", "slang")
    _w3(tmp_path)
    src = sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv")) + [str(tmp_path / "sva/w3ext_sva.sv")]
    p = subprocess.run([_eda("verilator")] + LINT + ["--top-module", "w3ext_fabric"] + src, capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]
    s = subprocess.run([_eda("slang"), "--top", "w3ext_fabric"] + src, capture_output=True, text=True)
    assert s.returncode == 0 and "0 errors, 0 warnings" in (s.stdout + s.stderr), (s.stdout + s.stderr)[-2000:]


def test_ext_bus_sim_real_apb4_and_axi4lite_slaves(tmp_path):
    _need("iverilog", "vvp")
    _w3(tmp_path)
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / "tb_wave3_ext.sv")] + sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv")),
                       capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=300).stdout
    assert "PASS: 36 checks" in out and "FAIL" not in out, out[-3000:]


def _soc7a_sim(tmp_path, mode, inject=False):
    r = soc.build(str(SOC7A), sets=[f"hierarchy={mode}"])
    assert r["ok"]
    write_all(r["files"], tmp_path)
    f = tmp_path / "rtl/soc7a_fabric.sv"
    if inject:   # fault injection: the security stage stops denying cpu requests
        t, n = re.subn(r"assign m_sdeny\[0\] = .*;", "assign m_sdeny[0] = 1'b0;", f.read_text())
        assert n == 1
        f.write_text(t)
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-DFC_SIM_ASSERT", "-o", str(exe), str(SIM / "tb_soc7a.sv")]
                       + sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv")), capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=900).stdout


@pytest.mark.parametrize("mode", ["flat", "grouped"])
def test_post_security_checks_run_in_simulation(mode, tmp_path):
    _need("iverilog", "vvp")
    out = _soc7a_sim(tmp_path, mode)
    assert "PASS: 242 checks" in out and "FC_ASSERT_FAIL" not in out, out[-3000:]


@pytest.mark.parametrize("mode", ["flat", "grouped"])
def test_post_security_checks_catch_injected_fault(mode, tmp_path):
    _need("iverilog", "vvp")
    out = _soc7a_sim(tmp_path, mode, inject=True)
    assert "FC_ASSERT_FAIL a_cpu_keys_1000_denied" in out
    if mode == "flat":
        assert "FC_ASSERT_FAIL a_cpu_keys_1000_no_req_valid" in out


def test_post_security_checks_derived_from_spec():
    rtl = soc.build(str(SOC7A), sets=["hierarchy=flat"])["files"]["rtl/soc7a_fabric.sv"]
    blk = rtl[rtl.index("ifdef FC_SIM_ASSERT"):rtl.index("endif", rtl.index("ifdef FC_SIM_ASSERT"))]
    assert "m_sdeny" not in blk   # independent of the generated security stage
    assert "a_dbg_cfg_6000_denied" in blk and "fw_wlock" in blk
