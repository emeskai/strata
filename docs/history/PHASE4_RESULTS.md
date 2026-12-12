# Phase 4 results: MCP server, offline viewer, diagrams, agent skill doc

Branch `feat/phase4-mcp-viewer`, merged into local `main`. Nothing has been pushed or published. There is still no license file and the name is a placeholder.
All examples are generic and written from scratch.

## 1. MCP server (AGT-5)

- `fabric_compiler/mcp_server.py` and `fabric mcp`: MCP over stdio (JSON-RPC 2.0, one message per line). It has **zero third-party dependencies**; the `mcp` Python package isn't installed, and the protocol surface needed is small. It implements `initialize` (negotiates 2025-06-18, 2025-03-26 and 2024-11-05), `notifications/*`, `ping`, `tools/list` and `tools/call`. Error codes: -32700 parse, -32600 invalid request, -32601 unknown method, -32602 unknown tool or bad arguments. A tool-level failure returns `isError: true` and never kills the server.
- **10 tools:** `fabric_validate`, `fabric_compile` (`dry_run`, `variant`, `allow_override`, `baseline`, `lint`), `fabric_query`, `fabric_perf` (`sweep`, `what_if`), `fabric_diff` (IR or spec inputs, `review` for the classified semantic review), `fabric_explain`, `fabric_rdl_import`, `fabric_schema`, `fabric_variants` and `fabric_export_viewer`. Each tool runs `cli.main([... '--json'])` in-process, so `structuredContent` **equals the CLI JSON**. The tests assert this for validate, query, explain, perf and variants on both soc4 and soc64.
- **Measured over stdio on soc64:** initialize 0.10 s (process start), validate 0.10 s, perf 0.06 s, query (address decode) 0.04 s, compile dry-run 0.13 s.

## 2. Offline HTML viewer (VIS-1 to VIS-10) and diagrams (VIS-8)

- `fabric_compiler/viewer.py` and `viewer_template.html` (inline CSS and vanilla JS, no libraries). Run it with `fabric viewer SPEC -o v.html [--compare OTHER|ir.json] [--compare-variant V] [--sweep K=..] [--dot F] [--mermaid F]`. `fabric soc compile` now also emits `viewer.html`, `topology.dot` and `topology.mmd`, and they are in the manifest.
- **Offline (VIS-1):** one file with the model embedded as JSON (`<`, `>` and `&` escaped). `external_refs()` scans for script src, link href, img, iframe, @import, url(http), fetch, XHR, WebSocket, sendBeacon and any URL. The only allowed match is the SVG namespace string `http://www.w3.org/2000/svg`, an identifier for `createElementNS` that is never fetched. Result: **0 external refs** for soc4 and soc64. The file also sets the CSP `default-src 'none'`, so the browser itself would block any network access.
- **Five tabs:** Topology (pan and zoom, arrays collapsed by default with click-to-expand, inspector showing explain, binding constraint, stages, domains and registers); Address maps (reachability matrix, master pills, name or hex search with DECERR hole decode, bitfield diagrams); Performance (bottleneck banner and explain, boot vs budget, master cards, 5-metric heatmap with path breakdown, resource utilisation); Power domains (diagram and table: isolation safe-error or clamp, clock gate, retention, wake paths, no-wake shadow); What-if & diff (declared variants are embedded automatically, plus `--compare` and `--sweep`; side-by-side metric deltas, ABI breaking or compatible, reachability widened or narrowed, power, frozen overrides).
- **Semantic review (AGT-10, VIS-7):** `viewer.semantic_review()`, also exposed as MCP `fabric_diff review:true`.
- **Samples:** `examples/soc4/viewer_preview.html` (95 KB; variants `lite` and `bad_secure_move`) and `examples/soc64/viewer_preview.html` (≈300 KB; variant `half` and a dma OT sweep). Diagrams: `examples/soc4/topology.{dot,mmd}` and `examples/soc64/topology.{dot,mmd}`.
- **Speed (VIS-10), soc64 (67 blocks, 4 masters, 233 paths):** viewer build 0.13–0.16 s, `fabric viewer` wall time 0.30–0.33 s (5 runs), full `soc compile` including the viewer 0.30–0.33 s, and with Verilator lint 1.78 s.
- **Browser check:** google-chrome was already installed and runs headless. A built-in `#selftest` drives every tab and interaction: all master, family and instance inspectors, array expand and collapse, zoom, every master's map, register expand, hex decode of a hit and a hole, name search, every heatmap metric, path breakdowns and every compare. **soc4: 91 steps, soc64: 96 steps, 0 JS errors.** This runs as a pytest test.
- **Screenshots (1600×1000, headless Chrome):** `docs/screenshots/soc64_{topology,addr,perf,power,diff}.png`.

