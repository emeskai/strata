# Phase 7C spec keys

All keys are opt-in. A spec that uses none of them generates the same fabric RTL, SVA, SDC, headers and IR as Phase 7B.
`fc_p7c_lib.sv` is only emitted when a block uses `soft_reset` or a memory uses `ecc`, `sleep_pins` or `sram_adapter`.
Example: `examples/soc7c/soc7c.fab.yaml`.

| key | where | values | effect |
|---|---|---|---|
| `soft_reset` | block (kind csr) | `true` / `false` (default) | The block gets an `fc_soft_rst_ctrl` between its fabric target port and its request/response queues, and a generated CSR module with a `warm_rst_n` input. |
| `soft_reset_ctrl: {base, name?}` | top | name default `soft_rst` | Adds a fabric-clock CSR block. `REQ` (offset 0, doorbell): bit i requests a soft reset of the i-th `soft_reset` block in spec order. `STATUS` (offset 4, RO): `BUSY[n-1:0]` = draining or in reset; `DONE[16+n-1:16]` = the last soft reset finished, cleared by the next request. Masters reach it only if their view lists it. Its hardware ports stay inside the fabric. |
| `warm_sticky` | register field, or register (all fields) | `true` | REG-7: only the cold reset clears the field. The block's soft reset leaves it alone. |
| `ecc` | memory | `none` (default) \| `secded` | Uses `fc_mem_core` + `fc_sram_ecc`: SECDED(39,32) per 32-bit lane, with check bits stored above the data (the macro pins widen to `width + 7*nsub`). Adds ECC CSRs and `sbe_irq` / `dbe_irq` outputs. |
| `sleep_pins` | memory | `true` / `false` (default) | Adds `mem_ls`, `mem_dslp`, `mem_sd` outputs and the MEM_PWR CSR. |
| `sram_adapter` | memory | `true` / `false` (default) | Uses `fc_mem_core` + `fc_sram_ecc` without ECC or sleep, so `read_latency` is enforced in RTL. |
| `read_latency` | memory | 1..8 | With `ecc`, `sleep_pins` or `sram_adapter`: the fixed macro read latency, enforced in RTL. `fc_sram_ecc` generates rvalid, so the macro has **no `mem_rvalid` pin**. Without those keys: the Phase 7B behaviour (performance model only; the macro drives `mem_rvalid`). I kept the 7B behaviour so soc7b stays unchanged. |
| `port_type` | memory (needs `hw_port: true` + entry atomicity) | `1rw` (default) \| `1r1w` \| `2rw` | `fc_mem_core #(.PT)`: dual issue. **1r1w**: pins `mem_wr_en/mem_wr_addr/mem_wdata/mem_wmask` carry all writes (SW and HW) and `mem_rd_en/mem_rd_addr/mem_rdata` carry all reads, so a read and a write issue in the same cycle. **2rw**: `mem_a_*` = SW port and `mem_b_*` = HW port, fully independent. Each channel has its own `fc_sram_ecc`, so `ecc`, `read_latency` and `sleep_pins` work with every port type. There is no `mem_rvalid`. |
| `hw_load` | memory | 0..0.95 | Performance model only: the fraction of SRAM cycles the HW port uses. The SW leaf service time is divided by `1 - e`, where `e` = `hw_load` (1rw), `hw_load / 2` (1r1w) or 0 (2rw). |

## Soft reset sequence (fc_soft_rst_ctrl, fabric clock)

1. RUN: pass-through. `pend` counts requests accepted into the block whose response has not left the block yet.
2. A write of the block's bit to `REQ` moves the controller to DRAIN. From that cycle on, new requests to the block are **held** by
   backpressure: nothing is dropped and nothing gets an error. Requests already inside the block complete normally.
3. When `pend == 0`, the controller moves to RST: `warm_rst_n` goes low for 4 fabric cycles. The block queues and the cold reset are
   untouched.
4. Back to RUN, with `STATUS.DONE` = 1. The held requests now go through and see the reset values.

- The warm reset is **synchronous**: it is the last statement of the generated CSR module's clocked block.
- With `dft: true`, `test_mode` forces `warm_rst_n` high. Without `dft`, `test_mode` is tied to 0.
- C header: `<CHIP>_<MASTER>_SOFT_RST_<BLOCK>_BIT`, `..._DONE` and `<CHIP>_<MASTER>_<BLOCK>_<REG>_<FIELD>_WARM_STICKY`.

## Memory control registers (Phase 7C core; offsets from the memory's existing CTRL register)

| offset | name | access | meaning |
|---|---|---|---|
| CTRL+4 | ECC_INJ | RW | bit0 SBE, bit1 DBE: corrupt the next SRAM write (bit 0, or bits 0 and 1, of every lane). Clears itself after that write. |
| CTRL+8 | SBE_COUNT | RO, any write clears | Corrected single-bit errors, once per SRAM read (SW fill or HW read). Saturates at 0xFFFF. |
| CTRL+12 | ECC_STATUS | RW1C | bit0 SBE, bit1 DBE, both sticky. `sbe_irq` = bit0 and `dbe_irq` = bit1 (level signals). |
| CTRL+16 | MEM_PWR | RW | 0 = ON. 1 = LS: the macro enters light sleep after 5 idle cycles, and a pending request wakes it 2 cycles before the access (transparent to software). 2 = DSLP, 3 = SD: SW array accesses get SLVERR and the macro is not touched; HW-port requests wait; the CSRs still work. Returning to ON or LS waits 4 cycles before the next access. SD also drops the read cache. |

- With `ecc` or `sleep_pins`, the memory window needs 16 more bytes. The span only changes if that crosses a power of two.
- ECC: a SW write with a partial byte strobe gets **SLVERR** and is not written, because a partial 32-bit lane would
  break the code.
- ECC: a double-bit error on a SW read marks the cached entry, so SW reads of it get **SLVERR** until it is rewritten.
  A write drops the cached copy.
- ECC: HW-port reads have no error channel. A double-bit error on a HW read only sets ECC_STATUS / `dbe_irq`.
  HW-port writes should cover whole 32-bit lanes.
- Dual-issue hazards:
  - A read and a write to the same entry in the same cycle: the read waits 1 cycle (write first).
  - On 2rw, a same-entry write-write: the HW write goes 1 cycle after the SW write.
  - A HW write during an outstanding SW fill of the same entry marks the fill stale, so SW refetches. SW never caches a
    copy from before the write.
  - On 1r1w, when SW and HW both want the one write port (or the one read port), `hw_sw_priority` /
    `max_stall_cycles` decide, as on 1rw.
  - Simulation-only `$error` checks flag any same-entry conflict on the two ports.
- `mem_dslp` / `mem_sd` follow MEM_PWR through the same 2-stage pipeline as the SRAM strobes.
- A write that selects DSLP or SD takes effect only once no read is outstanding. The macro is therefore never accessed
  while a sleep pin is high (a monitor checks this in simulation).

## Findings

| code | severity | meaning |
|---|---|---|
| FC904 | warning | `warm_sticky` in a block without `soft_reset` (no effect) |
| FC905 | error | One of: `soft_reset` without `soft_reset_ctrl`; more than 16 `soft_reset` blocks; a `soft_reset` block that is not a CSR block on the fabric clock in an always-on domain with flat hierarchy |
| FC906 | error | `ecc: secded` with `commit_policy: always_rmw` (the read-modify-write would re-encode an uncorrectable entry) |
| FC907 | error | `port_type` `1r1w` / `2rw` without `hw_port: true` and entry atomicity (`commit_on_last_word_only` / `shadow`) |
