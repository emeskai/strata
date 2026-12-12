# Phase 2 results: core SoC fabric (branch feat/phase2-core-fabric)

## Step 0: acc64h at 2 GHz (ASAP7, OpenROAD, typical corner, post-global-route)

The APB bridge's s_arready/s_awready now come straight from a flop (idle_q, exactly equal to st == IDLE).
One run (asic2 profile, RTL hash 4bd3e67b9020b63d):

- reg->reg worst slack **-0.69 ps** (Fmax 1997.2 MHz), from -11.35 ps in Phase 1. **Not closed** at 500 ps; well inside one-run placement noise.
- New worst path: u_hub s_bvalid flop -> u_hub/u_b_2_0 out_ready (hub write-response tree ready).
- All-paths WNS -207.15 ps is the IO-to-ideal-clock artifact described in ASIC_2GHZ_RESULTS.md (CTS insertion delay), not logic.
- Same caveats: no detailed route, no hold/SS corner, one seed. Next: register the hub b-tree ready the same way, then a seed sweep.

## Phase 2 features (fabric_compiler/soc.py, soc_schema.json, rtl_lib/fc_soc_lib.sv, `fabric soc ...`)

Example: examples/soc4/soc4.fab.yaml (generic, written from scratch): 3 masters (host AXI4-Lite OT 4, mcu AXI4-Lite OT 2
with base_offset 0x10000, debug APB4), core 2 GHz + periph 500 MHz async, 2 switchable domains (error / 0xDEADBEEF), a frozen block,
a 4-tile array, two variants.

1. Multi-master views: per-master base_offset, reachability (unlisted = DECERR), per-block and per-region RW/RO/WO/NONE (SLVERR),
   round-robin or priority arbiter, per-master C headers, SVA bind file (decode/reachability/permission per interval, one-hot grant,
   no order-FIFO overflow, isolation clamp).
2. OT depth: per-master window counter in the bus adapter, issue-order FIFO (depth = sum OT rounded up) so responses return in order,
   FIFO queues per target; ready drops when the window is full.
3. CDC: Gray-pointer async FIFOs with 2-FF synchronizers per request and response direction, reset synchronizers, SDC
   create_clock + set_clock_groups -asynchronous + set_max_delay -datapath_only on the synchronizers.
4. Low power: fc_iso at each switchable-domain boundary: off -> nothing forwarded (clamped to 0), immediate SLVERR or OKAY+safe value,
   requests already in flight answered locally in order, domain + crossing held in reset while off; optional fc_icg; retention/wake/no-wake
   metadata carried in the IR (metadata only: no retention flops are generated).
5. Variants and frozen: overlays disable blocks and change counts, bases, and master fields; frozen items reject variant/--set changes (FC601)
   and changes against a baseline IR (FC604) unless --allow-override; overrides are recorded in the IR and in `fabric soc diff`.
6. Pluggable bus: BUSES (master side: axi4-lite, apb4) and LEAF_BUSES (apb4) registries; a new bus is one entry + one adapter module.

## Verification

- tests/test_soc.py: 18 tests: Verilator -Wall lint clean (RTL + SVA bind, base and lite), byte-identical repeated compiles,
  Icarus simulation of tests/sim/tb_soc4.sv (330 checks: T1 reach, T2 permissions/views/DECERR/SLVERR, T3 OT=4 window under
  R and B backpressure + in-order + 16 pipelined reads in 268 vs 448 serial cycles, T4 three masters concurrently, T5 150 random
  transfers across 2 GHz <-> 500 MHz, T6 power-off error/safe value in <= 10 cycles, drop with 4 reads in flight, recovery) and the lite variant,
  plus checks, frozen guardrails, plugin registry, priority arbitration, CLI.
- The SVA is lint-checked only; no formal or assertion simulation was run (Icarus has no concurrent assertions).

## Known limits

- All masters run on the fabric clock; a master in another clock domain would need a master-side crossing (not built).
- The fabric core is one arbiter with one grant per cycle and a single issue-order FIFO; there's no per-target parallel response reordering.
- Phase 2 SoC specs use a separate front end (`fabric soc`) from the Phase 0/1 spike flow; folding the Phase 1 sizing/ASIC model into it is Phase 3 work.
- 2 GHz timing of the Phase 2 fabric itself has not been run through OpenROAD yet.
