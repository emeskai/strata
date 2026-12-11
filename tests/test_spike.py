import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from fabric_compiler import VERSION
from fabric_compiler.cli import build, main
from fabric_compiler.diff import semantic_diff
from fabric_compiler.emit import ir, render
from fabric_compiler.model import aligned_blocks, elaborate
from fabric_compiler.sizing import DEFAULT_CAL, cut_names, size

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "examples/acc16/acc16.fab.yaml"
EDA = Path(os.environ.get("FC_EDA_BIN", "/workspace/eda/oss-cad-suite/bin"))


def spec_with(tmp_path, mutate):
    raw = yaml.safe_load(SPEC.read_text())
    mutate(raw)
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw))
    return p


def codes(res):
    return [f.code for f in res["findings"]]


def test_example_compiles_clean():
    r = build(SPEC)
    assert r["ok"], [f.to_dict() for f in r["findings"]]
    assert len(r["model"].leaves) == 18 and len(r["model"].groups) == 5


def test_schema_error_has_path_and_fix(tmp_path):
    p = spec_with(tmp_path, lambda s: s["constraints"].update(freq={"core": "fast"}))
    r = build(p)
    f = next(f for f in r["findings"] if f.code == "FC001")
    assert f.path == "/constraints/freq/core" and f.fix


def test_unknown_key_rejected(tmp_path):
    p = spec_with(tmp_path, lambda s: s.update(bridges={"x": 1}))
    assert "FC001" in codes(build(p))


def test_overlap_detected(tmp_path):
    p = spec_with(tmp_path, lambda s: s["views"]["fw"]["map"]["dma"].update(base=0x40100000))
    r = build(p)
    f = next(f for f in r["findings"] if f.code == "FC130")
    assert f.path.startswith("/views/fw/map/") and "Move" in f.fix


def test_misaligned_base(tmp_path):
    p = spec_with(tmp_path, lambda s: s["views"]["fw"]["map"]["mgmt"].update(base=0x40000100))
    assert "FC124" in codes(build(p))


def test_stride_too_small(tmp_path):
    p = spec_with(tmp_path, lambda s: s["views"]["fw"]["map"]["tile"].update(stride=0x8000))
    assert "FC123" in codes(build(p))


def test_bad_register_offset(tmp_path):
    p = spec_with(tmp_path, lambda s: s["blocks"]["dma_csr"]["regs"].append({"name": "X", "offset": 0x0c, "access": "rw"}))
    assert "FC113" in codes(build(p))


def test_unmapped_instance(tmp_path):
    p = spec_with(tmp_path, lambda s: s["views"]["fw"]["map"].pop("dma"))
    assert "FC126" in codes(build(p))


def test_bad_traffic_target(tmp_path):
    p = spec_with(tmp_path, lambda s: s["traffic"]["fw"]["boot_config"]["sequence"].append({"write": "tile[*].NOPE"}))
    assert "FC150" in codes(build(p))


def test_unknown_pin(tmp_path):
    p = spec_with(tmp_path, lambda s: s["constraints"].update(pins={"port_slice.nowhere": True}))
    assert "FC141" in codes(build(p))


def test_infeasible_frequency_reported():
    r = build(SPEC, ["constraints.freq.core=2GHz"])
    f = next(f for f in r["findings"] if f.code == "FC201")
    assert f.path == "/constraints/freq/core" and "Lower" in f.fix


def test_tight_budget_fails():
    r = build(SPEC, ["budgets=[{name: b, profile: fw.boot_config, limit_us: 0.5}]"])
    f = next(f for f in r["findings"] if f.code == "FC301")
    assert "apb_bridge" in f.message


def test_aligned_blocks():
    assert aligned_blocks(0x40100000, 0x40140000) == [(0x40100000, 0x40000)]
    assert aligned_blocks(0x10000, 0x30000) == [(0x10000, 0x10000), (0x20000, 0x10000)]


def test_deterministic_output():
    a = render(*[build(SPEC)[k] for k in ("model", "sizing", "perf")], VERSION)
    b = render(*[build(SPEC)[k] for k in ("model", "sizing", "perf")], VERSION)
    assert a == b


def test_sizing_monotonic_in_frequency():
    raw = yaml.safe_load(SPEC.read_text())
    model, _ = elaborate(raw)
    prev = -1
    for mhz in range(40, 200, 5):
        s = size(model, DEFAULT_CAL, period_ns=1e3 / mhz)
        if not s.feasible:
            break
        n = sum(s.cuts.values())
        lat = s.cuts["decode_reg"] + sum(2 * s.cuts[k] for k in s.cuts if k.startswith("port_slice"))
        assert lat >= prev
        prev = lat


def test_explain_cites_binding_constraint():
    r = build(SPEC, ["constraints.freq.core=130MHz"])
    on = [e for e in r["sizing"].explain if e["value"] == 1]
    assert on and all(e["binding"] == "constraints.freq.core" and "ns >" in e["reason"] for e in on)


