"""Phase 7A: widened master bundle + dynamic security (AxPROT, on_deny, lock-until-reset firewall), per-leaf timeouts
with fault capture (FAB-7), memory entry atomicity + shadow-commit register banks (REG-8), broadcast / multicast windows
and starvation bounds. RTL lint (Verilator -Wall), Icarus simulation, findings FC801-FC812, generated C / Python /
docs, the boot-time model and byte-identical output for specs that use none of it."""
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc
from fabric_compiler.emit import write_all

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"
EDA = Path("/workspace/eda/oss-cad-suite/bin")
LIBS = [str(LIB / f) for f in ("fc_soc_lib.sv", "fc_asic_lib.sv", "fc_p5_lib.sv", "fc_p7a_lib.sv")]
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]
SOC7A = ROOT / "examples/soc7a/soc7a.fab.yaml"
PE64 = ["blocks.pe.count=64"]


def _eda(n):
    p = EDA / n
    return str(p) if p.exists() else None


def _need(*tools):
    for t in tools:
        if not _eda(t):
            pytest.skip(f"{t} missing")


def _lint(src, top, prm=()):
    p = subprocess.run([_eda("verilator")] + LINT + list(prm) + ["--top-module", top] + list(src), capture_output=True, text=True)
    assert p.returncode == 0 and "%Warning" not in p.stderr, (top, prm, p.stderr[-2000:])


def _sim(srcs, defs, tmp_path, timeout=900):
    exe = tmp_path / "t.vvp"
    c = subprocess.run([_eda("iverilog"), "-g2012"] + [f"-D{d}" for d in defs] + ["-o", str(exe)] + list(srcs), capture_output=True, text=True)
    assert c.returncode == 0, c.stderr[-2000:]
    return subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=timeout).stdout


def _codes(tmp_path, edit, sets=()):
    raw = yaml.safe_load(SOC7A.read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw, sort_keys=False))
    r = soc.build(p, sets=list(sets), emit=False)
    return r, {f.code: f.severity for f in r["findings"]}


def _blk(raw, name):
    return next(b for b in raw["blocks"] + raw.get("memories", []) if b["name"] == name)


def _mst(raw, name):
    return next(m for m in raw["masters"] if m["name"] == name)


@pytest.fixture(scope="module")
def g7(tmp_path_factory):
    r = soc.build(SOC7A)
    assert r["ok"] and not r["findings"], [f.message for f in r["findings"]]
    d = tmp_path_factory.mktemp("soc7a")
    write_all(r["files"], d)
    return r, d


# ---------------------------------------------------------------- RTL library
@pytest.mark.parametrize("top,prm", [
    ("fc_bus_axi4lite_sx", ["-GOT=4", "-GAXW=64", "-GIDW=4", "-GUW=2"]), ("fc_bus_axi4lite_sx", ["-GOT=1", "-GAXW=32", "-GIDW=1", "-GUW=1"]),
    ("fc_leaf_timeout", ["-GTO=64", "-GAW=2"]), ("fc_leaf_timeout", ["-GTO=3", "-GAW=1"]),
    ("fc_fault_cap", ["-GN=1"]), ("fc_fault_cap", ["-GN=5"]), ("fc_firewall", ["-GNB=1"]), ("fc_firewall", ["-GNB=32"]),
    ("fc_bcast", ["-GN=4", "-GWIN=1024", "-GSTR=768"]), ("fc_bcast", ["-GN=64", "-GWIN=1024", "-GSTR=768", "-GRQW=113"]),
    ("fc_bcast", ["-GN=2", "-GWIN=16", "-GSTR=16"])])
def test_p7a_modules_lint_wall_zero_warnings(top, prm):
    _need("verilator")
    _lint(LIBS, top, prm)


