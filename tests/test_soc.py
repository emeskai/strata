"""Phase 2 SoC fabric tests: multi-master views/permissions/arbitration, OT depth, CDC, power isolation,
variants, frozen guardrails, pluggable bus, determinism. RTL checks use Verilator lint and Icarus simulation."""
import copy
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import soc
from edatools import eda as _eda, soc_lint
from fabric_compiler.cli import main
from fabric_compiler.emit import write_all

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "examples/soc4/soc4.fab.yaml"
TB = ROOT / "tests/sim/tb_soc4.sv"


def codes(r):
    return {f.code for f in r["findings"]}


def mutated(tmp_path, fn):
    raw = yaml.safe_load(SPEC.read_text())
    fn(raw)
    p = tmp_path / "s.fab.yaml"
    p.write_text(yaml.safe_dump(raw))
    return p


@pytest.fixture(scope="module")
def gen(tmp_path_factory):
    out = {}
    for v in (None, "lite"):
        r = soc.build(SPEC, variant=v)
        assert r["ok"], [f.message for f in r["findings"]]
        d = tmp_path_factory.mktemp(f"soc4_{v}")
        write_all(r["files"], d)
        out[v] = (r, d)
    return out


def test_compiles_and_lints_clean_with_sva(gen):
    for v, (r, d) in gen.items():
        lr = soc_lint(d, "soc4_fabric")
        assert lr["ran"] and lr["exit"] == 0 and lr["count"] == 0, lr["messages"]


def test_deterministic_byte_identical():
    a = soc.build(SPEC)["files"]
    b = soc.build(SPEC)["files"]
    assert a == b
    assert soc.build(SPEC, variant="lite")["files"] == soc.build(SPEC, variant="lite")["files"]


