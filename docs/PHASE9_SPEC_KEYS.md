# Phase 9 spec keys: real-SoC partition features

Opt-in. A spec without these keys gives byte-identical output to Phase 8.
`tests/test_phase9.py` checks this by SHA-256 for every earlier example (`tests/golden_pre_phase9.json`).

## New partition node keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `clock` | clock name | parent clock | The clock of this partition. If it differs from the parent clock, Strata puts ONE crossing at the partition boundary. The crossing is `fc_sync_ratio_bridge` for a same-group clock with `ratio: N`. Otherwise it is an `fc_cdc_fifo` pair with `cdc.sync_stages` synchronizers. |
| `power_domain` | domain name | parent domain | A switchable domain gets ONE `fc_iso` isolator at the partition boundary. It uses the domain's `isolation` mode (error or value). The partition reset is `rst && pwr_on_<domain>`, synchronized. |
| `timeout_cycles` | 2..65535 | none | A timeout at the partition boundary, in parent-clock cycles. A request with no response in time gets SLVERR. The top port `<partition>_timeout_irq` pulses for one cycle. A late response is drained. A request offered but not accepted by the deadline stays offered, unchanged, until the subsystem accepts it. At most 255 responses are owed, so the drain counter cannot wrap. |
| `count` | 2..64 | none | Stamp-once tile partition. Strata makes N instances `<name>_0` .. `<name>_<N-1>` of ONE module `<chip>_split_<name>`. Instance i owns the i-th instance of each child array or family. The parent subtracts each tile base, so the shared module decodes tile-relative offsets `[0, size)`. |

## Rules

- Boundary order, from the parent side: timeout, then isolation, then CDC. All three sit in the stitched `<chip>_fabric.sv`, between the parent's `dn_<child>_*` port and the child's `up_*` port.
- The child splitter and every leaf inside the partition run on the partition clock and reset. These leaves get no per-leaf CDC and no per-leaf isolator.
- A leaf without its own `clock` or `power_domain` inherits the partition values. A leaf with a different explicit value is an error (FC917, FC918).
- Child partitions inherit the clock and domain of the parent partition.
- A partition with `clock`, `power_domain` or `timeout_cycles` must use `bus: fc` (FC919).
- A stamp partition holds only block, family or array names. All tiles must have the same layout (FC922).
- The timeout counts parent-clock cycles. It covers the CDC and the subsystem. Set it above the normal round trip.

## Composition with earlier phases

| Feature | With `partitions:` | How |
|---|---|---|
| Phase 7A bundle, MM-2 security, firewall, `on_deny` | supported | The master edge checks security. Only allowed requests enter the root splitter. Holes and denials get their answer at the master edge. Splitters carry the 69-bit core bundle. |
| Phase 7A broadcast, leaf timeouts, fault capture | supported (not in soc9) | Broadcast expands before the decode. Leaf timeouts stay at the leaf. |
| `ordering: strict`, fence | supported | `fc_wr_order` sits at the master edge, before the root splitter. |
| `dft: true` | supported | Partition reset synchronizers become `fc_rst_sync_t` with `test_mode`. |
| `soft_reset`, Q-Channel, `hierarchy: grouped` | not supported (FC916) | Soft reset and Q-Channel control leaves in the flat core. Grouped hierarchy is a different hierarchy model. |

## Findings

| Code | Severity | When |
|---|---|---|
| FC916 | error | `partitions:` with `soft_reset`, Q-Channel or `hierarchy: grouped`. |
| FC917 | error | A leaf clock differs from its partition clock. |
| FC918 | error | A leaf power domain differs from its partition domain, or switchable domains are nested. |
| FC919 | error | A partition with a boundary feature does not use `bus: fc`. |
| FC922 | error | A stamp partition is invalid: nested partition, wrong instance count or different tile layouts. |
| FC923 | error | Unknown partition clock or domain, or a same-group clock without `ratio`. |
