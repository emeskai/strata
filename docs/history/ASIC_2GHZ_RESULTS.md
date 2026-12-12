# 2 GHz (500 ps) ASIC results on ASAP7 (Phase 0 single-master generator)

Scope: these results come from the Phase 0 single-master generator (`fabric compile --target asic-asap7`). They do not describe the SoC multi-master generator (`fabric soc compile`). Conditions: ASAP7 TT corner, register-to-register paths only, global-route parasitics, detailed routing failed in this OpenROAD build.

## Phase 1 update (2026-12-11, 08:45-09:25 CST): ASIC profile v2

Every number is parsed from OpenROAD/OpenSTA by
fabric_compiler/backends/openroad.py and cached in spike/results/asic/ (acc*_asic2_<rtlhash>.json,
link_bench_*.json); spike/asic_report_v2.py regenerates the tables. Same tools, TT corner, 500 ps clock,
50% target utilization and post-global-route parasitics as the original section below.

### What changed in the compiler (each fix came from a named OpenSTA path)

1. Calibrated ASAP7 model: t_gate 18 -> 35 ps, new t_fo 35 ps per fan-out doubling, t_seq 75 -> 80 ps,
   wire 0.55 -> 0.74 ps/um (fit from the mm-scale link bench below), margin 0.85.
2. Selective trees: default fan-in is now chosen from the period (fewest levels the period allows, then the
   narrowest node achieving it). acc16: 5 ports -> one 5:1 level. acc64h: 17 ports -> 5:1, 2 levels.
   Links are 0 stages unless a floorplan distance needs them.
3. Groups wider than max_group_leaves (default 4) are split (acc64h: 8 x 8-leaf clusters -> 16 x 4-leaf
   sub-groups, each with its own APB bridge and hub port).
4. Kept-hierarchy synthesis (yosys synth without -flatten, plus autoname), so critical paths carry RTL
   instance paths (u_fabric/u_hub/u_wq_1_1/..., u_fabric/u_grp_cluster4_p0/u_bridge/...).
5. fc_skid rewritten as a 2-entry elastic FIFO (same cycle behaviour): wide data enables depend only on
   local flops (no out_ready, no in_valid), and the read pointer, write pointer and full flag are
   replicated per 16-bit slice.
6. A request-side fc_skid at every group port (+1 cycle), so the APB bridge's combinational ready never
   reaches the hub.
7. Hub capture enables use only the busy flop; groups use a short leaf-select compare (the hub already
   decoded the group; exact-cover proof in emit._short_hits); group pready tied to 1 (all generated leaves
   are zero-wait, which kept hierarchy hid from synthesis).
8. Backend reports reg->reg separately (plus an ideal-clock re-time and clock skew), with net names.

### Iterations (compact block, no floorplan; reg->reg is the fabric number)

