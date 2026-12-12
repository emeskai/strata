# Wave 3 Review Fixes (Partial)

This wave adds bounded formal checks and repairs the CI workflow. The other Wave 3 items are not done yet.
This file tells which items are done and which are open.

## Done

### CI repair

The first CI run (on the Wave 2 commit) failed in two jobs:

- **test (3.11):** `fabric_compiler/soc.py` had an f-string with nested double quotes. Python 3.11 does not accept this
  syntax (it is valid from Python 3.12). The expression now uses single quotes.
- **eda-sim:** the Ubuntu packages are Icarus Verilog 12.0 and Verilator 5.020. Icarus 12.0 does not support `break`
  or reference ports, which the testbenches use. Verilator 5.020 gives extra WIDTHTRUNC warnings. The job now installs
  the pinned OSS CAD Suite release 2026-11-30 (the same tool versions as development) and sets `FC_EDA_BIN`.

### SymbiYosys checks (`formal/`)

Each `.sby` file has a `bmc` task and a `cover` task. The `bmc` task shows that every assertion holds for all
inputs up to the given depth. The `cover` task shows that the important scenarios can occur, so the assertions
are not empty. `tests/test_wave3_formal.py` runs all four files. The test skips when `sby` or Yices is not installed.

| File | Design | BMC depth | Properties |
|---|---|---|---|
| `fc_cdc_fifo.sby` | `fc_cdc_fifo` (AW 2), two free asynchronous clocks | 12 solver steps | `in_ready` is low while the write side is in reset; no overflow and no underflow (0 <= writes - reads <= 4); data comes out in write order. Cover: FIFO full. |
| `fc_iso.sby` | `fc_iso` (AW 1, SLVERR mode) | 16 cycles | No request is forwarded while `pwr_on` is low; no response without an accepted request; each response has the write bit of the oldest open request (no local SLVERR is lost or reordered). Cover: a local SLVERR in the cycle that `pwr_on` rises. |
| `fc_timeout.sby` | `fc_leaf_timeout` (TO 4, AW 1) | 12 cycles | Each OKAY response has the tag of the oldest open request (a timeout never moves a later response to the wrong request); no response without a request; `d_req_valid` and `d_req_data` do not change before `d_req_ready`. Cover: timeout error, then an OKAY response. |
| `fc_p9_timeout.sby` | `fc_p9_part_timeout` (TO 4, AW 1) | 12 cycles | Same as `fc_timeout.sby`. |

Environment models: the downstream side answers in order and echoes a tag. A powered-off domain loses every
request in it. A domain reset (`dom_rst_n`) loses every request in the domain. The upstream side keeps an offer
stable until it is accepted.

Limits of these checks:

- They are bounded. k-induction did not converge without more invariants, so no unbounded proof exists.
- They use only port-level properties. Yosys did not read hierarchical references to internal signals correctly
  in our tests, and it does not support `bind`. Thus the checks do not cover the internal Gray-code encoding or the
  `owed <= 255` counter directly. The 255-response boundary stays covered by `tests/sim/tb_timeout_fixes.sv`.
- The valid/ready stability check stops after the first domain reset, because a domain reset withdraws the
  parked offer by design.

## Open

- **Per-master response return (review item 6).** Not done. The flat core, the grouped tree (`fc_tnode`) and the
  partition splitters all return responses in one order. For `soc9`, the root splitter `top_split` is also in
  order, so a fix only at the fabric core does not help. The fix needs per-master order FIFOs and per-target owner
  FIFOs in the flat core and in the root splitter (with one response channel per master), and a separate design for
  the grouped tree.
- **APB4 and AXI4-Lite ports for external blocks (review item 8).** Not done.
- **Post-security SVA that runs in simulation.** Not done. SVA is checked by lint only.
