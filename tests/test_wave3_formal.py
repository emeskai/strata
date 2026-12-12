"""Wave 3: SymbiYosys bounded model checks (BMC) and cover checks on the crossing, isolation and timeout primitives.

Each .sby file in formal/ has a 'bmc' task (every assertion holds for all inputs up to the depth) and a 'cover' task
(the interesting scenarios are reachable, so the assertions are not vacuous). Skips cleanly without sby / yices.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from edatools import eda

FORMAL = Path(__file__).resolve().parent.parent / "formal"
JOBS = ["fc_cdc_fifo", "fc_iso", "fc_timeout", "fc_p9_timeout"]


@pytest.mark.parametrize("job", JOBS)
def test_formal(job, tmp_path):
    sby = eda("sby")
    eda("yosys")
    eda("yosys-smtbmc")
    eda("yices-smt2")
    work = tmp_path / "f"
    shutil.copytree(FORMAL, work, ignore=shutil.ignore_patterns("fc_*_bmc", "fc_*_cover", "fc_*_prove"))
    (tmp_path / "fabric_compiler").symlink_to(FORMAL.parent / "fabric_compiler")
    env = dict(__import__("os").environ)
    env["PATH"] = str(Path(sby).parent) + ":" + env.get("PATH", "")
    p = subprocess.run([sby, "-f", f"{job}.sby"], cwd=work, capture_output=True, text=True, env=env, timeout=1200)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out[-3000:]
    assert out.count("DONE (PASS, rc=0)") == 2, out[-3000:]
