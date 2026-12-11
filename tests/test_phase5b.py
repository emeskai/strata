"""Phase 5B: IRQ-1..4, PMU-1/2, PERF-9, PWR-5/6, ITER-5, per-block queue sizing, divider-free coalescer, REG-4 viewer/docs."""
import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc
from fabric_compiler.cli import _eda, soc_lint
from fabric_compiler.emit import write_all

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "fabric_compiler/rtl_lib"
SIM = ROOT / "tests/sim"
SOC6 = ROOT / "examples/soc6/soc6.fab.yaml"
LINT = ["--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM"]


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300, **kw)


@pytest.fixture(scope="module")
def g6(tmp_path_factory):
    out = tmp_path_factory.mktemp("soc6")
    r = soc.build(SOC6)
    assert r["ok"], [f.message for f in r["findings"]]
    write_all(r["files"], out)
    return r, out


def test_p5b_modules_lint_clean():
    v = _eda("verilator")
    for top in ("fc_irq_agg", "fc_pmu", "fc_perf_mon", "fc_qchannel"):
        p = _run([v] + LINT + ["--top-module", top, str(LIB / "fc_p5b_lib.sv")])
        assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr


def test_sim_p5b_units(tmp_path):
    exe = tmp_path / "u.vvp"
    _run([_eda("iverilog"), "-g2012", "-o", str(exe), str(LIB / "fc_p5b_lib.sv"), str(SIM / "tb_p5b_units.sv")]).check_returncode()
    out = _run([_eda("vvp"), "-n", str(exe)]).stdout
    m = re.search(r"P5B_UNITS pass=(\d+) fail=(\d+)", out)
    assert m and int(m.group(2)) == 0 and int(m.group(1)) == 49, out[-2000:]


def test_soc6_lint_clean(g6):
    lr = soc_lint(g6[1], "soc6_fabric")
    assert lr["ran"] and lr["exit"] == 0 and lr["count"] == 0, lr


def test_sim_full_soc6(g6):
    out = g6[1]
    exe = out / "t.vvp"
    src = sorted(str(p) for p in (out / "rtl").glob("*.sv")) + [str(SIM / "tb_soc6.sv")]
    _run([_eda("iverilog"), "-g2012", "-o", str(exe)] + src).check_returncode()
    txt = _run([_eda("vvp"), "-n", str(exe)]).stdout
    m = re.search(r"SOC6 checks=(\d+) errors=(\d+)", txt)
    assert m and m.group(2) == "0" and int(m.group(1)) == 40, txt[-2000:]


def test_irq_pmu_perfmon_in_ir_header_python_docs(g6):
    r, out = g6
    M = r["model"]
    b = {x["name"]: x for x in M["blocks"]}
    assert b["irqc"]["irq"]["edge_mask"] == 0b1001 and b["irqc"]["irq"]["actlow_mask"] == 0b1100
    assert b["irqc"]["irq"]["route"] == [0b1011, 0b0110]
    assert [e["source"] for e in b["pmu0"]["pmu"]["events"]] == ["fabric", "fabric", "fabric", "input"]
    assert b["perf"]["perfmon"]["masters"] == ["host", "mcu"]
    ir = json.loads(r["files"]["ir.json"])
    assert ir["power_domains"]["pd_dsp"]["qchannel"] is True and ir["power_domains"]["pd_dsp"]["wake_latency_ns"] == 800
    h = r["files"]["include/soc6_host.h"]
    assert "#define SOC6_HOST_IRQC_STATUS_ADDR 0x00001004u" in h and "#define SOC6_HOST_IRQC_IRQ_DMA_DONE (1u << 0)" in h
    assert "soc6_host_pmu0_read" in h and "#define SOC6_PD_PD_DSP_WAKE_NS 800u" in h
    ns = {}
    exec(compile(r["files"]["sw/soc6_host_regs.py"], "regs", "exec"), ns)
    assert ns["P5B"]["irqc"]["sources"]["wdog"] == 2 and ns["P5B"]["pmu0"]["regs"]["CNT_LO1"] == 0x24
    regs = {0x2014: 0xffffffff, 0x2018: 0x1}
    assert ns["pmu_read64"](regs.__getitem__, 0x2000, 0) == 0x1ffffffff
    md = r["files"]["docs/soc6_host.md"]
    for s in ("## Interrupt aggregator: ", "## PMU counters: ", "## Fabric performance monitor: ", "## Power: Q-channel and wake latency"):
        assert s in md
    # mcu does not see pmu0: no PMU section / defines in its outputs
    assert "PMU0" not in r["files"]["include/soc6_mcu.h"] and "PMU counters" not in r["files"]["docs/soc6_mcu.md"]