@pytest.mark.parametrize("atom", [0, 1])
@pytest.mark.parametrize("msc", [0, 8])
def test_coalescer_atom_msc_lint_wall(atom, msc):
    _need("verilator")
    for pol in (0, 1, 2, 3):
        for prio in (0, 1, 2):
            _lint(LIBS, "fc_mem_coalesce", [f"-GWIDTH=100", "-GSTRIDE=16", "-GENTRIES=8", f"-GPOLICY={pol}", "-GHW_PORT=1",
                                            f"-GHW_PRIO={prio}", f"-GATOM={atom}", f"-GMSC={msc}"])


# ---------------------------------------------------------------- memory atomicity + starvation (unit)
@pytest.mark.parametrize("w,s,pol,checks", [(100, 16, 0, 37), (192, 24, 0, 49), (100, 16, 1, 39), (192, 24, 1, 51)])
def test_sim_entry_atomicity_no_tearing(w, s, pol, checks, tmp_path):
    """HW reads an entry after every SW sub-word write: it sees the old entry until the last word (POL 0) or the explicit
    commit (POL 1, shadow), then the whole new entry; entry switch abandons + flags, SW reads see committed data."""
    _need("iverilog", "vvp")
    out = _sim(LIBS + [str(SIM / "tb_mem_atomic.sv")], [f"W={w}", f"S={s}", f"POL={pol}", "ATOM=1", "MODE=0"], tmp_path)
    assert f"PASS: {checks} checks" in out and "FAIL" not in out, out[-3000:]
    assert re.search(r"TEARS=0\b", out)


def test_sim_allow_partial_tears_as_documented(tmp_path):
    _need("iverilog", "vvp")
    out = _sim(LIBS + [str(SIM / "tb_mem_atomic.sv")], ["W=100", "S=16", "POL=0", "ATOM=0", "MODE=0"], tmp_path)
    assert int(re.search(r"TEARS=(\d+)", out).group(1)) > 0


@pytest.mark.parametrize("hwp,hwop", [(0, 1), (1, 1), (0, 0)])
def test_sim_starvation_bound(hwp, hwop, tmp_path):
    """100% traffic on the favoured side: the other side is granted within max_stall_cycles = 8."""
    _need("iverilog", "vvp")
    out = _sim(LIBS + [str(SIM / "tb_mem_atomic.sv")], ["W=100", "S=16", "POL=0", "MODE=1", f"HWP={hwp}", "MSC=8", f"HWOP={hwop}"], tmp_path)
    m = re.search(r"maxwait=(\d+) lo_served=(\d+)", out)
    assert "PASS" in out and "FAIL" not in out, out[-3000:]
    assert int(m.group(1)) <= (8 if hwop else 10) and int(m.group(2)) > 100


def test_sim_starvation_without_bound_starves(tmp_path):
    _need("iverilog", "vvp")
    out = _sim(LIBS + [str(SIM / "tb_mem_atomic.sv")], ["W=100", "S=16", "POL=0", "MODE=1", "HWP=0", "MSC=0", "HWOP=1"], tmp_path)
    assert int(re.search(r"lo_served=(\d+)", out).group(1)) == 0


# ---------------------------------------------------------------- full fabric
@pytest.mark.parametrize("mode", ["grouped", "flat"])
def test_sim_soc7a_all_features(mode, tmp_path):
    _need("iverilog", "vvp", "verilator")
    r = soc.build(SOC7A, sets=[f"hierarchy={mode}"])
    assert r["ok"] and not r["findings"]
    write_all(r["files"], tmp_path)
    src = sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv"))
    _lint(src, "soc7a_fabric")
    out = _sim(src + [str(SIM / "tb_soc7a.sv")], [], tmp_path)
    assert "PASS: 242 checks" in out and "FAIL" not in out, out[-3000:]
    for grp, n in (("SEC", 161), ("TO", 31), ("ATOM", 15), ("BC", 35)):
        assert f"SOC7A {grp} checks={n} errors=0" in out