def _sim(d, defines=()):
    iv, vvp = _eda("iverilog"), _eda("vvp")
    exe = d / "tb.vvp"
    src = sorted(str(p) for p in (d / "rtl").glob("*.sv")) + [str(TB)]
    subprocess.run([iv, "-g2012", *[f"-D{x}" for x in defines], "-o", str(exe)] + src, check=True, capture_output=True)
    return subprocess.run([vvp, "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout


def test_sim_full_fabric(gen):
    """Multi-master permissions, OT=4 window + in-order + backpressure, 3-master arbitration,
    2 GHz <-> 500 MHz CDC stress, power-off isolation (error + safe value), drop with reads in flight, recovery."""
    out = _sim(gen[None][1])
    assert "PASS:" in out and "FAIL" not in out, out[-3000:]
    for t in ("T1 basic", "T2 permissions", "T3 OT done", "T4 arbitration", "T5 CDC", "T6 power"):
        assert t in out


def test_sim_lite_variant(gen):
    out = _sim(gen["lite"][1], ["LITE"])
    assert "PASS:" in out and "FAIL" not in out, out


def test_per_master_views_in_ir_and_headers(gen):
    r, d = gen[None]
    m = {x["name"]: x for x in r["model"]["masters"]}
    assert {v["block"] for v in m["mcu"]["map"]} == {"ctrl", "dma", "uart", "dsp", "tile0", "tile1", "tile2", "tile3"}
    assert m["mcu"]["map"][0]["lo"] == 0x10000
    ctrl = [v for v in m["host"]["map"] if v["block"] == "ctrl"]
    assert [(v["lo"], v["hi"], v["perm"]) for v in ctrl] == [(0, 0x20, "RW"), (0x20, 0x40, "RO"), (0x40, 0x100, "RW")]
    hh = (d / "include/soc4_host.h").read_text()
    mh = (d / "include/soc4_mcu.h").read_text()
    assert "SOC4_HOST_SECURE_BASE 0x00005000u" in hh and "SECURE" not in mh
    assert "SOC4_MCU_DMA_BASE 0x00011000u" in mh and "SOC4_MCU_DSP_PERM_0x0 FC_PERM_WO" in mh


def test_sva_emitted(gen):
    s = (gen[None][1] / "sva/soc4_sva.sv").read_text()
    assert s.count("assert property") > 40
    for n in ("a_host_unmapped_decerr", "a_mcu_dsp_", "a_iso_dsp_clamped", "a_iso_aux_clamped", "a_onehot_grant", "bind soc4_fabric"):
        assert n in s


def test_cdc_and_sdc(gen):
    r, d = gen[None]
    assert {x["block"] for x in r["model"]["crossings"]} == {"uart", "dsp"}
    rtl = (d / "rtl/soc4_fabric.sv").read_text()
    assert "fc_cdc_fifo" in rtl and "u_cdcq_uart" in rtl and "u_cdcs_dsp" in rtl
    sdc = (d / "constraints/soc4.sdc").read_text()
    assert "set_clock_groups -asynchronous" not in sdc   # Wave 1: would override the CDC max-delay bounds
    assert "-to [get_cells -hier *u_cdc*_uart*_w1*]" in sdc and "-to [get_cells -hier *u_cdc*_uart*_r1*]" in sdc
    assert "create_clock -name core -period 0.5000" in sdc and "-period 2.0000" in sdc


def test_power_rtl(gen):
    rtl = (gen[None][1] / "rtl/soc4_fabric.sv").read_text()
    assert "fc_iso #(.AW(3), .MODE(1'b0)" in rtl and ".SAFE(32'hdeadbeef)" in rtl and "fc_icg u_icg_aux" in rtl
    assert "pwr_on_pd_dsp" in rtl and "pwr_on_pd_dsp" not in (gen["lite"][1] / "rtl/soc4_fabric.sv").read_text()


def test_ot_sizing(gen):
    M = gen[None][0]["model"]
    assert M["order_depth"] == 8   # 4 + 2 + 1 rounded up
    assert "fc_bus_axi4lite_s #(.OT(4), .RWP(0)) u_m_host" in (gen[None][1] / "rtl/soc4_fabric.sv").read_text()


def test_ot_over_bus_limit(tmp_path):
    p = mutated(tmp_path, lambda r: r["masters"][2].update(ot_depth=4))
    assert "FC109" in codes(soc.build(p))


def test_variant_changes(gen):
    M = gen["lite"][0]["model"]
    names = [b["name"] for b in M["blocks"]]
    assert "dsp" not in names and "tile2" not in names and "tile1" in names
    assert next(b for b in M["blocks"] if b["name"] == "dma")["base"] == 0x1800


def test_frozen_variant_rejected_then_override_recorded(tmp_path):
    r = soc.build(SPEC, variant="bad_secure_move")
    assert not r["ok"] and "FC601" in codes(r)
    r2 = soc.build(SPEC, variant="bad_secure_move", allow_override=True)
    assert r2["ok"]
    assert r2["model"]["overrides"] == [{"variant": "bad_secure_move", "kind": "block", "name": "secure", "field": "base", "old": 0x5000, "new": 0x6000}]
    d = soc.soc_diff(soc.build(SPEC)["model"], r2["model"])
    assert "override block secure base" in d["summary"]
    assert any(c.get("frozen") and c["name"] == "secure" for c in d["changes"])


def test_frozen_set_rejected():
    r = soc.build(SPEC, sets=["blocks.secure.regs=8"])
    assert "FC601" in codes(r)
    assert soc.build(SPEC, sets=["blocks.secure.regs=8"], allow_override=True)["ok"]
    assert soc.build(SPEC, sets=["blocks.dma.regs=16"])["ok"]   # not frozen


def test_frozen_baseline_guard(tmp_path):
    base = json.loads(soc.build(SPEC)["files"]["ir.json"])
    p = mutated(tmp_path, lambda r: next(b for b in r["blocks"] if b["name"] == "secure").update(base=0x6000))
    r = soc.build(p, baseline=base)
    assert "FC604" in codes(r)
    assert soc.build(p, baseline=base, allow_override=True)["ok"]


def test_checks(tmp_path):
    assert "FC107" in codes(soc.build(mutated(tmp_path, lambda r: r["blocks"][1].update(base=0x0000))))
    assert "FC103" in codes(soc.build(mutated(tmp_path, lambda r: r["blocks"][1].update(base=0x1010))))
    assert "FC104" in codes(soc.build(mutated(tmp_path, lambda r: r["blocks"][1].update(clock="nope"))))
    assert "FC106" in codes(soc.build(mutated(tmp_path, lambda r: r["clocks"]["periph"].update(group="core"))))
    assert "FC108" in codes(soc.build(mutated(tmp_path, lambda r: r["masters"][0].update(bus="tilelink"))))
    assert "FC110" in codes(soc.build(mutated(tmp_path, lambda r: r["masters"][0]["view"]["access"].update(ghost="RW"))))
    assert "FC001" in codes(soc.build(mutated(tmp_path, lambda r: r["masters"][0]["view"]["access"].update(dma="XX"))))
    assert "FC001" in codes(soc.build(mutated(tmp_path, lambda r: r.update(bogus=1))))


def test_bus_plugin_registry(tmp_path, monkeypatch):
    """Adding a bus is one registry entry + its adapter module; nothing else in the generator changes."""
    reg = copy.deepcopy(soc.BUSES)
    reg["apb4-alt"] = dict(reg["apb4"])
    monkeypatch.setattr(soc, "BUSES", reg)
    p = mutated(tmp_path, lambda r: r["masters"][2].update(bus="apb4-alt"))
    r = soc.build(p)
    assert r["ok"] and "fc_bus_apb4_s #(.OT(1)) u_m_debug" in r["files"]["rtl/soc4_fabric.sv"]


def test_priority_arbitration_rtl(tmp_path):
    r = soc.build(mutated(tmp_path, lambda r: r.update(arbitration="priority")))
    assert r["ok"] and ".RR(1'b0)" in r["files"]["rtl/soc4_fabric.sv"]
    assert [m["name"] for m in r["model"]["masters"]] == ["debug", "host", "mcu"]


def test_cli_soc(tmp_path, capsys):
    assert main(["soc", "compile", str(SPEC), "-o", str(tmp_path / "o"), "--lint", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["lint"]["count"] == 0
    assert main(["soc", "compile", str(SPEC), "-o", str(tmp_path / "b"), "--variant", "bad_secure_move"]) == 1