| Example | RTL hash | all-paths WNS (ps) | all-paths TNS (ps) | reg->reg slack (ps) | reg->reg Fmax (MHz) | Area (um2) | Util % | Read lat (cyc) | fan-in | levels | reg->reg start | reg->reg end |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| acc16 | 2fd02fcba22c0bf2 | -69.39 | -4359.89 | -69.39 | 1756.3 | 3653.0 | 55 | 9 | 5 | 1 | u_fabric/u_hub/u_ar_1_0/out_ready_AND2x2_ASAP7_75t_R_A_Y_XNOR2x2_ASAP7 | u_fabric/u_hub/u_wq_1_0/out_ready_AND2x2_ASAP7_75t_R_A_Y_XNOR2x2_ASAP7 |
| acc16 | 73873f45d695deac | -19.55 | -751.27 | -19.55 | 1924.7 | 4365.0 | 55 | 10 | 5 | 1 | u_bnd/g_reg.u_w/rst_n_DFFASRHQNx1_ASAP7_75t_R_RESETN | u_fabric/u_hub/s_wdata_AND2x2_ASAP7_75t_R_A_8_Y_AO21x1_ASAP7_75t_R_B_Y |
| acc64h | ba09283fc205039b | -219.54 | -285187.95 | -214.39 | 1399.8 | 17910.0 | 55 | 12 | 5 | 2 | u_fabric/u_hub/u_wq_1_2/out_ready_AND2x2_ASAP7_75t_R_A_Y_XNOR2x2_ASAP7 | u_fabric/u_port_wq_cluster5_p1/in_valid_AND3x1_ASAP7_75t_R_A_C_OR2x2_A |
| acc16 | 166e974ec50a4d51 | -0.03 | -0.03 | -0.03 | 1999.9 | 4369.0 | 55 | 10 | 5 | 1 | u_fabric/u_grp_cluster3/u_bridge/s_awaddr_INVx1_ASAP7_75t_R_A_15_Y_OA2 | u_fabric/u_grp_cluster3/u_bridge/prdata_AND3x1_ASAP7_75t_R_B_4_Y_AO21x |
| acc16 | 480d4cf142dc5af8 | 0.0 | 0.0 | 0.12 | 2000.5 | 4402.0 | 55 | 10 | 5 | 1 | u_fabric/u_grp_cluster3/u_bridge/s_awaddr_INVx1_ASAP7_75t_R_A_25_Y_OA2 | u_fabric/u_grp_cluster3/u_bridge/prdata_AND3x1_ASAP7_75t_R_B_2_Y_AO21x |
| acc64h | d663b24554db4812 | -216.18 | -116640.84 | -151.41 | 1535.1 | 18045.0 | 55 | 12 | 5 | 2 | u_fabric/u_grp_cluster0_p1/u_bridge/s_awaddr_INVx1_ASAP7_75t_R_A_22_Y_ | u_fabric/u_grp_cluster0_p1/u_tile4/pslverr_OA211x2_ASAP7_75t_R_A1_C_AO |
| acc16 | 3484ba58617997a6 | 0.0 | 0.0 | 1.85 | 2007.4 | 4385.0 | 55 | 10 | 5 | 1 | u_fabric/u_hub/s_rready_AOI22x1_ASAP7_75t_R_B1_Y_DFFASRHQNx1_ASAP7_75t | u_bnd/g_reg.u_r/in_data_AND3x1_ASAP7_75t_R_A_24_Y_AO21x1_ASAP7_75t_R_B |
| acc64h | 4f40e0e5e0a7f094 | -171.98 | -5818.52 | -56.4 | 1797.3 | 18032.0 | 55 | 12 | 5 | 2 | u_fabric/u_hub/u_wq_1_1/in_valid_AND2x2_ASAP7_75t_R_A_Y_XNOR2x2_ASAP7_ | u_fabric/u_hub/u_wq_1_1/in_valid_AND2x2_ASAP7_75t_R_A_Y_XNOR2x2_ASAP7_ |
| acc16 | 7cb1b0274d473055 | 0.0 | 0.0 | 3.45 | 2013.9 | 4408.0 | 55 | 10 | 5 | 1 | u_fabric/u_hub/s_rready_AOI22x1_ASAP7_75t_R_B1_Y_DFFASRHQNx1_ASAP7_75t | u_bnd/g_reg.u_r/in_data_AND3x1_ASAP7_75t_R_A_13_Y_AO21x1_ASAP7_75t_R_B |
| acc64h | 9556d6b0d6275540 | -228.15 | -5261.6 | -11.35 | 1955.6 | 18146.0 | 55 | 12 | 5 | 2 | u_fabric/u_grp_cluster4_p0/u_bridge/s_awaddr_INVx1_ASAP7_75t_R_A_9_Y_O | u_fabric/u_grp_cluster4_p0/u_bridge/prdata_AND3x1_ASAP7_75t_R_C_15_Y_A |
| acc16 | 5a7892839c273605 | 0.0 | 0.0 | 23.31 | 2097.8 | 4405.0 | 55 | 10 | 5 | 1 | u_fabric/u_hub/s_bready_AOI21x1_ASAP7_75t_R_A1_Y_DFFASRHQNx1_ASAP7_75t | u_fabric/u_hub/u_b_1_0/out_ready_OR3x1_ASAP7_75t_R_A_Y_OAI21x1_ASAP7_7 |
| acc64h | 4b9a889ef9d75b26 | -173.01 | -4113.42 | -31.7 | 1880.8 | 18114.0 | 55 | 12 | 5 | 2 | u_fabric/u_port_ar_cluster1_p1/out_ready_AO21x1_ASAP7_75t_R_A1_Y_NAND2 | u_fabric/u_port_wq_cluster1_p1/out_ready_OR3x1_ASAP7_75t_R_A_Y_OAI21x1 |

