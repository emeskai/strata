# Phase 7A results: bundle + security, timeouts, atomicity + shadow commit, broadcast + starvation bounds

Branch `feat/phase7a-safety-bundle-broadcast` (off `main` @ `70b7e35`), merged --no-ff into local `main`. Nothing pushed, no
license file, nothing taken from any private repository. Spec keys: [docs/PHASE7A_SPEC_KEYS.md](docs/PHASE7A_SPEC_KEYS.md).
Example: `examples/soc7a/soc7a.fab.yaml` (3 masters: AXI cpu with 64-bit address, AxPROT, ID and USER; AXI dma with
raz_wi; APB dbg, non-secure and unprivileged; 11 blocks + a pe[0..3] composite array + a 100-bit HW/SW memory).

## Summary

| Feature | Status | Icarus evidence (all 0 errors) |
|---|---|---|
| 1. Widened bundle + MM-2 security (AxPROT, secure/privileged blocks and view entries, on_deny slverr/decerr/raz_wi, 64-bit aperture, lock-until-reset firewall) | done | tb_soc7a SEC: 148 checks x 2 cores (grouped, flat) |
| 2. FAB-7 per-leaf timeouts + fault capture + completion-timeout check | done | tb_soc7a TO: 27 checks x 2 cores |
| 3. Memory entry atomicity + REG-8 shadow-commit banks | done | tb_mem_atomic: 37 / 49 / 39 / 51 checks (100/192-bit x last-word/shadow), TEARS=0; tb_soc7a ATOM: 15 checks x 2 cores; tb_soc16g updated (122 checks) |
| 4. Broadcast / multicast windows + starvation bounds | done | tb_soc7a BC: 35 checks x 2 cores; tb_mem_atomic starvation: maxwait 8 / 8 / 10 cycles at max_stall_cycles = 8 |

- pytest: **308 passed** (259 existing + 49 new in `tests/test_phase7a.py`).
- Verilator `-Wall -Wno-DECLFILENAME -Wno-UNUSEDSIGNAL -Wno-UNUSEDPARAM`: 0 warnings on every example (soc4, soc4_rdl, soc5, soc6,
  soc16g, soc64, soc7a grouped + flat, soc7a with 64 PEs, acc16, acc64h). Every new module was linted on its own over a
  parameter sweep, and so was `fc_mem_coalesce` for ATOM x MSC x POLICY x HW_PRIO.
- Byte-identical output for specs that do not use Phase 7A: soc4, soc4_rdl and soc64 produce identical files. soc5 and
  soc6 differ only in the shared `fc_p5_lib.sv` (and its manifest hash). soc16g changes on purpose: its HW-port `wmem` now
  gets the non-tearing default (`.ATOM(1'b1)`).

## 1. Widened bundle + security

- **Bundle:** `bundle: {addr_width: 32|64, id_width, user_width}`. AXI4-Lite masters get `fc_bus_axi4lite_sx`. A sideband
  `{user, id, size=3'b010, prot, addr[63:32]}` rides above the 69-bit core bundle up to the security stage, and leaves keep the
  69-bit bundle. IDs are echoed on `bid/rid` from an ID FIFO (depth OT). soc7a's cpu bundle is 113 bits.
- **Security stage** (one per master, right after the decode, constant per-target vectors): secure-only and
  privileged-only blocks, per-view-entry requirements, firewall locks and the 64-bit aperture. A denial goes to the error
  leaf, so it never reaches the block and keeps its place in the response order.
- **on_deny** at the error leaf: `slverr` keeps the decode's code (DECERR for holes and the aperture), `decerr` makes
  every denial DECERR, and `raz_wi` returns OKAY with read 0 and the write dropped.
- **Firewall:** a CSR with WLOCK/RLOCK (write-1-to-set, cleared only by reset) and INFO.
- **TB (148 checks per core):**
  - Secure and non-secure access to keys, privileged and unprivileged access to priv, and holes.
  - Outside-aperture reads and writes (DECERR, no side effect).
  - dma raz_wi: reads return 0, writes are proven dropped by read-back, holes and blocks outside its view answer OKAY.
  - dbg (static non-secure, unprivileged, decerr): keys denied, and cfg denied through a `require_privileged` view entry.
  - Firewall: WLOCK on fuse gives cpu SLVERR and the dma write is dropped while reads still work. Software cannot clear
    WLOCK. RLOCK on keys blocks reads while writes still work. After reset the locks are gone.
  - Every AXI transaction in the whole TB checks the bid/rid echo; those checks are counted in SEC.

## 2. Timeouts + fault capture (FAB-7)

- **fc_leaf_timeout** sits around the leaf, in the leaf's clock: synchronous APB, the asynchronous APB on the 250 MHz
  domain, the external region and the memory.
  - When the head request passes `timeout_cycles` it answers an internal code that carries the global address.
  - It counts late responses and drains them.
  - A request the leaf did not accept by the deadline is answered locally. It stays offered, unchanged, until the leaf
    accepts it (valid/ready stability). Its response is then drained.
  - At most 255 responses are owed at any time, so the drain counter cannot wrap (fixed after release; see
    "Timeout recovery fixes" in `PHASE9_RESULTS.md`).
  - The master edge turns the code into SLVERR with rdata 0 and feeds **fc_fault_cap**: first fault {master, write,
    address}, OVERFLOW, COUNT, `fault_irq` pulse and top-level `fault_*` outputs.
- **completion_timeout_cycles** per master: FC811 (error) if leaf timeout + path latency exceeds it, and FC812
  (warning) for reachable external or HW-port leaves without a timeout.