def test_soc7a_64_pe_broadcast_lint_and_boot_model(tmp_path):
    _need("verilator")
    r = soc.build(SOC7A, sets=PE64)
    assert r["ok"] and not r["findings"]
    write_all(r["files"], tmp_path)
    rtl = (tmp_path / "rtl/soc7a_fabric.sv").read_text()
    assert ".N(64)" in rtl
    _lint(sorted(str(p) for p in (tmp_path / "rtl").glob("*.sv")), "soc7a_fabric")
    bt = r["perf"]["boot"]
    assert bt["unicast_writes"] == 420 and bt["writes"] == 42 and bt["master_transactions_saved"] == 378
    assert bt["broadcast_speedup"] >= 3.0 and bt["bound_by"] == "broadcast_issue"
    hdr = (tmp_path / "include/soc7a_cpu.h").read_text()
    assert "SOC7A_CPU_PE_BCAST_MASK_HI_ADDR 0x00020404u" in hdr and "SOC7A_CPU_PE_BCAST_ALL 0xffffffffffffffffULL" in hdr


def test_rtl_structure(g7):
    r, d = g7
    rtl = (d / "rtl/soc7a_fabric.sv").read_text()
    assert "fc_bus_axi4lite_sx #(.OT(4), .RWP(0), .AXW(64), .IDW(4), .UW(2))" in rtl
    assert re.search(r"fc_bcast #\(.*\.N\(4\)", rtl) and "m_sdeny" in rtl and "fc_leaf_timeout" in rtl
    assert "input  logic [63:0] cpu_awaddr" in rtl and "output logic [3:0] cpu_bid" in rtl and "output logic fault_irq" in rtl
    assert "input  logic [31:0] dbg_paddr" in rtl   # APB master stays 32-bit, static attributes
    csr = (d / "rtl/soc7a_cfg_csr.sv").read_text()
    for n in ("GAIN", "OFFSET", "MODE"):
        assert f"if (commit_fire) l_{n} <= r_{n};" in csr
    assert "fc_p7a_lib.sv" in " ".join(r["files"])


# ---------------------------------------------------------------- findings
def _no_fw(raw):
    del raw["firewall"]


def _no_lockable(raw):
    for b in raw["blocks"]:
        b.pop("firewall", None)


def _dbg_prot(raw):
    _mst(raw, "dbg")["security_prot"] = True


def _dbg_trusted(raw):
    d = _mst(raw, "dbg")
    del d["secure"], d["privileged"]


def _no_timeouts(raw):
    for b in raw["blocks"] + raw["memories"]:
        b.pop("timeout_cycles", None)
    _mst(raw, "cpu").pop("completion_timeout_cycles")


def _bc_misaligned(raw):
    _blk(raw, "pe")["broadcast"]["base"] = 0x20100


def _bc_overlap(raw):
    _blk(raw, "pe")["broadcast"]["base"] = 0x8000


def _no_msc(raw):
    del _blk(raw, "wmem")["max_stall_cycles"]


def _partial(raw):
    _blk(raw, "wmem")["atomicity"] = "allow_partial"


def _short_ct(raw):
    _mst(raw, "cpu")["completion_timeout_cycles"] = 100


def _ext_no_to(raw):
    del _blk(raw, "ext")["timeout_cycles"]


@pytest.mark.parametrize("edit,code,sev", [
    (_no_fw, "FC801", "error"), (_no_lockable, "FC802", "error"), (_dbg_prot, "FC803", "error"),
    (_dbg_trusted, "FC804", "warning"), (_no_timeouts, "FC805", "warning"), (_bc_misaligned, "FC806", "error"),
    (_bc_overlap, "FC808", "error"), (_no_msc, "FC809", "warning"), (_partial, "FC810", "warning"), (_short_ct, "FC811", "error"),
    (_ext_no_to, "FC812", "warning")])
def test_findings(edit, code, sev, tmp_path):
    r, codes = _codes(tmp_path, edit)
    assert codes.get(code) == sev, codes


def test_fc708_broadcast_count(tmp_path):
    _, codes = _codes(tmp_path, lambda raw: _blk(raw, "pe").update(count=65, stride=0x300))
    assert codes.get("FC807") == "error", codes


