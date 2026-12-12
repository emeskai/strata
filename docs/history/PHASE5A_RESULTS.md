# Phase 5A results: external registers and regions, memory windows, REG-2..6, composite arrays, ID ROM

Branch `feat/phase5a-ext-mem-regs`, merged into local `main`. **165/165 tests pass** (the 134 from before plus 31 new) in about 151 s. Nothing was pushed, there is no license file, and the working name is still `fabric-compiler`.

## What was built

| Item | Status | How |
|---|---|---|
| External registers | done | `external: true` on a register. The generated CSR keeps no storage for it and exports `ext_wr_en/ext_wr_data/ext_wr_strb/ext_rd_en` plus `ext_rd_data/ext_rd_valid/ext_ready` for each register. It works with 0 wait states (tie `ext_ready` and `ext_rd_valid` to 1) or as a multi-cycle handshake. |
| External regions (STR-5) | done | `kind: external` with `size`, using `fc_ext_region`: `ext_req_valid/ready/write/addr/wdata/wstrb` and `ext_resp_valid/ready/rdata/err`, with responses in order. It sits behind the block queue, CDC and isolation, so OT depth, CDC, permissions and power isolation all still apply. `ext_resp_err` becomes SLVERR. |
| Memory windows (STR-4) | done | You can declare them as `memories:`, as `kind: memory` blocks, or with RDL `external mem`. `width_bits` can be any value. `align_bits` defaults to 64, so `stride = ceil(w/64)*8`: 24b→8 B, 72b/100b/128b→16 B, 192b→24 B. A control word sits at `entries*stride`: writing bit0 flushes, reading returns dirty and the staged index. |
| Coalescing (`fc_mem_coalesce`) | done | Policies: `on_last_word` (the default when width > 32), `explicit_flush`, `always_rmw`, and `write_through` (when coalescing is off). A dirty partial entry is flushed automatically when an access moves to another entry or reads the same entry. A read does one wide SRAM read into a staging register, and later sub-word reads of that entry come from the stage. Bits above `width_bits` read 0. |
| Zero-bubble streaming | done at the coalescer | One sub-word write is accepted every cycle. `on_last_word` commits the merged entry to the SRAM port in the same cycle as the last sub-word. |
| REG-2: write-once and lock | done | `write_once: true` (or sw `rw1`/`w1`) and `lock_by: REG.FIELD`. |
| REG-3: hardware write precedence | done | `hw: r/w/rw` gives `_q`, `_hw_we` and `_hw_wdata` ports. `hw_precedence: hw_wins` (default) or `sw_wins`. |
| Field side effects | done | `onwrite: w1c/w1s` (RDL `woclr/woset`), `onread: rclr`, `swmod` pulse. |
| REG-4: enums | partial | Done in YAML, RDL `encode`, the IR, C `#define`s and Python `IntEnum`. **Not done:** Markdown tables and viewer tooltips. |
| REG-5: atomic 64-bit registers | done | `width: 64` (or RDL `regwidth = 64`). Reading LO latches HI into a shadow; writing LO stages and writing HI commits all 64 bits. C helpers `*_read64/_write64`. |
| REG-6: doorbells | done | `doorbell: true` gives a 1-cycle `db_pulse` plus `db_data`, with no storage. Reads return 0. |
| VAR-3: Discovery ID ROM | done | `id_rom: {base, revision, tile_family}`. Read-only words: MAGIC 0x46434944, SCHEMA 0x00050001, a 64-bit sha256 spec hash (LO/HI), VARIANT_ID (crc32 of the name), TILE_MASK, MAP_REVISION, NBLOCKS. It is added to every master's view as RO. Expected values are emitted in C and Python. |
| Composite arrays | done, with a caveat | `blocks:` entries can take `count` plus `subblocks:` and an optional `stride` (default: the power of two covering the largest sub-block end). `base(pe[i].sub) = base + i*stride + offset`. This is reflected in the IR (`array`), in C (`PE_BASE(i)`, `PE_CTRL_BASE(i)`, `PE_CTRL_GO(i)`, `PE_MEM_ENTRY_ADDR(i,e)`), in Python (`soc.pe[i].mem.entry_addr(e)`) and in the viewer. **Caveat:** the RTL decode is still the flat per-instance range compare, generated from the hierarchy. It is not a two-level index+offset decoder. |
| Firmware headers | done | O(1) indexed macros, memory geometry macros, `static inline` entry burst write/read helpers (the last word commits), and no runtime tables. They compile with `gcc -std=c99 -Wall -Werror` and are checked against the IR and the Python model. |
| RDL `external` | done | `external reg` → `external: true`. `external addrmap` → a `kind: external` block. `external mem` → a `kind: memory` block. Mixing these with registers in one block is rejected with FC706. |

## Simulation evidence (Icarus, self-checking)

**`tests/sim/tb_mem_coalesce.sv`** tests the coalescer alone with 100-bit × 16 entries and a 16-byte stride:
- `on_last_word` passes 15/15 checks.
  - 4 sub-word writes caused **exactly 1** wide SRAM write with the exact 100-bit payload and **0 stall cycles**.
  - 4 sub-word reads caused **exactly 1** wide SRAM read with exact data.
  - A partial write followed by an entry switch flushed only the dirty bits, with no data loss.
  - Bits above bit 99 read 0.
  - Streaming 16 sub-words (4 entries) caused **4** SRAM writes and **0 stall cycles** (1 word/cycle).
