# Phase 3 results: RDL import, unified SoC sizing/explain, performance model, CLI, full-chip benchmark

Branch `feat/phase3-rdl-perf-cli` (off main `b7406ad`), merged into local main. Nothing pushed. Times are America/Chicago (CST).
Everything here is generic and written from scratch (examples/soc4, examples/soc64).

## Tests

- **116 passed** (73 existing + 43 new in tests/test_phase3.py), full suite 142.7 s wall (Icarus/Verilator sims dominate).
- The 73 Phase 0–2 tests are unchanged and green. The soc4 RTL is byte-for-byte unchanged apart from the version banner and the master-index-width fix below.

## 1. Unified sizing + explain on the SoC path

`fabric_compiler/socsize.py` applies the Phase 1 ASAP7 calibration (t_seq 80 ps, t_gate 35 ps, t_fo 35 ps, wire 0.74 ps/um, margin 0.85, 0.29 um² per flop × 1.9) to the Phase 2 multi-master fabric:

- **Logic depth per segment:** per-master view decode, the shared arbiter, and the response mux. Over budget raises **FC403** (warning), and the explain entry names the fix.
- **Distance-driven link slices** from `physical.distance_um` are **inserted into the RTL**: valid/ready fc_fifo slices each way between the core and the block, before isolation.
  - The full Phase 2 soc4 testbench (permissions, OT, arbitration, CDC stress, power-off) passes with slices on 7 blocks.
- **Area estimate** against `physical.area_budget_um2` raises **FC402** (error).
- **ot_depth: auto** sizes OT from the bandwidth-delay product (offered rate × modelled mean latency + 1), capped at the bus limit.
- **Explain** covers every OT depth, pipeline segment, link, master/leaf/isolation bridge, CDC crossing, the order FIFO, area, the bottleneck and boot time. Each entry cites its binding constraint.
- **Commands:** `fabric soc explain`, or `fabric explain <soc spec>` (SoC specs are auto-detected).

soc64 at 2 GHz (model, not measured):

| Item | Result | Binding constraint |
|---|---|---|
| link.tilee (2400 um) | 5 slices each way | 0.74 ps/um × 2400 um = 1776 ps vs 345 ps per hop |
| link.tilew (1200 um) | 2 | 888 ps |
| link.uart (900 um) / link.pmu (600 um) / sysctrl (300 um) | 1 / 1 / 0 | |
| ot_depth.dma (auto) | 4 | 300 Mops × 8.6 ns = 2.59 in flight, +1 |
| order FIFO | 16 | sum OT 8+4+2+1 = 15, rounded up to a power of two |
| area | 95,482 um² (173,288 flops) | budget 150,000 um² |
| resp_mux (68:1) | 605 ps vs 425 ps usable: **FC403** | groups of ≤16 targets per level needed |
| decode.cpu (68 intervals) | 535 ps: **FC403** | |
| arbiter (4 masters × 68 targets) | 465 ps: **FC403** | |

**Honest gap:** the flat Phase 2 SoC core (one decode, one arbiter and one response mux across all 68 targets) does **not** fit 2 GHz at 64 tiles according to the calibrated model. Phase 1's grouped hierarchy is what closed acc64h. Porting it into the SoC core is the next real RTL job. Until then the compiler flags it (FC403) rather than hiding it.

## 2. SystemRDL 2.0 import (AGT-1)

- **Front end:** `systemrdl-compiler` 1.33.0 (the reference front end), installed into .venv from PyPI.
- **Importer:** `fabric_compiler/rdl.py`. It covers addrmap, regfile, reg, field, sw/hw access, reset, regwidth (32 only), arrays with stride, `@` offsets, desc/name, and onread/onwrite (kept as metadata).
  - Unsupported constructs are rejected with findings, never dropped: FC701 compile error or missing file, FC702 mem/nested addrmap, FC703 regwidth ≠ 32, FC704 misaligned offset, FC705 duplicate name.
