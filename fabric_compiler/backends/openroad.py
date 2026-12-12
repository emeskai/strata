"""OpenROAD/OpenSTA backend for the ASAP7 (7 nm predictive) ASIC profile.

Runs yosys synthesis -> OpenROAD floorplan/place/CTS/global+detailed route ->
post-route OpenSTA and returns measured numbers (WNS, TNS, achieved period,
cell area, utilization, critical path). Nothing here estimates: every number
in the returned dict is parsed from a tool report, and the raw reports are
kept in the work directory.

Tool locations (nothing is hard-coded; a missing tool makes available() false):
  FC_YOSYS     yosys binary    (else FC_EDA_BIN folders, else PATH)
  FC_OPENROAD  openroad binary (else FC_EDA_BIN folders, else PATH)
  FC_STA       OpenSTA binary  (else FC_EDA_BIN folders, else PATH)
  FC_ASAP7     ORFS asap7 platform dir (LEF and tech files)
  FC_ASAP7_LIB directory of uncompressed TT RVT NLDM liberty files
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from .. import tools

YOSYS = tools.find("yosys") or "yosys"
OPENROAD = tools.find("openroad") or "openroad"
STA = tools.find("sta")
ASAP7 = Path(os.environ.get("FC_ASAP7", "asap7-platform-not-set"))
LIBDIR = Path(os.environ.get("FC_ASAP7_LIB", "asap7-lib-not-set"))

PIN_H = os.environ.get("FC_PIN_H", "M4")
PIN_V = os.environ.get("FC_PIN_V", "M5")
CORNER = "TT, RVT, NLDM (asap7sc7p5t, 0.7 V, 25 C)"
DONT_USE = ["*x1p*_ASAP7*", "*xp*_ASAP7*", "SDF*", "ICG*"]


def libs():
    d = Path(os.environ["FC_ASAP7_LIB"]) if os.environ.get("FC_ASAP7_LIB") else LIBDIR
    return sorted(str(p) for p in d.glob("*.lib"))


def tool_versions():
    v = {}
    try:
        v["yosys"] = subprocess.run([YOSYS, "-V"], capture_output=True, text=True).stdout.strip()
    except OSError:
        v["yosys"] = None
    try:
        out = subprocess.run([OPENROAD, "-version"], capture_output=True, text=True, timeout=60).stdout.strip()
        v["openroad"] = out.splitlines()[-1] if out else None
    except (OSError, subprocess.TimeoutExpired):
        v["openroad"] = None
    return v


def available():
    plat = Path(os.environ["FC_ASAP7"]) if os.environ.get("FC_ASAP7") else ASAP7
    return bool(tools.find("openroad") and tools.find("yosys") and plat.is_dir() and libs())


def yosys_script(rtl, top, netlist, period_ps, keep_hier=True):
    # keep_hier: no flattening, so every cell and net in the netlist (and in OpenSTA's
    # critical-path report, after OpenROAD links the hierarchy) carries its RTL instance
    # path, e.g. u_fabric/u_hub/u_r_1_0/... Costs cross-boundary optimisation.
    L = ["read_verilog -sv " + " ".join(str(f) for f in rtl), f"hierarchy -check -top {top}",
         f"synth -top {top}" + ("" if keep_hier else " -flatten"), "opt -purge"]
    lib_args = " ".join(f"-liberty {l}" for l in libs())
    seq = [l for l in libs() if "SEQ" in l][0]
    du = " ".join(f"-dont_use {d}" for d in DONT_USE)
    # rename -wire: name each flop after the public net it drives BEFORE dfflibmap, so the synthesized
    # netlist keeps RTL names (u_cdcq_uart.mem[0][3]$..., wg_r1[1]$...) that the generated SDC patterns bind to.
    # Without it, autoname derives flop names from neighbouring cells and the CDC constraints match nothing.
    L += ["rename -wire"]
    L += [f"dfflibmap -liberty {seq} {du}", "opt",
          f"abc -D {period_ps} {lib_args} {du}",
          "opt_clean -purge", "autoname",
          "hilomap -singleton -hicell TIEHIx1_ASAP7_75t_R H -locell TIELOx1_ASAP7_75t_R L",
          "setundef -zero", "splitnets -ports", "opt_clean -purge",
          f"stat -top {top} {lib_args}", f"write_verilog -noattr -noexpr -nohex -nodec {netlist}"]
    return "\n".join(L) + "\n"


def openroad_script(netlist, top, period_ps, util, wd, detail_route=True, synth_area=None, max_fanout=16, die=None, pin_tcl=None, gpl_cmd=None):
    P = ASAP7
    L = [f"read_lef {P}/lef/asap7_tech_1x_201209.lef", f"read_lef {P}/lef/asap7sc7p5t_28_R_1x_220121a.lef"]
    L += [f"read_liberty {l}" for l in libs()]
    L += [f"read_verilog {netlist}", f"link_design {top}",
          f"create_clock -name clk -period {period_ps} [get_ports clk]",
          "set_input_delay 0 -clock clk [delete_from_list [all_inputs] [get_ports clk]]",
          "set_output_delay 0 -clock clk [all_outputs]",
          # reset is assumed synchronized and distributed by the SoC reset tree (timed separately)
          "set_false_path -from [get_ports rst_n]",
          f"source {P}/setRC.tcl",
          f"set_dont_use {{{' '.join(DONT_USE)}}}",
          f"set_max_fanout {max_fanout} [current_design]",
          # explicit square core sized from the synthesized (liberty) cell area at the target utilization:
          # with the 1x ASAP7 LEFs, this OpenROAD build's -utilization mode produced a die ~100x too large
          _floorplan(synth_area, util, die=die),
          f"source {P}/openRoad/make_tracks.tcl",
          pin_tcl or f"place_pins -hor_layers {PIN_H} -ver_layers {PIN_V} -random",
          gpl_cmd or f"global_placement -density {min(0.95, util + 0.15):.2f} -pad_left 1 -pad_right 1",
          "estimate_parasitics -placement",
          "repair_design",
          "detailed_placement",
          "clock_tree_synthesis -root_buf BUFx4_ASAP7_75t_R -buf_list {BUFx4_ASAP7_75t_R BUFx8_ASAP7_75t_R} -sink_clustering_enable",
          "set_propagated_clock [all_clocks]",
          "estimate_parasitics -placement",
          "repair_timing -setup",
          "detailed_placement",
          "set_routing_layers -signal M2-M7 -clock M2-M7",
          "global_route -allow_congestion",
          "estimate_parasitics -global_routing",
          "repair_timing -setup",
          "global_route -allow_congestion",
          "estimate_parasitics -global_routing"]
    if detail_route:
        L += [f"set drt_ok [expr {{![catch {{detailed_route -output_drc {wd}/drc.rpt -droute_end_iter 8 -verbose 0}} drt_err]}}]",
              f"set f [open {wd}/drt.rpt w]; puts $f [list DRT_OK $drt_ok]; if {{!$drt_ok}} {{puts $f $drt_err}}; close $f"]
    L += [f"set f [open {wd}/sta.rpt w]",
          "puts $f \"WNS [sta::worst_slack -max]\"",
          "puts $f \"TNS [sta::total_negative_slack -max]\"",
          "close $f",
          # reg->reg only (IO is constrained at 0 ps against an ideal clock while the internal clock is
          # propagated, so flop->port paths fail by the CTS insertion delay; see ASIC_2GHZ_RESULTS.md)
          f"set f [open {wd}/r2r.rpt w]",
          "report_checks -from [all_registers -clock_pins] -to [all_registers -data_pins] -path_delay max -group_count 20000 -endpoint_count 1 -format end -digits 2 > " + str(wd) + "/r2r.rpt",
          "close $f",
          "puts \"@@R2R_BEGIN\"", "report_checks -from [all_registers -clock_pins] -to [all_registers -data_pins] -path_delay max -fields {fanout input_pins nets} -digits 2", "puts \"@@R2R_END\"",
          f"report_worst_slack -max -digits 2", "report_tns -digits 2",
          f"puts \"@@CP_BEGIN\"", "report_checks -path_delay max -group_count 1 -fields {fanout nets} -digits 2", "puts \"@@CP_END\"",
          # ideal-clock re-time (clock skew removed): separates wire/logic delay from this block-level
          # CTS's skew, which on mm-long dies is not what a chip-level clock tree would deliver
          "unset_propagated_clock [all_clocks]",
          "puts \"@@R2RI_BEGIN\"", "report_checks -from [all_registers -clock_pins] -to [all_registers -data_pins] -path_delay max -fields {fanout nets} -digits 2", "puts \"@@R2RI_END\"",
          "set_propagated_clock [all_clocks]",
          "report_clock_skew",
          f"report_design_area",
          f"write_def {wd}/final.def"]
    return "\n".join(L) + "\nexit\n"


def _floorplan(synth_area, util, margin=5.0, die=None):
    if die:  # explicit die/core (mm-scale physical experiments)
        w, h = die
        return (f"initialize_floorplan -die_area {{0 0 {w:.3f} {h:.3f}}} "
                f"-core_area {{{margin} {margin} {w - margin:.3f} {h - margin:.3f}}} -site asap7sc7p5t")
    side = max(10.0, (synth_area / util) ** 0.5)
    return (f"initialize_floorplan -die_area {{0 0 {side + 2 * margin:.3f} {side + 2 * margin:.3f}}} "
            f"-core_area {{{margin} {margin} {side + margin:.3f} {side + margin:.3f}}} -site asap7sc7p5t")


AREA_RE = re.compile(r"Design area ([\d.]+) u\^2 (\d+)% utilization")


def run(rtl, top, period_ps, wd, util=0.5, detail_route=True, timeout=3600, keep_hier=True, max_fanout=16, die=None, pin_tcl=None, gpl_cmd=None):
    wd = Path(wd)
    wd.mkdir(parents=True, exist_ok=True)
    res = {"top": top, "period_ps": period_ps, "target_util": util, "corner": CORNER, "detail_route": detail_route,
           "keep_hier": keep_hier, "max_fanout": max_fanout, "die_um": die}
    net = wd / f"{top}.netlist.v"
    (wd / "synth.ys").write_text(yosys_script(rtl, top, net, period_ps, keep_hier))
    t0 = time.time()
    y = subprocess.run([YOSYS, "-q", "-l", str(wd / "yosys.log"), "-s", str(wd / "synth.ys")], capture_output=True, text=True, timeout=timeout)
    res["synth_s"] = round(time.time() - t0, 1)
    if y.returncode:
        res["error"] = "yosys: " + (y.stderr or y.stdout)[-2000:]
        return res
    ylog = (wd / "yosys.log").read_text()
    # with kept hierarchy, the per-module line only counts the top's own cells; prefer the hierarchy total
    am = re.findall(r"Chip area for top module '\\?%s': ([\d.]+)" % re.escape(top), ylog) or \
        re.findall(r"Chip area for module '\\?%s': ([\d.]+)" % re.escape(top), ylog)
    res["synth_area_um2"] = float(am[-1]) if am else None
    if not am:
        res["error"] = "yosys: no chip area in stat"
        return res
    (wd / "pnr.tcl").write_text(openroad_script(net, top, period_ps, util, wd, detail_route, res["synth_area_um2"], max_fanout, die, pin_tcl, gpl_cmd))
    t1 = time.time()
    o = subprocess.run([OPENROAD, "-no_init", "-exit", str(wd / "pnr.tcl")], capture_output=True, text=True, timeout=timeout)
    res["pnr_s"] = round(time.time() - t1, 1)
    (wd / "openroad.log").write_text(o.stdout + o.stderr)
    if o.returncode or not (wd / "sta.rpt").exists():
        res["error"] = "openroad: " + (o.stdout + o.stderr)[-3000:]
        return res
    return parse(wd, res)


def parse(wd, res):
    wd = Path(wd)
    sta = dict(l.split(None, 1) for l in (wd / "sta.rpt").read_text().splitlines() if l.strip())
    # OpenSTA reports in library time units: ASAP7 liberty uses ps
    wns = float(sta["WNS"])
    res["wns_ps"] = round(min(wns, 0.0), 2)
    res["worst_slack_ps"] = round(wns, 2)
    res["tns_ps"] = round(float(sta["TNS"]), 2)
    res["achieved_period_ps"] = round(res["period_ps"] - wns, 2)
    res["fmax_mhz"] = round(1e6 / res["achieved_period_ps"], 1)
    res["met"] = wns >= 0
    log = (wd / "openroad.log").read_text()
    m = AREA_RE.findall(log)
    if m:
        res["cell_area_um2"] = float(m[-1][0])
        res["utilization_pct"] = int(m[-1][1])
    drc = wd / "drc.rpt"
    if res.get("detail_route"):
        res["drc_violations"] = drc.read_text().count("violation type") if drc.exists() else None
        d = wd / "drt.rpt"
        res["detail_route_ok"] = d.exists() and d.read_text().startswith("DRT_OK 1")
    cp = log.split("@@CP_BEGIN")[-1].split("@@CP_END")[0] if "@@CP_BEGIN" in log else ""
    (wd / "critical_path.rpt").write_text(cp)
    sp = re.search(r"Startpoint: (\S+)", cp)
    ep = re.search(r"Endpoint: (\S+)", cp)
    res["critical_path"] = {"start": sp.group(1) if sp else None, "end": ep.group(1) if ep else None,
                            "cells": len(re.findall(r"\(\w+_ASAP7_75t_R\)", cp)), "report": cp.strip()[:6000]}
    r2r_cp = log.split("@@R2R_BEGIN")[-1].split("@@R2R_END")[0] if "@@R2R_BEGIN" in log else ""
    (wd / "critical_path_r2r.rpt").write_text(r2r_cp)
    m2 = re.findall(r"(-?[\d.]+)\s+slack \((MET|VIOLATED)\)", r2r_cp)
    if m2:
        sl = float(m2[-1][0])
        ends = []
        if (wd / "r2r.rpt").exists():
            for ln in (wd / "r2r.rpt").read_text().splitlines():
                f = ln.split()
                if len(f) >= 4 and re.fullmatch(r"-?[\d.]+", f[-1]) and re.fullmatch(r"-?[\d.]+", f[-2]):
                    ends.append(float(f[-1]))
        sp2 = re.search(r"Startpoint: (\S+)", r2r_cp)
        ep2 = re.search(r"Endpoint: (\S+)", r2r_cp)
        nets = re.findall(r"^\s+\d+\s+[\d.]+\s+[\d.]+\s+[\d.]+\s+[\d.]+\s+[\^v]\s+(\S+) \(net\)", r2r_cp, re.M)
        res["reg2reg"] = {"worst_slack_ps": sl, "wns_ps": round(min(0.0, sl), 2),
                          "tns_ps": round(sum(x for x in ends if x < 0), 2) if ends else None,
                          "violating_endpoints": sum(1 for x in ends if x < 0) if ends else None,
                          "endpoints_listed": len(ends), "achieved_period_ps": round(res["period_ps"] - sl, 2),
                          "fmax_mhz": round(1e6 / (res["period_ps"] - sl), 1), "met": sl >= 0,
                          "start": sp2.group(1) if sp2 else None, "end": ep2.group(1) if ep2 else None,
                          "report": r2r_cp.strip()[:8000],
                          "note": "reg->reg only, same post-global-route parasitics as the all-paths numbers; TNS summed over endpoints listed (cap 20000)"}
    ri = log.split("@@R2RI_BEGIN")[-1].split("@@R2RI_END")[0] if "@@R2RI_BEGIN" in log else ""
    mi = re.findall(r"(-?[\d.]+)\s+slack \((MET|VIOLATED)\)", ri)
    if mi:
        (wd / "critical_path_r2r_ideal.rpt").write_text(ri)
        sl = float(mi[-1][0])
        res["reg2reg_ideal_clock"] = {"worst_slack_ps": sl, "achieved_period_ps": round(res["period_ps"] - sl, 2),
                                      "fmax_mhz": round(1e6 / (res["period_ps"] - sl), 1), "met": sl >= 0,
                                      "note": "same placement/parasitics, clock treated as ideal (no CTS skew/latency)"}
    sk = re.findall(r"^\s*([\d.]+)\s+setup skew", log, re.M) or re.findall(r"Clock clk\s*\n.*?(-?[\d.]+)\s*$", log, re.M | re.S)
    ylog = (wd / "yosys.log").read_text() if (wd / "yosys.log").exists() else ""
    cm = re.findall(r"^\s+(\d+)\s+[\d.E+]+\s+cells$", ylog, re.M)
    if cm:
        res["synth_cells"] = int(cm[-1])
    (wd / "result.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    return res
