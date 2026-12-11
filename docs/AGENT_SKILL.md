# fabric-compiler: agent skill (AGT-8)

How an AI agent should drive this tool. Everything here works offline on the local machine.

## 1. The loop

1. **Author or edit a spec**: a YAML file validated by a published JSON Schema (`fabric schema --soc`). Start from an example:
   - `examples/soc4/soc4.fab.yaml`: 3 masters, 2 async clocks, 2 switchable power domains, variants (`lite`, `bad_secure_move`).
   - `examples/soc64/soc64.fab.yaml`: 4 masters, 64 tiles, SystemRDL blocks, floorplan distances, traffic, boot, budgets.
2. **Validate**: `fabric soc validate SPEC --json`. Fix every `error` finding. Read `warning` findings.
3. **Tune without RTL**: `fabric soc perf SPEC --json`, `fabric soc perf SPEC --sweep masters.dma.ot_depth=2,4,8 --json`, `fabric soc explain SPEC --item ot_depth --json`.
4. **Dry run**: `fabric soc compile SPEC -o OUT --dry-run --json` lists every file with `new|changed|unchanged`. Nothing is written.
5. **Compile**: `fabric soc compile SPEC -o OUT --lint --json`. Recompiling unchanged input rewrites nothing (`written: []`).
6. **Review**: `fabric diff OLD/ir.json NEW/ir.json --json`, or use the MCP `fabric_diff` tool with `review: true` for the classified review. Then open `OUT/viewer.html` (What-if & diff tab).

## 2. CLI (every command takes `--json` and prints exactly one JSON object)

| Command | Use it for |
|---|---|
| `fabric soc validate SPEC [--variant V] [--set K=V]` | schema + semantic checks |
| `fabric soc compile SPEC -o DIR [--dry-run] [--variant V] [--allow-override] [--baseline ir.json] [--lint]` | RTL, SVA, SDC, C headers, Python/cocotb, docs, IR, perf, explain, viewer.html, topology.dot/.mmd |
| `fabric query SPEC --what blocks|registers|reach|paths|bottleneck|addr|masters [--master M] [--block B] [--addr 0x..]` | answer questions about the compiled model |
| `fabric soc perf SPEC [--sweep K=V1,V2]` / `fabric soc what-if SPEC --sweep ...` | performance model and sweeps (no RTL) |
| `fabric soc explain SPEC [--item PREFIX]` | why each OT depth, stage, link, bridge, CDC, and the bottleneck |
| `fabric diff A/ir.json B/ir.json` | semantic diff |
| `fabric rdl-import FILE.rdl [--top NAME]` | SystemRDL 2.0 to schema-valid registers |
| `fabric variants SPEC`, `fabric schema --soc` | discovery |
| `fabric viewer SPEC -o v.html [--compare OTHER] [--compare-variant V] [--sweep ...] [--dot f.dot] [--mermaid f.mmd]` | offline HTML viewer and diagrams |
| `fabric mcp` | MCP server over stdio |

Exit code: 0 when `ok` is true, 1 when the spec has errors, 2 on usage errors.

## 3. MCP (AGT-5)

Register the server as a stdio command: `/path/to/fabric-compiler/bin/fabric mcp` (JSON-RPC 2.0, newline-delimited, protocol 2025-06-18; it also accepts 2025-03-26 and 2024-11-05).

Tools: `fabric_validate`, `fabric_compile`, `fabric_query`, `fabric_perf`, `fabric_diff`, `fabric_explain`, `fabric_rdl_import`, `fabric_schema`, `fabric_variants`, `fabric_export_viewer`.
Each tool runs the CLI code path, so `structuredContent` equals what `--json` prints (tests check this). `isError: true` means a tool-level problem, such as a missing argument or a nonexistent file. A spec with errors still returns `isError: false` with `ok: false` and findings. Check `ok`.

Example call:

    {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"fabric_query","arguments":{"spec":"examples/soc4/soc4.fab.yaml","what":"addr","master":"mcu","addr":"0x11004"}}}

## 4. Findings (AGT-3)

Every finding is `{code, severity, path, message, fix, source}`. `path` is a JSON pointer into the spec. Apply `fix` when it is unambiguous. Codes are stable:

- `FC0xx`: parse and usage errors. `FC1xx`: schema and static checks (overlap FC107/FC130, unknown names FC104/FC105/FC110, bus limits FC108/FC109, unreachable master FC113, register problems FC115 to FC119).
- `FC2xx`: timing infeasible or marginal. `FC3xx`/`FC5xx`: perf budgets violated, saturated resources, and OT too shallow (FC501 to FC503).
- `FC4xx`: generator, area and pipelining (FC401 lint, FC402 area budget, FC403 segment over the period budget).
- `FC6xx`: variants and frozen items (FC601 frozen change without `--allow-override`, FC604 baseline mismatch).
- `FC7xx`: SystemRDL import.

## 5. Rules agents must follow

- **Frozen items (AGT-9):** a block or master with `frozen: true` must not change. If a change is genuinely required, the human must approve it. Then pass `--allow-override`; the override is recorded in `ir.json` and shows in every diff. Never pass `--allow-override` on your own initiative.
- **Review semantic diffs, not YAML:** in `fabric_diff review:true`, block on `abi` entries with `breaking: true`, `reachability` entries of kind `widened` (a new access path needs security review), any `frozen_overrides`, and `power` changes. Quote the `perf.delta` for any tuning claim.
- **Use the model before RTL:** sweep with `fabric soc perf --sweep` and cite `explain` (binding constraint) when proposing OT depths or stages.
- **Outputs are deterministic:** if a recompile of unchanged input reports anything in `written`, that is a bug. Report it.
- **The viewer is offline:** `viewer.html` is safe to open for private designs. Do not upload it anywhere.
