# Phase 6 results: memory read/write conflict resolution, HW port, grouped 2 GHz SoC core

Branch `feat/phase6-2ghz-soc-and-mem-rw` (off `main` @ `4291666`), merged into local `main`. Nothing pushed. Working name `fabric-compiler`, no license file.

Scope: memory read/write conflict resolution, plus HW/SW memory collisions, priority, and backpressure on either interface. The subsequent constraint audit and Phase 7 packages are **not** part of Phase 6.

## Summary

| Item | Status |
|---|---|
| `fc_mem_coalesce` SW read/write conflict resolution (RAW flush, WAR / read-cache write-update, single-port SRAM) | done, simulated |
| `rw_policy` (`write_first` \| `read_first`) for same-cycle AW+W vs AR at the AXI4-Lite front-end, loser gets the next slot | done, simulated |
| HW port on memories (`hw_port`), `hw_sw_priority: hw_priority \| sw_priority \| round_robin`, backpressure on both request and both response interfaces | done, simulated |
| 2 GHz pipelining of `fc_mem_coalesce` | **improved, not closed**: best final WNS −30.64 ps (SW-only, 100-bit); HW-port configs −92.9 / −112.0 ps |
| Grouped 2 GHz SoC core + two-level composite-array decode (`fabric_compiler/hier.py`, `fc_p6_lib.sv`) | **ported; model clears FC403, OpenROAD does not close 2 GHz**: soc16g grouped 1041.0 MHz all-paths (1370.2 MHz reg-to-reg) |

## 1. Memory read/write conflict resolution

`fc_mem_coalesce` (`fabric_compiler/rtl_lib/fc_p5_lib.sv`) is now pipelined:
`in skid -> A (reciprocal-multiply entry/sub-word index) -> B (lane decode) -> EX`, where EX is split into
**D** (decide, narrow state only) and **X** (apply, wide datapath driven from flopped action bits `xa_*`).
The SRAM port (`mem_wr_en`, `mem_rd_en`, addr, wdata, wmask) is registered, and the read return is registered.

- **Single-port SRAM serialization:** EX issues at most one SRAM operation per cycle (flush > fill > commit). The SRAM
  interface changed from `mem_en`/`mem_we` to separate `mem_wr_en`/`mem_rd_en`; the RTL has
  `if (mem_wr_en && mem_rd_en) $error(...)`, and every stress TB counts collisions.
- **Same-cycle read+write:** AW/W and AR only meet at the AXI4-Lite front-end, so the same-cycle policy lives there
  (`rw_policy`, parameter `RWP`). The loser is owed the next slot, so neither direction starves. The coalescer then
  sees one ordered stream and executes it in arrival order.
- **RAW:** a read of the entry that is dirty in the staging buffer (and not in the read cache) flushes the staged bytes
  first, partial words included, then fills. Reads of other entries no longer flush the staging buffer.
- **WAR / stale cache:** a write to the cached entry updates the read cache in place (write-update). Requests behind a
  fill wait, so no write overtakes a read in flight.
- **HW port (`hw_port: true`):** entry-wide HW request/response interface with byte strobes; HW writes are posted.
  EX serves exactly one owner per cycle, so there is still at most one SRAM access per cycle.
  - `hw_sw_priority`: `hw_priority` (default) and `sw_priority` are strict (the other side can starve under continuous
    traffic, by design); `round_robin` alternates.
  - **Backpressure on either interface:** SW `req_ready`/`resp_ready`, HW `hw_req_ready`/`hw_resp_ready`. A side that
    cannot proceed does not block the other.
  - **Coherence:** a HW access to the SW-dirty staged entry flushes SW staging first (HW waits); a HW write to SW's
    cached entry invalidates the cache. One SRAM read outstanding across both sides.
- The commit policies are unchanged (`on_last_word`, `explicit_flush`, `always_rmw`, `write_through`).
- Not covered (Phase 7 list): entry atomicity for partially written SW entries beyond flush-before-HW, starvation
  bounds (`max_stall_cycles`), SRAM `read_latency` > 1.

Spec keys and semantics: [docs/PHASE6_SPEC_KEYS.md](docs/PHASE6_SPEC_KEYS.md).

## 2. Icarus simulation (exact counts, re-run at wrap-up)

| testbench | configuration | result |
|---|---|---|
| `tb_mem_rw.sv` | 100-bit/16 B and 192-bit/24 B × POLICY 0..3 × RWP 0..1 (16 runs) | **457/457 checks** in every run; `collisions=0` in every run; 909–1583 same-cycle conflict cycles per run |
| `tb_mem_hwsw.sv` | 100-bit, POL 0, HWP 0/1/2 | **380 / 375 / 383 checks**, 0 errors |
| `tb_mem_hwsw.sv` | 192-bit, POL 0, HWP 0/1/2 | **378 / 375 / 381 checks**, 0 errors |
| `tb_mem_hwsw.sv` | 100-bit, POL 1/2/3, HWP 2 | **379 / 375 / 393 checks**, 0 errors |
| `tb_mem_coalesce.sv` | POL 0/1/2/3 | **16 / 12 / 11 / 11 checks** (was 15/11/10/10; +1 collision check each) |
| `tb_soc4.sv` | flat / grouped | **330/330** / **330/330** |
| `tb_soc5.sv` | flat / grouped | **79/79** / **79/79** |
| `tb_soc6.sv` | flat / grouped | **40/40** / **40/40** |
| `tb_soc16g.sv` | grouped (default) | **121/121** (`concurrent_ok=60`) |