- `explicit_flush` passed 11/11, `always_rmw` 10/10 and `write_through` 10/10.

**`tests/sim/tb_soc5.sv`** tests the whole generated fabric (AXI4-Lite host with OT 4, APB mcu, 2 GHz core and 500 MHz async periph) and passed **79/79 checks**:
- **T1 registers:**
  - lock_by (5 checks)
  - write_once
  - w1c, plus hw_wins against a simultaneous w1c
  - rclr
  - swmod (1 pulse)
  - w1s accumulating
  - sw_wins while hw_we is held
  - 64-bit atomic read (HI comes from the shadow after hw changed it) and atomic write (LO alone leaves q unchanged; HI commits all 64 bits)
  - doorbell (exactly 1 pulse, width 1 cycle, correct data, reads 0)
- **T2 external registers** (across CDC):
  - EXT0 (0-wait) had 1 write and 1 read handshake.
  - EXT1 (multi-cycle, accepted after 3 cycles, data 4 cycles later) had 2 write and 2 read handshakes, with 8 stalled periph cycles absorbed. Data was correct.
- **T3 external region:**
  - Writes and reads went through a responder that is ready only every other cycle and answers 5 cycles later.
  - `ext_resp_err` came back as SLVERR.
  - With the power domain off, accesses got SLVERR from isolation; after power-on they recovered.
- **T4 the 100-bit window through the fabric:**
  - 4 writes caused 1 SRAM write with the exact payload and 0 coalescer write stalls.
  - 4 reads caused 1 SRAM read.
  - The high sub-word reads 0.
  - A partial write stayed staged (0 writes) and was flushed when the access switched entry.
  - The APB mcu reads the coalesced data.
- **T5 composite pe[0..3]:**
  - CFG reset and write/read on every PE.
  - Each GO doorbell pulsed once on the correct PE.
  - 3 sub-word writes caused 1 wide write on each PE's own 72-bit SRAM, with exact payloads.
  - Readback was correct.
- **T6 ID ROM:**
  - MAGIC, SCHEMA, HASH_LO/HI (taken from the generated header), TILE_MASK = 0xF and MAP_REVISION = 3 all matched.
  - Writes are ignored.
  - The mcu can read it.

## Lint and determinism
- The `soc5` fabric plus all generated CSR modules pass Verilator `-Wall` with **0 warnings**, as do `fc_mem_coalesce` and `fc_ext_region` on their own.
- `soc.build` gives byte-identical output across runs.
- The ID ROM hash is stable across runs and changes when the spec changes (count 4 → 2 also changes TILE_MASK to 0x3).
- The `soc5` offline viewer passes the headless-Chrome self-test with no external references. It shows memory geometry, external regions, composite placement and the CSR kind.

## Compatibility
- A spec that uses none of the new features (`soc4`, `soc64`) produces the same RTL and Python as before.
- **The one change for existing specs:** C headers for block arrays now also emit O(1) `<FAMILY>_BASE(i)` / `_COUNT` macros (plus `<stdint.h>`).
- RDL-imported `hw = w` fields stay metadata unless the block sets `hw_ports: true`. This keeps Phase 3 RDL blocks on `fc_apb_regs`.

## Honest gaps and caveats
1. **Composite arrays use a flat RTL decode.** It is correct (simulated), but it is not a hierarchical index+offset decoder. `soc5` still raises the known `FC403` warning on the flat SoC core decode at 2 GHz, which is the same Phase 3 gap.
2. **Zero-bubble streaming is proven at the coalescer, not end to end.** The AXI and APB master adapters and the issue-order logic in front of it still cost several cycles per transaction, so the fabric does not sustain 1 word/cycle for a single master yet.
3. **New block kinds skip the APB leaf.** Memory, external and generated-CSR blocks attach to the internal stream directly to cut latency, so `leaf_bus` does not apply to them.
4. **No 2 GHz OpenROAD run on the new RTL yet.** `fc_mem_coalesce` uses constant division and modulo by STRIDE, which is not a power of two for strides like 24 B. That needs timing at ASAP7 or a reciprocal-multiply form.
5. **Missing pieces:**
   - Markdown docs have no Phase 5A sections yet (memories, enums, attributes).
   - The viewer has no enum tooltips.
   - The Python `RegisterModel` mirror does not model side effects (w1c, rclr, write_once).

## Updated P0 scorecard (94 items)
**59 done, 25 partial, 10 missing.** At the end of Phase 4 it was 52 / 24 / 18.
- Now done: REG-2, REG-3, REG-5, REG-6, STR-4, STR-5, VAR-3.
- Now partial: REG-4 (enum Markdown tables and viewer tooltips are missing).
- Still missing: IRQ-1..4, PMU-1..2, PWR-5..6 (Q-channel and wake-latency check), PERF-9 (RTL perf monitors), ITER-5 (incremental builds).

These are the Phase 5B scope, along with porting the grouped 2 GHz hierarchy into the SoC core (FC403) and the end-to-end streaming front end.
