"""Wave 3 part 2: per-master non-blocking response return (flat core and fc root splitter)."""
import subprocess
from pathlib import Path

from edatools import eda as _eda, need as _need
from fabric_compiler import soc
from fabric_compiler.emit import write_all

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "tests/sim"
SOC9 = ROOT / "examples/soc9/soc9.fab.yaml"
W3PM = SIM / "w3pm.fab.yaml"


def _sim(tb, d, tmp_path):
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012", "-o", str(exe), str(SIM / tb)] + sorted(str(p) for p in (d / "rtl").glob("*.sv")),
                       capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout


def test_flat_core_structure():
    rtl = soc.build(str(W3PM))["files"]["rtl/w3pm_fabric.sv"]
    assert "u_order_m0" in rtl and "u_order_m1" in rtl and "u_err_m1" in rtl and " u_order (" not in rtl
    assert "u_towner_0" in rtl and "u_towner_1" in rtl   # both targets are shared by cpu and dbg
    one = soc.build(str(ROOT / "examples/soc7c/soc7c.fab.yaml"))["files"]["rtl/soc7c_fabric.sv"]
    assert " u_order (" in one and "u_order_m0" not in one   # a single-master fabric keeps the one order FIFO


def test_root_splitter_per_master_channels():
    r = soc.build(str(SOC9))
    top = r["files"]["rtl/soc9_split_top_split.sv"]
    assert "up_req_mid" in top and "output logic [1:0] up_resp_valid" in top and "u_om1" in top and "u_ow0" in top
    assert "u_order_m1" in r["files"]["rtl/soc9_fabric.sv"]
    bus = soc.build(str(ROOT / "examples/soc8/soc8_bus.fab.yaml"))["files"]
    assert "up_req_mid" in bus["rtl/soc8_split_top_split.sv"]   # fc root: per master
    assert "up_req_mid" not in bus["rtl/soc8_split_hier_c.sv"]   # below the AXI4-Lite boundary (no IDs): one order


def test_flat_no_cross_master_hol(tmp_path):
    _need("iverilog", "vvp")
    write_all(soc.build(str(W3PM))["files"], tmp_path)
    out = _sim("tb_wave3_per_master.sv", tmp_path, tmp_path)
    assert "PASS: 12 checks" in out and "FAIL" not in out, out[-3000:]


def test_soc9_dbg_reads_cfg_while_cpu_hung(tmp_path):
    _need("iverilog", "vvp")
    write_all(soc.build(str(SOC9))["files"], tmp_path)
    out = _sim("tb_soc9.sv", tmp_path, tmp_path)
    assert "PASS 50/50" in out, out[-3000:]
    line = next(x for x in out.splitlines() if x.startswith("DBG_WHILE_HUNG"))
    kv = dict(p.split("=") for p in line.split()[1:])
    assert int(kv["dbg_cycles"]) < 25 and 400 <= int(kv["cpu_timeout_lat"]) < 440
    assert "LAT sub=53 cfg=10" in out   # no added latency on the normal path


def test_lint_per_master_fabrics(tmp_path):
    _need("verilator", "slang")
    lint = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
    for spec, top in ((W3PM, "w3pm_fabric"), (SOC9, "soc9_fabric")):
        d = tmp_path / top
        write_all(soc.build(str(spec))["files"], d)
        src = sorted(str(p) for p in (d / "rtl").glob("*.sv")) + sorted(str(p) for p in (d / "sva").glob("*.sv"))
        p = subprocess.run([_eda("verilator")] + lint + ["--top-module", top] + src, capture_output=True, text=True)
        assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]
        s = subprocess.run([_eda("slang"), "--top", top] + src, capture_output=True, text=True)
        assert "0 errors, 0 warnings" in s.stdout + s.stderr, (s.stdout + s.stderr)[-2000:]
