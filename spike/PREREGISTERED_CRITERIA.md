# Preregistered criteria for the strengthened Phase 0 spike

STATUS: PROPOSAL awaiting final acceptance. This is NOT the design doc's official stop rule.
The doc's rule is "if regenerate-and-close isn't clearly faster than hand edits, stop".
This file turns "clearly faster" into numbers. It is committed before any run of the
strengthened experiment, and is not edited after results are seen. Any later change goes
in a separate, dated "amendments" section with the reason.

Written 2026-12-10 ~23:20 CST on branch spike/phase0-strengthen (from spike/phase0 at c8668df).

## 1. What is frozen

- The compiler package fabric_compiler/ (delay model, sizing, calibration procedure, perf model,
  emitters) is frozen at commit c8668df (tree hash of fabric_compiler/ files: 4dcdc31d3471f834).
  DEFAULT_CAL, the level formulas and calibrate() are not changed for this experiment.
- If a bug is found in frozen code, it is reported separately. The numbers produced with the
  frozen code stay the primary result.
- Allowed changes: spike tooling outside fabric_compiler/ (device and floorplan support in
  spike/pnr.py, a result cache, experiment scripts) and the new example files.

## 2. Examples

- A = examples/acc16 (16 tiles, ECP5-25F). The model was tuned on it, so A is reported but NOT decisive.
- B = examples/acc64h (held-out, written for this experiment, never used for tuning): 64 tiles in
  8 clusters of 8, a 10-register tile block in a 4 KiB window, plus DMA and management blocks, on the
  largest ECP5 part nextpnr supports (LFE5U-85F, CABGA381). Implementation floorplan: each cluster's
  bridge and leaves are constrained to its own region spread around the die (2 rows x 4 columns),
  so the demux-to-cluster distance is real. The floorplan is an implementation constraint only; the
  frozen model has no distance term and does not see it.
- B is decisive.

## 3. Flows (same as spike v1)

- Regen: set constraints.freq.core to the target, compile with the frozen model and the calibration
  accumulated so far in this seed's sequence (starting from DEFAULT_CAL at the first target),
  implement. On a miss, fold the result into the calibration and regenerate, up to 4 attempts.
  If the compiler reports FC201 (infeasible), stop that target with no implementation run.
- Hand (baseline): an automated proxy for a careful engineer. Start each target from the last
  configuration the hand flow had. Implement; if timing fails, read the critical path, add the register
  stage that splits it, applied to every structurally identical group at once; re-implement. Stop when
  closed, when the critical path has no stage left to add, or after 6 runs. Human thinking and editing
  time count as zero (this favours the hand flow).
- Both flows start from the no-cuts configuration at the first target and use the same placer seed
  for every run in that seed's sequence.

## 4. Seeds and targets

- Primary analysis: placer seeds 1-5 on both examples. Supplementary (if time allows, reported but
  not part of the verdict): seeds 6-10.
- A targets: 80, 100, 105, 110, 120 MHz (same as v1).
- B targets, fixed by rule before any B result: characterise B with the no-cuts configuration at a
  nominal 50 MHz target on seeds 1-5; f0 = median fmax. Targets = round(f0 x [0.85, 1.00, 1.10, 1.20, 1.35]).
  A smoke test (one run, to confirm the device and floorplan script work) is allowed and does not
  change anything here.

## 5. Metrics

- Implementation time of a flow for one seed = sum over the implementation runs it needed of
  (synthesis + place-and-route) seconds. Runs are cached by (RTL hash, target, seed); a cached run
  counts its originally measured time. Compile time of the regen flow is added.
- A run that exceeds 30 minutes is stopped, counted as a timing failure costing 1,800 s.
- Targets closed per seed; implementation runs per seed; first-attempt closures; refusals.

## 6. Pass criteria (each evaluated per example on seeds 1-5)

- C1 Speed: median over seeds of (hand implementation time / regen implementation time) >= 2.0.
- C2 Consistency: regen implementation time < hand implementation time in at least 4 of 5 seeds.
- C3 No quality loss: summed over seeds, regen closes at least as many targets as hand, and in no seed
  does regen close 2 or more fewer targets than hand.
- C4 First-try accuracy: of the (seed, target) pairs regen closes, at least 70% close on the first attempt.
- C5 No false refusals: (seed, target) pairs where regen refused (FC201) but hand closed are at most
  10% of all pairs.

Verdict, decided on B only:
- PASS: C1-C5 all hold on B.
- FAIL: C1 or C2 fails on B.
- AMBIGUOUS: otherwise.

## 7. Hierarchy-change leg (reported separately, not part of the timing verdict)

For each of 4 changes per example (re-cluster, fewer tiles, more tiles, move one block), count spec
lines changed vs the hand edit to the RTL:
- raw: changed functional RTL lines (comments and blanks excluded) between the two generated designs,
  an upper bound for this code style;
- minimal: distinct changed lines after replacing every digit run with one placeholder, a lower-bound
  proxy for a hand design that uses generate loops and parameters.
"Clear win" if minimal hand edit >= 10x spec lines for every change. This is still a line count, not
a timed human edit.

## Amendments (dated; criteria and targets rule unchanged)

- 2026-12-10 ~23:45 CST, amendment 1, after the B smoke test and before any B characterisation run:
  B implementation uses nextpnr's router2. With the default router the smoke run had not finished
  routing after 20 minutes, which would have hit the 30-minute cap on every run.
- 2026-12-10 ~23:57 CST, amendment 2, same stage: B synthesis uses synth_ecp5 -noflatten. With
  flattening, cells of 3 of the 8 clusters lost their hierarchical names, so the floorplan constrained
  only about 120 cells in those clusters. With -noflatten every cluster gets about 8,000 constrained cells.
  The smoke run then finished in 5 minutes at 46.6 MHz (critical path: demux ready loop, 83% routing).
- Both are implementation-tool settings for B only. The frozen compiler, the criteria, the seeds and the
  B targets rule are unchanged. Example A results (seeds 1-5) were already produced and evaluated when
  these amendments were made; A is not decisive.
