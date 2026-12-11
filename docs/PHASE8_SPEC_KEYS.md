# Phase 8 spec keys: explicit physical hierarchy (`partitions:`)

Opt-in. Specs without `partitions:` produce byte-identical output to Phase 7C. `tests/test_phase8.py` checks this by SHA-256 for every earlier example.

## Top-level keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `partitions` | node, or a list of children | (none) | The physical hierarchy tree. A list is wrapped in an implicit root named `top_split`. |
| `partition_bus` | `fc` / `apb4` / `axi4lite` | `fc` | The default upstream boundary protocol for every node. |

## Node keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `name` | identifier | required | The splitter name. The module is `<chip>_split_<name>` in `rtl/<chip>_split_<name>.sv`. |
| `children` | list | required | A block name or a nested node, at any depth. A block name can be an instance, a family or a composite-array name; a family or array name means all of its instances. |
| `base`, `size` | int | derived | The aperture. If omitted, it is `[min child base, max child end)`. If given, every child must fit inside it (FC913). |
| `bus` | `fc` / `apb4` / `axi4lite` | `partition_bus` | The protocol of this node's upstream port (`up_*`). The parent's `dn_<name>_*` port uses the same protocol. |
| `pipe_stages` | 0..4 | 1 | Register slices on the request input and on the response output. Each hop adds `pipe_stages` cycles in each direction. |
| `ot` | 1..64 | sum of master OT | The most transactions in flight in this splitter (order FIFO + counter). |
| `relative_addr` | bool | false | If true, this splitter subtracts each child partition's base before forwarding, and the child decodes relative apertures. The default forwards the full address, so every level decodes absolute addresses with no offset surprises. Leaves always get a block-relative offset. |

## Behaviour

- **Decode.** Each splitter compares the address only against its immediate children's apertures. When no child matches, it answers DECERR (`2'b11`) from its order-FIFO head and touches no child. Across an APB4 boundary this becomes `pslverr`, which the parent turns into SLVERR.
- **Responses and leaves.** Responses return in order. Leaf children always use the internal `fc` bundle; the leaf bus, CDC and isolation stay in the stitched wrapper.
- **Master edge.** In `rtl/<chip>_fabric.sv` the master front-ends enforce the view and permissions:
  - RO, WO and NONE violations get SLVERR.
  - An address inside a block outside the master's view gets DECERR at the edge.
  - Everything else goes to the root splitter, including addresses that hit no block. Those get DECERR at the level that owns the hole.
- **Clock and standalone use.** Every splitter uses the fabric clock and reset. Each needs only `fc_soc_lib.sv` (plus `fc_p8_lib.sv` for an AXI4-Lite child) and lints cleanly on its own.
- **Outputs:**
  - `ir.json` has a `partitions` section, and each block gets a `split_path`.
  - `manifest.json` has `_splitters`: module, file, parent, children, `[base, end)`, bus, depth, pipe_stages and ot.
  - The viewer has a **Partitions** tab.
  - `topology.dot` and `topology.mmd` draw fabric -> root -> ... -> blocks.

## Findings

| Code | Severity | When |
|---|---|---|
| FC910 | error | A child names an unknown block. |
| FC911 | error | A block is assigned twice, or a partition name is duplicated. |
| FC912 | error | Sibling apertures overlap. |
| FC913 | error | A child is outside its parent's explicit `[base, base+size)`. |
| FC914 | error | Some enabled blocks are not covered by `partitions:`. |
| FC915 | warning | A partition has a single child (a degenerate splitter). |
| FC916 | error | Phase 8 only. Phase 9 narrows it to soft_reset, Q-channel and hierarchy: grouped (see docs/PHASE9_SPEC_KEYS.md). |
