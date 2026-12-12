# Wave 1 review fixes: crossings, CDC constraints, fail-closed security

## Crossings that survive a reset of one side
* `fc_cdc_fifo` never asserts `in_ready` while its write side is in reset, so a request offered then is not lost.
* Both reset synchronizers of every async crossing (`u_crst_*` / `u_trst_*`, Phase 9 `u_p9crst_*` / `u_p9rst_*`) take
  the same combined asynchronous reset (both domain resets, plus `pwr_on_*` for a switchable domain). Resetting either
  domain alone resets both sides of the request and response FIFOs together: no stale pointer replay, no leftover
  response.
* Every async crossing (and every switchable domain) sits behind an `fc_iso` guard on the fabric side. Its `pwr_on` input
  is a ready level: `pwr_on_*` synchronized with `fc_sync_2ff` AND a "far side out of reset" flag brought back with
  `fc_sync_2ff`. While it is low, nothing is forwarded; requests in flight are answered locally (SLVERR, or the
  isolation value) in order, and new requests get an immediate local answer. So a request that arrives in the same cycle
  as `pwr_on` rising, or in the cycles before the crossing leaves reset, is answered and never vanishes. After a
  reset of one side alone, transactions in flight are answered with SLVERR instead of hanging the master.
  `fc_iso` also finishes a pending local answer before it forwards again.
* `fc_leaf_timeout` / `fc_p9_part_timeout` have a `dom_rst_n` input (synchronous to `clk`). When it is low, the unit
  stops forwarding, withdraws a parked offer, clears the late-response drain count and answers every tracked request
  locally with SLVERR, without owing a late response. The generated fabrics tie it to 1 when an `fc_iso` guard sits
  between the timeout and the crossing, because the guard already answers every forwarded request exactly once.

Not yet done: a cfg read on another target, issued while a hung request is still pending, waits behind it because
responses return in order. A non-blocking or per-master return path is planned for a later wave.

## CDC timing constraints (SDC)
* `set_clock_groups -asynchronous` is only emitted between clock groups that share no async FIFO. On a FIFO clock pair
  it would override the max-delay bounds.
* For every async FIFO pair, both Gray pointer directions (`*_w1*`, `*_r1*`) are bounded to the faster period, both
  storage-to-read-side data paths to one destination period, and hold is not checked (`set_false_path -hold`).
* The max-delay option is chosen by a Tcl switch: `-ignore_clock_latency` (OpenSTA, PrimeTime; the default) or
  `-datapath_only` (Vivado: set `FC_SDC_TOOL=vivado`).
* Reset ports, `pwr_on_*` and `test_mode` are false paths. The far-side ready flag into `u_tbk_*` / `u_p9tbk_*` is a false path too.

## Fail-closed security
* A master without AxPROT now defaults to `secure: false, privileged: false`. FC804 warns when such a master reaches
  secure or privileged blocks. Set `secure: true` / `privileged: true` explicitly for a trusted master.
* The firewall lock CSRs and the fault-capture CSRs are always `require_secure` + `require_privileged`. A non-secure or
  unprivileged access gets SLVERR (or the master's `on_deny` code), so untrusted software can neither lock out secure
  firmware nor read the address where a secure access faulted.

## Verification
`tests/test_wave1_fixes.py` runs `tests/sim/tb_wave1_fixes.sv` (Icarus). It covers a 10 ns / 17 ns crossing with random
backpressure, several requests in flight and an in-order scoreboard; core-only reset, slow-only reset, power-off with
traffic and requests near `pwr_on` rising (no replay, no hang, one response per request, exact data afterwards); and
the timeout downstream-reset flush. It also checks the generated SDC, the reset coupling and the security defaults.
`tests/sim/tb_soc7a.sv` adds negative tests for firewall and fault-capture access by non-secure and unprivileged masters.
