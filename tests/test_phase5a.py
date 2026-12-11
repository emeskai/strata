"""Phase 5A tests: external registers + external regions, arbitrary-width 64-bit-aligned memory windows with
coalescing (zero-bubble streaming), REG-2..6 + field side effects, composite pe[0..3] arrays, Discovery ID ROM,
SystemRDL 'external' import, firmware header helpers, Python model, viewer. RTL: Verilator -Wall + Icarus."""
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc
from fabric_compiler.cli import _eda, soc_lint
from fabric_compiler.emit import write_all
from fabric_compiler.rdl import import_rdl

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "examples/soc5/soc5.fab.yaml"
SIM = ROOT / "tests/sim"
LIB = ROOT / "fabric_compiler/rtl_lib"


def load_py(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def g5(tmp_path_factory):
    r = soc.build(SPEC)
    assert r["ok"], [f.message for f in r["findings"] if f.severity == "error"]
    d = tmp_path_factory.mktemp("soc5")
    write_all(r["files"], d)
    return r, d


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600, **kw)


def test_lint_clean(g5):
    lr = soc_lint(g5[1], "soc5_fabric")
    assert lr["ran"] and lr["exit"] == 0 and lr["count"] == 0, lr["messages"]


def test_coalescer_module_lint_clean():
    v = _eda("verilator")
    for top in ("fc_mem_coalesce", "fc_ext_region"):
        p = _run([v, "--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM", "--top-module", top,
                  str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_asic_lib.sv"), str(LIB / "fc_p5_lib.sv")])
        assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr


def test_deterministic_byte_identical():
    assert soc.build(SPEC)["files"] == soc.build(SPEC)["files"]


@pytest.mark.parametrize("pol,checks", [(0, 16), (1, 12), (2, 11), (3, 11)])
def test_sim_coalescer_unit(tmp_path, pol, checks):
    """100-bit x 16, stride 16 B. on_last_word: 4 sub-word writes -> 1 SRAM write, 4 reads -> 1 SRAM read,
    zero stall cycles on back-to-back write bursts (1 word/cycle), flush on entry switch, high bits read 0."""
    exe = tmp_path / "t.vvp"
    _run([_eda("iverilog"), "-g2012", f"-DPOL={pol}", "-o", str(exe), str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_asic_lib.sv"), str(LIB / "fc_p5_lib.sv"), str(SIM / "tb_mem_coalesce.sv")]).check_returncode()
    out = _run([_eda("vvp"), "-n", str(exe)]).stdout
    assert f"PASS: {checks} checks" in out and "FAIL" not in out, out


def _idrom(r):
    b = next(b for b in r["model"]["blocks"] if b.get("id_rom"))
    return {x["name"]: x["reset"] for x in b["registers"]}


def test_sim_full_soc5(g5):
    r, d = g5
    ids = _idrom(r)
    exe = d / "tb.vvp"
    src = sorted(str(p) for p in (d / "rtl").glob("*.sv")) + [str(SIM / "tb_soc5.sv")]
    _run([_eda("iverilog"), "-g2012", f"-DIDH_LO=32'h{ids['HASH_LO']:08x}", f"-DIDH_HI=32'h{ids['HASH_HI']:08x}", "-o", str(exe)] + src).check_returncode()
    out = _run([_eda("vvp"), "-n", str(exe)]).stdout
    assert "PASS: 79 checks" in out and "FAIL" not in out, out[-3000:]
    for t in ("T1 regs", "T2 external regs", "T3 external region", "T4 memory", "T5 composite pe", "T6 id rom"):
        assert t in out
    assert "e0w=1 e0r=1 e1w=2 e1r=2" in out


@pytest.mark.parametrize("w,stride", [(1, 8), (24, 8), (32, 8), (40, 8), (64, 8), (65, 16), (72, 16), (100, 16), (128, 16), (192, 24), (200, 32)])
def test_memory_stride_64bit_aligned(w, stride):
    g = soc.mem_geom({"entries": 4, "width_bits": w})
    assert g["stride_bytes"] == stride and g["stride_bytes"] % 8 == 0
    assert g["nsub"] == -(-w // 32) and g["coalescing"] == (w > 32)
    assert soc.mem_geom({"entries": 4, "width_bits": w, "align_bits": 128})["stride_bytes"] % 16 == 0


def test_memory_in_ir_header_python(g5):
    r, d = g5
    wm = next(b for b in r["model"]["blocks"] if b["name"] == "wmem")
    assert wm["kind"] == "memory" and wm["memory"]["stride_bytes"] == 16 and wm["memory"]["ctrl_offset"] == 256 and wm["span"] == 0x200
    h = (d / "include/soc5_host.h").read_text()
    for s in ("#define SOC5_HOST_WMEM_STRIDE 16u", "#define SOC5_HOST_WMEM_WIDTH_BITS 100u", "#define SOC5_HOST_WMEM_ENTRIES 16u",
              "#define SOC5_HOST_WMEM_ENTRY_ADDR(e) (SOC5_HOST_WMEM_BASE_ADDR + (uint32_t)(e) * 16u)", "static inline void soc5_host_wmem_write_entry("):
        assert s in h, s
    py = load_py(d / "sw/soc5_host_regs.py", "soc5_host_regs")
    assert py.wmem.entry_addr(3) == 0x4030 and py.wmem.STRIDE_BYTES == 16
    assert py.Node.join_entry(py.wmem.split_entry((1 << 100) - 1)) == (1 << 100) - 1


def test_c_header_macros_match_python_and_ir(g5, tmp_path):
    """Compile the host header with gcc and compare O(1) macros against the IR and the Python model."""
    r, d = g5
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("no gcc")
    py = load_py(d / "sw/soc5_host_regs.py", "soc5_host_regs2")
    B = {b["name"]: b for b in r["model"]["blocks"]}
    c = tmp_path / "t.c"
    lines = ['#include <stdio.h>', '#include "soc5_host.h"', "int main(void){"]
    for i in range(4):
        lines += [f'printf("%u %u %u %u %u\\n", (unsigned)SOC5_HOST_PE_BASE({i}), (unsigned)SOC5_HOST_PE_CTRL_BASE({i}), (unsigned)SOC5_HOST_PE_CTRL_GO({i}),'
                  f' (unsigned)SOC5_HOST_PE_MEM_ENTRY_ADDR({i}, 5), (unsigned)SOC5_HOST_PE_MEM_WORD_ADDR({i}, 7, 2));']
    lines += ['printf("%u %u %u\\n", (unsigned)SOC5_HOST_WMEM_ENTRY_ADDR(15), (unsigned)SOC5_HOST_REGS_CTRL_MODE_SLEEP, (unsigned)SOC5_HOST_IDROM_MAGIC_EXPECTED);', "return 0;}"]
    c.write_text("\n".join(lines))
    exe = tmp_path / "t"
    _run([gcc, "-std=c99", "-Wall", "-Werror", "-I", str(d / "include"), str(c), "-o", str(exe)]).check_returncode()
    rows = [list(map(int, l.split())) for l in _run([str(exe)]).stdout.split("\n") if l]
    for i in range(4):
        base = 0x10000 + i * 0x200
        assert rows[i] == [base, base, base + 4, base + 0x100 + 5 * 16, base + 0x100 + 7 * 16 + 8]
        assert B[f"pe{i}_ctrl"]["base"] == base and B[f"pe{i}_mem"]["base"] == base + 0x100
        assert py.pe[i].ctrl.base == base and py.pe[i].ctrl.GO == base + 4 and py.pe[i].mem.entry_addr(5) == base + 0x100 + 80
    assert rows[4] == [0x4000 + 15 * 16, 2, 0x46434944]
    assert py.REGS_CTRL_MODE.SLEEP == 2 and py.IDROM_EXPECTED["MAGIC"] == 0x46434944


def test_composite_array_ir_and_access(g5):
    r, _ = g5
    pe = [b for b in r["model"]["blocks"] if b.get("array", {}).get("name") == "pe"]
    assert len(pe) == 8 and {b["array"]["stride"] for b in pe} == {0x200}
    host = next(m for m in r["model"]["masters"] if m["name"] == "host")
    assert {v["block"] for v in host["map"]} >= {b["name"] for b in pe}


def test_composite_stride_errors(tmp_path):
    raw = yaml.safe_load(SPEC.read_text())
    pe = next(b for b in raw["blocks"] if b["name"] == "pe")
    pe["stride"] = 0x100
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    assert "FC122" in {f.code for f in soc.build(p)["findings"]}
    pe.pop("stride")
    pe["subblocks"][1]["offset"] = 0x180
    p.write_text(yaml.safe_dump(raw))
    assert "FC121" in {f.code for f in soc.build(p)["findings"]}


def test_external_ports_and_regs_rtl(g5):
    r, _ = g5
    top = r["files"]["rtl/soc5_fabric.sv"]
    for s in ("output logic xregs_EXT1_ext_rd_en", "input  logic xregs_EXT1_ext_ready", "output logic xreg_region_ext_req_valid",
              "input  logic xreg_region_ext_resp_err", "fc_ext_region #(", "fc_mem_coalesce #(.WIDTH(100), .ENTRIES(16), .STRIDE(16), .POLICY(0)",
              "output logic [63:0] regs_TS64_q", "output logic regs_DB_db_pulse", "output logic regs_CFG_GAIN_swmod"):
        assert s in top, s
    csr = r["files"]["rtl/soc5_regs_csr.sv"]
    assert "write-once" in csr and "read-to-clear" in csr and "atomic write: HI commits" in csr


def test_id_rom_ir_header_python_deterministic(g5, tmp_path):
    r, d = g5
    ids = _idrom(r)
    assert ids["MAGIC"] == 0x46434944 and ids["TILE_MASK"] == 0xF and ids["MAP_REVISION"] == 3 and ids["VARIANT_ID"] == 0
    assert _idrom(soc.build(SPEC)) == ids
    raw = yaml.safe_load(SPEC.read_text())
    next(b for b in raw["blocks"] if b["name"] == "pe")["count"] = 2
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    i2 = _idrom(soc.build(p))
    assert i2["TILE_MASK"] == 0x3 and (i2["HASH_LO"], i2["HASH_HI"]) != (ids["HASH_LO"], ids["HASH_HI"])
    h = (d / "include/soc5_mcu.h").read_text()
    assert f"#define SOC5_MCU_IDROM_HASH_LO_EXPECTED 0x{ids['HASH_LO']:08x}u" in h
    host = next(m for m in r["model"]["masters"] if m["name"] == "host")
    assert any(v["block"] == "id_rom" and v["perm"] == "RO" for v in host["map"])


def test_lock_by_validation(tmp_path):
    raw = yaml.safe_load(SPEC.read_text())
    raw["blocks"][0]["registers"][0]["fields"][1]["lock_by"] = "NOPE.X"
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    assert "FC125" in {f.code for f in soc.build(p)["findings"]}


def test_rdl_external_reg_side_effects_enum_wide(tmp_path):
    f = tmp_path / "x.rdl"
    f.write_text('''
enum mode_e { IDLE = 0; RUN = 1; };
addrmap blk {
  default regwidth = 32;
  reg { field { sw = rw; hw = r; encode = mode_e; } MODE[1:0] = 0; field { sw = rw; hw = w; onwrite = woclr; } IRQ[8:8] = 0;
        field { sw = r; hw = w; onread = rclr; } CNT[23:16] = 0; field { sw = rw; hw = r; swmod; } G[31:28] = 0; } CTRL @ 0x0;
  external reg { field { sw = rw; } D[31:0] = 0; } EXT @ 0x4;
  reg { regwidth = 64; field { sw = rw; hw = r; } V[63:0] = 0; } WIDE @ 0x8;
};''')
    b, fs = import_rdl(f)
    assert not [x for x in fs if x.severity == "error"], [x.message for x in fs]
    R = {r["name"]: r for r in b["registers"]}
    F = {x["name"]: x for x in R["CTRL"]["fields"]}
    assert F["MODE"]["enum"] == {"idle": 0, "run": 1} and F["IRQ"]["onwrite"] == "woclr" and F["CNT"]["onread"] == "rclr" and F["G"]["swmod"]
    assert R["EXT"]["external"] is True and R["WIDE"]["width"] == 64


def test_rdl_external_mem_and_addrmap(tmp_path):
    m = tmp_path / "m.rdl"
    m.write_text("addrmap mblk { external mem { mementries = 32; memwidth = 72; } ram @ 0x0; };")
    b, fs = import_rdl(m)
    assert not fs and b["memory"] == {"entries": 32, "width_bits": 72} and b["registers"] == []
    a = tmp_path / "a.rdl"
    a.write_text("addrmap inner { reg { field { sw = rw; } D[31:0] = 0; } R @ 0x0; reg { field { sw = rw; } D[31:0] = 0; } S @ 0xffc; };\n"
                 "addrmap outer { external inner sub @ 0x0; };")
    b, fs = import_rdl(a, "outer")
    assert not fs and b["external_region"]["size"] == 0x1000
    raw = yaml.safe_load(SPEC.read_text())
    raw["blocks"].append({"name": "rmem", "base": 0x8000, "rdl": str(m)})
    raw["blocks"].append({"name": "rext", "base": 0x9000, "rdl": str(a), "rdl_top": "outer"})
    raw["masters"][0]["view"]["access"].update({"rmem": "RW", "rext": "RW"})
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    r = soc.build(p)
    assert r["ok"], [x.message for x in r["findings"] if x.severity == "error"]
    B = {b["name"]: b for b in r["model"]["blocks"]}
    assert B["rmem"]["kind"] == "memory" and B["rmem"]["memory"]["stride_bytes"] == 16 and B["rext"]["kind"] == "external"


def test_viewer_shows_memory_external_composite(g5):
    r, _ = g5
    from fabric_compiler import viewer
    html = r["files"]["viewer.html"]
    assert not viewer.external_refs(html)
    fam = {f["name"]: f for f in viewer.families(r["model"])}
    assert fam["wmem"]["memory"]["stride_bytes"] == 16 and fam["xreg_region"]["kind"] == "external"
    assert fam["pe_mem"]["array"]["name"] == "pe" and fam["pe_mem"]["count"] == 4
    assert "memory window" in html and "composite" in html


CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


@pytest.mark.skipif(not CHROME, reason="no headless browser on this machine")
def test_viewer_soc5_headless_browser(g5):
    out = g5[1] / "viewer.html"
    p = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=5000", "--dump-dom", f"file://{out}#selftest"],
                       capture_output=True, text=True, timeout=120)
    m = re.search(r'data-selftest="([^"]*)"', p.stdout)
    assert m and m.group(1).startswith("pass:"), m and m.group(1)


def test_pre_5a_outputs_unchanged_for_soc4():
    """No Phase 5A file appears for a spec that uses none of the new features."""
    r = soc.build(ROOT / "examples/soc4/soc4.fab.yaml")
    assert "rtl/fc_p5_lib.sv" not in r["files"] and not any(k.endswith("_csr.sv") for k in r["files"])
    assert "Phase 5A" not in r["files"]["sw/soc4_host_regs.py"]
    # arrays gain O(1) indexed macros in the header (firmware helper), nothing else changes
    assert "#define SOC4_HOST_TILE_BASE(i) (0x00008000u + (uint32_t)(i) * 0x100u)" in r["files"]["include/soc4_host.h"]
