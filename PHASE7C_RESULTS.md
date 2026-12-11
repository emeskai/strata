# Phase 7C results: soft reset + warm-sticky fields, ECC wiring, 1R1W/2RW dual issue, SRAM sleep pins

Branch `feat/phase7c-softreset-sram-wiring` (off `main` @ `60f515a`), merged into local `main` with `--no-ff`. Nothing pushed, no
remote, no license file, nothing taken from any private repository. Spec keys: [docs/PHASE7C_SPEC_KEYS.md](docs/PHASE7C_SPEC_KEYS.md).
Example: `examples/soc7c/soc7c.fab.yaml`, a 1 GHz fabric with:
- an AXI cpu (OT 4) and `dft: true`
- a `soft_reset` CSR block `sr` (normal fields, a warm-sticky field, a warm-sticky register, an external register) plus `soft_reset_ctrl`
- `emem`: 64-bit, `ecc: secded`, `read_latency: 2`, `sleep_pins`
- `smem` / `dmem` / `qmem`: 64-bit, `hw_port`, `1rw` / `1r1w` / `2rw`

## Summary

| Item | Status | Evidence (Icarus, tests/sim/tb_soc7c.sv) |
|---|---|---|
| 1. Soft reset, drain-before-reset, REG-7 `warm_sticky`, DFT bypass, FC904/FC905 | done | SR: 20 checks, 0 errors |
| 2. `ecc: secded` + `read_latency` wired through `fc_sram_ecc`: SLVERR on DBE, ECC_INJ / SBE_COUNT / ECC_STATUS, `sbe_irq` / `dbe_irq`, FC906 | done | MEM: 37 checks, 0 errors (ECC and sleep together) |
| 3. `port_type: 1r1w / 2rw` dual issue + perf model (`hw_load`), FC907 | done | DP: 27 checks, 0 errors |
| 4. `sleep_pins`: `mem_ls` / `mem_dslp` / `mem_sd` + MEM_PWR CSR | done | MEM (sleep part) |

- pytest: **368 passed** (336 existing + 32 new in tests/test_phase7c.py).
- Verilator `-Wall` (same waivers as 7A/7B: DECLFILENAME, UNUSEDSIGNAL, UNUSEDPARAM): **0 warnings**.
  - Covers `soc7c_fabric`, `fc_soft_rst_ctrl`, and `fc_mem_core` over 7 parameter sets: ECC/sleep, 32/64/100-bit, shadow policy,
    1R1W, 2RW+ECC+sleep, and 1R1W round-robin+MSC.
- Byte-identical: soc4, soc5, soc6, soc16g, soc64, soc7a and soc7b generate exactly the same files as `main` (SHA-256 of every
  output file compared). `fc_mem_coalesce` and every earlier library file are untouched.

## 1. Soft reset (measured)

- Drain:
  - The external-register write is stalled 40 cycles in block `sr`. The controller stays in DRAIN for **42 cycles**, and the
    request to `warm_rst_n` low takes **44 cycles**.
  - `warm_rst_n` is still high when the stalled write is released, and the warm reset follows its completion.
  - A per-cycle monitor saw `warm_rst_n` low with a transaction in flight 0 times. All 3 bresps are OKAY.
  - A `CFG` write issued during the drain is held and lands after the reset.
- Warm reset:
  - `CFG.MODE` returns to 0x0003.
  - The `warm_sticky` field `CFG.KEEP` (0xBEEF) and the `warm_sticky` register `STICKY` (0xCAFEF00D) keep their values.
- DFT: with `test_mode` the request completes, but the warm reset is bypassed (the CSR keeps 0xAAAABBBB).
- Cold reset clears everything.

## 2. ECC (measured, 2-cycle macro model, 16 x 78 bits)

- Normal read/write works, and check bits are stored above the data.
- Injected SBE:
  - ECC_INJ is one-shot, and the macro really holds the flipped bit.
  - Both words read back corrected with OKAY.
  - SBE_COUNT = 1, `sbe_irq` = 1 and ECC_STATUS = 1. A W1C write clears the IRQ, and a write clears the counter.
- Injected DBE:
  - Reads get **SLVERR**, on the fill and on the following cache hit.
  - `dbe_irq` = 1, and the DBE is not counted as an SBE.
  - Rewriting the entry repairs it (OKAY plus the new data).
- A partial-strobe write gets **SLVERR**.

