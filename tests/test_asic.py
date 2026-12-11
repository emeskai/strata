"""ASIC (ASAP7, 2 GHz) profile: pipelined trees, skid buffers, multi-hop links, area check, calibration."""
import json
import os
import random
import subprocess
from pathlib import Path

import pytest

from fabric_compiler import asic
from fabric_compiler.cli import build, main
from fabric_compiler.model import elaborate
from fabric_compiler.sizing import DEFAULT_CAL, calibrate, cut_names

ROOT = Path(__file__).resolve().parents[1]
EX = {n: ROOT / f"examples/{n}/{n}.fab.yaml" for n in ("acc16", "acc64h")}
FP = {n: ROOT / f"examples/{n}/asic_floorplan.json" for n in ("acc16", "acc64h")}
EDA = Path(os.environ.get("FC_EDA_BIN", "/workspace/eda/oss-cad-suite/bin"))
LIB = ROOT / "fabric_compiler/rtl_lib/fc_asic_lib.sv"
F2G = "constraints.freq.core=2000MHz"
need_sim = pytest.mark.skipif(not (EDA / "iverilog").exists(), reason="iverilog not installed")


def _sim_dir(out):
    rtl = sorted((out / "rtl").glob("*.sv"))
    subprocess.run([str(EDA / "iverilog"), "-g2012", "-o", str(out / "sim.vvp")] + [str(p) for p in rtl] + [str(p) for p in (out / "tb").glob("*.sv")], check=True)
    return subprocess.run([str(EDA / "vvp"), "-n", str(out / "sim.vvp")], capture_output=True, text=True, check=True).stdout


def _sim_src(tmp_path, src, files=(LIB,)):
    tb = tmp_path / "tb.sv"
    tb.write_text(src)
    subprocess.run([str(EDA / "iverilog"), "-g2012", "-o", str(tmp_path / "a.vvp")] + [str(f) for f in files] + [str(tb)], check=True)
    return subprocess.run([str(EDA / "vvp"), "-n", str(tmp_path / "a.vvp")], capture_output=True, text=True, check=True).stdout


@need_sim
@pytest.mark.parametrize("ex,fanin,fp", [("acc16", 4, True), ("acc16", 2, True), ("acc16", 8, False), ("acc64h", 4, True), ("acc64h", None, True), ("acc64h", 16, True)])
def test_asic_rtl_functional_and_exact_latency(tmp_path, ex, fanin, fp):
    args = ["compile", str(EX[ex]), "-o", str(tmp_path), "--target", "asic-asap7", "--set", F2G, "--lint"]
    if fanin is not None:
        args += ["--fanin", str(fanin)]
    if fp:
        args += ["--floorplan", str(FP[ex])]
    assert main(args) == 0
    r = build(EX[ex], [F2G], target="asic-asap7", floorplan=FP[ex] if fp else None, fanin=fanin)
    log = _sim_dir(tmp_path)
    assert "TB_DONE errors=0" in log, log[-3000:]
    lat = {l.split()[1]: int(l.split()[2]) for l in log.splitlines() if l.startswith("LAT_R")}
    latw = {l.split()[1]: int(l.split()[2]) for l in log.splitlines() if l.startswith("LAT_W")}
    want = {leaf: p["read_cycles"] for p in r["perf"]["paths"] for leaf in p["leaves"]}
    assert lat == want
    assert all(latw[k] == want[k] for k in latw)
    prof = {l.split()[1]: int(l.split()[2]) for l in log.splitlines() if l.startswith("PROFILE")}
    assert prof["fw.boot_config"] == r["perf"]["profiles"]["fw.boot_config"]["cycles"]
    if fp:  # multi-hop links really vary per group and show up in latency
        assert len(set(r["sizing"].plan.hops.values())) > 1


SKID_TB = r"""
module tb;
  logic clk = 0, rst_n = 0; always #5 clk = ~clk;
  localparam int N = NHOPS;
  logic iv, ir, ov, orr; logic [15:0] id, od;
  logic [N:0] v, r; logic [15:0] d [N+1];
  assign v[0] = iv; assign ir = r[0]; assign d[0] = id; assign ov = v[N]; assign r[N] = orr; assign od = d[N];
  for (genvar i = 0; i < N; i++) begin : g
    fc_skid #(.W(16)) u (.clk(clk), .rst_n(rst_n), .in_valid(v[i]), .in_ready(r[i]), .in_data(d[i]), .out_valid(v[i+1]), .out_ready(r[i+1]), .out_data(d[i+1]));
  end
  int sent = 0, got = 0, errors = 0, cyc = 0, first_out = -1;
  int seed = SEED;
  initial begin
    iv = 0; id = 0; orr = 0;
    repeat (2) @(posedge clk); rst_n = 1;
    while (got < 400 && cyc < 20000) begin
      @(negedge clk);
      if (MODE == 1) begin iv = (sent < 400); orr = 1; end
      else begin if (!iv || ir) iv = (sent < 400) && ($urandom(seed) % 3 != 0); orr = ($urandom(seed) % 4 != 0); end
      id = sent[15:0];
      @(posedge clk); cyc++;
      if (ov && orr) begin if (od !== got[15:0]) begin errors++; $display("ORDER_FAIL got=%0d exp=%0d", od, got); end if (first_out < 0) first_out = cyc; got++; end
      if (iv && ir) sent++;
      seed = seed + 1;
    end
    $display("SKID_DONE errors=%0d got=%0d cycles=%0d first=%0d", errors, got, cyc, first_out);
    $finish;
  end
endmodule
"""