def test_pins_override_compiler():
    r = build(SPEC, ["constraints.pins={port_slice.sys: true}"])
    assert r["sizing"].cuts["port_slice.sys"] == 1
    e = next(e for e in r["sizing"].explain if e["cut"] == "port_slice.sys")
    assert "pinned" in e["reason"]


def test_perf_latency_formula():
    r = build(SPEC, ["constraints.pins={decode_reg: true, port_slice.sys: true}"])
    p = {x["path"]: x for x in r["perf"]["paths"]}
    assert p["fw -> sys"]["read_cycles"] == 9 and p["fw -> cluster0"]["read_cycles"] == 7


def test_semantic_diff_freq_retune_is_abi_compatible():
    a = build(SPEC)
    b = build(SPEC, ["constraints.freq.core=130MHz"])
    d = semantic_diff(json.loads(a["files"]["ir.json"]), json.loads(b["files"]["ir.json"]))
    assert not d["abi_breaking"] and d["pipeline"]
    assert a["files"]["sw/acc16_fw.h"] == b["files"]["sw/acc16_fw.h"]


def test_semantic_diff_variant_is_breaking():
    a = build(SPEC)
    b = build(SPEC, ["params.N_TILES=4"])
    d = semantic_diff(json.loads(a["files"]["ir.json"]), json.loads(b["files"]["ir.json"]))
    assert d["abi_breaking"] and len(d["abi"]["removed"]) == 12


def test_cli_json(capsys):
    assert main(["validate", str(SPEC), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["findings"] == []


def _sim(out):
    rtl = sorted((out / "rtl").glob("*.sv"))
    rtl = [p for p in rtl if p.name == "fc_lib.sv"] + [p for p in rtl if p.name != "fc_lib.sv"]
    subprocess.run([str(EDA / "iverilog"), "-g2012", "-o", str(out / "sim.vvp")] + [str(p) for p in rtl] + [str(p) for p in (out / "tb").glob("*.sv")], check=True)
    return subprocess.run([str(EDA / "vvp"), "-n", str(out / "sim.vvp")], capture_output=True, text=True, check=True).stdout


ALL = "constraints.pins={" + ", ".join(f"{k}.{g}: true" for k in ("port_slice", "leaf_rdreg") for g in ("cluster0", "cluster1", "cluster2", "cluster3", "sys")) + ", decode_reg: true}"
RD = "constraints.pins={" + ", ".join(f"leaf_rdreg.{g}: true" for g in ("cluster0", "cluster1", "cluster2", "cluster3", "sys")) + "}"


@pytest.mark.skipif(not (EDA / "iverilog").exists(), reason="iverilog not installed")
@pytest.mark.parametrize("sets", [[], [ALL], [RD], ["constraints.pins={decode_reg: true, port_slice.cluster1: true, leaf_rdreg.sys: true}"], ["params.N_TILES=4"],
                                  ["params.TILES_PER_CLUSTER=8"]])
def test_rtl_simulation_matches_model(tmp_path, sets):
    assert main(["compile", str(SPEC), "-o", str(tmp_path), "--lint"] + [x for s in sets for x in ("--set", s)]) == 0
    r = build(SPEC, sets)
    log = _sim(tmp_path)
    assert "TB_DONE errors=0" in log, log[-3000:]
    lat = {l.split()[1]: int(l.split()[2]) for l in log.splitlines() if l.startswith("LAT_R")}
    want = {}
    for p in r["perf"]["paths"]:
        for leaf in p["leaves"]:
            want[leaf] = p["read_cycles"]
    assert lat == want
    prof = {l.split()[1]: int(l.split()[2]) for l in log.splitlines() if l.startswith("PROFILE")}
    assert prof["fw.boot_config"] == r["perf"]["profiles"]["fw.boot_config"]["cycles"]


def test_stale_outputs_removed(tmp_path):
    assert main(["compile", str(SPEC), "-o", str(tmp_path)]) == 0
    assert (tmp_path / "rtl/acc16_grp_cluster3.sv").exists()
    assert main(["compile", str(SPEC), "-o", str(tmp_path), "--set", "params.N_TILES=4"]) == 0
    assert not (tmp_path / "rtl/acc16_grp_cluster3.sv").exists()


def test_only_changed_files_rewritten(tmp_path, capsys):
    main(["compile", str(SPEC), "-o", str(tmp_path)])
    capsys.readouterr()
    main(["compile", str(SPEC), "-o", str(tmp_path), "--set", "constraints.freq.core=130MHz", "--json"])
    j = json.loads(capsys.readouterr().out)
    assert set(j["written"]) <= {"explain.json", "ir.json", "report.md", "rtl/acc16_fabric.sv"}