## 3. Docs (AGT-8)

`docs/AGENT_SKILL.md` covers the agent loop, the CLI and MCP reference, finding-code families, frozen-override and review rules. `README.md` was rewritten with an overview, install, quickstart, CLI, MCP, viewer and links to every phase report.

## 4. Fixes along the way

- **AGT-6 / ITER-7 bug:** `write_all` rewrote `manifest.json` on every SoC recompile (two different manifests fought). It now keeps the SoC manifest, so recompiling unchanged input writes nothing (tested).

## 5. Tests

- 116 existing tests plus **18 new Phase 4 tests** (`tests/test_phase4.py`): MCP initialize and version negotiation, tools/list schemas, protocol errors, CLI and MCP JSON equality on soc4 and soc64, address query, perf sweep, what-if, compile dry-run, variant and allow_override, diff and review, schema, RDL import, export_viewer; viewer offline scan and CSP, embedded model and collapsed arrays, determinism, compare via spec, IR and variant plus sweep, frozen-override review, a leak-detector negative test, DOT and Mermaid structure, compile emitting the viewer idempotently, soc64 speed, and the headless browser self-test for soc4 and soc64.
- **Full suite: 134 passed in 154.6 s** (116 existing + 18 new) on the feature branch, and again on `main` after the merge.

## 6. P0 checklist against design doc draft 3 (94 P0 items)

**52 done, 24 partial, 18 missing.** "Build everything" is **not finished**. Phase 4 completes the agent and visual surface (all AGT and VIS P0s). Large P0 groups are still missing: interrupts (IRQ), PMU counters, rich register semantics (REG-2 to REG-6), memory windows and external regions, discovery ROM, Q-channel and wake-latency checks, RTL perf monitors, the TLM model and dependency-graph incremental builds.

