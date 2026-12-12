"""Timeout-recovery fixes in fc_leaf_timeout (Phase 7A) and fc_p9_part_timeout (Phase 9).

1. The late-response counter (drop) can never wrap: admission needs drop + in-flight + parked offer < 255.
2. A timed-out request that is already offered downstream is never withdrawn: it stays valid and unchanged until the
   receiver accepts it, and its late response is drained. READY on the deadline cycle completes normally.
tests/sim/tb_timeout_fixes.sv checks both with a per-cycle valid/ready stability monitor and an in-order scoreboard."""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
TB = ROOT / "tests/sim/tb_timeout_fixes.sv"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
DUTS = {
    "fc_leaf_timeout": ([], [LIB / f for f in ("fc_soc_lib.sv", "fc_asic_lib.sv", "fc_p5_lib.sv", "fc_p7a_lib.sv")]),
    "fc_p9_part_timeout": (["-DPART"], [LIB / f for f in ("fc_soc_lib.sv", "fc_p9_lib.sv")]),
}
CHECKS = {"fc_leaf_timeout": 37, "fc_p9_part_timeout": 39}


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


@pytest.mark.parametrize("top", sorted(DUTS))
@pytest.mark.parametrize("prm", [["-GTO=64", "-GAW=2"], ["-GTO=3", "-GAW=1"], ["-GTO=8", "-GAW=2"], ["-GTO=400", "-GAW=3"]])
def test_lint_wall_zero_warnings(top, prm):
    _need("verilator")
    p = subprocess.run([_eda("verilator")] + LINT + prm + ["--top-module", top] + [str(x) for x in DUTS[top][1]],
                       capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr[-2000:]


@pytest.mark.parametrize("top", sorted(DUTS))
def test_sim_drop_boundary_deadline_ready_stall_recovery(top, tmp_path):
    _need("iverilog", "vvp")
    defs, libs = DUTS[top]
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012"] + defs + ["-o", str(exe), str(TB)] + [str(x) for x in libs
                       if x.name in ("fc_soc_lib.sv", "fc_p7a_lib.sv", "fc_p9_lib.sv")], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=300).stdout
    assert f"DUT {top}" in out, out[-2000:]
    assert f"PASS: {CHECKS[top]} checks" in out and "FAIL" not in out, out[-3000:]
    assert "STAB_VIOLATIONS=0" in out and "STAB " not in out and "WRAP " not in out, out[-3000:]
    m = re.search(r"T1_boundary=(\d+) T2A_deadline_ready=(\d+) T2B_stall_recovery=(\d+) T3_random=(\d+)", out)
    assert m and all(int(x) > 0 for x in m.groups()), out[-2000:]
