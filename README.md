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
- **Pre-RTL performance and timing model.** Strata calculates the latency of each path, the bottleneck and the timing slack.
- **Offline HTML viewer.** One HTML file shows the topology, address maps, performance and power domains. It needs no network.
- **CLI and MCP server.** Every command prints JSON. Agents can use the same commands through the Model Context Protocol (MCP).

## Quick Start

1. Install the Python dependencies.

       python3 -m venv --system-site-packages .venv
       .venv/bin/pip install jsonschema pytest pyyaml systemrdl-compiler

2. Build a fabric and open the viewer.

       bin/fabric soc compile examples/soc9/soc9.fab.yaml -o gen/soc9 --lint --json
       bin/fabric viewer examples/soc9/soc9.fab.yaml -o gen/soc9/viewer.html
       xdg-open gen/soc9/viewer.html

3. Run the test suite.

       .venv/bin/python -m pytest -q

The `--lint` option and the simulation tests need the OSS CAD Suite (Verilator and Icarus Verilog).
Set `FC_EDA_BIN` to its `bin` folder. The default is `/workspace/eda/oss-cad-suite/bin`.
The viewer and the MCP server need no third-party packages.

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
| [soc16g](examples/soc16g) | A 16-block grouped hierarchy. It is the 2 GHz OpenROAD test case. |
| [soc64](examples/soc64) | A 64-block full chip with SystemRDL blocks and a viewer preview. |
| [soc7a](examples/soc7a) | Security and firewall, leaf timeouts, fault capture and broadcast windows. |
| [soc7b](examples/soc7b) | Strict write ordering, a fence register, 3-FF CDC, a ratio bridge and DFT hooks. |
| [soc7c](examples/soc7c) | Soft reset with drain, warm-sticky fields, SECDED memories and dual-port memories. |
| [soc8](examples/soc8) | Six blocks behind three hierarchies, with one standalone splitter per partition. |
| [soc9](examples/soc9) | Partition CDC, power isolation and timeout, stamp-once tiles, security and strict ordering. |
| [acc16](examples/acc16) | A 16-tile accelerator spec with an ASAP7 floorplan. |
| [acc64h](examples/acc64h) | A 64-tile accelerator spec with an ASAP7 floorplan. |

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

- **Tests.** The suite has 424 pytest tests. All of them pass.
- **Lint.** Verilator `-Wall` gives 0 warnings on every example fabric. It also gives 0 warnings on each splitter module alone.
- **Simulation.** Icarus Verilog runs a testbench for each example. The `soc9` testbench passes 47 of 47 checks.
- **Compatibility.** A new phase must not change the output of older specs. Tests compare the SHA-256 hash of every generated file.
- **ASIC timing.** OpenROAD runs on the ASAP7 7 nm library.
  - `acc16` meets 2 GHz register-to-register timing with +3.45 ps of slack.
  - `acc64h` does not meet 2 GHz yet. Its best result is -11.35 ps (1955.6 MHz).
  - The grouped `soc16g` core reaches 1041 MHz on all paths after global routing (1370 MHz register to register). It does not meet 2 GHz.
  - OpenROAD has not run on the Phase 7, 8 or 9 modules yet.

Each phase has a results file. Most phases also have a spec-key file.

| Phase | Results | Spec keys |
|---|---|---|
| 0 and 1 | [SPIKE_RESULTS.md](SPIKE_RESULTS.md), [SPIKE_RESULTS_v2.md](SPIKE_RESULTS_v2.md), [ASIC_2GHZ_RESULTS.md](ASIC_2GHZ_RESULTS.md) | |
| 2 to 5B | [PHASE2](PHASE2_RESULTS.md), [PHASE3](PHASE3_RESULTS.md), [PHASE4](PHASE4_RESULTS.md), [PHASE5A](PHASE5A_RESULTS.md), [PHASE5B](PHASE5B_RESULTS.md) | |
| 6 | [PHASE6_RESULTS.md](PHASE6_RESULTS.md) | [PHASE6_SPEC_KEYS.md](docs/PHASE6_SPEC_KEYS.md) |
| 7A | [PHASE7A_RESULTS.md](PHASE7A_RESULTS.md) | [PHASE7A_SPEC_KEYS.md](docs/PHASE7A_SPEC_KEYS.md) |
| 7B | [PHASE7B_RESULTS.md](PHASE7B_RESULTS.md) | [PHASE7B_SPEC_KEYS.md](docs/PHASE7B_SPEC_KEYS.md) |
| 7C | [PHASE7C_RESULTS.md](PHASE7C_RESULTS.md) | [PHASE7C_SPEC_KEYS.md](docs/PHASE7C_SPEC_KEYS.md) |
| 8 | [PHASE8_RESULTS.md](PHASE8_RESULTS.md) | [PHASE8_SPEC_KEYS.md](docs/PHASE8_SPEC_KEYS.md) |
| 9 | [PHASE9_RESULTS.md](PHASE9_RESULTS.md) | [PHASE9_SPEC_KEYS.md](docs/PHASE9_SPEC_KEYS.md) |

Known limits:

- A partition with its own clock, power domain or timeout must use the internal `fc` boundary bus.
- `partitions:` does not work with `soft_reset`, Q-Channel or `hierarchy: grouped`. Strata reports finding FC916.
- The pre-RTL timing check (FC403) models the flat core. It does not model each splitter yet.

## License

Strata is licensed under the Apache License 2.0. See [LICENSE](LICENSE).