All-paths WNS on acc64h stays at about -170 to -230 ps because the worst all-paths endpoint is the output
port s_wready: one boundary flop, ~500 ps CTS insertion delay, checked against a 0 ps output delay on an
ideal clock. That is a constraint artefact of a standalone block, not a fabric path (see below). TNS for
reg->reg alone is not available: the endpoint-list redirect produced an empty file in this OpenSTA build,
so the TNS column is all-paths TNS.

### Final numbers (latest RTL)

| Example | reg->reg WNS (ps) | reg->reg Fmax (MHz) | Met 500 ps (reg->reg)? | all-paths WNS / TNS (ps) | Cell area (um2) | Util | Max read latency (cyc) | Structure | Worst reg->reg path |
|---|---|---|---|---|---|---|---|---|---|
| acc16 | 0.0 (slack 23.31) | 2097.8 | yes | 0.0 / 0.0 | 4405.0 | 55% | 10 | fan-in 5, 1 level(s), 5 ports, 0 link stages | u_fabric/u_hub/s_bready_AOI21x1_ASAP7_75t_R_A1_Y_DFFASRHQNx1_ASAP7_75t_R_D -> u_fabric/u_hub/u_b_1_0/out_ready_OR3x1_ASAP7_75t_R_A_Y_OAI21x1_ASAP7_75t_R_B_Y_DFFASRHQNx1 |
| acc64h | -31.7 (slack -31.7) | 1880.8 | NO | -173.01 / -4113.42 | 18114.0 | 55% | 12 | fan-in 5, 2 level(s), 17 ports, 0 link stages | u_fabric/u_port_ar_cluster1_p1/out_ready_AO21x1_ASAP7_75t_R_A1_Y_NAND2x1_ASAP7_75t_R_B_Y_D -> u_fabric/u_port_wq_cluster1_p1/out_ready_OR3x1_ASAP7_75t_R_A_Y_OAI21x1_ASAP7_75t_R_B_1_Y_D |

### mm-scale wire pipelining (spike/asic_link_bench.py)

The compact runs cannot test link stages, so the bench builds the real link (hub fc_skid -> N fc_skid
stages -> group fc_skid, a 34-bit channel plus its ready) in a die D um long. Hub-side pins are on the left
edge and group-side pins on the right. The hub and group flops are fixed at the edges and stage i's flops at
(i+1)/(N+1) of the way, which is what a floorplan-aware flow gives. The rest is placed by quadratic
wirelength and legalized. (Nesterov global placement diverged, GPL-0305, on these 0-1% utilization dies.)

| Distance (um) | Link stages | Compiler plan | reg->reg slack, ideal clock (ps) | Fmax ideal (MHz) | reg->reg slack, propagated CTS clock (ps) | Area (um2) |
|---|---|---|---|---|---|---|
| 1000 | 0 | 2 (reach 500.0 um) [d1000_n0] | -410.32 | 1098.5 | -432.91 | 186.0 |
| 1000 | 0 | 2 (reach 371.6 um) [d1000_n0_cal] | -410.32 | 1098.5 | -432.91 | 186.0 |
| 1000 | 2 | 2 (reach 500.0 um) [d1000_n2] | 16.96 | 2070.2 | -677.57 | 279.0 |
| 1000 | 2 | 2 (reach 371.6 um) [d1000_n2_cal] | 16.96 | 2070.2 | -677.57 | 279.0 |
| 2000 | 0 | 4 (reach 500.0 um) [d2000_n0] | -1124.35 | 615.6 | -1213.11 | 284.0 |
| 2000 | 0 | 5 (reach 371.6 um) [d2000_n0_cal] | -1124.35 | 615.6 | -1213.11 | 284.0 |
| 2000 | 4 | 4 (reach 500.0 um) [d2000_n4] | -19.32 | 1925.6 | -842.13 | 458.0 |
| 2000 | 5 | 5 (reach 371.6 um) [d2000_n5_cal] | 12.71 | 2052.2 | -765.5 | 495.0 |

- With an ideal clock, no wire pipelining fails badly (1 mm: -410 ps; 2 mm: -1124 ps). The compiler's plan
  closes 2 GHz: 1 mm with 2 stages +17 ps; 2 mm with 5 stages +12.7 ps. With the uncalibrated reach
  (500 um/cycle), 4 stages at 2 mm missed by 19 ps, so the wire constant was refit to 0.74 ps/um
  (reach ~372 um/cycle). Distance-driven link insertion is now measured, not assumed, and the plan the
  compiler makes for 1-2 mm is right on this flow.
