"""Wave 1 review fixes: independent-reset-safe crossings, power-up race, timeout downstream-reset flush, portable CDC
SDC and fail-closed security defaults."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"


def _eda(n):
    for p in (shutil.which(n), f"/workspace/eda/oss-cad-suite/bin/{n}"):
        if p and Path(p).exists():
            return p
    return None


def test_sim_wave1_crossing_resets_power_and_timeout_flush(tmp_path):
    iv, vvp = _eda("iverilog"), _eda("vvp")
    if not (iv and vvp):
        pytest.skip("iverilog not found")
    out = tmp_path / "w1"
    subprocess.run([iv, "-g2012", "-o", str(out), str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_p9_lib.sv"), str(SIM / "tb_wave1_fixes.sv")],
                   check=True, capture_output=True, text=True)
    r = subprocess.run([vvp, "-n", str(out)], capture_output=True, text=True, timeout=600)
    assert "PASS: 48 checks" in r.stdout and "FAIL" not in r.stdout, r.stdout[-3000:]


def _build(name):
    r = soc.build(str(ROOT / f"examples/{name}/{name}.fab.yaml"))
    assert r["ok"]
    return r


@pytest.mark.parametrize("name", ["soc4", "soc9", "soc7a", "soc7b"])
def test_sdc_no_clock_groups_on_cdc_pairs_and_portable(name):
    r = _build(name)
    sdc = next(v for k, v in r["files"].items() if k.endswith(".sdc"))
    assert "set_clock_groups -asynchronous" not in sdc
    assert "-datapath_only 1" not in sdc and "-datapath_only 0" not in sdc   # only behind the Vivado switch
    assert "set_false_path -from [get_ports {" in sdc
    for nm in ("u_cdcq_", "u_p9cdcq_"):
        for m in re.finditer(nm + r"(\w+)\*mem", sdc):
            blk = m.group(1)
            assert re.search(rf"\*_w1\*", sdc) and re.search(rf"\*_r1\*", sdc), blk


def test_crossing_resets_coupled_and_iso_gated():
    rtl = _build("soc4")["files"]["rtl/soc4_fabric.sv"]
    m = re.search(r"fc_rst_sync u_crst_uart \(.clk\(clk_\w+\), .arst_n\(([^)]*)\)", rtl)
    t = re.search(r"fc_rst_sync u_trst_uart \(.clk\(clk_\w+\), .arst_n\(([^)]*)\)", rtl)
    assert m and t and m.group(1) == t.group(1) and "&&" in m.group(1)
    assert re.search(r"u_iso_uart \(.*\.pwr_on\(uart_rdy\)", rtl)
    rtl9 = _build("soc9")["files"]["rtl/soc9_fabric.sv"]
    assert ".pwr_on(p9rdy_sub)" in rtl9 and "u_p9pws_sub" in rtl9


def _raw7a():
    return yaml.safe_load((ROOT / "examples/soc7a/soc7a.fab.yaml").read_text())


def test_fail_closed_default_master_without_axprot(tmp_path):
    raw = _raw7a()
    d = next(m for m in raw["masters"] if m["name"] == "dbg")
    del d["secure"], d["privileged"]
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    r = soc.build(str(p))
    m = next(m for m in r["model"]["masters"] if m["name"] == "dbg")
    assert m["security"]["secure"] is False and m["security"]["privileged"] is False
    assert any((f["code"] if isinstance(f, dict) else f.code) == "FC804" for f in r["findings"])
    assert "static prot (secure=False, privileged=False)" in r["files"]["rtl/soc7a_fabric.sv"]


def test_firewall_and_faultcap_always_secure_privileged():
    M = _build("soc7a")["model"]
    for b in M["blocks"]:
        if b.get("kind") in ("firewall", "faultcap"):
            assert b["require_secure"] and b["require_privileged"], b["name"]