- **TB (27 checks per core):**
  - External region: accepts a request and does not answer. The master gets SLVERR within the bound. The fault is latched
    (cpu, read, 0x3020) and fault_irq pulses once. The late answer is drained and the next read gets its own data.
  - `ctrl_pready` forced low: two masters queued on it both get SLVERR. A read of another leaf queued behind it completes
    OKAY. After release, reads return correct, unshifted data and writes plus another master's read work.
  - OVERFLOW is set, then cleared with W1C.
  - Async leaf with pready stuck: SLVERR, the fault address is captured, and the leaf recovers.
  - fault_irq pulse count equals the fault count (5).

## 3. Memory atomicity + shadow commit

- `atomicity: commit_on_last_word_only | shadow | allow_partial`. The default with `hw_port` is non-tearing: last-word
  commit, or shadow for `explicit_flush`.
- In `fc_mem_coalesce` (`ATOM`):
  - No early flush of the staging buffer.
  - Switching to another entry abandons the partial bytes and sets ABANDONED (control word bit 30; write bit1 to clear).
  - SW reads see committed data.
- `max_stall_cycles` (`MSC`) puts a bound on starvation; FC809 warns about `hw_priority` without it.
- **REG-8** (`csrgen.py`): `shadow: true` registers plus `shadow_commit: REG.FIELD`. SW sees the shadow copy and writing 1 to
  the commit field updates every live copy on one edge.
- **TB:**
  - tb_mem_atomic: HW reads after every SW sub-word write on 100- and 192-bit entries, last-word and shadow modes. 37,
    49, 39 and 51 checks, TEARS=0.
  - With `ATOM=0` (allow_partial) the same run shows TEARS=3, which proves the hazard is real.
  - tb_soc7a ATOM: 3 shadow registers do not move until COMMIT.GO, a write of 0 does nothing, all three change on the
    **same clock edge**, and HW never sees a torn 100-bit entry through the fabric (15 checks).

## 4. Broadcast + starvation bounds

- `broadcast: {base}` on an array block. `fc_bcast` at the master edge turns one write into N unicast writes, one per cycle,
  skipping masked instances. Each goes through the normal decode, permissions, security, OT and ordering, and the master
  gets one OR-ed response.
- Reads of the window give SLVERR. The mask (MASK_LO, plus MASK_HI above 32 instances) is per master and resets to all
  ones.
- Generated helpers: C `_BCAST_BASE/ADDR/MASK_*` plus `*_bcast_write/_mask`; Python `BROADCAST`, `bcast_write`, `bcast_mask`.
- In the boot model a broadcast counts as one master transaction.
- **TB (35 checks per core):**
  - A broadcast reaches all 4 PEs.
  - A read of the window gives SLVERR.
  - With mask 4'b0101 only pe0 and pe2 are written.
  - dma has its own all-ones mask.
  - A broadcast into the second sub-block works.
  - A broadcast into a hole gives the OR-ed DECERR.
  - An empty mask gives OKAY with no write.
  - MASK_HI is absent for 4 PEs (SLVERR).
  - dbg gets no window.
  - SW reads complete under 100% HW write traffic on wmem (worst 36 cycles grouped, 28 flat, path included).
- **Starvation (unit, 100% traffic on the favoured side, max_stall_cycles = 8):**

  | Case | Longest SW wait | SW requests served |
  |---|---|---|
  | hw_priority, HW writing | 8 cycles | 332 |
  | sw_priority (HW is the side waiting) | 8 cycles | 335 |
  | HW reading | 10 cycles | 271 |
  | no bound | 2997 cycles | 0 |

### Boot time, 64 PEs (`--set blocks.pe.count=64`, model)

Master transactions drop from 420 to 42, a 10x cut (378 saved).

| core | cpu OT | unicast | broadcast | speedup | bound by |
|---|---|---|---|---|---|
| grouped | 4 | 1.822 us | 0.574 us | **3.17x** | fc_bcast issue (64 leaf writes / broadcast, 1 per cycle) |
| flat | 4 | 0.871 us | 0.487 us | 1.79x | fc_bcast issue |
| grouped | 1 | 7.237 us | 1.201 us | 6.03x | OT window |
| flat | 1 | 3.027 us | 0.771 us | 3.93x | OT window |

With 4 PEs (soc7a as shipped) the gain is 1.3x.

## Caveats

- AxSIZE is fixed at 32-bit, AxUSER is carried but not consumed, and AxID is only echoed.
- The 64-bit map is one 4 GiB aperture per master (`addr_hi`).
- Broadcast saves master issue slots and OT, not leaf bandwidth: the fabric still performs N writes, one per cycle. It also
  adds +1 cycle to that master's other requests.
- The broadcast mask is per master. The MASK_HI path (>32 instances) is linted (64 PEs) and model-checked, but only
  simulated for 4 PEs.
- A timeout gives SLVERR, but a write can still have taken effect in the leaf. Software must treat the result as unknown.
  The timer runs per head request, so a queued request can wait up to (queue position + 1) x timeout.
- In atomic modes SW reads see committed data, not the partially staged bytes (this differs from Phase 6
  allow_partial). The default change alters soc16g's wmem behaviour, so `tb_soc16g` and two `test_phase6` expectations were
  updated: HW now sees the old entry until the last word, then the whole new entry.
- Phase 7A findings use the free range FC801..FC812, because FC700..FC706 belong to the SystemRDL importer.
- The viewer shows the new blocks and registers through the IR, but has no dedicated Phase 7A panels.
- Timing at 2 GHz was not re-run in OpenROAD for the new modules; the security stage adds one compare level after the
  decode skid.