| ID | Status | Notes |
|---|---|---|
| FAB-1 | 🟡 partial | Instance arrays and per-block clock/power placement in the SoC spec. Grouped hierarchy (sub-fabrics) exists only in the Phase 1 ASIC profile; the SoC core is still one flat decode/arbiter/response mux. |
| FAB-2 | 🟡 partial | AXI4-Lite and APB4 masters, APB4 leaves, isolation and CDC bridges inserted automatically, behind a pluggable bus registry. No full AXI4 (bursts/IDs) yet. |
| FAB-3 | 🟡 partial | Link stages from floorplan distance (SoC and ASIC); hub tree pipelining in the ASIC profile. The flat SoC core flags FC403 instead of pipelining its decode and response mux. |
| FAB-4 | ✅ done | OT depth per master, or auto from Little's law (ot_depth: auto). |
| FAB-5 | ✅ done | Async Gray-code FIFOs plus SDC wherever a block's clock group differs from the fabric's. |
| FAB-6 | ✅ done | Sparse, non-power-of-2 regions per master view. |
| FAB-7 | 🟡 partial | DECERR for holes and SLVERR from leaves and isolation. The per-leaf timeout exists only in the Phase 0 path, not in the SoC core. |
| FAB-8 | ✅ done | frozen: true on blocks and masters, plus a baseline IR check (FC601/FC604). |
| FAB-9 | ✅ done | perf.json, explain.json, per-master docs and the viewer. |
| MM-1 | 🟡 partial | Per-master base, visibility and holes. No aliases. |
| MM-2 | 🟡 partial | RW/RO/WO/NONE at block and region level. No secure/non-secure or privilege. |
| MM-4 | ✅ done | Per-master C headers, Python models and Markdown docs. |
| MM-5 | ✅ done | Overlap and alignment checks in every view (no aliases to resolve yet). |
| MM-6 | 🟡 partial | Reachability matrix generated (query, viewer). Changes are classed widened/narrowed in the semantic review. There is no separate 'declared intent' file to diff against. |
| MM-7 | 🟡 partial | Permission enforcement generated into the decode, with SVA properties. No formal run (no SymbiYosys proof in CI). |
| MM-8 | ✅ done | DMA is a first-class master with its own view (soc64 dma). |
| REG-1 | 🟡 partial | Access types imported from SystemRDL into the IR, headers and models. The RTL side effects (W1C/W1S/RC/...) are not generated yet. |
| REG-2 | ❌ missing | Write-once and lock-protected fields. |
| REG-3 | ❌ missing | Hardware-writable fields with declared precedence. |
| REG-4 | ❌ missing | Enums in every output language. |
| REG-5 | ❌ missing | Atomic wide reads and snapshot. |
| REG-6 | ❌ missing | Doorbell and mailbox registers. |
| STR-1 | 🟡 partial | RDL regfiles are flattened on import. No nested groups in the generated RTL. |
| STR-2 | ✅ done | Strided arrays with explicit stride. |
| STR-3 | ✅ done | count/stride instance arrays (soc64: 2×32 tiles). |
| STR-4 | ❌ missing | Memory windows (the RDL importer rejects mem: FC702). |
| STR-5 | ❌ missing | External pass-through regions with declared OT. |
| VAR-1 | 🟡 partial | Counts, bases and disabled blocks per variant. No parameterised widths or optional fields. |
| VAR-2 | ✅ done | Variant overlays validated against the schema, with frozen guardrails. |
| VAR-3 | ❌ missing | Discovery ID/version/parameter ROM. |
| VAR-4 | 🟡 partial | Per-variant headers. No shared driver API keyed off discovery. |
| VAR-5 | ✅ done | Phase 4 semantic review classes ABI changes as breaking or compatible (viewer, MCP fabric_diff review). Not yet gated in a CI. |
| IRQ-1 | ❌ missing |  |
| IRQ-2 | ❌ missing |  |
| IRQ-3 | ❌ missing |  |
| IRQ-4 | ❌ missing |  |
| PMU-1 | ❌ missing |  |
| PMU-2 | ❌ missing |  |
| PWR-1 | ✅ done | Power domain per block; fabric partitioned with isolation at the boundary. |
| PWR-2 | ✅ done | Bounded error or clamp response to off domains, simulated without hangs (Phase 2). |
| PWR-3 | 🟡 partial | Retention declared per domain (register list), shown in the IR and viewer. Not per register class in the generated software views. |
| PWR-4 | 🟡 partial | wake list and no_wake_shadow declared and modelled. The always-on shadow RTL is not generated. |
| PWR-5 | ❌ missing | Q-channel handshake. |
| PWR-6 | ❌ missing | Wake latency vs master timeout check. |
| CLK-1 | ✅ done | Clock and reset per block and fabric segment. |
| OUT-1 | ✅ done | Fabric, decode, bridges, CDC, isolation and register leaves (simple semantics; see REG-1). |
| OUT-2 | ✅ done | C headers per master view and per variant compile. |
| OUT-3 | ✅ done | Python model plus cocotb accessor. |
| OUT-4 | 🟡 partial | SVA for decode, reachability and isolation. Access-semantics properties are limited. |
| OUT-5 | ✅ done | Markdown per master view, plus the HTML viewer (Phase 4). |
| PERF-1 | 🟡 partial | Analytical model (Little's law, M/D/1, M/M/1 p99). No discrete-event TLM model yet. |
| PERF-2 | ✅ done | Per-master rate, read mix and target distribution. |
| PERF-3 | 🟡 partial | Boot sequence profile. No polling-loop or ISR profiles. |
| PERF-4 | ✅ done | Mean, p99, throughput, OT occupancy and arbitration waits per path. |
| PERF-5 | 🟡 partial | In-order HOL behind slow and CDC leaves. Power-domain wake latency is not modelled. |
| PERF-6 | ✅ done | Bottleneck component, constraint and explain. |
| PERF-7 | ✅ done | --sweep over any spec key, no RTL emitted (OT, distances, clocks, arbitration via --set). |
| PERF-8 | ✅ done | boot_us / p99_ns budgets (FC501). The CLI exits non-zero on violation. |
| PERF-9 | ❌ missing | RTL performance monitors. |
| PERF-10 | 🟡 partial | Unloaded latency checked against Icarus simulation in tests. No counter-based correlation. |
| ITER-1 | ✅ done | soc64 compile 0.30 s, 1.78 s with Verilator lint (60 s budget). |
| ITER-2 | ✅ done | Full regeneration is already < 1 s, so a single change is too. |
| ITER-3 | ✅ done | One sweep point is about 0.1 s. |
| ITER-4 | 🟡 partial | Content-hash writes (unchanged files are not rewritten). No per-block compute cache. |
| ITER-5 | ❌ missing | Dependency-graph incremental and parallel regeneration. |
| ITER-6 | 🟡 partial | Perf, query and explain build the in-memory model without emitting RTL. No persistent model across runs. |
| ITER-7 | ✅ done | Byte-stable outputs, tested; Phase 4 fixed the manifest rewrite churn. |
| ITER-8 | 🟡 partial | Speed assertions in pytest (soc64 compile and viewer). No CI exists (nothing pushed). |
| ITER-9 | 🟡 partial | Outer OpenROAD/nextpnr loop feeding calibration exists for the Phase 0/ASIC paths, not wired to the SoC path. |
| AGT-1 | ✅ done |  |
| AGT-2 | ✅ done | fabric schema --soc |
| AGT-3 | ✅ done |  |
| AGT-4 | ✅ done |  |
| AGT-5 | ✅ done | Phase 4: fabric mcp, 10 tools, same JSON as the CLI (tested). |
| AGT-6 | ✅ done | Viewer byte-identical across runs; recompiles write nothing. |
| AGT-7 | ✅ done |  |
| AGT-8 | ✅ done | Phase 4: docs/AGENT_SKILL.md plus the soc4 and soc64 examples. |
| AGT-9 | ✅ done |  |
| AGT-10 | ✅ done | Phase 4: semantic review covering ABI, reachability, perf, power and frozen. |
| VIS-1 | ✅ done | One file, no external references (checked), CSP default-src 'none'. |
| VIS-2 | ✅ done |  |
| VIS-3 | ✅ done |  |
| VIS-4 | ✅ done |  |
| VIS-5 | ✅ done | Variants embedded automatically, plus --compare and --sweep. |
| VIS-6 | ✅ done |  |
| VIS-7 | ✅ done |  |
| VIS-8 | ✅ done | topology.dot and topology.mmd. |
| VIS-9 | ✅ done | ir.json |
| VIS-10 | ✅ done | Arrays collapsed by default. soc64 viewer generated in 0.13 s and drawn in the headless self-test with no errors. |
| PROC-1 | ✅ done |  |
| PROC-2 | ✅ done |  |
| PROC-3 | ✅ done | systemrdl-compiler |
| PROC-5 | 🟡 partial | Compat diff exists; no CI. |
| PROC-6 | ✅ done |  |

## 7. Honest remaining gaps (beyond the checklist)

1. **2 GHz on the SoC core:** the calibrated model still flags FC403 on soc64's flat decode, arbiter and response mux. The Phase 1 grouped hierarchy closes timing only in the ASIC profile (acc64h at −0.69 ps). Porting it into the SoC core, then running OpenROAD on soc64, is the biggest RTL job left.
2. **Area:** per-block request/response FIFOs are sized to the global order depth (Phase 3 gap). Most of soc64's ≈95k µm² comes from that.
3. **Loaded perf numbers** (queueing, p99, HOL) are analytic and not yet checked against simulation. Only unloaded latency is.
4. **Viewer limits:** it doesn't yet show per-instance link stages for every array member at a glance (they appear on expand and in the inspector). It has no field-level permissions (MM-3 is P1). It is checked in headless Chrome only, not Firefox or Safari.
5. **MCP:** stdio only (no HTTP transport), tools only (no resources or prompts). Tool calls run serially in one process.
6. **No CI:** the speed and compat gates (ITER-8, PROC-5) are pytest assertions, because nothing is pushed anywhere.

## 8. Open decisions

- **Name** (placeholder `fabric-compiler`)
- **License** (none yet; the doc recommends Apache-2.0)
- **Standalone vs inside ZenChip** (standalone layout for now; the doc recommends standalone)
- **First bus** (AXI4-Lite masters and APB4 leaves behind the bus registry as placeholders)
- **Data-plane scope** (PERF-14 is P2; not started)
- **Next priority** among the missing P0 groups. My recommendation: IRQ, REG-2 to REG-6 and discovery first, since software depends on them; then porting the grouped hierarchy into the SoC core for 2 GHz.
