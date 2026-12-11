# Phase 5B results: closing the missing P0s

Branch `feat/phase5b-close-all-p0` (off `main` @ `1c6c9c0`), merged into local `main`. Nothing pushed. Working name `fabric-compiler`, no license file.

## Summary

| Item | Status | What exists now |
|---|---|---|
| IRQ-1 status/enable/mask/test regs | **done** | `fc_irq_agg`: RAW, STATUS (W1C), ENABLE, SET (software set / test), PENDING, GROUP, OUT, INFO |
| IRQ-2 level vs edge | **done** | per-source `type: level|edge`, `polarity: high|low`, 2-flop sync, edge capture into sticky STATUS |
| IRQ-3 aggregation tree from topology | **partial** | registered group rollups (`irq_group`) from spec-declared `group:`; **not** derived automatically from the tile→cluster→top hierarchy |
| IRQ-4 per-master routing | **done** | each source lists its output lines (e.g. `irq_cpu`, `irq_mcu`); per-line route masks in RTL, C, Python, docs |
| PMU-1 event select + counter arrays | **partial** | one `kind: pmu` block: N counters (1..8) × EVSEL over up to 64 events; built-in `fabric.<master>.req|stall|resp` events wired internally, others become input pins. **Not** auto-replicated per block instance |
| PMU-2 64-bit atomic counters | **done** | read CNT_LO snapshots CNT_HI; freeze/clear; overflow W1C + `pmu_ovf_irq` |
| PWR-5 Q-channel | **done** | `fc_qchannel` per `qchannel: true` switchable domain: denies while requests are in flight / waiting / device qactive, accepts once drained, holds (not errors) new requests while stopped and raises qactive, resumes on qreqn rise. Works alongside `fc_iso` |
| PWR-6 wake-latency check | **done** | `wake_latency_ns` (domain) vs `max_wake_latency_ns` (master) → error **FC620**; in `explain` (`wake.<master>.<domain>`), IR, C (`*_WAKE_NS`), docs |
| PERF-9 RTL perf monitors | **partial** | `kind: perfmon` (`perf_monitors:`): per-master TXN, STALL cycles, PEAK_OT, MAX_LAT, free-running CYCLES, clear. **Not yet:** latency histograms, monitors at leaves |
| ITER-5 incremental builds | **partial** | dependency graph (tool+libs → everything; block slice+RDL → its CSR module; master view+reached blocks → its header/Python; whole model → fabric/IR/docs/viewer), `.fc_build_cache.json`, `incremental: {rebuilt, cached}` in `--json`. **Not** parallel |
| REG-4 enums | **done** (was partial) | Markdown "Enumerated fields" section + viewer bitfield tooltips / description column |

### P0 scorecard (94 items)

| | Phase 5A | Phase 5B |
|---|---:|---:|
| done | 59 | **66** |
| partial | 25 | **28** |
| missing | 10 | **0** |

Missing is 0, but not everything is done: IRQ-3, PMU-1, PERF-9 and ITER-5 moved to partial (see the table above).

## Not done in this phase (open)

1. **Grouped 2 GHz hierarchy and two-level composite-array decode were not ported into the SoC core.** `soc64` still raises **FC403** on 6 segments at 2 GHz (decode.cpu ~535 ps, decode.debug ~535 ps, decode.dma ~500 ps, decode.mcu ~500 ps, arbiter (4, 68) ~465 ps, resp_mux 68 ~605 ps vs 425 ps usable). This is the biggest remaining RTL gap.
2. **The coalescer does not close 2 GHz yet** (see the OpenROAD section). Removing the divider fixed the non-power-of-2 case but did not close it.
3. P-channel (P1), IRQ priority encoding (priority is kept in the IR only), PMU per-instance replication, perf histograms, parallel regeneration.

## Per-block queue sizing (soc64)

