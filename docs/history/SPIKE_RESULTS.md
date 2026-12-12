# Phase 0 spike results

Date: 2026-12-10 (runs 22:38-23:14 CST). Branch: spike/phase0. Spec: design doc draft 3, "Phase 0: Spike".

## Verdict: AMBIGUOUS, so the stop rule is NOT cleared. Stop after the spike.

The doc's kill criterion is "if regenerate-and-close isn't clearly faster than hand edits, stop".
In this run, regeneration was faster than the hand-edit baseline (4 vs 7 implementation runs,
589 s vs 1,267 s, same targets closed, unreachable targets refused in 0.3 s instead of wasted runs).
But it is not clearly faster:

1. Placement noise is as large as the knob's whole effect. Same RTL, five placer seeds:
   fmax spread is 91.5-110.5 MHz for one configuration. Pipeline cuts move the median by about 10%.
   One different seed would have made both flows miss 100 MHz.
2. The advantage comes from avoiding one or two slow failing runs, from a single seed per point.
3. The hand-edit baseline is an automated proxy (implement, read the critical path, add the stage,
   applied to every identical cluster at once). It counts no human thinking or editing time. A real
   engineer could be slower or faster.
4. The doc asks for Vivado. Vivado is not installed here, so the spike used Yosys + nextpnr-ecp5 on a
   Lattice ECP5-25F. Results may not transfer to the FPGA the prototype uses.
5. I changed one formula in the delay model (mux levels) after seeing the first place-and-route
   results on this same example. That is calibration on the test data, so the model's first-try
   accuracy is somewhat flattered.

Under the instruction "if it fails or is ambiguous, stop after the spike", I did not start the full build.

## What was built (all local, branch spike/phase0)

- fabric_compiler/: JSON Schema (spike subset), YAML loader with --set overrides, elaboration and
  static checks, pipeline sizing with explain records, analytical perf model with budgets and
  bottleneck naming, SystemVerilog + testbench + C header + JSON IR + report emitters, semantic diff, CLI
  (validate, compile, explain, perf, diff, schema; --json on all).