@need_sim
@pytest.mark.parametrize("hops,seed", [(1, 1), (3, 7), (5, 42)])
def test_skid_chain_random_backpressure_no_loss_in_order(tmp_path, hops, seed):
    out = _sim_src(tmp_path, SKID_TB.replace("NHOPS", str(hops)).replace("SEED", str(seed)).replace("MODE", "0"))
    assert f"errors=0 got=400" in out, out


@need_sim
@pytest.mark.parametrize("hops", [1, 4])
def test_skid_chain_full_throughput_and_latency(tmp_path, hops):
    out = _sim_src(tmp_path, SKID_TB.replace("NHOPS", str(hops)).replace("SEED", "3").replace("MODE", "1"))
    f = dict(kv.split("=") for kv in out.split("SKID_DONE")[1].splitlines()[0].split())
    assert f["errors"] == "0" and f["got"] == "400"
    assert int(f["first"]) == hops + 1          # one cycle per hop (data visible at hop N after N edges)
    assert int(f["cycles"]) == 400 + hops       # one transfer per cycle once full: no bubbles


def test_skid_outputs_are_registered():
    """valid/data/ready of fc_skid must come straight from flops (no combinational pass-through)."""
    src = LIB.read_text().split("module fc_skid")[1].split("endmodule")[0]
    assert "assign in_ready  = !full;" in src and "assign out_valid = nz;" in src and "rp_c[j] ? e1[HI:LO] : e0[HI:LO]" in src
    # wide data enables must not depend on out_ready (acc64h 2 GHz critical path)
    for line in src.split("always_ff @(posedge clk) begin")[-1].split("end")[0].splitlines():
        assert "out_ready" not in line and "pop" not in line and "in_valid" not in line


def _model(ex, sets=()):
    return build(EX[ex], [F2G, *sets], rtl=False, target="asic-asap7", floorplan=FP[ex])


def test_hops_follow_distance():
    r = _model("acc64h")
    pl = r["sizing"].plan
    pairs = sorted((pl.dist_um[g], pl.hops[g]) for g in pl.hops)
    assert all(h1 <= h2 for (_, h1), (_, h2) in zip(pairs, pairs[1:]))
    assert pl.hops["sys"] == 0 and max(pl.hops.values()) >= 5


def test_lower_freq_needs_fewer_hops():
    a = _model("acc64h")["sizing"].plan
    b = _model("acc64h", ["constraints.freq.core=1000MHz"])["sizing"].plan
    assert sum(b.hops.values()) < sum(a.hops.values())
    assert all(b.hops[g] <= a.hops[g] for g in a.hops)


def test_fanin_capped_by_period():
    m = _model("acc16")["model"]
    tight = asic.plan(m, 150.0, None, fanin=16)
    loose = asic.plan(m, 1000.0, None, fanin=16)
    assert tight.fanin < 16 and loose.fanin == 16
    assert any(e["cut"] == "tree.fanin" and "only" in e["reason"] for e in tight.explain)


def test_tree_levels():
    assert asic.tree_levels(5, 4) == 2 and asic.tree_levels(4, 4) == 1 and asic.tree_levels(9, 4) == 2
    assert asic.tree_levels(17, 4) == 3 and asic.tree_levels(1, 4) == 1 and asic.tree_levels(9, 16) == 1


def test_area_budget_refuses_unplaceable(tmp_path):
    fp = json.loads(FP["acc64h"].read_text())
    fp["fabric_area_budget_um2"] = 500
    p = tmp_path / "fp.json"
    p.write_text(json.dumps(fp))
    r = build(EX["acc64h"], [F2G], rtl=False, target="asic-asap7", floorplan=p)
    assert not r["ok"] and any(f.code == "FC402" for f in r["findings"])


def test_area_grows_with_hops():
    a = _model("acc64h")["sizing"].plan
    b = _model("acc64h", ["constraints.freq.core=1000MHz"])["sizing"].plan
    assert a.area_est_um2 > b.area_est_um2


def test_asic_calibration_median_is_robust_to_one_bad_run():
    cal = None
    for p in (300.0, 310.0, 305.0, 900.0):   # one outlier run
        cal = asic.calibrate_asic(cal, {"achieved_period_ps": p, "levels": 10})
    assert cal["t_gate_ps"] < 25 and len(cal["samples"]) == 4


def test_fpga_calibration_uses_median_not_max():
    m = build(EX["acc16"], rtl=False)["model"]
    cuts = {k: 0 for k in cut_names(m)}
    cal = dict(DEFAULT_CAL)
    for d in (8.0, 8.2, 20.0):  # 20.0 = one unlucky seed
        cal = calibrate(cal, m, cuts, {"critical": {"delay_ns": d, "segment": "demux.ready_loop"}, "target_mhz": 100, "fmax_mhz": 1000 / d})
    c = cal["classes"][next(k for k in cal["classes"] if k.startswith("demux.ready_loop"))]
    assert c["measured_ns"] == 8.2


def test_asic_output_deterministic(tmp_path):
    a = build(EX["acc64h"], [F2G], target="asic-asap7", floorplan=FP["acc64h"])["files"]
    b = build(EX["acc64h"], [F2G], target="asic-asap7", floorplan=FP["acc64h"])["files"]
    assert a == b


def test_fpga_profile_unchanged_by_default():
    r = build(EX["acc16"])
    assert "rtl/fc_asic_lib.sv" not in r["files"] and "decode_reg" in r["sizing"].cuts
