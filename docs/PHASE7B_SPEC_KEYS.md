# Phase 7B spec keys

All keys are opt-in. A spec that uses none of them generates the same fabric RTL, SVA, SDC, headers and IR as Phase 7A.
The shared library `fc_soc_lib.sv` gains a `SYNC` parameter on `fc_cdc_fifo` (default 2), so the library file and
the manifest hash change.

| key | where | values | effect |
|---|---|---|---|
| `ordering` | master | `per_target` (default) \| `strict` | `strict`: `fc_wr_order` holds a write to a target other than the previous write's target while any earlier write of this master has no response yet. Reads are not held. SVA `a_strict_write_order` is bound to every gate. |
| `fence: {base, name?}` | top | | Adds a fabric-clock RO CSR `BARRIER` (reads `0x46454E43`) that every master can read. Responses return in issue order, so a completed read is a full barrier. Headers get `<CHIP>_<MASTER>_FENCE_ADDR` and `<chip>_<master>_fence()`. |
| `cdc: {sync_stages}` | top | `auto` (default) \| `2` \| `3` | Sets the Gray-FIFO synchronizer depth (`fc_cdc_fifo #(.SYNC(n))`). `auto` gives 3-FF when either side is >= 1500 MHz. With `cdc:` present the SDC also gets `set_max_delay -datapath_only` from the FIFO storage to the read clock (both directions) and on the write-side pointer synchronizer. |
| *(no `cdc:`)* | | | Every FIFO stays 2-FF. **FC903** (warning) flags each crossing at >= 1500 MHz. |
| `ratio: N` | clock | 2..16 | The clock is the fabric clock / N, edge-aligned, in the fabric's `group`. Its blocks use `fc_sync_ratio_bridge` (toggle handshake, no synchronizers) instead of two Gray FIFOs. The SDC notes the `create_generated_clock -divide_by N`. **FC902** if the frequencies don't match N. **FC106** still fires for a same-group clock without `ratio`. |
| `dft: true` | top | | Adds a `test_mode` input. Every `fc_icg.test_en` gets `test_mode`. Every reset synchronizer becomes `fc_rst_sync_t` (`test_mode ? arst_n : synchronized`). |
| `read_latency` | memory | 1..8 (default 1) | Performance model only: it adds `(read_latency - 1)` leaf cycles to the memory's path and service time. The macro still drives `mem_rvalid` (see caveats). |

Findings:

| code | severity | meaning |
|---|---|---|
| FC901 | warning | `ordering: strict` on a master with OT 1 (no effect) |
| FC902 | error | a clock's `ratio` does not match the frequencies |
| FC903 | warning | a crossing at >= 1500 MHz uses 2-FF synchronizers because there is no `cdc:` section |

Library only (unit-verified, not yet emitted by the generator): `fc_sram_ecc`, an SRAM macro adapter. It generates
rvalid for a fixed read latency RL, does SECDED(39,32) per 32-bit lane with check bits above the data, widens lane masks
and has `inj_sbe`/`inj_dbe` error injection. Its building block is `fc_secded32`.
