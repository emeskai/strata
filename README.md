# Strata

Strata is a compiler for the register and control fabric of a system on chip (SoC).
You write one YAML spec. Strata generates the full fabric from it.

- Repository: [emeskai/strata](https://github.com/emeskai/strata)
- License: Apache-2.0 (see [LICENSE](LICENSE))

## What Strata Does

Strata reads a constraint spec (a `.fab.yaml` file) and generates synthesizable SystemVerilog for the fabric.
The fabric connects the bus masters to every register block, memory window and subsystem on the chip.
Strata also predicts latency and timing before you write any RTL.

Core capabilities:

- **Constraints to RTL.** Strata generates the decoders, arbiters, pipeline stages, outstanding-transaction (OT) queues, clock-domain crossings (CDC) and power isolation.
- **Physical hierarchical splitters.** You declare the hierarchy in the spec. Strata emits one standalone splitter module for each partition.
- **Real-SoC partition features.** A partition can have its own clock, power domain and timeout. Strata puts the CDC, the isolation and the timeout at the partition boundary, once.
- **Stamp-once tiles.** Strata emits one shared splitter module for a repeated tile. The fabric instantiates it once per tile.
- **Security and ordering.** Strata supports AxPROT security checks, a runtime firewall, strict write ordering and fence registers.
- **Per-master response return.** In the flat core and in an `fc` root splitter, each master gets its responses in its own order. A hung target does not stop a master that uses a different target.
- **Standard ports for external IP.** A `kind: external` block can have an APB4 or AXI4-Lite master port (`bus: apb4` or `bus: axi4-lite`).
- **Pre-RTL performance and timing model.** Strata calculates the latency of each path, the bottleneck and the timing slack.
- **Offline HTML viewer.** One HTML file shows the topology, address maps, performance and power domains. It needs no network.
- **CLI and MCP server.** Every command prints JSON. Agents can use the same commands through the Model Context Protocol (MCP).

## Two Generators

Strata has two generators. They use different specs. Their results are not the same.

| | SoC multi-master generator | Phase 0 single-master generator |
|---|---|---|
| Command | `fabric soc compile` | `fabric compile` |
| Role | The main generator. | An earlier generator for one master and one clock. |
| Features | Multiple masters, CDC, power isolation, partitions, timeouts, security, firewall. | A pipelined register tree for a tile array. |
| Examples | `soc4` to `soc9`, `soc16g`, `soc64`. | `acc16`, `acc64h`. |

**SoC multi-master generator.**
The grouped `soc16g` core reaches 1041 MHz on all paths and 1370 MHz register to register.
These numbers come from OpenROAD on ASAP7 after global routing.
`soc16g` does not meet 2 GHz.
OpenROAD has not run on the Phase 7, 8 and 9 modules yet. These are security, CDC, isolation, partitions and timeouts.

**Phase 0 single-master generator.**
The 2 GHz results come from this generator only.
The target is 2 GHz (500 ps) on the ASAP7 TT corner.
The checks cover register-to-register paths only. They use global-route parasitics.
Detailed routing failed in the OpenROAD build that we used.

- `acc16` meets the target with +3.45 ps of slack.
- `acc64h` misses the target by 11.35 ps (1955.6 MHz).

See [docs/history/ASIC_2GHZ_RESULTS.md](docs/history/ASIC_2GHZ_RESULTS.md) for the conditions.

## Quick Start

1. Create a virtual environment and install Strata.

       python3 -m venv .venv
       .venv/bin/pip install -e ".[dev,rdl]"

   The core needs only `pyyaml` and `jsonschema`. The `rdl` extra adds `systemrdl-compiler`. The `dev` extra adds `pytest`.

2. Build a fabric and open the viewer.

       bin/fabric soc compile examples/soc9/soc9.fab.yaml -o gen/soc9 --lint --json
       bin/fabric viewer examples/soc9/soc9.fab.yaml -o gen/soc9/viewer.html
       xdg-open gen/soc9/viewer.html

3. Run the test suite.

       .venv/bin/python -m pytest -q -rs

External tools are optional. Strata finds them in this order:

1. An environment variable for the tool, for example `FC_YOSYS`.
2. The folders in `FC_EDA_BIN`. Separate several folders with `:`.
3. The `PATH`.

Without Verilator, `--lint` reports `"skipped": true` and Strata still succeeds.
The viewer and the MCP server need no third-party packages.
The MCP server writes only below `FC_MCP_ROOT`. The default is the current folder.

## Offline Viewer Preview

These screenshots show the viewer for the 64-block example `soc64`.

![Topology tab: masters, fabric core, block families and power domains](docs/screenshots/soc64_topology.png)

*Topology: masters, the fabric core, block families, CDC points and isolation boundaries.*

![Address map tab: reachability matrix and register search](docs/screenshots/soc64_addr.png)

*Address maps: what each master can reach, with register and bit-field details.*

![Performance tab: bottleneck banner and per-path latency heatmap](docs/screenshots/soc64_perf.png)

*Performance: the bottleneck, the latency of each path and the use of shared resources.*

## How a Spec Works

A spec is a YAML file. The schema is in `fabric_compiler/soc_schema.json`.
This short example shows the main sections.

```yaml
chip: demo
fabric_clock: core                  # the clock of the fabric core
clocks:
  core: {freq: "1000 MHz"}
  slow: {freq: "200 MHz", group: slow}   # its own group: asynchronous
power_domains:
  psub: {switchable: true}          # this domain can power off
masters:
  - name: cpu
    bus: axi4-lite
    ot_depth: 4                     # up to 4 transactions in flight
    view: {access: {ctrl: RW, dma: RW, tile: RW, wmem: RW}}
blocks:
  - {name: ctrl, base: 0x00100000, regs: 4}
  - {name: dma,  base: 0x00100100, regs: 4}
  - name: tile                      # 4 identical tiles
    base: 0x00200000
    count: 4
    stride: 0x1000
    subblocks:
      - {name: regs, offset: 0x000, regs: 4}
memories:
  - {name: wmem, base: 0x00400000, entries: 16, width_bits: 64}
partitions:                         # the physical hierarchy
  name: top_split
  children:
    - {name: sub, clock: slow, power_domain: psub, timeout_cycles: 400, children: [ctrl, dma]}
    - {name: tile, count: 4, children: [tile]}   # one shared splitter module, 4 instances
    - {name: mem, children: [wmem]}
```

Each partition becomes one splitter module, `rtl/<chip>_split_<name>.sv`.
Each splitter decodes only its own children. An address that hits no child gets a DECERR response.
The keys are in [docs/PHASE8_SPEC_KEYS.md](docs/PHASE8_SPEC_KEYS.md) and [docs/PHASE9_SPEC_KEYS.md](docs/PHASE9_SPEC_KEYS.md).

## Examples

| Example | Description |
|---|---|
| [soc4](examples/soc4) | A 4-block baseline SoC. It also shows SystemRDL import. |
| [soc5](examples/soc5) | External registers, coalescing memory windows and a composite `pe[*]` array. |
| [soc6](examples/soc6) | An ID ROM, an interrupt aggregator, a PMU, performance monitors and a Q-Channel. |
| [soc16g](examples/soc16g) | A 16-block grouped hierarchy. It reached 1041 MHz (1370 MHz register to register) in OpenROAD on ASAP7. |
| [soc64](examples/soc64) | A 64-block full chip with SystemRDL blocks and a viewer preview. |
| [soc7a](examples/soc7a) | Security and firewall, leaf timeouts, fault capture and broadcast windows. |
| [soc7b](examples/soc7b) | Strict write ordering, a fence register, 3-FF CDC, a ratio bridge and DFT hooks. |
| [soc7c](examples/soc7c) | Soft reset with drain, warm-sticky fields, SECDED memories and dual-port memories. |
| [soc8](examples/soc8) | Six blocks behind three hierarchies, with one standalone splitter per partition. |
| [soc9](examples/soc9) | Partition CDC, power isolation and timeout, stamp-once tiles, security and strict ordering. |
| [acc16](examples/acc16) | A 16-tile accelerator spec for the Phase 0 generator, with an ASAP7 floorplan. It meets 2 GHz register to register. |
| [acc64h](examples/acc64h) | A 64-tile accelerator spec for the Phase 0 generator, with an ASAP7 floorplan. It misses 2 GHz by 11.35 ps. |

## Architecture and Generated Outputs

The compiler is in `fabric_compiler/`. The RTL library is in `fabric_compiler/rtl_lib/`.
The command `bin/fabric soc compile SPEC -o DIR` writes these outputs:

| Output | Path | Contents |
|---|---|---|
| Fabric RTL | `rtl/<chip>_fabric.sv` | The top module. It connects masters, splitters and leaves. |
| Standalone splitters | `rtl/<chip>_split_<name>.sv` | One module for each partition. A stamp-once tile has one shared module. |
| RTL library | `rtl/fc_*_lib.sv` | FIFOs, CDC FIFOs, bus adapters, isolators and timeouts. |
| Assertions | `sva/<chip>_sva.sv` | SystemVerilog assertions (SVA) for the fabric. |
| Timing constraints | `constraints/<chip>.sdc` | Clocks, clock groups and CDC delay limits (SDC). |
| C headers | `include/<chip>_<master>.h` | One header for each master view. |
| Python model | `sw/<chip>_<master>_regs.py` | A register model that also works with cocotb. |
| Documents | `docs/<chip>_<master>.md` | The address map for each master. |
| Model | `ir.json`, `perf.json`, `explain.json` | The elaborated model, the performance model and the reasons for each sizing decision. |
| Viewer | `viewer.html` | The offline HTML viewer. |
| Diagrams | `topology.dot`, `topology.mmd` | Graphviz and Mermaid diagrams. |
| Manifest | `manifest.json` | A SHA-256 hash for each file and the splitter list. |

Other commands are `fabric soc validate`, `fabric soc perf`, `fabric soc explain`, `fabric query`, `fabric diff` and `fabric rdl-import`.
Run `bin/fabric --help` for the full list.
To start the MCP server, run `bin/fabric mcp`. Agents can read [docs/AGENT_SKILL.md](docs/AGENT_SKILL.md).

## Verification and Status

See [STATUS.md](STATUS.md) for the current state in one page.

- **Tests.** The suite has 455 pytest tests. All of them pass when every tool is installed.
- **Clean machine.** Tests skip when a tool is missing. A run with no EDA tools gives 304 passed and 151 skipped. It gives 0 failures.
- **Lint.** Verilator `-Wall` gives 0 warnings on every example fabric. It also gives 0 warnings on each splitter module alone.
- **Simulation.** Icarus Verilog runs a testbench for each example. The `soc9` testbench passes 47 of 47 checks.
- **Compatibility.** A new phase must not change the output of older specs. Tests compare the SHA-256 hash of every generated file.
- **CDC constraints.** A test synthesizes `soc4` with Yosys. OpenSTA then checks that every cell pattern in the generated SDC matches real flops.
- **Continuous integration.** GitHub Actions runs the tests on Python 3.11 and 3.13. A second job runs Verilator and Icarus Verilog.

Some tests need external tools. A test skips when its tool is missing.

| Tool | What needs it |
|---|---|
| `verilator` | Lint tests and the `--lint` option. |
| `iverilog` and `vvp` | All RTL simulation tests. |
| `systemrdl-compiler` | SystemRDL import tests. Also the `soc4_rdl` and `soc64` examples. |
| `yosys`, `sta` and the ASAP7 liberty files (`FC_ASAP7_LIB`) | The SDC cell-binding test. |
| Headless Chrome | The viewer self-test. |
| `gcc` | The C header test. |

### Lint Waivers

The tests run Verilator with `-Wall`. They turn off three warning classes for the whole run:

- `DECLFILENAME`: the file name does not match the module name. The generated files hold several modules.
- `UNUSEDSIGNAL`: a signal is not used. Some library ports are optional.
- `UNUSEDPARAM`: a parameter is not used.

The Phase 0 `--lint` option also turns off `PINCONNECTEMPTY`.
The library has no file-wide waiver. The old `MULTIDRIVEN` waiver in `fc_soc_lib.sv` was not needed, so we removed it.
Two narrow waivers remain in `fc_soc_lib.sv`: `LATCH` around the clock-gate latch in `fc_icg`, and `WIDTHTRUNC` around the round-robin index in the arbiter.

### Phase Reports

The old phase reports are lab notebooks. They are in [docs/history/](docs/history/).
They name branches and commits from before the public release. Those names do not exist in this repository.
The spec-key files are still current.

| Phase | Report | Spec keys |
|---|---|---|
| 0 and 1 | [SPIKE_RESULTS.md](docs/history/SPIKE_RESULTS.md), [SPIKE_RESULTS_v2.md](docs/history/SPIKE_RESULTS_v2.md), [ASIC_2GHZ_RESULTS.md](docs/history/ASIC_2GHZ_RESULTS.md) | |
| 2 to 5B | [PHASE2](docs/history/PHASE2_RESULTS.md), [PHASE3](docs/history/PHASE3_RESULTS.md), [PHASE4](docs/history/PHASE4_RESULTS.md), [PHASE5A](docs/history/PHASE5A_RESULTS.md), [PHASE5B](docs/history/PHASE5B_RESULTS.md) | |
| 6 | [PHASE6_RESULTS.md](docs/history/PHASE6_RESULTS.md) | [PHASE6_SPEC_KEYS.md](docs/PHASE6_SPEC_KEYS.md) |
| 7A | [PHASE7A_RESULTS.md](docs/history/PHASE7A_RESULTS.md) | [PHASE7A_SPEC_KEYS.md](docs/PHASE7A_SPEC_KEYS.md) |
| 7B | [PHASE7B_RESULTS.md](docs/history/PHASE7B_RESULTS.md) | [PHASE7B_SPEC_KEYS.md](docs/PHASE7B_SPEC_KEYS.md) |
| 7C | [PHASE7C_RESULTS.md](docs/history/PHASE7C_RESULTS.md) | [PHASE7C_SPEC_KEYS.md](docs/PHASE7C_SPEC_KEYS.md) |
| 8 | [PHASE8_RESULTS.md](docs/history/PHASE8_RESULTS.md) | [PHASE8_SPEC_KEYS.md](docs/PHASE8_SPEC_KEYS.md) |
| 9 | [PHASE9_RESULTS.md](docs/history/PHASE9_RESULTS.md) | [PHASE9_SPEC_KEYS.md](docs/PHASE9_SPEC_KEYS.md) |
| Review fixes | [WAVE1](docs/WAVE1_REVIEW_FIXES.md), [WAVE2](docs/WAVE2_REVIEW_FIXES.md) | |

Known limits:

- A partition with its own clock, power domain or timeout must use the internal `fc` boundary bus.
- `partitions:` does not work with `soft_reset`, Q-Channel or `hierarchy: grouped`. Strata reports finding FC916.
- The pre-RTL timing check (FC403) models the flat core. It does not model each splitter yet.

## License

Strata is licensed under the Apache License 2.0. See [LICENSE](LICENSE).

### Verify transactions on the soc9 example

Run `bin/fabric verify examples/soc9/soc9.fab.yaml --seed 42 --json` with
Icarus Verilog and vvp available. The command builds the fabric in a temporary
directory and compares CPU AXI completions with register values calculated from
the input YAML. It checks full-word writes and reads, all 16 CPU byte-enable masks with readback, response backpressure,
secure access denial, and a stopped-clock read followed by a read of another
leaf after recovery. A mismatch reports the seed, transaction index, address,
and expected and observed status/data in hexadecimal. Verification errors exit
nonzero. The profile accepts the shipped soc9 specification. Its recovery sequence
fills all four CPU read slots, powers down the slow partition, and completes a
debug APB read through a different splitter while CPU responses are stalled.
A second debug read contends for the CPU's splitter as CPU backpressure lifts.
The checker compares each master's responses in order, then checks the slow
register reset value after power-up. Shared-splitter forward progress under
indefinite backpressure is outside this scenario.

The interrupted-write scenario observes successful APB writes at the switched
register bank independently of AXI responses. It cuts power before and after a
destination write, checks isolation and reset readback across wake-up, and
reads the always-on bank while the slow clock is stopped. It also stops the
clock without removing power, waits for timeout, restarts the clock, and retries
the command. Address and data arrive in both orders. A write that returns SLVERR
can already have reached the destination, or can still execute on clock restart.
Retrying a non-idempotent command therefore requires device-specific evidence
of completion or a duplicate-suppression protocol. The example models logical
power and reset behavior with a normal register and a destination write counter.

The seeded return-path stress issues 64 four-slot CPU batches. Each batch
observes a younger fast read response waiting at the root while the older
slow partition has no response. Eight batches cut power at that point. The
others restart the slow clock after a seeded delay. The checker varies CPU
read and write response backpressure independently, compares each channel in
order, and checks concurrent debug reads and cross-master write readback.
The JSON report counts witnessed inverted batches, power cuts during those
inversions, and cycles of actual stalled read and write responses.