Each block's request/response queue now has depth `block_ot` (per block, or a top-level default), defaulting to `min(4, global order depth)`. Before, every queue had the global order depth (16 on soc64). The issue-order FIFO still uses the global depth.

| soc64 (64 tiles, 4 masters) | per-block queue depth | estimated area (model) |
|---|---:|---:|
| before (= `--set block_ot=16`) | 16 | 95,482 µm² |
| after (default) | 4 | **49,392 µm² (−48%)** |

These areas come from the flop-count area model, not from layout. FC403 is unchanged (see above).

## Divider-free `fc_mem_coalesce`

`addr / STRIDE` and `addr % STRIDE` are replaced by a multiply by the reciprocal (Granlund-Montgomery, `MAG = ceil(2^S/K)`, `S = NX + ceil(log2 K)`, with `STRIDE = 8K`). The result is exact for every in-range address, entries stay 64-bit aligned, and a power-of-2 K reduces to a shift. It was checked exhaustively for widths {33, 64, 72, 100, 128, 192, 200, 520} × entries {1, 3, 16, 100}, and the existing coalescer sims still pass.

**OpenROAD ASAP7 check** (`spike/p5b_or_check.py`, post-global-route, typical corner, 500 ps, util 0.5; `spike/results/p5b_or_check.json`):

| config | divider (5A) WNS | divider-free WNS | synth area (div → no-div) |
|---|---:|---:|---:|
| 100-bit, 16 entries, stride 16 (pow2) | −166.9 ps | −169.7 ps | 263.4 → 267.7 µm² |
| 192-bit, 16 entries, stride 24 (non-pow2) | −1344.4 ps | **−414.1 ps** | 482.0 → 470.6 µm² |

The non-power-of-2 case is 3.2× better, but **neither config closes 2 GHz**. For power-of-2 strides the divider was already a shift, so the remaining ~170 ps is in the merge and read-cache datapath. That needs a register cut (next step).

## Verification

- **Full suite: 213 tests pass** (165 existing + 48 new in `tests/test_phase5b.py`).
- `tests/sim/tb_p5b_units.sv` (Icarus): **49/49 checks**. IRQ edge latch + W1C, level pass-through, active-low level and edge, mask/enable, software set, output/group rollup. PMU event select, freeze, clear, atomic 64-bit read across a carry, overflow + IRQ hook. Perf monitor TXN, stall cycles, peak OT, max latency, clear. Q-channel deny-while-busy, deny-while-qactive, accept-when-drained, hold + qactive while stopped, exit to RUN.
- `tests/sim/tb_soc6.sv` (Icarus, the generated `soc6` fabric through AXI4-Lite masters): **40/40 checks**. IRQ through the fabric, including a SLVERR on a write from the RO master view. PMU counting fabric events (3 mcu requests, 3 host requests). Perf monitor counts. Q-channel holding a read while stopped and completing it with correct data on wake, denying while a read is in flight, and denying while the device is qactive.
- Verilator `-Wall`: 0 warnings on all four new modules, the coalescer at strides 16 and 24, and the full `soc6` fabric.
- ITER-5 unit test: changing `uart.rdl` rebuilds the fabric, IR and the host header. The mcu header and Python (mcu cannot see uart) and the libraries stay cached with their **mtimes preserved**. The incremental output is byte-identical to a fresh build. CLI `--json`: on a second compile everything is cached and `written == []`.
- Viewer: headless-Chrome self-test passes on soc6 (`pass:56`) and soc5. No external references.

## New spec keys

`interrupts: {block, outputs, sources: [{name, type, polarity, group, priority, outputs}]}`, `pmu: {block, counters, events}`, `perf_monitors: true | {block}`, block `kind: irq | pmu | perfmon`, `block_ot` (top-level or per block), `power_domains.<pd>.qchannel`, `power_domains.<pd>.wake_latency_ns`, `masters[].max_wake_latency_ns`. New findings: FC610–FC617 and FC620. The example is `examples/soc6`.