- rtl_lib/fc_lib.sv: pipe register, AXI4-Lite slice, AXI4-Lite to APB4 bridge (written from scratch).
- examples/acc16: generic 16-tile accelerator (4 clusters x 4 tiles + DMA + mgmt), written from scratch.
- spike/pnr.py (outer loop: synth + place-and-route + critical-path classification),
  spike/run_spike.py (whole experiment), spike/seed_sweep.py (noise study), spike/results/*.json.
- tests/: 33 pytest tests, including RTL simulation of 7 configurations. All pass.

Reproduce: see README.md. "spike/run_spike.py --quick" needs no place-and-route (about 10 s).

## Measured numbers

### Iteration speed (doc budgets: 60 s full, 5 s incremental, 5 s what-if)

| Operation | Measured | Budget |
|---|---|---|
| Full regeneration + Verilator lint + perf model (fresh CLI process, 5 runs) | median 0.26 s, max 0.28 s | 60 s |
| Single-constraint change (frequency) | 0.22 s; 4 of 17 files rewritten | 5 s |
| What-if perf point, no RTL | median 0.11 s | 5 s |
| Determinism: two compiles, compared by SHA-256 manifest | byte-identical (17 files) | |

Caveat: this is the spike subset (one master, no CDC, power, IRQ, firewall). The full feature set
will be slower, but there is a lot of room.

### Functional correctness and model correlation (RTL simulation, Icarus Verilog)

7 configurations (no cuts, all cuts, leaf read registers only, a mixed set, 4-tile variant, 2x8
re-cluster, default). Every one: every register of all 18 leaves read and written, read-only writes
ignored, SLVERR for unmapped offsets, DECERR for holes, 0 check failures. Predicted read latency
matched simulation exactly for every leaf (6 cycles with no cuts, 9 with decode register + port slice).
Predicted boot-configuration sequence matched exactly (192 cycles / 1.92 us at 100 MHz with no cuts;
288 cycles with all cuts).

### Frequency retune: regenerate vs hand edit (place-and-route, seed 1)

Both flows start from the same RTL and step through the same targets.

| Target | Regen: result | Regen impl runs / wall | Hand proxy: result | Hand impl runs / wall |
|---|---|---|---|---|
| 80 MHz | closed (94.7 MHz) | 1 / 409 s | closed (94.7 MHz) | 1 / 415 s |
| 100 MHz | closed first try (105.3 MHz), leaf read registers on 4 clusters | 1 / 57 s | closed on 2nd try, same RTL | 2 / 507 s |
| 105 MHz | closed (105.3 MHz), no RTL change | 1 / 59 s | closed, no RTL change | 1 / 54 s |
| 110 MHz | 1 failed run (99.1 MHz), then refused (FC201) | 1 / 64 s | 2 failed runs, then stuck (no stage left) | 2 / 175 s |
| 120 MHz | refused before implementation (FC201) | 0 / 0.3 s | 1 failed run, then stuck | 1 / 116 s |
| Total | 3 targets closed | 4 runs / 589 s | 3 targets closed | 7 runs / 1,267 s |

RTL hand-edit size for the frequency knob is small either way: 4 functional lines in 1 file
(100 MHz step). Spec change for regeneration: 1 line.

### Placement noise (target 100 MHz, placer seeds 1-5)

| Configuration | fmax min / median / max (MHz) | Std dev | Pass at 100 MHz | LUTs / FFs |
|---|---|---|---|---|
| No cuts | 90.9 / 94.3 / 99.0 | 2.7 | 0 of 5 | 8,400 / 3,956 |
| Leaf read registers only (compiler's choice at 100 MHz) | 92.2 / 103.5 / 105.3 | 4.7 | 4 of 5 | 4,505 / 4,550 |
| All cuts (adds decode register + port slices) | 91.5 / 100.7 / 110.5 | 7.0 | 3 of 5 | 8,458 / 5,357 |

Readings:
- The leaf read register is a real lever: +9 MHz median and 0 to 4 of 5 passes. The compiler picked
  exactly that, first try, at 100 MHz.
- Port slices and the decode register do not help at this scale; they cost latency (up to +3 cycles)
  and flops for nothing. At 110 MHz the compiler added the decode register, which did not help.
- The critical paths are 65-80% routing delay. On a small FPGA with 16 tiles, "distance" barely
  exists, so the frequency knob has little room to work.
- The LUT count halving with leaf read registers (8,400 to 4,505) is unexplained. I have not
  investigated it; it may be a synthesis mapping effect.

### Topology retunes (beyond the spike's knob; no place-and-route)

| Change | Spec lines | Regen time | RTL a hand edit would touch | C header changed | ABI breaking (diff) |
|---|---|---|---|---|---|
| Re-cluster 4x4 to 2x8 | 1 | 0.23 s | 6 files, +70 / -182 lines | no | no |
| 16 to 4 tiles (lite variant) | 1 | 0.22 s | 5 files, +28 / -232 lines | yes | yes |
| 16 to 32 tiles (DMA moved up) | 2 | 0.34 s | 7 files, +302 / -30 lines | yes | yes |
| Move DMA window | 1 | 0.27 s | 2 files, 2 lines (decode constants) | yes | yes |

Each regenerated variant passed lint and the full simulation. This is where regeneration clearly beats
hand edits, but it is not the spike's stated knob.

### Mistakes caught before RTL (10 of 10, each with code, JSON-pointer path and suggested fix)

Overlapping windows (FC130), misaligned base (FC124), stride smaller than block (FC123), non-power-of-2
block (FC110), unknown key (FC001), bad frequency string (FC001), traffic naming a missing register
(FC150), unknown pinned cut point (FC141), unreachable frequency (FC201), budget too tight (FC301,
names the bottleneck: APB bridge access).

## Assumptions (spike only)

- AXI4-Lite master with APB4 leaves, taken from the doc's Phase 0 text. This is a placeholder;
  the first-bus decision is still open.
- One master, one clock domain, inline register lists standing in for RDL import.
- Yosys + nextpnr-ecp5 (ECP5-25F) instead of Vivado.
- Hand-edit baseline is an automated proxy, described above.
- Working name fabric-compiler; no license file.

## Problems with the spec, and pushback

1. The Phase 0 kill criterion is not measurable as written. "Clearly faster than hand edits" needs a
   defined baseline (who edits, how much time is counted), a number of placer seeds, and a margin
   (for example "median wall time to closure at least 2x lower over N seeds and K targets").
2. The frequency knob is the wrong test of the tool's value on a small FPGA. Hand edits for it are
   tiny (4 lines), and noise swamps the effect. Hierarchy and variant changes (FAB-2's own rationale)
   are where hand edits hurt, and there the tool wins by 1 line versus 30 to 330 lines.
3. The doc's "pipeline depth from a wire-delay model" needs a floorplan or distance input to matter.
   Without it, cuts are mostly useless on an FPGA this size. FAB-10 (floorplan hints) is P1 but
   probably needs to come earlier for the timing value to show.
4. Calibration across runs is noisy. One path class measured 10.09 ns in one run but was bounded by
   9.49 ns in another. A single-seed outer loop cannot calibrate below about 7%. The design needs
   multi-seed or statistical calibration.
5. The doc lists clocks twice (clocks: and constraints.freq) without saying which one wins.
   The spike uses constraints.freq as the one knob.
6. A 15-19 week single-engineer MVP with every P0 is still the biggest risk.

## Suggested way to resolve the ambiguity (about 3-5 days)

- Run the same experiment on Vivado on the prototype's FPGA family, with 5+ seeds per point.
- Add a larger or floorplan-spread case (32-64 tiles across the die) where distance matters.
- Make the stop rule's second leg the topology retune (re-cluster, variant), measured against a
  timed human edit of the same RTL.
- Fix the pass criterion in numbers before running.

## Open decisions (not decided here)

Name, license (doc recommends Apache-2.0), standalone vs inside ZenChip (doc recommends standalone),
first bus (spike used AXI4-Lite + APB4 as a placeholder), data-plane scope. New: whether the
spike criterion above is acceptable, and whether Vivado runs are available.
