# Phase 7A spec keys: bundle, security, firewall, timeouts, atomicity, shadow commit, broadcast

These keys are in `fabric_compiler/soc_schema.json` (`soc schema` prints them). Everything is opt-in. A spec that uses
none of them generates byte-identical RTL, IR, headers and docs to Phase 6, with one exception: memories with
`hw_port: true` now default to a non-tearing `atomicity` (see below), so soc16g's `wmem` changes behaviour on purpose.
The example that uses all of it is `examples/soc7a/soc7a.fab.yaml`.

## Widened master bundle: `bundle` (top level)

    bundle: {addr_width: 64, id_width: 4, user_width: 2}

- `addr_width`: `32` (default) or `64`. With 64, AXI4-Lite masters get 64-bit `awaddr`/`araddr`. The register fabric
  occupies one 4 GiB aperture per master, `masters.<m>.addr_hi` (default 0). Any other upper word is DECERR, which
  `on_deny` then maps.
- `id_width`, `user_width` (0..16): AXI4-Lite masters get `awid/arid`, `bid/rid` (echoed), `awuser/aruser`.
- AxPROT (`awprot/arprot`) ports appear on AXI4-Lite masters with `security_prot: true` (default true when the master
  reaches a secure or privileged block).
- AxSIZE is fixed at 3'b010 (32-bit) in the bundle. AxUSER is carried to the security stage but nothing consumes it
  yet.

The bundle is widened **once, at the master edge**. The adapter `fc_bus_axi4lite_sx` puts a sideband
`{user, id, size, prot, addr[63:32]}` above the 69-bit core bundle. The security stage consumes it right after the decode,
and leaves keep the 69-bit bundle. The 2 GHz core, the queues and the CDC FIFOs do not grow; only the master skid and
the L1/L2 decode skids of a master carry the extra bits (113 bits in soc7a).

## Security (MM-2): `require_secure`, `require_privileged`, `on_deny`

- On a block or sub-block: `require_secure: true` admits only AxPROT[1] = 0. `require_privileged: true` admits only
  AxPROT[0] = 1.
- On a view entry: `access: {cfg: {perm: RW, require_privileged: true}}` applies the requirement to that master only.
- Masters without AxPROT ports (APB, or `security_prot: false`) carry static `secure: true|false` and
  `privileged: true|false` (default `false`, fail closed). A master that reaches a secure or privileged block with
  neither ports nor static attributes is treated as non-secure and unprivileged: it is denied there and gets warning
  FC804. Set `secure: true` / `privileged: true` explicitly for a trusted master.
- The firewall and fault-capture CSR blocks always require secure + privileged access (Wave 1), whatever the spec
  says. Untrusted software can neither set lock bits nor read a faulting address.
- `on_deny` (top level default, per master override) sets the answer the error leaf gives that master for every
  fabric-generated denial (hole, permission, security, firewall, aperture):
  - `slverr` (default): keep the decode's code: DECERR for holes and the aperture, SLVERR for permission, security and
    the firewall.
  - `decerr`: every denial DECERR.
  - `raz_wi`: OKAY. Reads return 0 and writes are dropped, so the map cannot be probed.

The check is per (master, target) with constant vectors, one cycle after the decode (`m_sdeny`). A denied request is
sent to the error leaf, so it never reaches the block and keeps its place in the response order.

## Runtime firewall: `firewall` (top level) + `firewall: true` on blocks

    firewall: {base: 0x7000}
    blocks: [{name: keys, base: 0x1000, regs: 4, firewall: true}, ...]

The fabric gets a CSR block (fabric clock, always on): WLOCK @0 and RLOCK @4 (write-1-to-set; **only reset clears a
bit**), and INFO @8 (number of lockable blocks). Bit k locks the k-th lockable block in address order (C macros
`<M>_FW_BIT_<BLOCK>`, helper `<m>_fw_lock(wbits, rbits)`). A locked access is denied like a security failure. A master with `firewall_exempt: true` ignores
the locks. Typical use: boot firmware programs keys and fuses, then sets the lock until the next reset.

## Timeouts (FAB-7): `timeout_cycles`, `completion_timeout_cycles`, `fault_capture`

- `timeout_cycles` on a block, sub-block or memory wraps its leaf in `fc_leaf_timeout`, in the leaf's own clock. If the
  head request gets no response within that many leaf cycles, the master gets SLVERR with rdata 0. The leaf's late
  response is later drained and dropped. A request the leaf has not accepted by the deadline is answered locally, but
  it stays offered to the leaf, unchanged, until the leaf accepts it. Its response is then drained. At most 255
  responses are owed at any time, so the drain counter cannot wrap.
  Later transactions, to that leaf and to others, complete normally.
