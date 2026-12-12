# Phase 8 results: explicit hierarchy and standalone per-partition splitters

The input spec now declares the physical hierarchy (`partitions:`, any depth). Each hierarchy level decodes only its own children.

Each splitter is emitted as its own module, `rtl/<chip>_split_<name>.sv`, so it can be placed inside a different physical block. `rtl/<chip>_fabric.sv` stitches together the master front-ends, the arbiter, all the splitters and the leaves for full-chip simulation.

## Example: examples/soc8

Six leaf blocks sit behind 3 hierarchies:

- `top_split` -> `hier_a` {ctrl_a, dma_a}
- `top_split` -> `hier_b` {ctrl_b, dma_b}
- `top_split` -> `hier_c` -> `hier_c_sub` {ctrl_c, dma_c}

`soc8.fab.yaml` uses `fc` boundaries throughout. `soc8_bus.fab.yaml` has the same map, with an APB4 boundary on `hier_b` and an AXI4-Lite boundary plus `relative_addr` on `hier_c`.

Both specs emit the same 5 splitters: `rtl/soc8_split_top_split.sv`, `rtl/soc8_split_hier_a.sv`, `rtl/soc8_split_hier_b.sv`, `rtl/soc8_split_hier_c.sv` and `rtl/soc8_split_hier_c_sub.sv`.

## Verification

| Check | Result |
|---|---|
| tb_soc8.sv on soc8_fabric (fc) | **41/41**. Covers: write and read-back of 2 registers in all 6 blocks; DECERR holes at the top level (0x150000, 0x400000), inside hier_b (0x200800) and inside hier_c (0x305000, read and write); leaf SLVERR; master-edge RO -> SLVERR and out-of-view -> DECERR (APB debug master); 4 pipelined reads across hierarchies (3-level target first) returned in order with exact data |
| tb_soc8.sv on soc8_bus | **40/40**. The hier_b hole returns SLVERR through the APB4 pslverr boundary |
| tb_split_standalone.sv (no soc8_fabric.sv) | **9/9**. Covers: soc8_split_hier_a (fc) routing with the full address; holes (including addresses outside its aperture) answered DECERR without touching a child; in-order return with the slow child first; the APB4-upstream soc8_split_hier_b handling a read, a write and a hole (pslverr) |
| Verilator -Wall (project standard: -Wno-DECLFILENAME/UNUSEDSIGNAL/UNUSEDPARAM) | 0 warnings on soc8_fabric + SVA for both specs. 0 warnings on each of the 10 splitter files when linted **alone** with fc_soc_lib.sv + fc_p8_lib.sv. With plain -Wall, the only messages for a splitter are DECLFILENAME on the two library files |
| Backward compatibility | SHA-256 of every generated file is identical for soc4, soc4_rdl, soc5, soc6, soc16g, soc64, soc7a, soc7b and soc7c (tests/golden_pre_phase8.json, captured on main before any Phase 8 change) |

## Hop latency (AR handshake -> R valid, 1 GHz fabric)

| Path | fc | soc8_bus |
|---|---|---|
| ctrl_a (2-level) | 10 cycles | 10 cycles |
| ctrl_b (2-level) | 10 cycles | 13 cycles (the APB4 boundary adds 3) |
| ctrl_c (3-level) | **12 cycles** (+2: 1 request + 1 response slice) | 13 cycles (the AXI4-Lite boundary adds 1) |

The perf model adds `split_req.<node>` and `split_resp.<node>`, each `pipe_stages` cycles. It also adds boundary-adapter cycles: APB4 is 2 request + 1 response, and AXI4-Lite is 1 request. In both variants the model's 3-level vs 2-level difference matches the measured difference exactly, and a test checks this.

## Design choices and caveats

- **Permissions at the master edge, routing in the splitters.** Splitters only route by address and answer DECERR locally, so they stay small and portable. An address that hits no block is forwarded, so the level that owns the hole decodes it.
- **Address forwarding.** The full address is forwarded by default. `relative_addr` can be set per node. Leaves always get a block-relative offset, computed in the wrapper.
- **Default `ot` is the sum of master OT depths, not the max.** The root sees every master's traffic merged, so the max would throttle it. `ot` can be set per node.
- **APB4 boundaries.** They lose the DECERR/SLVERR distinction (pslverr is 1 bit) and carry one transaction at a time. AXI4-Lite boundaries keep the response codes.
- **Leaves and clocking.** Leaf children use the internal fc bundle; the leaf APB, CDC, isolation and timeouts stay in the wrapper. All splitters run on the fabric clock, so partition boundaries are not clock-domain crossings.
- **FC916: unsupported combinations.** `partitions:` is rejected together with the Phase 7A master edge (64-bit bundle, security stage, broadcast, fault capture, firewall), ordering: strict, soft_reset, Q-channel or hierarchy: grouped.
- **Timing not yet covered.** Pre-RTL timing (sizing/FC403) still models the flat core, with no per-splitter segments. OpenROAD has not been run on the splitters.
- **Expected FC915 warning on soc8.** hier_c has a single child (hier_c_sub), which is the requested 3-level scenario.