- **In a spec:** `rdl: regs/x.rdl` on a block (plus optional `rdl_top`), or inline `registers:` (schema in `$defs/register`). Spec errors are FC115–FC119.
- **Standalone:** `fabric rdl-import file.rdl [--top X] [--json]` prints YAML (default) or JSON. The output is checked against the register schema (FC706).
- **RTL:** the reset values and software read/write masks now reach the RTL. fc_apb_regs takes RST/WMASK/RMASK parameters (the defaults keep Phase 2 behaviour), so RO fields ignore writes, WO fields read 0, and unused bits read 0.
- **Not modelled yet:** hardware-side ports (hw=w), and side effects such as rclr/woclr and swmod.
- **Examples:** examples/soc4/regs/{uart,dma}.rdl (dma has a `CH[2]` regfile array) with examples/soc4/soc4_rdl.fab.yaml; examples/soc64/regs/{tile,sysctrl,uart}.rdl.
- **Tests:** the RDL resets and masks agree across the RTL parameters, the C header (ADDR/RESET/LSB/MASK), and the Python model. An Icarus sim of the RDL-parameterised register block matches the Python model's mirror on reset, all-ones writes and readback.

## 3. Performance and bottleneck model (VIS-4, AGT-4, AGT-7)

The model is in `fabric_compiler/socperf.py` and is analytic (no simulation). It covers:

- **Per-path latency:** unloaded latency from named components, each in its own clock.
- **Queueing** at the shared arbiter and at each APB leaf: M/D/1 for the mean, an M/M/1 tail bound for p99 (conservative for deterministic service).
- **Head-of-line blocking** from the shared in-order return FIFO.
- **OT occupancy** by Little's law, capped by OT depth (FC503 when OT-bound). Saturation raises FC502.
- **CDC penalties** in both source and destination cycles.
- **Boot sequence time.**
- **Budgets:** `perf_budgets.boot_us` and `p99_ns` raise FC501 when missed.
- **Bottleneck:** the component with the highest utilisation, where a saturated shared resource outranks the OT-bound masters behind it. When nothing is loaded, it is the slowest path and its dominant component.

**Checked against simulation** (tests/sim/tb_soc4_latency.sv, Icarus): host→ctrl measured 7 core cycles, model 7 (exact). Host→uart through the 2 GHz→500 MHz CDC measured 26–27 cycles. The first model said 31; I recalibrated it (the request-FIFO read overlaps APB setup) to 27, and a test now holds it within 1 cycle. Loaded numbers (queueing, HOL, p99) have **not** been checked against simulation yet.

soc64 with offered traffic (cpu 120 Mops, dma 300 Mops, mcu 20 Mops):

| Path | Unloaded | Mean | p99 | HOL mean / p99 (blocker) | CDC |
|---|---|---|---|---|---|
| cpu→sysctrl | 3.5 ns (7 cyc) | 7.60 ns | 17.38 ns | 4.01 / 11.0 ns (uart) | – |
| cpu→tilew0 | 5.5 ns (11 cyc) | 7.70 ns | 16.48 ns | 2.12 / 9.0 ns (uart) | – |
| cpu→tilee0 | 8.5 ns (17 cyc) | 9.21 ns | 16.48 ns | 0.64 / 6.0 ns | – |
| cpu→uart | 14.5 ns (29 cyc) | 15.07 ns | 24.41 ns | 0.36 / 0 | 8.0 ns |
| cpu/mcu→pmu (100 MHz) | 54.5 ns (109 cyc) | 55.44 ns | 101.69 ns | 0 | 32.0 ns |

- **Masters:** cpu OT 1.08/8, dma OT 2.54/4 (auto), mcu OT 0.37/2. Every offered rate is achieved.
- **Utilisation:** arbiter 22% (440 of 2000 Mops), pmu leaf 8%, uart leaf 6.4%.
- **Bottleneck:** `master:dma.ot_depth` (throughput-bound, 63% of its OT window).
- **Boot:** 401 writes by cpu in **0.58 us**, bound by leaf service. Budget 2 us.
- **Takeaway:** in-order return lets slow CDC targets (uart) add up to 9–11 ns of HOL p99 to fast tile and sysctrl paths. That is a real argument for per-target response reordering, or for keeping slow peripherals off the fast masters' shared return path.