def test_schema_documents_and_rejects(tmp_path):
    txt = (ROOT / "fabric_compiler/soc_schema.json").read_text()
    for k in ("bundle", "on_deny", "firewall", "fault_capture", "security_prot", "require_secure", "require_privileged", "timeout_cycles",
              "completion_timeout_cycles", "shadow_commit", "shadow", "atomicity", "max_stall_cycles", "broadcast"):
        assert f'"{k}"' in txt, k
    r, _ = _codes(tmp_path, lambda raw: _mst(raw, "dma").update(on_deny="ignore"))
    assert not r["ok"]
    r, _ = _codes(tmp_path, lambda raw: raw["bundle"].update(addr_width=48))
    assert not r["ok"]


# ---------------------------------------------------------------- software / docs / explain
def test_header_python_docs_explain(g7, tmp_path):
    r, d = g7
    hdr = d / "include/soc7a_cpu.h"
    if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0:
        c = subprocess.run(["gcc", "-Wall", "-Wextra", "-Werror", "-std=c99", "-fsyntax-only", "-x", "c", str(hdr)], capture_output=True, text=True)
        assert c.returncode == 0, c.stderr
    h = hdr.read_text()
    assert "#define SOC7A_CPU_PE_BCAST_BASE 0x00020000u" in h and "soc7a_cpu_pe_bcast_write" in h and "MASK_HI" not in h
    assert "#define SOC7A_CPU_FAULT_STATUS_ADDR 0x00007100u" in h and "SOC7A_CPU_FAULT_MASTER_DBG 2u" in h
    ns = {}
    exec((d / "sw/soc7a_cpu_regs.py").read_text(), ns)
    assert ns["BROADCAST"]["pe"]["base"] == 0x20000 and ns["BROADCAST"]["pe"]["count"] == 4 and ns["ON_DENY"] == "slverr"
    assert ns["MEMORIES"]["wmem"]["commit_policy"] == "on_last_word"
    assert "BROADCAST" not in (d / "sw/soc7a_dbg_regs.py").read_text()   # dbg has no write access to pe
    md = (d / "docs/soc7a_cpu.md").read_text()
    assert "## Phase 7A" in md and "raz_wi" in (d / "docs/soc7a_dma.md").read_text()
    items = {e["item"] for e in r["explain"]}
    assert {"security.cpu", "security.dma", "security.dbg", "broadcast.cpu.pe", "timeout.ext"} <= items


def test_explain_cli_lists_phase7a(tmp_path):
    from fabric_compiler.cli import main
    import contextlib, io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main(["soc", "explain", str(SOC7A), "--item", "timeout", "--json"])
    ex = json.loads(buf.getvalue())["explain"]
    assert {e["item"] for e in ex} == {"timeout.ctrl", "timeout.ext", "timeout.slowdev", "timeout.wmem"}


def test_boot_model_soc7a_counts_broadcast_as_one(g7):
    r, _ = g7
    bt = r["perf"]["boot"]
    assert bt["broadcast_arrays"] == ["pe"] and bt["unicast_writes"] - bt["writes"] == 18


# ---------------------------------------------------------------- nothing changes for specs that do not use Phase 7A
@pytest.mark.parametrize("ex", ["soc4/soc4", "soc4/soc4_rdl", "soc5/soc5", "soc6/soc6", "soc64/soc64"])
def test_specs_without_phase7a_are_untouched(ex):
    r = soc.build(ROOT / f"examples/{ex}.fab.yaml")
    assert r["ok"]
    assert not any("fc_p7a_lib" in k for k in r["files"])
    for k, v in r["files"].items():
        if k.endswith((".sv", ".h", ".py", ".md")) and "fc_p5_lib" not in k:
            assert "Phase 7A" not in v and "fc_bcast" not in v and "fc_leaf_timeout" not in v and "m_sdeny" not in v, k
    M = r["model"]
    assert not any(M.get(k) for k in ("bundle", "security_stage", "fault", "broadcast", "firewall"))