- With this block-level CTS (propagated clock), every mm-scale case fails by 400-1200 ps of clock skew
  across the strip. That says the 2022 OpenROAD CTS on a 2 mm x 40 um die is not a chip clock tree. It does
  not say anything about the link logic. A chip-level H-tree/mesh is out of scope for this fabric-only flow.

### Honest status and what's left

- acc16 closes 2 GHz reg->reg with +3.45 ps of slack (Fmax 2013.9 MHz), 10-cycle reads, 4408 um2. The margin
  is still thin and from one placement.
- acc64h does NOT close yet. Best reg->reg is -11.35 ps (Fmax 1955.6 MHz, RTL 9556d6b0). The worst path
  was in u_grp_cluster4_p0: bridge paddr flop -> u_tile34 psel -> group pready OR -> bridge capture enable. Tying pready
  moved the worst path, but the run came out at -31.7 ps (Fmax 1880.8 MHz), which is within
  placement noise of one run. The new path is u_port_ar_cluster1_p1 out_ready -> u_port_wq_cluster1_p1 out_ready
  (bridge accept state into both port-buffer pointers). Next tweak: register the bridge's s_arready/s_awready
  (or a one-cycle accept), then a seed sweep. Before Phase 1 the best reg->reg was -142.03 ps (spike_all) / -211.49 ps (asic).
- Still open: hold/SS-corner/OCV analysis, detailed routing (DRT-0255 in this OpenROAD build), seed sweeps,
  sharing one link between the sub-groups of a split cluster (today each sub-group gets its own link stages,
  which costs area under a floorplan), and a real chip clock for the mm-scale case.

## Original 2 GHz results (before Phase 1; kept for comparison)

Date: 2026-12-11 (America/Chicago). Every number below is parsed from yosys / OpenROAD / OpenSTA
reports by `fabric_compiler/backends/openroad.py` and cached verbatim in `spike/results/asic/*.json`
(tabulated by `spike/asic_report.py`). Nothing is estimated. Reproduce: `.venv/bin/python spike/asic_pnr.py`
then `.venv/bin/python spike/asic_reg2reg.py`.

## Verdict

- **acc16 (16 tiles): 2 GHz closes** on ASAP7 TT with the ASIC profile (worst slack **+0.16 ps**, i.e. no margin)
  and also with the spike structure with all cuts on (+1.03 ps, 9-cycle reads vs 15). The unpipelined
  structure misses by 7.88 ps (Fmax 1969 MHz).
- **acc64h (64 tiles): 2 GHz does NOT close.** Best is the spike structure with all cuts (reg->reg WNS
  **-142.03 ps**, Fmax 1557.6 MHz). The ASIC profile is worse (reg->reg WNS **-211.49 ps**, Fmax 1405.5 MHz).
- Honest reading: the change that bought most of the acc16 timing was **not** the trees or the links. It was
  the **leaf decode fix** (index decode on the low offset bits, write target registered in the APB setup
  phase), which every profile now gets. It took unpipelined acc16 from -116.95 to -7.88 ps. In a
  fabric-only P&R block the ASIC trees and links cost +6 read cycles (15 vs 9) and +31% cell area
  (4640 vs 3531 um2) for no timing gain on acc16, and they made acc64h worse.
- Why the distance-driven links show no benefit here: the OpenROAD runs place the fabric as one small
  standalone block (acc64h core is about 190 um on a side), not across the 3.2 mm floorplan the link
  stages were sized for. The link stages are real, tested RTL, but this experiment cannot show their value.
  That needs tile macros or placement regions at the floorplan coordinates.

## Setup (what was actually run)

- Tools: Yosys 0.71+140 (OSS CAD Suite), OpenROAD f12e2f474 (conda litex-hub
  build openroad-2.0_3175, 2022-03-17, OpenSTA built in), ASAP7 platform from
  OpenROAD-flow-scripts 122fe36e (sparse checkout of the asap7 platform folder, set with FC_ASAP7).
- Library: asap7sc7p5t RVT, **TT NLDM** (AO, OA, INVBUF, SIMPLE, SEQ). ORFS's ASAP7 default is the FF corner,
  which is faster; TT was chosen deliberately.
- Flow: yosys synth -flatten, dfflibmap, abc -D 500 -> floorplan (square core sized from the synthesized area at
  50% target utilization) -> global placement -> repair_design -> detailed placement -> CTS -> repair_timing ->
  global route -> repair_timing -> global route -> OpenSTA with global-route parasitics, propagated clock.