In `tb_mem_hwsw.sv`, `hw_priority` gave HW every contended cycle (hw_won = contended_cycles), `sw_priority` gave HW none
(hw_won = 0), and `round_robin` split them (e.g. 233 of 462 at 100-bit). `collisions=0` in all 9 runs. The checks are
golden-model scoreboards plus directed coherence cases. **No mutation-testing record was found in the repo**, so this
report does not claim mutation-tested coherence.

## 3. OpenROAD ASAP7 (500 ps, post-global-route, TT RVT NLDM, util 0.5, no detail route)

### `fc_mem_coalesce` (`spike/results/p6_or_check.json`, the last coalescer run, 11:54 CT)

| config | WNS (ps) | TNS (ps) | Fmax (MHz) | cell area (µm²) | 2 GHz |
|---|---:|---:|---:|---:|---|
| 100-bit, stride 16, HW_PORT=0 | **−30.64** | −386.42 | 1884.5 | 1055.0 | no |
| 192-bit, stride 24, HW_PORT=0 | **−42.09** | −1670.69 | 1844.7 | 1530.0 | no |
| 100-bit, stride 16, HW_PORT=1 (round robin) | **−92.90** | −2607.65 | 1686.6 | 1463.0 | no |
| 192-bit, stride 24, HW_PORT=1 (round robin) | **−112.02** | −19147.72 | 1633.9 | 2316.0 | no |

Top critical paths (final run):
- SW-only, both widths: B-stage skid flop (`u_b/out_valid…`) → read-cache update / `go` control (`rc_upd`, `b_v`) → back into the B-stage skid flop. 20 cells.
- HW_PORT=1, 100-bit: B-stage skid flop → `hw_wr` arbitration → `h_pop` → `xa_addr` flop. 21 cells.
- HW_PORT=1, 192-bit: B-stage skid flop → `hw_wr` arbitration → `h_v`/`h_pop` → HW input skid flop (`g_hw.u_hin/out_valid`). 24 cells.

Earlier iterations, for reference only (not the final RTL state):
- `p6_or_check_v1_singleEX.json`: −192.41 / −258.06 / −304.76 / −342.58 ps (1444.2 / 1319.2 / 1242.6 / 1186.8 MHz).
- `p6_or_check_v2_DX.json`: −13.11 / −19.56 / −144.58 / −84.84 ps (1948.9 / 1924.7 / 1551.4 / 1709.9 MHz). The final run is
  worse than v2 on the two SW-only configs and on 192-bit HW, and better on 100-bit HW.

Phase 5B baseline for comparison: −169.7 ps (100-bit) and −414.1 ps (192-bit), SW-only.

### `soc16g` grouped vs flat

**Important:** `fabric_compiler/hier.py` and `fabric_compiler/soc.py` were modified at 12:13 CT, after
`p6_or_soc_v2_mask_offsets.json` was written (12:12 CT). A v3 run started at 12:13 CT and finished synthesis, but its
place-and-route never completed (`spike/logs/p6_or_soc_v3.log` is empty). The v3 synthesis area differs from v2
(grouped 13,434 vs 14,124 µm²), so v2 does not describe the RTL being committed. At wrap-up I re-ran the same
`spike/p6_or_soc.py` flow on the current RTL; the generated RTL and synthesized netlist match the unfinished v3 run.
Those numbers are in `spike/results/p6_or_soc_v3_current.json` and are the ones to use.

| soc16g, current RTL | WNS (ps) | TNS (ps) | Fmax (MHz) | reg-to-reg WNS (ps) / Fmax | cell area (µm²) | model FC403 |
|---|---:|---:|---:|---:|---:|---|
| grouped (3 tree levels) | **−460.66** | −264,882.20 | **1041.0** | −229.83 / 1370.2 | 14,878 | 0 |
| flat | **−1064.86** | −4,968,810.14 | **639.0** | −1064.86 / 639.0 | 12,511 | 4 (decode.dma/host/mcu, resp_mux) |

Earlier runs on earlier generator output:
- v1 (subtract offsets): grouped −487.85 ps / 1012.3 MHz / 15,755 µm²; flat −1188.67 ps / 592.2 MHz / 13,334 µm².
- v2 (mask offsets): grouped −499.94 ps / 1000.1 MHz / 15,697 µm² (reg-to-reg −289.32 ps / 1266.9 MHz); flat −1061.72 ps / 640.3 MHz / 13,309 µm².

