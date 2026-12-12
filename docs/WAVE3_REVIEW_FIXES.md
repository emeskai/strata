# Wave 3 Review Fixes

Part 1 adds bounded formal checks and repairs the CI workflow. Part 2 adds standard ports for external blocks,
post-security checks that run in simulation, and per-master response return. This file tells what is done and what is open.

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

### APB4 and AXI4-Lite ports for external blocks (review item 8)

A `kind: external` block has a new optional key `bus`: `ext` (default, the old `<block>_ext_req_*` / `<block>_ext_resp_*` pair),
`apb4` or `axi4-lite`. Old specs give the same output.

- `apb4`: ports `<block>_ext_psel`, `_penable`, `_pwrite`, `_paddr`, `_pwdata`, `_pstrb`, `_prdata`, `_pready`, `_pslverr`, driven by the
  verified `fc_bus_apb4_m` bridge. The port names keep the block prefix of the old external ports.
- `axi4-lite`: ports `<block>_ext_awaddr` to `<block>_ext_rready` with `awprot` and `arprot`, driven by the verified `fc_p8_axil_m`
  bridge (up to the order depth in flight). In the flat core the AxPROT of the requesting master travels in offset bits
  31:29 (XOR 3'b010, so zero means non-secure, unprivileged: fail closed). The port shows a 29-bit offset. Finding FC840
  rejects a larger region. The grouped and partitioned cores give the fixed value 3'b010.
- The block keeps `clock`, `timeout_cycles`, `power_domain` and security, because only the leaf instance changes.
- Tests: `tests/test_wave3_ext_sva.py` and `tests/sim/tb_wave3_ext.sv` attach a real APB4 slave (wait states, PSLVERR, byte
  strobes) and a real AXI4-Lite slave (random AW/W/AR ready, B and R stalls, SLVERR, AxPROT log) to the generated fabric.
  36 of 36 checks pass, including a hung APB slave that the leaf timeout answers with SLVERR.

### Post-security checks that run in simulation (review item 4c)

The fabric has a new `ifdef FC_SIM_ASSERT` block when the security stage exists. The generator derives each check from the
spec (view range, permission, `require_secure`, `require_privileged`, firewall lock bit, 64-bit aperture), not from the
generated security stage. The checks look at the routed result after AxPROT and firewall:

- a denied request goes to the local error leaf with a non-OKAY code;
- a denied request never raises a target `t_in_valid` (flat core);
- an allowed request reaches its target.

`tests/test_wave3_ext_sva.py` runs `tb_soc7a` (flat and grouped) with `-DFC_SIM_ASSERT` in Icarus Verilog: 242 of 242 checks
pass and no check fires. Fault injection (`assign m_sdeny[0] = 1'b0`) makes the checks fire (for example
`a_cpu_keys_1000_denied` and `a_cpu_keys_1000_no_req_valid`). Verilator `--binary --assert` was not used: the box has no
C++ build tools for it.

### Per-master response return (review item 6)

- **Flat core, two or more masters:** one order FIFO per master (`u_order_m<i>`, target index of each request in flight),
  one local-error FIFO per master (`u_err_m<i>`), and one owner FIFO (`u_towner_<t>`) per target that more than one master
  reaches. Master i takes a response when the target of its oldest request answers and the oldest owner of that target
  is i. Grants are in one global order, so the oldest request is always at the head of both FIFOs: no deadlock. A
  single-master fabric keeps the old single order FIFO (same output).
- **Partitioned core with an `fc` root splitter and two or more masters (`soc8`, `soc8_bus`, `soc9`):** the root splitter gets
  `up_req_mid` (master index) and one response channel per master (`up_resp_valid[i]`, own register slices). Inside: an
  order FIFO per master and an owner FIFO per child. The core has an order FIFO and a local-error FIFO per master.
- **Result in `tb_soc9`:** with the `sub` clock stopped, cpu reads `sub`. Without a wait for the timeout, dbg reads `cfg`: the
  read finishes in 12 cycles while cpu still waits. Then cpu gets SLVERR after 404 cycles. The old RTL needs 403 cycles
  for the same dbg read. The normal latency does not change (`LAT sub=53 cfg=10`).
- **Flat result (`tests/sim/tb_wave3_per_master.sv`):** cpu reads an external region that the testbench stalls. Four dbg
  reads of a CSR block finish in 8 cycles each while cpu waits.
- **Performance model:** `socperf.py` counts head-of-line wait only from the traffic of the master itself when per-master
  return applies. Waits at a shared target stay in the leaf queueing terms.

## Open

- The grouped tree (`fc_tnode`), the lower splitters and the splitters below an APB4 or AXI4-Lite boundary (for example
  `hier_c` in `soc8_bus`) still return in one order. AXI4-Lite has no IDs, so one order is correct at that boundary.
- The concurrent SVA in `sva/` is still checked for lint only.