- `fault_capture: {base}` adds a CSR block. It holds STATUS @0 (bit0 VALID W1C, bit1 OVERFLOW W1C, bit2 WRITE, bits 15:8
  MASTER), ADDR @4 (global address) and COUNT @8. It drives the top-level outputs `fault_irq` (one-cycle pulse per fault),
  `fault_valid`, `fault_master`, `fault_write` and `fault_addr`. The first fault is kept until it is cleared; later ones set
  OVERFLOW and count.
- `masters.<m>.completion_timeout_cycles`: the master's own bus timeout, in fabric cycles. The compiler checks that
  every reachable leaf with a timeout answers in time, path latency included (FC811 error). It also checks that every
  reachable external region or HW-port memory has a timeout (FC812 warning).

## Memory atomicity (HW/SW): `atomicity`, `max_stall_cycles`

- `atomicity`: one of
  - `commit_on_last_word_only`: the default with `hw_port` and `commit_policy: on_last_word`.
  - `shadow`: the default with `explicit_flush`; it forces `explicit_flush`.
  - `allow_partial`: the Phase 6 behaviour (FC810 warning for multi-word entries).

  With the first two, the staging buffer is never flushed early. HW only ever reads whole entries, old or new. Writing a
  different entry while one is partly staged drops the partial bytes and sets ABANDONED (control word bit 30; write
  bit1 to clear). SW reads return committed data.
- `max_stall_cycles` (1..65535): under `hw_priority` or `sw_priority`, the losing side wins the next grant once it has waited
  this long. `hw_priority` without it gives FC809 (SW can starve forever).

## Shadow-commit register banks (REG-8): `shadow`, `shadow_commit`

    - name: cfg
      shadow_commit: COMMIT.GO
      registers:
        - {name: GAIN, offset: 0x0, shadow: true, fields: [{name: VALUE, lsb: 0, width: 16, sw: rw, hw: r}]}

Software writes and reads the shadow copy. Writing 1 to the commit field copies **every** shadow register of the block
to its live copy on one clock edge, and the hardware outputs (`<blk>_<REG>_<FIELD>_q`) come from the live copies. Use
`shadow: true` on the block to shadow every register except the commit register.

## Broadcast and multicast windows: `broadcast` on an array block

    - {name: pe, base: 0x10000, count: 4, stride: 0x300, broadcast: {base: 0x20000}, subblocks: [...]}

- The window is `[base, base + 2*W)`, where W is the stride rounded up to a power of two, and base must be 2W-aligned
  (FC806).
  - A **write** to `base + off` (off < stride) becomes one unicast write to `pe[k] + off` for every enabled k, issued one per
    cycle by `fc_bcast` at the master edge. Each one goes through the normal decode, permission, security, OT and
    ordering logic. The master gets **one** response, the OR of all of them.
  - A **read** of the window is SLVERR (write-only).
  - The mask sits at `base + W` (MASK_LO) and, for more than 32 instances, `base + W + 4` (MASK_HI). It is per master,
    resets to all ones, and a write with an empty mask is OKAY with no effect.
- Only masters with write access to the whole array get a window. 2..64 instances are allowed, all enabled (FC807). The
  window must not overlap a block (FC808).
- C: `<M>_<ARR>_BCAST_BASE`, `<M>_<ARR>_BCAST_ADDR(off)`, `<m>_<arr>_bcast_write(off, v)`, `<m>_<arr>_bcast_mask(m)`.
  Python: `BROADCAST`, `await bcast_write(bus, "pe", off, v)`, `await bcast_mask(bus, "pe", mask)`.
- `boot: {broadcast: true}` (default) makes the boot model count a broadcast as one master transaction.
- Cost: +1 cycle on that master's other requests. The fabric still performs N leaf writes, so the gain is in master
  issue slots and OT, not in leaf bandwidth.

## Findings

| code | severity | when |
|---|---|---|
| FC801 | error | blocks marked `firewall: true` but no top-level `firewall` |
| FC802 | error | a firewall with 0 or more than 32 lockable blocks, or one that locks itself |
| FC803 | error | `security_prot` on a master without AxPROT (APB) |
| FC804 | warning | a master reaches secure/privileged blocks without AxPROT or static attributes (trusted) |
| FC805 | warning | `fault_capture` without any `timeout_cycles` |
| FC806 | error | broadcast window not aligned to its size |
| FC807 | error | broadcast array with fewer than 2 or more than 64 instances, or with disabled instances |
| FC808 | error | broadcast window overlaps a block |
| FC809 | warning | `hw_priority` without `max_stall_cycles` |
| FC810 | warning/error | `allow_partial` on multi-word HW-port entries (warning); atomicity incompatible with `commit_policy` (error) |
| FC811 | error | a reachable leaf's timeout plus path latency exceeds the master's `completion_timeout_cycles` |
| FC812 | warning | a master with a completion timeout reaches an external region or HW-port memory without `timeout_cycles` |

FC700-FC706 remain the SystemRDL importer's codes.
