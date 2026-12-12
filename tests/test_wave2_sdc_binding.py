"""Wave 2: every cell pattern in the generated CDC SDC must bind to real flops in a synthesized netlist.

Flow: generate soc4 -> Yosys (flattened, ASAP7 liberty, the project's synthesis script) -> OpenSTA reads the netlist and
the generated SDC. Needs yosys, sta and the ASAP7 liberty files (FC_ASAP7_LIB). Skips cleanly when one is missing.
"""
import re
import subprocess
from pathlib import Path

import pytest

from fabric_compiler import soc, tools
from fabric_compiler.backends import openroad

ROOT = Path(__file__).resolve().parents[1]
SOC4 = ROOT / "examples/soc4/soc4.fab.yaml"


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    yosys, sta = tools.find("yosys"), tools.find("sta")
    if not (yosys and sta):
        pytest.skip("yosys and sta (OpenSTA) are needed")
    libs = openroad.libs()
    if not libs:
        pytest.skip("set FC_ASAP7_LIB to the ASAP7 TT liberty folder")
    wd = tmp_path_factory.mktemp("sdc_bind")
    r = soc.build(SOC4)
    assert r["ok"]
    for rel, txt in r["files"].items():
        (wd / rel).parent.mkdir(parents=True, exist_ok=True)
        (wd / rel).write_text(txt)
    rtl = sorted((wd / "rtl").glob("*.sv"))
    rtl = [f for f in rtl if f.name == "fc_soc_lib.sv"] + [f for f in rtl if f.name != "fc_soc_lib.sv"]
    script = openroad.yosys_script(rtl, "soc4_fabric", wd / "soc4_flat.v", 500, keep_hier=False)
    assert "rename -wire" in script
    (wd / "syn.ys").write_text(script)
    p = subprocess.run([yosys, "-q", "-l", str(wd / "yosys.log"), "-s", str(wd / "syn.ys")], capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stderr[-2000:]
    return wd, sta, libs


def test_every_sdc_cell_pattern_binds_to_flops(synth):
    wd, sta, libs = synth
    sdc = (wd / "constraints/soc4.sdc").read_text()
    pats = sorted(set(re.findall(r"get_cells -hier (\S+?)\]", sdc)))
    assert len(pats) == 10   # 4 FIFO groups + 1 sync group, for each of uart and dsp
    tcl = [f"read_liberty {l}" for l in libs] + [f"read_verilog {wd / 'soc4_flat.v'}", "link_design soc4_fabric"]
    for pat in pats:
        tcl.append(f'set n 0; foreach c [get_cells -hier {pat}] {{ if {{[string match DFF* [get_property $c ref_name]]}} {{ incr n }} }}; puts "BIND {pat} $n"')
    tcl.append(f"read_sdc {wd / 'constraints/soc4.sdc'}")
    (wd / "bind.tcl").write_text("\n".join(tcl) + "\n")
    p = subprocess.run([sta, "-no_init", "-exit", str(wd / "bind.tcl")], capture_output=True, text=True, timeout=600)
    out = p.stdout + p.stderr
    bound = {m.group(1): int(m.group(2)) for m in re.finditer(r"^BIND (\S+) (\d+)$", out, re.M)}
    assert set(bound) == set(pats), out[-2000:]
    assert [k for k, v in bound.items() if v == 0] == [], bound
    assert "not found" not in out and "Error" not in out, out[-2000:]


def test_four_cdc_constraint_groups_bind_for_each_fifo_pair(synth):
    wd, sta, libs = synth
    sdc = (wd / "constraints/soc4.sdc").read_text()
    for blk in ("uart", "dsp"):
        req = f"*u_cdcq_{blk}*mem*"
        resp = f"*u_cdcs_{blk}*mem*"
        w1 = f"*u_cdc*_{blk}*_w1*"
        r1 = f"*u_cdc*_{blk}*_r1*"
        for pat in (req, resp, w1, r1):
            assert f"get_cells -hier {pat}]" in sdc, pat
