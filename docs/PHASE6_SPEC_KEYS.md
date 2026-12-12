# Phase 6 spec keys: `hierarchy`, `rw_policy`, `hw_port`, `hw_sw_priority`

These keys are in `fabric_compiler/soc_schema.json` (`soc schema` prints them). The example that uses all
four is `examples/soc16g/soc16g.fab.yaml`.

## `hierarchy` (top level): `auto` | `flat` | `grouped`, default `auto`

How the SoC core between the master front-ends and the leaf bridges is built.

- **flat**: one registered decode per master (every window compared in one cycle), an N-way arbiter, and a
  (T+1):1 response mux. Lowest latency. On large fabrics it misses 2 GHz: the model flags FC403 on soc64's
  decode, arbiter and response-mux segments.
- **grouped**: leaves are packed in address order into groups of at most 4. The error leaf joins the first
  group, and the sub-blocks of one composite-array instance always stay in the same group. The groups hang
  off a balanced tree of at most 4-ary `fc_tnode`s (fc_p6_lib.sv). Each node has an fc_skid input cut, a
  one-hot child select from 2 path bits, an order FIFO of child indices and an fc_skid response cut.
  Each master gets a **two-level registered decode**:
  - **L1**: parallel range compares of the address against each top-level bucket (a plain window or a
    whole array). For arrays it also computes the instance index: a bit slice for a power-of-2 stride,
    otherwise an exact multiply-by-reciprocal. When the base is 2^tz-aligned, that multiply is a narrow
    modular subtract plus a tiny constant ROM. There is no divider.
  - **L2**: inside the hit bucket, a one-hot AND-OR select of the window, or for an array the common
    sub-block inside the PE (narrow compare on the in-instance offset, then an instance x sub-block target
    ROM). L2 produces the target, the path bits, the leaf offset and DECERR/SLVERR.

  Permissions, DECERR/SLVERR, OT limits, CDC, isolation, Q-channel, IRQ, PMU and perf monitors behave as in
  the flat core. The soc4/soc5/soc6 testbenches pass unchanged on `hierarchy=grouped`. The cost is
  latency: **+2 decode cycles + 2 per tree level** (request + response) on every access, plus
  head-of-line blocking inside a node (a throughput cost, not a correctness one).
- **auto**: grouped if the flat core misses the fabric clock in the pre-RTL delay model, otherwise flat.
  soc64 and soc16g come out grouped. soc4 and soc5 also come out grouped by ~5 ps of model margin, so their
  specs pin `hierarchy: flat` to keep the 7-cycle access latency (see history/PHASE6_RESULTS.md).

`soc explain` reports the choice and its stages: `hierarchy.mode`, `hierarchy.tree`, `hierarchy.group.<i>`,
`array.<name>` (index method), `decode.<master>.l1` and `decode.<master>.l2`. FC403 is computed on the grouped
segments (decode_l1, decode_l2, arbiter, tree_node, resp_return). `perf` adds `hier_decode`, `tree_req` and
`tree_resp` to the latency components.

## `rw_policy` (top level, and per AXI4-Lite master): `write_first` | `read_first`, default `write_first`

When AW+W and AR are both valid in the same cycle on an AXI4-Lite master, this sets which one goes first.
The loser is **owed the next slot**, so neither direction can starve. Requests are never dropped. The
front-end accepts at most OT requests and returns responses in acceptance order on one stream.

Why it lives at the master front-end and not on the memory: AW/W and AR only meet in the same cycle at an
AXI front-end. A memory's coalescer sees one ordered request stream, so a memory-level same-cycle policy
would never fire. Inside the memory, the ordering rules below make reads see every earlier write.

Caveat: responses come back in acceptance order. A master that holds RREADY low until it sees BVALID, for
a read accepted before that write, would deadlock. AXI4-Lite masters must not make R depend on B.

## Memories: read/write conflict resolution (always on)

`fc_mem_coalesce` (fc_p5_lib.sv) is pipelined for 2 GHz:

    in skid -> A: reciprocal entry index -> B: one-hot / byte mask / pre-decode -> D: decide -> X: apply

D only decides, using narrow state. X applies the wide datapath from flop-driven action bits, and the
SRAM read return is registered first.

- **Single-port safe:** at most one SRAM access per cycle (`mem_wr_en` and `mem_rd_en` are never both high).
  A simulation `$error` checks this, and every stress TB counts collisions (always 0).
- **RAW:** a read of the entry that is dirty in the staging buffer flushes it first, including partial-word
  writes. A write to the cached read entry updates the cache in place (write-update).
- **WAR:** a read is serviced, from the cache or an SRAM fill, before any later write in stream order
  touches the SRAM. The cache never returns stale data, because a write either updates it or, from the HW
  side, invalidates it.
- Commit policies are unchanged (`on_last_word`, `explicit_flush`, `always_rmw`, `write_through`).

## `hw_port` (memory): boolean, default false

Adds an entry-wide hardware port to the memory window:

| port | dir | meaning |
|---|---|---|
| `<mem>_hw_req_valid` / `_ready` | in / out | request handshake (backpressure from the fabric side) |
| `<mem>_hw_req_write` | in | 1 = write, 0 = read |
| `<mem>_hw_req_addr[IW-1:0]` | in | entry index |
| `<mem>_hw_req_wdata[W-1:0]`, `_wstrb[ceil(W/8)-1:0]` | in | write data and byte strobes |
| `<mem>_hw_resp_valid` / `_ready` | out / in | read-response handshake (the HW side may backpressure) |
| `<mem>_hw_resp_rdata[W-1:0]` | out | read data |

Rules:
- HW and SW share the one SRAM port, so there is still **at most one access per cycle**.
- A HW access to the entry that SW has dirty in staging **flushes it first**, and HW waits (backpressured)
  until it has.
- A **HW write invalidates** SW's read cache if it caches that entry.
- HW writes are posted. HW reads return one beat each.
- Only one SRAM read is outstanding at a time across HW and SW, which caps HW read throughput (caveat).
- Both interfaces can be backpressured: SW via `req_ready` and `resp_ready`, HW via `hw_req_ready` and
  `hw_resp_ready`. A stalled HW response blocks only HW reads, and a stalled SW response blocks only SW.

## `hw_sw_priority` (memory): `hw_priority` (default) | `sw_priority` | `round_robin`

Who wins the SRAM port when HW and SW can both proceed in the same cycle. `hw_priority` and
`sw_priority` are strict, so the other side can starve under continuous traffic, by design.
`round_robin` alternates, so neither side starves. `tests/sim/tb_mem_hwsw.sv` checks the rule on every
contended cycle.