**Why grouped is ~1.04 GHz and flat ~0.64 GHz.** The flat core sends each master's queued request through a
combinational decode and a wide (T+1)-way target fan-out / ready tree, and returns responses through a (T+1):1 mux.
Its worst path is register-to-register, 51 cells, from the host master queue (`u_m_host/u_q`) through the
`timer_dr` target-ready OR tree into the `ctrl` leaf queue. The grouped core cuts that into registered stages:
L1/L2 decode registers, an N-way arbiter that drives a flop, and a tree of ≤4-ary `fc_tnode`s whose boundaries are
flop-direct skids. Its worst reg-to-reg path is shorter: −229.83 ps, from a tree-node input skid (`u_tn_n2_0/u_q`)
through the node's pop/ready logic into the `dmac` leaf queue.

**Remaining critical path (grouped).** The all-paths WNS is **not** a reg-to-reg path. It runs from the root order FIFO
(`u_order`) through its output mux and the root tree node's response-valid logic (`tn_n0_0_orv`) into the dma master
adapter (`u_m_dma/s_bvalid`) and out to the top-level port **`dma_bvalid`**. That is a register-to-output path, and the
backend puts no output delay and no clock insertion on the port, so the response valid is combinational from internal
flops all the way to the pin. Even the reg-to-reg paths (1370.2 MHz) miss 2 GHz. The grouped core costs area
(+18.9% vs flat on soc16g) and latency (soc16g host accesses 7 → 15 cycles in the perf model).

**Conclusion:** neither the coalescer nor the grouped SoC core closes 2 GHz in OpenROAD. The pre-RTL model reports
0 FC403 on the grouped cores, so the model is optimistic against post-global-route ASAP7 timing here.

## 4. Grouped 2 GHz hierarchy in the SoC core

- `fabric_compiler/hier.py`: `hierarchy: auto | flat | grouped` (default `auto`). Leaves are packed in address order into
  groups of ≤4 (composite-array instances stay whole), joined by a balanced ≤4-ary `fc_tnode` tree (`fc_p6_lib.sv`).
- Two-level decode per master: L1 bucket compares plus the array instance index (bit slice for power-of-two stride,
  exact reciprocal multiply otherwise; narrow aligned modular subtract when the base is 2^tz-aligned); L2 selects the
  sub-block / window and resolves permissions, DECERR and SLVERR. Leaf offsets use a mask instead of a subtract when aligned.
- `auto`: grouped when the flat core misses the model budget. soc64 and soc16g come out grouped. soc4 and soc5 also come
  out grouped (flat is ~5 ps over the model budget), so their specs pin `hierarchy: flat` to keep the 7-cycle latency.
- **soc64:** `hierarchy.mode = grouped`, 4 tree levels, 17 groups, **0 FC403** (flat: 6 FC403). Build with RTL emission:
  0.193 s first run, 0.129 / 0.123 s repeats. Verilator `-Wall`: 0 warnings.
- Side effect: soc64's longer grouped round trip raises auto OT for dma from 4 to 6 and the global order depth from 16 to 32.
- Latency (perf model, unloaded): soc4/soc5 host 7 → 13 cycles grouped; soc16g 7 → 15; soc64 cpu→sysctrl 7 → 17.
  The grouped soc4 latency model matches Icarus (13 cycles on `ctrl`).
- Verilator `-Wall`: 0 warnings on soc4, soc5, soc6 (flat and grouped), soc16g and soc64.
- Model area (flop-count estimate, not layout): soc64 flat 49,392 µm², grouped 55,149 µm² (+11.7%), partly from order depth 16 → 32.
- Also fixed: `lock_by` validation ran outside the field loop and crashed on registers without fields.

## 5. Verification

- **Full suite: 259 passed** (213 before + 46 in `tests/test_phase6.py`). No assertion was weakened; updated expectations
  reflect intended Phase 6 changes (soc64 grouped OT/order depth, the `RWP` parameter in the emitted adapter, +1 coalescer check).

## 6. P0 scorecard (94 items)

| | Phase 5B | Phase 6 |
|---|---:|---:|
| done | 66 | **66** |
| partial | 28 | **28** |
| missing | 0 | **0** |

No item moved from partial to done. FAB-1 (declare hierarchy / sub-fabrics) and FAB-3 (insert pipeline stages to meet a
frequency constraint) stay **partial**: the grouped core is generated and clears the model, but OpenROAD shows it at
1041.0 MHz all-paths / 1370.2 MHz reg-to-reg, short of 2 GHz.

## 7. Open items

1. Close 2 GHz on `fc_mem_coalesce` (SW-only is within ~31–42 ps; HW-port configs are ~93–112 ps short).
2. Close 2 GHz on the grouped SoC core: register the response-valid outputs at the master adapters, and shorten the
   tree-node ready paths. Re-check the FC403 delay model against OpenROAD, since it clears designs that miss in layout.
3. Phase 7 packages: timeouts + fault capture, HW–SW entry atomicity + shadow-commit registers, write
   ordering/fences, widened bundle + `on_deny: raz_wi`, `pe[*]` broadcast/multicast + starvation bounds, soft-reset drain +
   3FF CDC / sync-ratio bridges + DFT hooks, SRAM macro parameters.
