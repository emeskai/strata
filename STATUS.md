# Strata Status

This file is the one-page state of the project. The old phase reports are in [docs/history/](docs/history/).

## What Works (Verified)

- **SoC multi-master generator** (`fabric soc compile`): address map, decoders, arbiters, pipeline stages, outstanding-transaction queues, async CDC FIFOs with reset-safe crossings, power isolation, partition timeouts, security and firewall (fail-closed defaults), strict write ordering, soft reset, SystemRDL registers.
- **Phase 0 single-master generator** (`fabric compile`): a pipelined register tree for a tile array, with ASIC sizing from a calibrated model.
- **Pre-RTL model:** latency, bottleneck and timing slack for each path. The latency model matches RTL simulation cycle for cycle on the checked examples.
- **Outputs:** RTL, SVA, SDC, C headers, Python register model, per-master address-map documents, JSON model, offline HTML viewer, DOT and Mermaid diagrams.
- **Interfaces:** CLI with `--json` on every command. MCP server over stdio. The MCP server writes only below `FC_MCP_ROOT`.
- **Generator output is stable:** SHA-256 golden hashes cover every file of every older example (`tests/golden_pre_phase8.json`, `tests/golden_pre_phase9.json`).

## Test and Tool Matrix

| Run | Result |
|---|---|
| All tools installed (Verilator, Icarus Verilog, systemrdl-compiler, Yosys, OpenSTA, ASAP7 liberty, Chrome, gcc) | 455 passed, 0 skipped |
| No EDA tools (`FC_EDA_BIN=/nonexistent`, `PATH=/usr/bin:/bin`), systemrdl-compiler installed | 304 passed, 151 skipped, 0 failed |
| No EDA tools and no systemrdl-compiler | 254 passed, 201 skipped, 0 failed |

Static checks on the generated fabrics:

- Verilator `-Wall` gives 0 warnings. Three warning classes are off for the whole run (see the README, section Lint Waivers).
- slang gives 0 errors and 0 warnings.
- OpenSTA 2.3.1 binds every cell pattern of the `soc4` CDC constraints to real flops in a Yosys-synthesized ASAP7 netlist (test `tests/test_wave2_sdc_binding.py`).

CI (`.github/workflows/ci.yml`) runs the tests on Python 3.11 and 3.13. A second job installs a pinned OSS CAD Suite (2026-11-30) and runs the Verilator, Icarus Verilog and SymbiYosys tests.

## Timing Results

| Generator | Design | Result | Conditions |
|---|---|---|---|
| Phase 0 | `acc16` | 2 GHz met, +3.45 ps | ASAP7 TT, register to register, global-route parasitics |
| Phase 0 | `acc64h` | -11.35 ps (1955.6 MHz) | same |
| SoC | `soc16g` | 1041 MHz all paths, 1370 MHz register to register | ASAP7, after global routing |

Detailed routing failed in the OpenROAD build that we used. No hold, SS-corner or OCV analysis exists.
OpenROAD has not run on the Phase 7, 8 and 9 modules.

## Known Limits

- A hung target stalls every master behind it. Per-master response return is planned.
- External IP needs standard APB4 or AXI4-Lite master ports. They are planned.
- SVA is checked for lint only. Tests do not simulate it.
- SymbiYosys checks (`formal/`) are bounded (BMC) and use only port-level properties. Unbounded (k-induction) proofs and checks on internal Gray-pointer encoding do not exist yet. Refer to `docs/WAVE3_REVIEW_FIXES.md`.
- Random multi-master traffic with a scoreboard is limited to the Wave 1 crossing testbench. Most testbenches are directed.
- The CDC SDC binds only when the netlist keeps RTL register names. The Yosys script in `fabric_compiler/backends/openroad.py` does this with `rename -wire`. Other flows must do the same.
- A partition with its own clock, power domain or timeout must use the internal `fc` boundary bus.
- `partitions:` does not work with `soft_reset`, Q-Channel or `hierarchy: grouped` (finding FC916).
- The pre-RTL timing check (FC403) models the flat core. It does not model each splitter.