What-if (`fabric soc perf soc64 --sweep masters.dma.ot_depth=1,2,4,8 --sweep clocks.core.freq=1000MHz --json`):

| Sweep | Result |
|---|---|
| dma OT 1 | dma throughput −181.7 Mops (OT-bound) |
| dma OT 2 | −63.4 Mops |
| dma OT 8 | +62,197 um²: FC402, because sum OT 19 doubles the order and queue FIFOs to 32 |
| core 1 GHz | 130 fewer link slices, −14,895 um², boot +0.38 us, about +3.1 ns mean latency per master |

## 4. Additional outputs and CLI

- **OUT-3:** `sw/<chip>_<master>_regs.py` for each master view. It has address, reset, permission and mask constants, and field LSB/MASK constants.
  - `pack`/`unpack` helpers check field widths.
  - An async `RegisterModel(bus)` is cocotb-compatible: any object with `async read/write`. It does permission checks, field read-modify-write, and keeps an expected-value mirror.
- **OUT-5:** `docs/<chip>_<master>.md` for each master view: address map with permissions, register and field tables (with the RDL source), clock and power-domain summary, the performance report, and the tuning (explain) table.
- **Also emitted:** `perf.json` and `explain.json`.
- **CLI:** `--json` works on validate, compile, query, perf, diff, explain, rdl-import, schema and variants, at top level and under `soc`. Every command is covered by a parametrised test.
  - `--dry-run` on compile reports new/changed/unchanged with sha256 per file and writes nothing.
  - `query --what blocks|masters|registers|reach|paths|bottleneck|addr`. For example, `--what addr --master mcu --addr 0x10001008` returns uart.CTRL, RW.
  - `fabric diff` auto-detects SoC IRs.
- **Fix:** the response-path master index width was `$clog2(N+1)`, which is too wide when N is a power of two (Verilator WIDTHTRUNC on 4 masters). It is now `$clog2(N)`; soc4 (N=3) is unaffected.

## 5. Sub-minute full-chip benchmark (spike/bench_phase3.py, spike/results_phase3_bench.json)

**soc64:** 64 tiles plus 3 peripherals (67 blocks), 4 masters, 3 clock groups, 2 switchable power domains, 401 registers from SystemRDL, and link pipelining.

- **Pipeline timed end to end:** RDL import, validate, sizing (with an auto-OT second pass), perf model, explain, RTL, SVA, SDC, C headers, Python/cocotb models, Markdown, IR, manifest, write, then Verilator `-Wall` lint.
- **Wall-clock over 5 runs: 2.036, 2.031, 2.104, 2.061, 2.197 s** (max 2.20 s against the 60 s budget).
  - Generation is about 0.145 s. Verilator lint is about 1.89 s.
- **Output:** 20 files, 1.98 MB, 3,597-line fabric RTL, lint 0 warnings.
- **Determinism:** the manifest sha256 is identical across all 5 runs (`a0319f7a…`), and the output trees are byte-identical.

## Known gaps and pushback (for Phase 4)

1. **The flat SoC core can't reach 2 GHz at 64 targets** (model FC403 on resp_mux, decode and arbiter). The Phase 1 grouped hierarchy has to come into the SoC RTL, and then go through OpenROAD (no OpenROAD runs were done for soc64 in this phase).
2. **Per-block request/response FIFOs are sized to the global order depth** (16 entries × 104 bits × 67 blocks). That is most of the 95k um², and it is why dma OT 8 blows the budget. Per-target depth should be sized from that target's own need. This is the biggest area win available.
3. **In-order return causes measurable HOL** (up to 11 ns p99 on fast paths in soc64). Consider per-master or per-target reordering as an option.
4. **Loaded perf numbers** (queueing, p99, HOL) are analytic and not yet checked against simulation. Only unloaded latency is (exact for synchronous paths, within 1 cycle through CDC).
5. **RDL hardware-side ports and field side effects** (hw=w, rclr, woclr, swmod) are not generated yet.
