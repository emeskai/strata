# Strengthened Phase 0 spike: results v2 (final for seeds 1-5)

Criteria: spike/PREREGISTERED_CRITERIA.md. This is a PROPOSAL awaiting final acceptance, not the design doc's official stop rule.
Frozen compiler: fabric_compiler/ at c8668df. It was not changed.
Written 2026-12-11 ~02:00 CST on branch spike/phase0-strengthen.

## Verdict on the decisive held-out example B (acc64h, 85F, floorplan), seeds 1-5: **FAIL**

C1 fails on B (median time ratio 1.42 < 2.0). Under the preregistered rule, failing C1 or C2 on B means FAIL.
C3 also fails.

| criterion | need | B value | result |
|---|---|---|---|
| C1 speed | median hand/regen time >= 2.0 | 1.421 (per seed 1.086, 1.421, 0.390, 1.458, 1.575) | FAIL |
| C2 consistency | regen faster in >= 4/5 seeds | 4/5 | pass |
| C3 no quality loss | regen closes >= hand, no seed deficit >= 2 | regen 17 vs hand 20; worst seed deficit 2 | FAIL |
| C4 first try | >= 70% | 16/17 = 94% | pass |
| C5 false refusals | <= 10% | 2/25 = 8% | pass |

B targets: 40, 47, 51, 56, 63 MHz (from f0 = 46.63 MHz, the median no-cuts fmax on seeds 1-5).

| seed | regen time s / runs / closed | hand time s / runs / closed | hand/regen |
|---|---|---|---|
| 1 | 1706 / 4 / 40-56 | 1852 / 6 / 40-56 | 1.09 |
| 2 | 1519 / 4 / 40-56 | 2159 / 6 / 40-56 | 1.42 |
| 3 | 5304 / 7 / 40-51 (56: 4 attempts, placement failed each time) | 2069 / 6 / 40-56 | 0.39 |
| 4 | 1691 / 4 / 40-56 | 2466 / 7 / 40-56 | 1.46 |
| 5 | 1265 / 3 / 40, 47 (refused 51, 56, 63) | 1992 / 6 / 40-56 | 1.58 |
| total | 11485 / 22 | 10538 / 31 | 0.92 |

- 63 MHz: neither flow closed it on any seed. Regen refused it on all 5 seeds; hand got stuck.
- Implementation runs: regen 22, hand 31. Per run, regen's implementations were slower (median about 450 s vs about 340 s).
  Without the 4 failed placements (about 4,165 s) regen would total about 7,320 s, a ratio of about 1.44. That still fails C1.
  Even on seeds 1, 2 and 4, where regen closed the same targets as hand, the ratio was only 1.1-1.5.
- Final fmax: hand's closed designs at 47-56 MHz had median 60.7 MHz. Regen at 56 MHz had median 61.0 MHz on the 3 seeds that placed.
- Data: spike/results/v2_B_retune.json, spike/results/v2_B_summary_s1-5.json

## Example A (acc16; the model was tuned on it, so A is not decisive), seeds 1-5: PASS on C1-C5
- C1: median ratio 4.47 (per seed 2.06, 1.11, 4.85, 4.69, 4.47)
- C2: 5/5. C3: regen 7 vs hand 7. C4: 7/7 = 100%. C5: 0/25
- Caveat: most of A's speedup comes from regen refusing 100-120 MHz without running implementation, where hand burns runs and gets stuck.
  Neither flow closes above about 105 MHz.
- Data: spike/results/v2_A_summary_s1-5.json

## Bugs and findings (reported separately; the frozen compiler and the original numbers are unchanged)
1. Driver bug (spike/run_strengthen.py): when implementation errors, there is no fmax, so calibration doesn't change and regen retries
   byte-identical RTL up to 4 times. Errored runs are also not cached. On B seed 3 at 56 MHz this wasted about 3 x 1,030 s.
   Without the retries, seed 3 regen would be about 3,220 s (ratio about 0.64), which still fails.
2. Tool gap: on B seed 3 at 56 MHz the model added port_slice.sys and leaf_rdreg.sys. nextpnr then failed every attempt with
   "Unable to find legal placement ... utilisation limit" under the fixed floorplan regions. The compiler has no area or
   floorplan awareness.
3. Seed 5: one miss at 47 MHz (43.81 MHz) made the calibration too pessimistic, so regen refused 51 and 56 MHz, which hand closed.
4. Reporting bug, fixed after the runs: `evaluate` crashed when a run had no fmax. The fix only skips those runs in the
   final-fmax summary table; the criteria logic is unchanged.

## Hierarchy-change leg (spike/results/v2_hier.json); preregistered "clear win" = FALSE
Spec lines vs minimal hand RTL edit lines (raw lines in parentheses). Generation takes 0.2-0.5 s, and all simulations pass.
- A re-cluster 4x4->2x8: 1 vs 136 (252), 6 files. A 16->4 tiles: 1 vs 122 (260). A 16->32 tiles: 2 vs 126 (332). A move DMA window: 1 vs 4 (4).
- B re-cluster 8x8->16x4: 1 vs 136 (888), 18 files. B 64->16: 1 vs 121 (536). B move mgmt window: 1 vs 4 (5).
- B 64->96 tiles: rejected by the compiler with FC301 (boot budget 23.04 us > 20 us, bottleneck apb_bridge), caught before RTL.
- The leg misses the bar only because moving an address window is a 4-line hand edit. Structural changes are 60-136x.

## Not run
- Supplementary seeds 6-10 on both examples.

## Recommendation
On the held-out, floorplanned example, regeneration does not clearly beat the scripted hand baseline: it is only about 1.4x faster
and closes fewer targets. Do not start the full build on this evidence. The model needs distance/area/floorplan awareness and
more robust calibration, and the experiment should be rerun with the accepted criteria.