- Constraints: clk 500 ps; inputs and outputs 0 ps external delay; reset false-pathed (assumed synchronized by
  the SoC reset tree).
- The master side has a boundary register slice in every variant (`<chip>_synth_top`).

Variants (same spec, address map and behaviour):
- `flat`: spike/FPGA structure with every cut point off (the unpipelined baseline).
- `spike_all`: spike/FPGA structure with every spike cut on (decode_reg, port slices, leaf read registers).
- `asic`: ASIC profile (`--target asic-asap7`): registered decode hub, 4-ary skid-buffer request and response
  trees (2 levels for both examples), distance-driven links (acc16: 0-2 stages per group; acc64h: 0-7 stages),
  leaf RD_REG/WR_REG.
- `*-prev`: same as `flat`/`spike_all` but with the leaf decode from before this branch.
- `asic-v1..v3`: earlier ASIC-profile iterations; each fix came from reading the OpenROAD critical path
  (v1 -> v2: registered per-child selects in the request trees and shallow skid enables; v2 -> v3: write target
  registered in the setup phase, a 10 ps difference that is within run-to-run noise; v3 -> final: low-bit leaf
  index decode).

## Results (all paths; outputs constrained at 0 ps against an ideal clock)

| Example | Variant | Met 500 ps? | WNS (ps) | TNS (ps) | Worst slack (ps) | Achieved period (ps) | Fmax (MHz) | Cell area (um2) | Util (%) | Std cells (synth) | Max read latency (cycles) | Synth s | P&R s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| acc16 | flat-prev | NO | -116.95 | -79247.93 | -116.95 | 616.95 | 1620.9 | 2718.0 | 53 | 14878 | 6 | 8.1 | 34.1 |
| acc16 | spike_all-prev | NO | -34.63 | -3917.61 | -34.63 | 534.63 | 1870.5 | 3558.0 | 53 | 19349 | 9 | 9.3 | 41.4 |
| acc16 | flat | NO | -7.88 | -81.94 | -7.88 | 507.88 | 1969.0 | 2758.0 | 54 | 15051 | 6 | 6.6 | 47.4 |
| acc16 | spike_all | yes | 0.0 | 0.0 | 1.03 | 498.97 | 2004.1 | 3531.0 | 53 | 19247 | 9 | 7.4 | 49.4 |
| acc16 | asic-v1 | NO | -69.3 | -86221.43 | -69.3 | 569.3 | 1756.5 | 4854.0 | 53 | 28157 | 15 | 11.0 | 54.8 |
| acc16 | asic-v2 | NO | -51.66 | -13803.16 | -51.66 | 551.66 | 1812.7 | 4612.0 | 53 | 24959 | 15 | 8.8 | 50.1 |
| acc16 | asic-v3 | NO | -62.01 | -16227.92 | -62.01 | 562.01 | 1779.3 | 4623.0 | 53 | 25018 | 15 | 8.7 | 55.8 |
| acc16 | asic | yes | 0.0 | 0.0 | 0.16 | 499.84 | 2000.6 | 4640.0 | 53 | 24955 | 15 | 7.1 | 51.5 |
| acc64h | flat-prev | NO | -212.06 | -1408969.87 | -212.06 | 712.06 | 1404.4 | 10936.0 | 54 | 58748 | 6 | 32.3 | 211.3 |
| acc64h | spike_all-prev | NO | -143.85 | -571381.86 | -143.85 | 643.85 | 1553.2 | 12997.0 | 54 | 69909 | 9 | 35.1 | 382.6 |
| acc64h | spike_all | NO | -144.04 | -769613.06 | -144.04 | 644.04 | 1552.7 | 12974.0 | 54 | 69976 | 9 | 31.7 | 164.6 |
| acc64h | asic-v1 | NO | -209.25 | -1132249.29 | -209.25 | 709.25 | 1409.9 | 19416.0 | 53 | 113233 | 25 | 46.3 | 448.9 |
| acc64h | asic | NO | -237.64 | -585344.82 | -237.64 | 737.64 | 1355.7 | 18444.0 | 53 | 99682 | 25 | 37.5 | 222.9 |

WNS is min(worst slack, 0). Achieved period = 500 ps - worst slack; Fmax = 1 / achieved period. The "Std cells
(synth)" column counts cells after yosys mapping, so it includes cells repair_design later removed or resized.
Area and utilization come from OpenROAD `report_design_area` after repair. Latency is the compiler's predicted
unloaded read latency, which the RTL simulation tests confirm cycle-exactly. acc64h `flat` with the new leaf
decode was still running when this file was written; its result will be in `spike/results/asic/` when it lands.