## 3. Dual issue (measured)

Workload: 16 back-to-back SW reads (8 entries) while the HW port streams 64 writes to 8 other entries. All three memories use
`hw_priority` with `max_stall_cycles: 8`.

| port_type | phase length | cycles with a SW and a HW SRAM access in the same cycle |
|---|---|---|
| 1rw | 126 cycles | 0 |
| 1r1w | **66 cycles** | 8 (every SW fill overlapped a HW write) |
| 2rw | **66 cycles** | 8 |

- All of these hold on every port type:
  - 0 corrupted words, and HW read-back equals the last HW writes.
  - Same-entry HW-write vs SW-read: every value SW read was a real written value, and the reads after the burst return the
    newest value (no stale cache).
  - Same-entry SW-write vs HW-read: HW only ever saw whole entries.
  - The model monitors counted 0 same-entry conflicts across the two ports, and no `fc_mem_core:` assertion fired.
- 66 cycles is the HW stream's own length. The SW reads were fully hidden.
- Perf model (`hw_load: 0.5`): SW leaf service x2.000 (1rw), x1.333 (1r1w), x1.000 (2rw).

## 4. Sleep pins (measured)

- MEM_PWR=2: after the pipeline delay, the pins read `{sd,dslp,ls}` = 010. Array read and array write both get SLVERR, and
  MEM_PWR stays readable.
- MEM_PWR=3: pins = 100.
- MEM_PWR=0: pins = 000, and a read works again after the wake delay.
- MEM_PWR=1:
  - `mem_ls` asserts after the macro has been idle a few cycles.
  - A read drops `mem_ls`, really reads the SRAM, returns the right data, and then `mem_ls` comes back.
- A monitor checked every cycle that the macro was never accessed while any sleep pin was high: 0 violations.

## Design choices and pushback

- **`fc_mem_core` is a new module, not an edit of `fc_mem_coalesce`.** The brief said dual issue "in fc_mem_coalesce".
  - I forked it into `fc_mem_core` in `fc_p7c_lib.sv` (ECC, sleep, and `PT` 0/1/2 dual issue). A memory uses it only when
    it sets one of the new keys.
  - Editing the timing-tuned coalescer would have changed the shared library, and so the output, of every existing design.
  - Cost: about 300 lines of shared logic are duplicated. A later cleanup can make `fc_mem_coalesce` a thin wrapper once we
    accept one library-hash change.
- **`read_latency` alone keeps the 7B meaning** (performance model only, the macro drives `mem_rvalid`), so soc7b stays
  byte-identical. RTL latency applies with `ecc`, `sleep_pins`, `port_type` or the new `sram_adapter: true`.
- **Held, not SLVERR, during a soft-reset drain.** Software that races a reset gets correct post-reset behaviour instead of
  a spurious bus error. Only that target's ready drops.
- **Synchronous warm reset** in the generated CSR module, so there is no new async reset tree.
- **LS is automatic idle sleep**, with a 2-cycle wake on demand. DSLP and SD answer SW SLVERR instead of auto-waking:
  waking from deep sleep is a software power decision. HW-port requests wait.

## Caveats (honest)

- Soft reset: only CSR blocks on the fabric clock, in an always-on domain, with flat hierarchy (FC905).
  - Async blocks need the warm pulse synchronized into the block clock; the CDC FIFOs themselves must not be reset.
  - Grouped cores route target ports differently.
- ECC:
  - The DBE flag covers the whole entry (per-lane SLVERR would need a per-lane flag out of `fc_sram_ecc`).
  - A DBE on a HW-port read only sets ECC_STATUS / `dbe_irq`, because the HW port has no error channel.
  - HW-port writes to an ECC memory must cover whole 32-bit lanes.
  - `always_rmw` + ECC is rejected (FC906).
  - SBE_COUNT counts at most 1 per cycle, so two simultaneous corrected reads on 2RW count once.
- Sleep: entering DSLP/SD does not flush a partially staged entry; commit it first.
- Dual issue:
  - Needs `hw_port` + entry atomicity (FC907).
  - The same-cycle hazard rules are covered by simulation assertions and the integrity checks above. There is no formal
    proof yet: the SVA is simulation-only `$error`.
- SW-visible latency of a 1R1W/2RW read is unchanged. The gain is throughput under concurrent HW traffic.
- OpenROAD was not re-run for `fc_mem_core` / `fc_soft_rst_ctrl`.
