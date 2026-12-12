# Phase 9 results: real-SoC hierarchical splitters

Phase 9 adds four features to `partitions:`:

1. Partition-boundary CDC and power isolation, once for each partition.
2. Partition-level timeout with late-response drain.
3. Stamp-once tile partitions: one shared splitter module, N instances.
4. `partitions:` now works with Phase 7A security, `ordering: strict` and `dft: true`.

The keys are in [docs/PHASE9_SPEC_KEYS.md](docs/PHASE9_SPEC_KEYS.md).

## Example: examples/soc9

- `sub`: a 200 MHz asynchronous partition in the switchable domain `psub`, with `timeout_cycles: 400`. It holds `sub_ctrl` and `sub_dma`.
- `tile` with `count: 4`: four instances of ONE module, `soc9_split_tile`. Each tile holds `ctrl` and `dma`.
- `misc`: `cfg` and the secure-only block `sec`.
- The `cpu` master has AxPROT ports and `ordering: strict`. The spec sets `dft: true`.

Generated splitters: `soc9_split_top_split.sv`, `soc9_split_sub.sv`, `soc9_split_tile.sv` (instantiated 4 times) and `soc9_split_misc.sv`.

## Verification

| Check | Result |
|---|---|
| tb_soc9.sv (Icarus) | **47/47** |
| Partition CDC | Both `sub` leaves pass through ONE `fc_cdc_fifo` pair. The fabric has no per-leaf CDC. Read latency: 53 cycles for `sub` and 10 cycles for `cfg`. The perf model gives 54 cycles. |
| Partition isolation | With `pwr_on_psub` low, a read and a write get SLVERR in under 20 cycles. Other partitions keep working. After power-up the registers are at reset and work again. |
| Partition timeout | With the `sub` clock stopped, a read gets SLVERR after 400 to 440 cycles. `sub_timeout_irq` pulses once. A `cfg` read during the hang works. After the clock restarts, the late response is drained and no stray response reaches the master. |
| Stamp-once tiles | All 4 tiles write and read back independently, by `cpu` and by `dbg`. A hole inside a tile gets DECERR. The fabric has 4 instances of `soc9_split_tile`. The shared module contains no absolute tile base. |
| MM-2 security | A non-secure read or write of `sec` gets SLVERR. The denied write does not change the register. |
| ordering: strict | A `cfg` write after a `sub` write is held until the `sub` write completes. Both writes land. |
| Verilator -Wall (project flags) | 0 warnings on `soc9_fabric` + SVA, and on each of the 4 splitter files alone. Also 0 warnings on a variant with a ratio-clocked partition. |
| Backward compatibility | SHA-256 of every generated file is identical for soc4, soc4_rdl, soc5, soc6, soc16g, soc64, soc7a, soc7b, soc7c, soc8 and soc8_bus. |

## Design choices and caveats

- **Boundary in the wrapper.** The timeout, isolator and CDC sit in `<chip>_fabric.sv`, between two splitters. The splitter modules stay single-clock and need only `fc_soc_lib.sv` and `fc_p8_lib.sv`.
- **fc boundary only.** APB4 and AXI4-Lite partition boundaries do not carry CDC, isolation or timeout yet (FC919).
- **Late writes.** A timed-out write can still land when a gated subsystem restarts. The master already got SLVERR. Software must treat a timed-out write as unknown.
- **Security answers at the edge.** With MM-2 security or `on_deny`, holes get DECERR at the master edge, not at the splitter that owns the hole.
- **Stamp partitions.** They hold only leaves. Nested partitions inside a tile are not supported yet.
- **Timeout events.** The partition timeout does not feed the Phase 7A fault-capture block. It has its own `<partition>_timeout_irq` port.
- **Not covered.** No OpenROAD run on the Phase 9 modules. The FC403 timing check still models the flat core.

## Timeout recovery fixes

Two bugs in `fc_leaf_timeout` (Phase 7A) and `fc_p9_part_timeout` (Phase 9) are fixed.

- **Drain counter wrap (high).** The 8-bit counter of owed late responses could wrap from 255 to 0. A late response could then reach a newer read as its data. Now a request is admitted only when owed responses + accepted requests + a parked offer < 255. The counter cannot wrap. When 255 responses are owed, a new request gets the timeout response and does not reach the leaf.
- **Withdrawn request (medium).** On a timeout, the wrapper could drop `d_req_valid` before the receiver accepted the request. Now the request stays valid and unchanged until the receiver accepts it. READY on the deadline cycle completes the request normally, with one completion. If READY comes later, the master gets the timeout response and the late response is drained.
- **No added latency.** The request path stays combinational, so every measured latency and the perf model stay the same. `d_req_valid` does not depend on `d_req_ready` or on the timer.
- **Tests.** `tests/sim/tb_timeout_fixes.sv` runs on both modules. It has a per-cycle valid/ready monitor and an in-order scoreboard. It sends 260 reads that time out across the 255/256 boundary, drains 255 poison responses, then checks 4 reads to distinct addresses. It also covers READY on the deadline cycle, a permanent stall with recovery, and 3000 random requests. The old RTL fails this bench: it forwards the poison responses and has 4 valid/ready violations.