def test_explain_wake_and_qchannel(g6):
    items = {e["item"]: e for e in g6[0]["explain"]}
    assert items["wake.host.pd_dsp"]["value"] == 800 and "<=" in items["wake.host.pd_dsp"]["reason"]
    assert "qchannel.pd_dsp" in items and "block_queues" in items


def _variant(tmp_path, edit):
    raw = yaml.safe_load(SOC6.read_text())
    edit(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    return soc.build(p, emit=False)


def test_fc620_wake_latency_exceeded(tmp_path):
    def e(raw):
        raw["masters"][0]["max_wake_latency_ns"] = 500
    r = _variant(tmp_path, e)
    assert not r["ok"] and any(f.code == "FC620" and "800 ns exceeds its budget 500 ns" in f.message for f in r["findings"])


def test_p5b_validation_errors(tmp_path):
    r = _variant(tmp_path, lambda raw: raw["interrupts"].update(block="ctrl"))
    assert any(f.code == "FC610" for f in r["findings"])
    r = _variant(tmp_path, lambda raw: raw["interrupts"]["sources"][0].update(outputs=["nope"]))
    assert any(f.code == "FC614" for f in r["findings"])
    def e(raw):
        raw["power_domains"]["pd_x"] = {"switchable": False, "qchannel": True}
    r = _variant(tmp_path, e)
    assert any(f.code == "FC617" for f in r["findings"])


def test_per_block_queue_sizing_soc64():
    r = soc.build(ROOT / "examples/soc64/soc64.fab.yaml", emit=False)
    M = r["model"]
    assert M["order_depth"] == 32 and {b["block_ot"] for b in M["blocks"]} == {4}   # grouped since Phase 6 (flat: 16)
    raw = yaml.safe_load((ROOT / "examples/soc64/soc64.fab.yaml").read_text())
    assert r["sizing"]["area_um2"] < 60000
    rtl = soc.emit_fabric(M)
    assert re.search(r"fc_(cdc_)?fifo #\(\.W\(69\), \.AW\(2\)\) u_(q|cdcq)_", rtl) and not re.search(r"\.W\(69\), \.AW\(4\)\) u_(q|cdcq)_", rtl)
    assert r["sizing"]["area_um2"] < 0.6 * soc.build(ROOT / "examples/soc64/soc64.fab.yaml", sets=["block_ot=16"], emit=False)["sizing"]["area_um2"]


def test_block_ot_override(tmp_path):
    r = _variant(tmp_path, lambda raw: None)
    b = {x["name"]: x for x in r["model"]["blocks"]}
    assert b["dsp"]["block_ot"] == 2 and b["dsp"]["queue_aw"] == 1 and b["ctrl"]["block_ot"] == 4


@pytest.mark.parametrize("w", [33, 64, 72, 100, 128, 192, 200, 520])
@pytest.mark.parametrize("entries", [1, 3, 16, 100])
def test_divider_free_index_exact(w, entries):
    st = -(-w // 64) * 8
    K = st // 8
    NX = math.ceil(math.log2(entries * K + 1))
    S = NX + (math.ceil(math.log2(K)) if K > 1 else 0)
    MAG = ((1 << S) + K - 1) // K
    for a in range(0, entries * st, 4):
        x = a >> 3
        q = (x * MAG) >> S
        assert q == a // st and (((x - q * K) << 3) | (a & 7)) >> 2 == (a % st) >> 2


def test_coalescer_has_no_divider_and_lints_for_non_pow2_stride():
    src = (LIB / "fc_p5_lib.sv").read_text()
    body = src[src.index("module fc_mem_coalesce"):]
    assert "/ 32'(STRIDE)" not in body and "% 32'(STRIDE)" not in body
    v = _eda("verilator")
    for prm in (["-GWIDTH=192", "-GSTRIDE=24", "-GENTRIES=12"], ["-GWIDTH=100", "-GSTRIDE=16"]):
        p = _run([v] + LINT + prm + ["--top-module", "fc_mem_coalesce", str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_asic_lib.sv"), str(LIB / "fc_p5_lib.sv")])
        assert p.returncode == 0 and "%Warning" not in p.stderr, p.stderr


def test_incremental_build_rebuilds_only_dependents(tmp_path):
    src = tmp_path / "src"
    shutil.copytree(ROOT / "examples/soc4", src)
    raw = yaml.safe_load((src / "soc4_rdl.fab.yaml").read_text())
    for m in raw["masters"]:
        if m["name"] == "mcu":
            m["view"]["access"].pop("uart", None)
    spec = src / "inc.fab.yaml"
    spec.write_text(yaml.safe_dump(raw))
    out = tmp_path / "out"

    def compile_():
        r = soc.build(spec, cache_dir=out)
        write_all(r["files"], out)
        soc.save_cache(out, r["build_cache"])
        return r
    r1 = compile_()
    assert r1["build_cache"]["cached"] == [] and (out / ".fc_build_cache.json").exists()
    r2 = compile_()
    assert r2["build_cache"]["rebuilt"] == [] and len(r2["build_cache"]["cached"]) == len(r1["build_cache"]["rebuilt"])
    keep = {k: (out / k).stat().st_mtime_ns for k in ("include/soc4r_mcu.h", "sw/soc4r_mcu_regs.py", "rtl/fc_soc_lib.sv")}
    time.sleep(0.05)
    u = src / "regs/uart.rdl"
    u.write_text(u.read_text().replace("16'd27", "16'd28"))
    r3 = compile_()
    reb = set(r3["build_cache"]["rebuilt"])
    assert {"rtl/soc4r_fabric.sv", "ir.json", "include/soc4r_host.h"} <= reb
    assert not reb & set(keep), reb & set(keep)
    for k, t in keep.items():
        assert (out / k).stat().st_mtime_ns == t
    fresh = soc.build(spec)["files"]
    assert fresh == r3["files"]


def test_cli_reports_incremental_counts(tmp_path):
    out = tmp_path / "o"
    cmd = [str(ROOT / "bin/fabric"), "soc", "compile", str(SOC6), "-o", str(out), "--json"]
    a = json.loads(_run(cmd).stdout)
    b = json.loads(_run(cmd).stdout)
    assert a["incremental"]["cached"] == 0 and a["incremental"]["rebuilt"] > 10
    assert b["incremental"]["rebuilt"] == 0 and b["incremental"]["cached"] == a["incremental"]["rebuilt"] and b["written"] == []


def test_viewer_has_p5b_blocks_and_enum_tooltips(g6):
    from fabric_compiler import viewer
    html = g6[0]["files"]["viewer.html"]
    assert not viewer.external_refs(html)
    fam = {f["name"]: f for f in viewer.families(g6[0]["model"])}
    assert fam["irqc"]["irq"]["outputs"] == ["irq_cpu", "irq_mcu"] and fam["pmu0"]["pmu"]["counters"] == 2
    assert "function enumTip" in html and "enum: " in html


CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


@pytest.mark.skipif(not CHROME, reason="no headless browser on this machine")
def test_viewer_soc6_headless_browser(g6):
    p = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--virtual-time-budget=5000", "--dump-dom", f"file://{g6[1] / 'viewer.html'}#selftest"],
                       capture_output=True, text=True, timeout=120)
    m = re.search(r'data-selftest="([^"]*)"', p.stdout)
    assert m and m.group(1).startswith("pass:"), m and m.group(1)


def test_markdown_phase5a_sections():
    r = soc.build(ROOT / "examples/soc5/soc5.fab.yaml")
    md = "\n".join(v for k, v in r["files"].items() if k.startswith("docs/"))
    for s in ("## External register regions", "## Memory windows", "## Composite arrays", "## Discovery ID ROM"):
        assert s in md, s