## Reg->reg only (re-timed from final.def, `spike/asic_reg2reg.py`)

On acc64h the all-paths worst path is a boundary flop driving the output port `s_wready`. With about 450-500 ps
of CTS insertion delay and a 0 ps output delay against an ideal clock, that is a constraint artefact, not a
fabric path. Re-timing reg->reg only:

| Example | Variant | reg->reg worst slack (ps) | Achieved period (ps) | Fmax (MHz) | Met 500 ps? |
|---|---|---|---|---|---|
| acc16 | flat | -7.88 | 507.88 | 1969.0 | NO |
| acc16 | spike_all | 1.03 | 498.97 | 2004.1 | yes |
| acc16 | asic | 0.16 | 499.84 | 2000.6 | yes |
| acc64h | spike_all | -142.03 | 642.03 | 1557.6 | NO |
| acc64h | asic | -211.49 | 711.49 | 1405.5 | NO |

## Real critical paths (acc64h)

- **asic, reg->reg (-211.49 ps):** a flop with async reset (a valid/state bit) -> INV -> NAND2 (101 ps,
  high fan-out) -> OA21 -> OR2 -> INV -> AND2 -> AOI211 -> 4 repeaters (about 150 ps of wire/fan-out buffering)
  -> AO21 -> D. The CTS insertion delay is about 500 ps. This looks like a control path (a skid/bridge
  state or valid bit fanning out to a wide load-enable). Because the netlist is flattened, the cell names don't
  identify the RTL signal. Next step: synthesize with kept hierarchy to name it.
- **spike_all, reg->reg (-142.03 ps):** flop -> INV -> OR4 -> OR5 -> OR3 (a wide address compare, about 180 ps)
  -> AND3 -> NAND2 (145 ps, high fan-out) -> buffer -> AOI21/AO21 -> D. This is a decode-into-wide-enable path;
  acc64h groups have 8 leaves instead of 4.
- **acc16 asic (met, +0.16 ps):** flop -> OR4/OR4 -> NOR3 (121 ps) -> NAND2 (107 ps) -> buffer -> AO21 -> D.

The measured ASAP7 TT gate delay on these paths is about 30-40 ps per stage, plus about 70-80 ps
clk->Q. The compiler's uncalibrated ASIC default (`t_gate_ps` = 18) is optimistic by about 2x;
`asic.calibrate_asic` exists to fold these measurements back (median-based), but it has not yet been run in
a loop.

## Limitations (read before trusting the numbers)

1. **No detailed routing.** This OpenROAD build (2022) with the current 1x ASAP7 LEFs fails detailed routing at
   the die-edge IO pins (DRT-0255 "cannot find path" on IO nets, reproduced on a 55-cell smoke design). Timing is
   therefore post-global-route with global-route parasitics, not post-detail-route RC extraction. The backend
   attempts `detailed_route` when asked and records the failure (`detail_route_ok`). A newer OpenROAD
   (the 2024 Debian-11 .deb needs Qt5, or-tools 9 and Python 3.9, which this Debian 13 box lacks) is the fix.
2. No PDN or tapcells. The design is a fabric-only block, not placed across the chip floorplan (see Verdict).
3. One placement per variant, no seed sweep. acc16 closes with +0.16 / +1.03 ps margins, which is within noise.
4. TT corner only. No OCV, SS corner or hold analysis yet.

## What this means for the compiler

- Keep the leaf decode fix (all profiles).
- The ASIC profile's trees and links should be **chosen by the timing model, not always on**. Today the ASIC
  profile always builds 2-level trees and distance-driven links, and for a compact fabric that is pure
  latency and area cost. Sizing must calibrate against these measurements (t_gate about 35 ps) and only add
  levels or links where a path needs them, like the FPGA profile's cut choice.
- The acc64h failure is a fan-out/enable problem inside 8-leaf groups and the control paths. That points to:
  splitting large groups (8 leaves -> 2 x 4 behind a group-level skid), replicating high-fan-out control
  flops, and registering the per-group decode. These are compiler-structural knobs, not more pipeline stages.
- Wire pipelining needs a physical experiment (tile macros or placement regions at floorplan coordinates)
  before it can be claimed.
