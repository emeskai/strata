"""Phase 2 SoC fabric: multi-master views, OT depth, CDC, power isolation, variants, frozen guardrails.

One YAML/JSON spec (schema: soc_schema.json) -> deterministic SystemVerilog fabric, SVA bind file,
per-master C headers, SDC, and a JSON IR. The bus layer is a plugin registry (BUSES / LEAF_BUSES):
AXI4-Lite and APB4 are implemented; another bus is one more entry plus its adapter module.
"""
import copy
import hashlib
import json
import re
from pathlib import Path

import jsonschema
import yaml

from .findings import Finding
from . import p7a, p7b, p7c

HERE = Path(__file__).parent
SCHEMA = json.loads((HERE / "soc_schema.json").read_text())
VER = "Strata"  # tool name in every generated banner; changing it changes every generated file
OKAY, SLVERR, DECERR = 0, 2, 3

# ---- pluggable bus layer -------------------------------------------------------------------
# Master-side plugins: the fabric exposes a slave port of this bus per master.
BUSES = {
    "axi4-lite": {"module": "fc_bus_axi4lite_s", "max_ot": 64, "ports": [
        ("input", 32, "awaddr"), ("input", 1, "awvalid"), ("output", 1, "awready"),
        ("input", 32, "wdata"), ("input", 4, "wstrb"), ("input", 1, "wvalid"), ("output", 1, "wready"),
        ("output", 2, "bresp"), ("output", 1, "bvalid"), ("input", 1, "bready"),
        ("input", 32, "araddr"), ("input", 1, "arvalid"), ("output", 1, "arready"),
        ("output", 32, "rdata"), ("output", 2, "rresp"), ("output", 1, "rvalid"), ("input", 1, "rready")]},
    "apb4": {"module": "fc_bus_apb4_s", "max_ot": 1, "ports": [
        ("input", 32, "paddr"), ("input", 1, "psel"), ("input", 1, "penable"), ("input", 1, "pwrite"),
        ("input", 32, "pwdata"), ("input", 4, "pstrb"), ("output", 32, "prdata"), ("output", 1, "pready"),
        ("output", 1, "pslverr")]},
}
# Leaf-side plugins: fabric -> block bus master adapter (runs in the block's clock domain).
LEAF_BUSES = {"apb4": {"module": "fc_bus_apb4_m", "regs": "fc_apb_regs",
                       "signals": [("paddr", 32), ("psel", 1), ("penable", 1), ("pwrite", 1), ("pwdata", 32), ("pstrb", 4),
                                   ("prdata", 32), ("pready", 1), ("pslverr", 1)]}}
PERM_RD = {"RW": True, "RO": True, "WO": False, "NONE": False}
PERM_WR = {"RW": True, "RO": False, "WO": True, "NONE": False}


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def _set(raw, expr):
    key, _, val = expr.partition("=")
    cur = raw
    parts = key.split(".")
    for p in parts[:-1]:
        if isinstance(cur, list):
            cur = next(x for x in cur if x.get("name") == p)
        else:
            cur = cur.setdefault(p, {})
    cur[parts[-1]] = yaml.safe_load(val)


def _by_name(lst, name):
    for x in lst:
        if x.get("name") == name:
            return x
    return None


def apply_overlay(raw, name, ov, allow_override=False):
    """Apply a variant overlay. Changing anything marked frozen is an error unless allow_override;
    allowed overrides are returned so they land in the IR and the semantic diff."""
    out, overrides = copy.deepcopy(raw), []
    fs = []
    out.pop("variants", None)

    def touch(kind, item, field, new, path):
        old = item.get(field)
        if old == new:
            return
        if item.get("frozen"):
            rec = {"variant": name, "kind": kind, "name": item["name"], "field": field, "old": old, "new": new}
            if not allow_override:
                fs.append(_f("FC601", path, f"variant '{name}' changes frozen {kind} '{item['name']}'.{field} ({old!r} -> {new!r})",
                             "Leave frozen items alone, or pass --allow-override to record an explicit override."))
                return
            overrides.append(rec)
        item[field] = new

    for b in ov.get("disable", []):
        it = _by_name(out["blocks"], b)
        if it is None:
            fs.append(_f("FC602", f"/variants/{name}/disable", f"unknown block '{b}'", "Use a block name from 'blocks'."))
        else:
            touch("block", it, "enabled", False, f"/variants/{name}/disable")
    for kind, key in (("block", "blocks"), ("master", "masters")):
        for n, patch in sorted(ov.get(key, {}).items()):
            it = _by_name(out[key], n)
            if it is None:
                fs.append(_f("FC602", f"/variants/{name}/{key}/{n}", f"unknown {kind} '{n}'", f"Use a {kind} name from '{key}'."))
                continue
            for fld, v in sorted(patch.items()):
                touch(kind, it, fld, v, f"/variants/{name}/{key}/{n}/{fld}")
    return out, overrides, fs


def load(path, sets=(), variant=None, allow_override=False):
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        return None, [_f("FC000", "", f"YAML parse error: {e}", "Fix the YAML syntax.")], []
    base = copy.deepcopy(raw)
    for s in sets:
        _set(raw, s)
    fs = []
    v = jsonschema.Draft202012Validator(SCHEMA)
    for e in sorted(v.iter_errors(raw), key=lambda e: [str(p) for p in e.absolute_path]):
        fs.append(_f("FC001", "/" + "/".join(str(p) for p in e.absolute_path), e.message, "See 'fabric soc schema'."))
    if fs:
        return raw, fs, []
    overrides = []
    # --set on a frozen item is guarded exactly like a variant overlay
    for kind, key in (("block", "blocks"), ("master", "masters")):
        for it in raw[key]:
            b = _by_name(base.get(key, []), it["name"])
            if b and b.get("frozen"):
                for fld in sorted(set(b) | set(it)):
                    if b.get(fld) != it.get(fld):
                        rec = {"variant": "--set", "kind": kind, "name": it["name"], "field": fld, "old": b.get(fld), "new": it.get(fld)}
                        if allow_override:
                            overrides.append(rec)
                        else:
                            fs.append(_f("FC601", f"/{key}/{it['name']}/{fld}", f"--set changes frozen {kind} '{it['name']}'.{fld}",
                                         "Pass --allow-override to record an explicit override."))
    if variant:
        ov = raw.get("variants", {}).get(variant)
        if ov is None:
            return raw, fs + [_f("FC603", "/variants", f"unknown variant '{variant}'", f"Known: {sorted(raw.get('variants', {}))}")], overrides
        raw, ovr, f2 = apply_overlay(raw, variant, ov, allow_override)
        overrides += ovr
        fs += f2
    else:
        raw = copy.deepcopy(raw)
        raw.pop("variants", None)
    from . import p7a
    p7a.add_blocks(raw)
    from . import p7b
    p7b.add_blocks(raw)
    from . import p7c
    p7c.add_blocks(raw)
    fs += expand_structure(raw)
    fs += resolve_registers(raw, path.parent)
    if raw.get("id_rom") and not any(f.severity == "error" for f in fs):
        add_id_rom(raw, variant)
    return raw, fs, overrides


POLICY = {"on_last_word": 0, "explicit_flush": 1, "always_rmw": 2, "write_through": 3}
ATOMICITY = ("commit_on_last_word_only", "shadow", "allow_partial")
HW_PRIO = {"hw_priority": 0, "sw_priority": 1, "round_robin": 2}
RW_POLICY = {"write_first": 0, "read_first": 1}


def mem_geom(m):
    """Arbitrary width, align_bits-aligned (default 64) entries: stride_bytes = ceil(width/align)*align/8."""
    al = m.get("align_bits", 64)
    stride = -(-m["width_bits"] // al) * al // 8
    co = m.get("coalescing", {})
    en = co.get("enabled", m["width_bits"] > 32)
    pol = co.get("commit_policy", "on_last_word") if en else "write_through"
    data = m["entries"] * stride
    g = {"entries": m["entries"], "width_bits": m["width_bits"], "align_bits": al, "stride_bytes": stride,
         "nsub": -(-m["width_bits"] // 32), "data_bytes": data, "ctrl_offset": data, "coalescing": en, "commit_policy": pol,
         "policy_id": POLICY[pol], "hw_port": bool(m.get("hw_port", False)),
         "hw_sw_priority": m.get("hw_sw_priority", "hw_priority"), "hw_prio_id": HW_PRIO[m.get("hw_sw_priority", "hw_priority")]}
    # Phase 7A: HW/SW entry atomicity (default: never let HW see a half-written entry) + starvation bound
    at = m.get("atomicity")
    if g["hw_port"] or at:
        if at is None:
            at = {"on_last_word": "commit_on_last_word_only", "explicit_flush": "shadow"}.get(pol, "allow_partial")
        if at == "shadow" and "commit_policy" not in co and pol == "on_last_word":
            pol = "explicit_flush"   # shadow = explicit-commit-only staging
            g.update(commit_policy=pol, policy_id=POLICY[pol])
        ok = {"commit_on_last_word_only": "on_last_word", "shadow": "explicit_flush"}.get(at, pol) == pol
        g.update(atomicity=at, atom=at != "allow_partial" and ok, atom_ok=ok)
    if m.get("max_stall_cycles"):
        g["max_stall_cycles"] = m["max_stall_cycles"]
    if m.get("read_latency", 1) != 1:   # Phase 7B: fixed multi-cycle SRAM macro read latency (perf model)
        g["read_latency"] = m["read_latency"]
    if m.get("ecc", "none") == "secded":   # Phase 7C (opt-in keys only land in the IR when used)
        g["ecc"] = "secded"
    for k in ("sleep_pins", "sram_adapter"):
        if m.get(k):
            g[k] = True
    if m.get("port_type", "1rw") != "1rw":
        g["port_type"] = m["port_type"]
    if "hw_load" in m:   # Phase 7C perf model: fraction of SRAM cycles the HW port uses
        g["hw_load"] = m["hw_load"]
    return g


def block_span(b):
    k = b.get("kind", "csr")
    if k == "memory":
        mg = mem_geom(b["memory"])
        need = mg["data_bytes"] + (20 if (mg.get("ecc") or mg.get("sleep_pins")) else 4)   # Phase 7C: ECC / MEM_PWR CSRs
    elif k in ("external", "irq", "pmu", "perfmon", "firewall", "faultcap"):
        need = b.get("size", 0x100)
    else:
        return _span(b["regs"])
    s = 0x100
    while s < need:
        s <<= 1
    return s


def expand_structure(raw):
    """memories: -> kind: memory blocks; composite blocks (subblocks:) -> one block family per sub-block.
    base(parent[i].sub) = parent.base + i * parent.stride + sub.offset (stride defaults to the power of two
    covering the largest sub-block end)."""
    fs = []
    for m in raw.pop("memories", []) or []:
        b = {k: m[k] for k in ("name", "base", "clock", "power_domain", "count", "stride", "frozen", "require_secure", "require_privileged",
                               "firewall", "timeout_cycles") if k in m}
        b["kind"] = "memory"
        b["memory"] = {k: m[k] for k in ("entries", "width_bits", "align_bits", "coalescing", "hw_port", "hw_sw_priority", "atomicity", "max_stall_cycles", "read_latency",
                                                     "ecc", "sleep_pins", "port_type", "sram_adapter", "hw_load") if k in m}
        raw["blocks"].append(b)
    out = []
    for i, b in enumerate(raw["blocks"]):
        if not b.get("subblocks"):
            out.append(b)
            continue
        if b.get("registers") or b.get("rdl") or b.get("kind") not in (None, "csr"):
            fs.append(_f("FC120", f"/blocks/{i}", f"{b['name']}: a composite holds only subblocks", "Move registers into a sub-block."))
            continue
        subs = []
        for sb in b["subblocks"]:
            x = {k: v for k, v in sb.items() if k != "offset"}
            if x.get("kind", "csr") == "csr" and "regs" not in x and not x.get("registers") and not x.get("rdl"):
                x["regs"] = 2
            subs.append((sb["offset"], x))
        end = 0
        for off, x in subs:
            sp = block_span(x) if (x.get("kind", "csr") != "csr" or "regs" in x) else 0x100
            if off % sp:
                fs.append(_f("FC121", f"/blocks/{i}/subblocks/{x['name']}", f"offset 0x{off:x} not aligned to sub-block span 0x{sp:x}", "Align the offset."))
            end = max(end, off + sp)
        pstride = 0x100
        while pstride < end:
            pstride <<= 1
        stride = b.get("stride", pstride)
        if stride < end:
            fs.append(_f("FC122", f"/blocks/{i}/stride", f"composite stride 0x{stride:x} < sub-block extent 0x{end:x}", f"Use stride >= 0x{pstride:x}."))
        for off, x in subs:
            x.update({"base": b["base"] + off, "count": b.get("count", 1), "stride": stride,
                      "_parent": {"name": b["name"], "sub": x["name"], "offset": off, "stride": stride, "base": b["base"], "count": b.get("count", 1)}})
            if b.get("broadcast") or "broadcast_base" in b:   # Phase 7A
                x["_parent"]["broadcast"] = b.get("broadcast") or {"base": b["broadcast_base"]}
            x["name"] = f"{b['name']}_{x['name']}"
            for k in ("clock", "power_domain", "enabled", "frozen", "require_secure", "require_privileged", "firewall", "timeout_cycles"):
                if k in b and k not in x:
                    x[k] = b[k]
            out.append(x)
    raw["blocks"] = out
    return fs


IDROM_MAGIC = 0x46434944  # 'FCID'
IDROM_SCHEMA = 0x00050001  # schema 5.1 (phase 5A)


def add_id_rom(raw, variant):
    """VAR-3 discovery ROM: deterministic, read-only, reachable RO by every master."""
    import zlib
    cfg = raw["id_rom"]
    body = {k: v for k, v in raw.items() if k not in ("id_rom", "_auto_ot")}
    h = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).digest()
    h64 = int.from_bytes(h[:8], "little")
    fams = [b for b in raw["blocks"] if b.get("count", 1) > 1 and b.get("enabled", True)]
    tf = cfg.get("tile_family") or (max(fams, key=lambda b: b.get("count", 1))["name"] if fams else None)
    tb = next((b for b in raw["blocks"] if b["name"] == tf or (b.get("_parent") or {}).get("name") == tf), None)
    mask = ((1 << tb.get("count", 1)) - 1) & 0xFFFFFFFF if tb is not None and tb.get("enabled", True) else 0
    vals = [("MAGIC", IDROM_MAGIC), ("SCHEMA_VERSION", IDROM_SCHEMA), ("HASH_LO", h64 & 0xFFFFFFFF), ("HASH_HI", h64 >> 32),
            ("VARIANT_ID", zlib.crc32(variant.encode()) & 0xFFFFFFFF if variant else 0), ("TILE_MASK", mask),
            ("MAP_REVISION", cfg.get("revision", 1)), ("NBLOCKS", sum(b.get("count", 1) for b in raw["blocks"] if b.get("enabled", True)))]
    regs = [{"name": n, "offset": 4 * i, "reset": v, "fields": [{"name": "VALUE", "lsb": 0, "width": 32, "sw": "r", "reset": v}]} for i, (n, v) in enumerate(vals)]
    raw["blocks"].append({"name": "id_rom", "base": cfg["base"], "regs": len(regs), "registers": regs, "_id_rom": True})
    for m in raw["masters"]:
        m["view"].setdefault("access", {}).setdefault("id_rom", "RO")


def resolve_registers(raw, base_dir):
    """rdl: -> registers (via the SystemRDL importer); registers -> regs (count of 32-bit slots)."""
    from .rdl import import_rdl
    fs = []
    for i, b in enumerate(raw.get("blocks", [])):
        if b.get("kind", "csr") != "csr":
            if b.get("registers") or b.get("rdl"):
                fs.append(_f("FC123", f"/blocks/{i}", f"{b['name']}: kind {b['kind']} cannot hold registers", "Use kind: csr."))
            if b["kind"] == "memory" and not b.get("memory"):
                fs.append(_f("FC124", f"/blocks/{i}", f"{b['name']}: kind memory needs 'memory:'", "Add memory: {entries, width_bits}."))
                continue
            b["regs"] = 2
            continue
        if b.get("rdl"):
            if b.get("registers"):
                fs.append(_f("FC116", f"/blocks/{i}", f"{b['name']}: both 'rdl' and 'registers' given", "Use one source of registers."))
                continue
            imp, f2 = import_rdl(base_dir / b["rdl"], b.get("rdl_top"))
            fs += [type(f)(f.code, f.severity, f"/blocks/{i}/rdl" + (":" + f.path if f.path else ""), f.message, f.fix, "") for f in f2]
            if imp is None or any(f.severity == "error" for f in f2):
                continue
            if imp.get("memory") and not imp["registers"]:
                b.pop("rdl")
                b["kind"], b["memory"], b["regs"] = "memory", imp["memory"], 2
                continue
            if imp.get("external_region") and not imp["registers"]:
                b.pop("rdl")
                b["kind"], b["size"], b["regs"] = "external", imp["external_region"]["size"], 2
                continue
            b["registers"] = imp["registers"]
        if b.get("registers"):
            slots = max(r["offset"] // 4 + (2 if r.get("width", 32) > 32 else 1) for r in b["registers"])
            if "regs" in b and b["regs"] < slots:
                fs.append(_f("FC117", f"/blocks/{i}/regs", f"{b['name']}: regs={b['regs']} < {slots} slots used by its registers", f"Use regs >= {slots} or drop 'regs'."))
            b["regs"] = max(2, b.get("regs", slots), slots)
            names = [r["name"] for r in b["registers"]]
            if len(set(names)) != len(names):
                fs.append(_f("FC118", f"/blocks/{i}/registers", f"{b['name']}: duplicate register names", "Rename them."))
            offs = [r["offset"] for r in b["registers"]]
            if len(set(offs)) != len(offs):
                fs.append(_f("FC118", f"/blocks/{i}/registers", f"{b['name']}: two registers share an offset", "Give each register its own offset."))
            for r in b["registers"]:
                used = 0
                for fl in r.get("fields", []):
                    m = ((1 << fl["width"]) - 1) << fl["lsb"]
                    if fl["lsb"] + fl["width"] > r.get("width", 32) or used & m:
                        fs.append(_f("FC119", f"/blocks/{i}/registers/{r['name']}/{fl['name']}", "field overlaps another field or exceeds 32 bits", "Fix lsb/width."))
                    used |= m
                    lb = fl.get("lock_by")   # (Phase 6 fix: was outside the field loop -> crash on field-less registers)
                    if lb:
                        lr, _, lf = lb.partition(".")
                        tgt = next((q for q in b["registers"] if q["name"] == lr), None)
                        if tgt is None or not any(x["name"] == lf for x in tgt.get("fields", [])):
                            fs.append(_f("FC125", f"/blocks/{i}/registers/{r['name']}/{fl['name']}", f"lock_by '{lb}' names no field in this block", "Use REG.FIELD of this block."))
        elif "regs" not in b:
            fs.append(_f("FC115", f"/blocks/{i}", f"{b['name']}: no 'regs', 'registers' or 'rdl'", "Give one of them."))
    return fs


def _period_ps(freq):
    s = freq.replace(" ", "")
    mhz = float(s[:-3]) * (1000.0 if s.endswith("GHz") else 1.0)
    return round(1e6 / mhz, 3), mhz


def _span(regs):
    s = 0x100
    while s < regs * 4:
        s <<= 1
    return s


def elaborate(raw, variant=None, overrides=()):
    fs = []
    clocks = {}
    for n, c in sorted(raw["clocks"].items()):
        per, mhz = _period_ps(c["freq"])
        clocks[n] = {"name": n, "period_ps": per, "freq_mhz": mhz, "reset": c.get("reset", "active_low"), "group": c.get("group", n)}
    fc = raw["fabric_clock"]
    if fc not in clocks:
        fs.append(_f("FC101", "/fabric_clock", f"unknown clock '{fc}'", "Name a clock from 'clocks'."))
        return None, fs
    pds = {"aon": {"name": "aon", "switchable": False}}
    for n, p in sorted(raw.get("power_domains", {}).items()):
        iso = p.get("isolation", {})
        pds[n] = {"name": n, "switchable": p.get("switchable", False), "iso_mode": iso.get("mode", "error"),
                  "iso_value": iso.get("value", 0), "clock_gate": p.get("clock_gate", False),
                  "retention": sorted(p.get("retention", [])), "wake": sorted(p.get("wake", [])),
                  "no_wake_shadow": p.get("no_wake_shadow", False)}
    blocks, names = [], set()
    for i, b in enumerate(raw["blocks"]):
        if not b.get("enabled", True):
            continue
        cnt = b.get("count", 1)
        span = block_span(b)
        stride = b.get("stride", span)
        if cnt > 1 and stride < span:
            fs.append(_f("FC102", f"/blocks/{i}/stride", f"stride 0x{stride:x} < block span 0x{span:x}", f"Use stride >= 0x{span:x}."))
        for k in range(cnt):
            nm = b["name"] if cnt == 1 else f"{b['name']}{k}"
            base = b["base"] + k * stride
            if base % span:
                fs.append(_f("FC103", f"/blocks/{i}/base", f"{nm} base 0x{base:x} not aligned to its span 0x{span:x}", "Align the base."))
            clk = b.get("clock", fc)
            pd = b.get("power_domain", "aon")
            if clk not in clocks:
                fs.append(_f("FC104", f"/blocks/{i}/clock", f"unknown clock '{clk}'", "Name a clock from 'clocks'."))
                continue
            if pd not in pds:
                fs.append(_f("FC105", f"/blocks/{i}/power_domain", f"unknown power domain '{pd}'", "Name one from 'power_domains'."))
                continue
            if clk != fc and clocks[clk]["group"] == clocks[fc]["group"] and "ratio" not in raw["clocks"][clk]:   # Phase 7B: ratio -> sync bridge
                fs.append(_f("FC106", f"/blocks/{i}/clock", f"{nm}: clock '{clk}' is synchronous to the fabric but different",
                             "Put the clock in its own async 'group' (CDC FIFO) or use the fabric clock."))
            names.add(nm)
            par = b.get("_parent")
            if par:
                nm = f"{par['name']}{k}_{par['sub']}" if cnt > 1 else b["name"]
            blocks.append({"name": nm, "family": b["name"], "base": base, "span": span, "regs": b["regs"], "clock": clk,
                           "power_domain": pd, "async": clk != fc, "frozen": bool(b.get("frozen", False))})
            kind = b.get("kind", "csr")
            if kind != "csr":
                blocks[-1]["kind"] = kind
            if kind == "memory":
                blocks[-1]["memory"] = mem_geom(b["memory"])
            if kind in ("external", "irq", "pmu", "perfmon", "firewall", "faultcap"):
                blocks[-1]["size"] = b.get("size", span)
            if kind == "external" and b.get("bus", "ext") != "ext":   # Wave 3: standard APB4 / AXI4-Lite master port
                blocks[-1]["ext_bus"] = b["bus"]
                if b["bus"] == "axi4-lite" and span > (1 << 29):
                    fs.append(_f("FC840", f"/blocks/{i}/size", f"{nm}: an AXI4-Lite external region is at most 512 MiB (offset bits 31:29 carry AxPROT inside the fabric)",
                                 "Lower size, or split the region into several blocks."))
            for k7, m7 in (("require_secure", "require_secure"), ("require_privileged", "require_privileged"), ("firewall", "lockable"),
                           ("timeout_cycles", "timeout_cycles"), ("shadow", "shadow"), ("shadow_commit", "shadow_commit"),
                           ("soft_reset", "soft_reset"), ("_softrst_ctrl", "softrst_ctrl")):   # Phase 7A, 7C
                if b.get(k7):
                    blocks[-1][m7] = b[k7]
            if b.get("block_ot"):
                blocks[-1]["_block_ot"] = b["block_ot"]
            if par:
                blocks[-1]["array"] = {"name": par["name"], "index": k, "sub": par["sub"], "offset": par["offset"],
                                       "stride": par["stride"], "base": par["base"], "count": par["count"]}
            if b.get("_id_rom"):
                blocks[-1]["id_rom"] = True
            if b.get("registers"):
                blocks[-1]["registers"] = copy.deepcopy(b["registers"])
                if b.get("hw_ports"):
                    blocks[-1]["hw_ports"] = True
                from .csrgen import needs_custom
                if needs_custom(b):
                    blocks[-1]["csr_module"] = f"{raw['chip']}_{b['name']}_csr"
                if b.get("rdl"):
                    blocks[-1]["rdl"] = b["rdl"]
    blocks.sort(key=lambda x: x["base"])
    for a, b in zip(blocks, blocks[1:]):
        if a["base"] + a["span"] > b["base"]:
            fs.append(_f("FC107", "/blocks", f"{a['name']} overlaps {b['name']}", "Move one of the bases."))
    idx = {b["name"]: t for t, b in enumerate(blocks)}
    fam = {}
    for b in blocks:
        fam.setdefault(b["family"], []).append(b["name"])
        if b.get("array"):
            fam.setdefault(b["array"]["name"], []).append(b["name"])
    masters = []
    for i, m in enumerate(sorted(raw["masters"], key=lambda m: (-m.get("priority", 0), raw["masters"].index(m))) if raw.get("arbitration") == "priority" else raw["masters"]):
        bus = m["bus"]
        if bus not in BUSES:
            fs.append(_f("FC108", f"/masters/{m['name']}/bus", f"bus '{bus}' has no plugin", f"Implemented: {sorted(BUSES)}"))
            continue
        ot = m.get("ot_depth", 1)
        ot_auto = ot == "auto"
        if ot_auto:
            ot = (raw.get("_auto_ot") or {}).get(m["name"], 1)
        if ot > BUSES[bus]["max_ot"]:
            fs.append(_f("FC109", f"/masters/{m['name']}/ot_depth", f"{bus} supports at most {BUSES[bus]['max_ot']} outstanding", "Lower ot_depth."))
        off = m["view"].get("base_offset", 0)
        ivs = []
        for key, acc in sorted(m["view"].get("access", {}).items()):
            targets = [key] if key in idx else fam.get(key, [])
            if not targets:
                known = {b["name"] for b in raw["blocks"]} | {b["_parent"]["name"] for b in raw["blocks"] if b.get("_parent")}
                if key not in known:
                    fs.append(_f("FC110", f"/masters/{m['name']}/view/access/{key}", f"unknown block '{key}'", "Use a block name."))
                continue   # disabled by a variant: unreachable
            acc = {"perm": acc} if isinstance(acc, str) else acc
            sx = {k: True for k, a in (("sec", "require_secure"), ("priv", "require_privileged")) if acc.get(a)}   # Phase 7A view-entry security
            for tn in targets:
                b = blocks[idx[tn]]
                lo = off + b["base"]
                cuts = [(0, b["span"], acc["perm"])]
                for r in sorted(acc.get("regions", []), key=lambda r: r["offset"]):
                    if r["offset"] + r["size"] > b["span"]:
                        fs.append(_f("FC111", f"/masters/{m['name']}/view/access/{key}", f"region 0x{r['offset']:x}+0x{r['size']:x} beyond {tn} span", "Shrink it."))
                        continue
                    nc = []
                    for (a, z, p) in cuts:
                        ra, rz = r["offset"], r["offset"] + r["size"]
                        if rz <= a or ra >= z:
                            nc.append((a, z, p))
                            continue
                        if a < ra:
                            nc.append((a, ra, p))
                        nc.append((max(a, ra), min(z, rz), r["perm"]))
                        if rz < z:
                            nc.append((rz, z, p))
                    cuts = nc
                for (a, z, p) in cuts:
                    ivs.append({"lo": lo + a, "hi": lo + z, "block": tn, "tgt": idx[tn], "view_base": lo, "perm": p, **sx})
        ivs.sort(key=lambda v: v["lo"])
        if ivs and ivs[-1]["hi"] > 1 << 32:
            fs.append(_f("FC112", f"/masters/{m['name']}/view/base_offset", "view exceeds 32-bit space", "Lower base_offset."))
        masters.append({"name": m["name"], "bus": bus, "ot_depth": ot, "priority": m.get("priority", 0), "base_offset": off,
                        "frozen": bool(m.get("frozen", False)), "map": ivs})
        if bus == "axi4-lite":   # Phase 6: same-cycle AW/W vs AR arbitration
            masters[-1]["rw_policy"] = m.get("rw_policy", raw.get("rw_policy", "write_first"))
        if ot_auto:
            masters[-1]["ot_auto"] = True
        if m.get("traffic"):
            masters[-1]["traffic"] = copy.deepcopy(m["traffic"])
    for m in masters:
        if not m["map"]:
            fs.append(_f("FC113", f"/masters/{m['name']}/view", f"master '{m['name']}' reaches nothing", "Add view.access entries.", "warning"))
    leaf = raw.get("leaf_bus", "apb4")
    if leaf not in LEAF_BUSES:
        fs.append(_f("FC114", "/leaf_bus", f"leaf bus '{leaf}' has no plugin", f"Implemented: {sorted(LEAF_BUSES)}"))
    tot = sum(m["ot_depth"] for m in masters) or 1
    aw = max(2, (tot - 1).bit_length())
    crossings = [{"block": b["name"], "from": fc, "to": b["clock"], "kind": "async_gray_fifo", "depth": 1 << aw} for b in blocks if b["async"]]
    model = {"chip": raw["chip"], "variant": variant, "fabric_clock": fc, "arbitration": raw.get("arbitration", "round_robin"),
             "leaf_bus": leaf, "clocks": clocks, "power_domains": pds, "blocks": blocks, "masters": masters,
             "crossings": crossings, "order_depth": 1 << aw, "aw": aw, "overrides": list(overrides)}
    for k in ("physical", "boot", "perf_budgets"):
        if raw.get(k):
            model[k] = copy.deepcopy(raw[k])
    from . import p5b
    p5b.elaborate(raw, model, fs)
    from . import hier
    hier.plan(model, raw)
    from . import p7a
    p7a.elaborate(raw, model, fs)
    from . import p7b
    p7b.elaborate(raw, model, fs)
    from . import p7c
    p7c.elaborate(raw, model, fs)
    if raw.get("partitions") is not None:   # Phase 8 explicit hierarchy (opt-in)
        from . import splitters
        splitters.elaborate(raw, model, fs)
    for b in blocks:   # Phase 7A memory atomicity / commit-policy consistency
        g = b.get("memory") or {}
        if g.get("atom_ok") is False:
            fs.append(_f("FC810", f"/blocks/{b['family']}/memory/atomicity", f"memory {b['name']}: atomicity {g['atomicity']} needs commit_policy "
                         f"{ {'commit_on_last_word_only': 'on_last_word', 'shadow': 'explicit_flush'}[g['atomicity']]} (has {g['commit_policy']})",
                         "Drop commit_policy or pick a matching atomicity."))
    return model, fs


def check_frozen_baseline(model, base_ir, allow_override=False):
    """Frozen items recorded in a previous IR must come out identical (no silent change)."""
    fs, ovr = [], []
    for key in ("blocks", "masters"):
        cur = {x["name"]: x for x in model[key]}
        for old in base_ir.get(key, []):
            if not old.get("frozen"):
                continue
            new = cur.get(old["name"])
            if new != old:
                rec = {"variant": "baseline", "kind": key[:-1], "name": old["name"], "field": "*", "old": old, "new": new}
                if allow_override:
                    ovr.append(rec)
                else:
                    fs.append(_f("FC604", f"/{key}/{old['name']}", f"frozen {key[:-1]} '{old['name']}' differs from the baseline IR",
                                 "Restore it, or pass --allow-override to record the change."))
    model["overrides"] = model["overrides"] + ovr
    return fs


# ---- emit -------------------------------------------------------------------------------------
def _rst_port(c):
    return f"rst_{c['name']}" if c["reset"] == "active_high" else f"rst_n_{c['name']}"


def _rng(i, lo, hi):
    hi_t = f"{{1'b0, m_addr[{i}]}} < 33'h{hi:09x}" if hi < (1 << 32) else ""
    lo_t = f"m_addr[{i}] >= 32'h{lo:08x}" if lo else ""
    return " && ".join(x for x in (lo_t, hi_t) if x) or "1'b1"


def _decode(m, i, T):
    from . import hier
    L = [f"  // master {m['name']} view decode (base_offset 0x{m['base_offset']:x}); unmapped -> DECERR, perm fail -> SLVERR",
         "  always_comb begin",
         f"    m_tgt[{i}] = TW'({T}); m_code[{i}] = 2'b11; m_off[{i}] = 32'd0;",
         f"    if (m_req_valid[{i}]) begin"]
    first = True
    for v in m["map"]:
        ok_r, ok_w = PERM_RD[v["perm"]], PERM_WR[v["perm"]]
        cond = _rng(i, v["lo"], v["hi"])
        allow = "1'b1" if ok_r and ok_w else "!m_we[%d]" % i if ok_r else "m_we[%d]" % i if ok_w else "1'b0"
        L.append(f"      {'if' if first else 'else if'} ({cond}) begin  // {v['block']} {v['perm']}")
        L.append(f"        m_off[{i}] = {hier.off_expr(f'm_addr[{i}]', v['view_base'], v['hi'])};")   # mask when aligned (Phase 6)
        L.append(f"        if ({allow}) begin m_tgt[{i}] = TW'({v['tgt']}); m_code[{i}] = 2'b00; end else m_code[{i}] = 2'b10;")
        L.append("      end")
        first = False
    L += ["    end", "  end"]
    return L


def emit_fabric(M):
    ch, fc = M["chip"], M["fabric_clock"]
    clocks, pds, blocks, masters = M["clocks"], M["power_domains"], M["blocks"], M["masters"]
    N, T, AW = len(masters), len(blocks), M["aw"]
    grouped = (M.get("hierarchy") or {}).get("mode") == "grouped"
    tw = max(1, T.bit_length())
    part = bool(M.get("partitions"))   # Phase 8: standalone splitters replace the flat core
    used_clk = sorted({fc} | {b["clock"] for b in blocks})
    sw_pds = sorted({b["power_domain"] for b in blocks if pds[b["power_domain"]]["switchable"]})
    ports = []
    for c in used_clk:
        ports += [f"  input  logic clk_{c}", f"  input  logic {_rst_port(clocks[c])}"]
    for p in sw_pds:
        ports.append(f"  input  logic pwr_on_{p}")
    from . import p7a
    for m in masters:
        for d, w, n in (p7a.master_ports(M, m) or BUSES[m["bus"]]["ports"]):
            ports.append(f"  {d:6s} logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{m['name']}_{n}")
    for b in blocks:
        if b.get("softrst_ctrl"):   # Phase 7C: the soft-reset CSR block's hw ports stay inside the fabric
            continue
        for d, w, n in block_ports(b):
            ports.append(f"  {d:6s} logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{b['name']}_{n}")
    from . import p5b
    from . import splitters as _sp
    for d, w, n in p5b.qchannel_ports(M) + p7a.top_ports(M) + _sp.top_ports(M):
        ports.append(f"  {d:6s} logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{n}")
    L = [f"// Generated by {VER}. Do not edit; edit the spec and regenerate.",
         f"// Fabric '{ch}'{' variant ' + M['variant'] if M['variant'] else ''}: {N} masters ({M['arbitration']}), {T} blocks, leaf bus {M['leaf_bus']}.",
         f"module {ch}_fabric (", ",\n".join(ports), ");",
         f"  localparam int TW = {tw};",
         f"  localparam int N = {N};",
         "  localparam int MW = (N > 1) ? $clog2(N) : 1;  // master-index width (Phase 3 fix: was $clog2(N+1), too wide for N = 2^k)"]
    for c in used_clk:
        cc = clocks[c]
        L.append(f"  logic rn_{c}; assign rn_{c} = {'!' if cc['reset'] == 'active_high' else ''}{_rst_port(cc)};")
    L += [f"  logic [N-1:0] m_req_valid, m_req_ready, m_resp_valid, m_resp_ready, m_we;",
          f"  logic [{p7a.rqw(M) - 1}:0] m_req_data [0:N-1];", f"  logic [34:0] m_resp_data [0:N-1];",
          f"  logic [31:0] m_addr [0:N-1]; logic [31:0] m_off [0:N-1];",
          f"  logic [TW-1:0] m_tgt [0:N-1]; logic [1:0] m_code [0:N-1];"]
    hdr_end = len(L)
    for i, m in enumerate(masters):
        bp = BUSES[m["bus"]]
        conns = ", ".join(f".s_{n}({m['name']}_{n})" for _, _, n in bp["ports"])
        rwp = f", .RWP({RW_POLICY[m['rw_policy']]})" if m.get("rw_policy") else ""
        q = "m0_valid[%d]), .req_ready(m0_ready[%d]), .req_data(m0_data[%d])" % (i, i, i) if grouped else "m_req_valid[%d]), .req_ready(m_req_ready[%d]), .req_data(m_req_data[%d])" % (i, i, i)
        ml = p7a.master_lines(M, i, m, grouped, rwp)
        if ml is not None:   # Phase 7A master edge (widened bundle / broadcast expanders / timeout-code normalisation)
            L += ml
            if not grouped:
                dl = _decode(m, i, T)
                L += [x.replace(f"m_tgt[{i}]", f"m_tgt_d[{i}]").replace(f"m_code[{i}]", f"m_code_d[{i}]") for x in dl] if M.get("security_stage") else dl
            continue
        L += [f"  // master {i}: {m['name']} ({m['bus']}, OT {m['ot_depth']}{', ' + m['rw_policy'] if m.get('rw_policy') else ''})",
              f"  {bp['module']} #(.OT({m['ot_depth']}){rwp}) u_m_{m['name']} (.clk(clk_{fc}), .rst_n(rn_{fc}), {conns},",
              f"    .req_valid({q},",
              f"    .resp_valid(m_resp_valid[{i}]), .resp_ready(m_resp_ready[{i}]), .resp_data(m_resp_data[{i}]));",
              f"  assign m_we[{i}] = m_req_data[{i}][68]; assign m_addr[{i}] = m_req_data[{i}][67:36];"]
        if not grouped:
            dl = _decode(m, i, T)
            L += [x.replace(f"m_tgt[{i}]", f"m_tgt_d[{i}]").replace(f"m_code[{i}]", f"m_code_d[{i}]") for x in dl] if M.get("security_stage") else dl
    # target-side arrays (index T = local error responder)
    if grouped:
        from . import hier
        core = hier.emit_core(M)
        from . import p5b as _p5b
        L[hdr_end:hdr_end] = core[:4] + _p5b.hold_decls(M) + p7a.decls(M, True)   # grouped-core declarations precede the master adapters
        L += p7a.deny_map(core[4:], M)
    elif part:
        from . import splitters
        L += splitters.core_lines(M)
    elif N > 1:
        L += _pm_core(M)
    else:
     L += [f"  logic [{T}:0] t_in_valid, t_in_ready, t_resp_valid, t_resp_ready;",
          f"  logic [68:0] t_in_data; logic [34:0] t_resp_data [0:{T}];",
          f"  logic [N-1:0] arb_req, gnt; logic [7:0] gidx; logic ord_in_ready, ord_out_valid, any_gnt;",
          f"  logic [7+TW:0] ord_out; logic [7:0] hm; logic [TW-1:0] ht; logic [TW-1:0] sel_tgt;",
          "  always_comb begin",
          "    for (int i = 0; i < N; i++) arb_req[i] = m_req_valid[i] && t_in_ready[m_tgt[i]] && ord_in_ready;",
          "  end",
          f"  fc_arb #(.N(N), .RR(1'b{1 if M['arbitration'] == 'round_robin' else 0})) u_arb (.clk(clk_{fc}), .rst_n(rn_{fc}), .req(arb_req), .adv(any_gnt), .gnt(gnt), .gidx(gidx));",
          "  assign any_gnt = |gnt;",
          "  assign m_req_ready = gnt;",
          "  always_comb begin",
          "    sel_tgt = '0; t_in_data = '0;",
          "    for (int i = 0; i < N; i++) if (gnt[i]) begin",
          "      sel_tgt = m_tgt[i];",
          "      t_in_data = (m_tgt[i] == TW'(" + str(T) + ")) ? {m_we[i], 30'd0, m_code[i], 32'd0, 4'd0} : {m_we[i], m_off[i], m_req_data[i][35:0]};",
          *[f"      if (m_tgt[i] == TW'({t})) t_in_data[67:65] = m_prot[i] ^ 3'b010;   // {b['name']}: AXI4-Lite external, carry AxPROT" for t, b in enumerate(blocks) if b.get("ext_bus") == "axi4-lite"],
          "    end",
          f"    for (int t = 0; t <= {T}; t++) t_in_valid[t] = any_gnt && (sel_tgt == TW'(t));",
          "  end",
          f"  // issue-order FIFO {{master, target}}: responses return in grant order (depth {M['order_depth']} = sum OT rounded up)",
          f"  fc_fifo #(.W({8 + tw}), .AW({AW})) u_order (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(any_gnt), .in_ready(ord_in_ready),",
          "    .in_data({gidx, sel_tgt}), .out_valid(ord_out_valid), .out_ready(ord_out_valid && t_resp_valid[ht] && m_resp_ready[hm[MW-1:0]]), .out_data(ord_out));",
          "  assign hm = ord_out[7+TW:TW]; assign ht = ord_out[TW-1:0];",
          "  always_comb begin",
          "    for (int i = 0; i < N; i++) begin m_resp_valid[i] = ord_out_valid && t_resp_valid[ht] && (hm == 8'(i)); m_resp_data[i] = t_resp_data[ht]; end",
          f"    for (int t = 0; t <= {T}; t++) t_resp_ready[t] = ord_out_valid && (ht == TW'(t)) && m_resp_ready[hm[MW-1:0]];",
          "  end",
          "  // local error responder (unmapped: DECERR, permission: SLVERR)",
          f"  logic [2:0] err_q;   // error leaf keeps only {{we, code}} (Phase 6)",
          f"  fc_fifo #(.W(3), .AW({AW})) u_err (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(t_in_valid[{T}]), .in_ready(t_in_ready[{T}]),",
          f"    .in_data({{t_in_data[68], t_in_data[37:36]}}),",
          f"    .out_valid(t_resp_valid[{T}]), .out_ready(t_resp_ready[{T}]), .out_data(err_q));",
          f"  assign t_resp_data[{T}] = {{err_q, 32'd0}};"]
    if not grouped:
        L = L[:hdr_end] + p7a.decls(M, False) + p7a.deny_map(L[hdr_end:], M)
        L[hdr_end:hdr_end] = _prot_lines(M)
        L += p5b.hold_decls(M)
    leaf = LEAF_BUSES[M["leaf_bus"]]
    for t, b in enumerate(blocks):
        nm, pd = b["name"], pds[b["power_domain"]]
        tc = b["clock"]
        blk_start = len(L)
        L.append(f"  // block {t}: {nm} @0x{b['base']:08x} span 0x{b['span']:x}, clock {tc}, power {pd['name']}{' (async: gray CDC FIFO)' if b['async'] else ''}")
        L += [f"  logic {nm}_dv, {nm}_dr, {nm}_rv, {nm}_rr; logic [68:0] {nm}_dd; logic [34:0] {nm}_rd;",
              f"  logic {nm}_lv, {nm}_lr, {nm}_bv, {nm}_br; logic [68:0] {nm}_ld; logic [34:0] {nm}_bd;",
              f"  logic {nm}_crst_n, {nm}_trst_n, {nm}_clk;"]
        QA = b.get("queue_aw", AW)
        QC = max(2, QA)
        guard = pd["switchable"] or (b["async"] and not (b.get("soft_reset") and M.get("soft_reset")))
        if guard and not b.get("p9_iso"):   # Phase 9: isolated once at the partition boundary instead
            # Wave 1: an async crossing and/or a switchable domain sits behind fc_iso, driven by a ready level that needs
            # the synchronized pwr_on AND both crossing sides out of reset; both reset synchronizers see every reset.
            pn = pd["name"]
            ar = " && ".join([f"rn_{fc}"] + ([f"rn_{tc}"] if tc != fc else []) + ([f"pwr_on_{pn}"] if pd["switchable"] else []))
            L.append(f"  logic {nm}_tok, {nm}_tbk, {nm}_rdy;" + (f" logic {nm}_pws;" if pd["switchable"] else ""))
            iso_at = len(L)
            L += [f"  fc_iso #(.AW({AW}), .MODE(1'b{1 if pd.get('iso_mode') == 'value' and pd['switchable'] else 0}), .SAFE(32'h{pd.get('iso_value', 0) if pd['switchable'] else 0:08x})) u_iso_{nm} (.clk(clk_{fc}), .rst_n(rn_{fc}), .pwr_on({nm}_rdy),",
                  f"    .u_req_valid(t_in_valid[{t}]), .u_req_ready(t_in_ready[{t}]), .u_req_data(t_in_data),",
                  f"    .u_resp_valid(t_resp_valid[{t}]), .u_resp_ready(t_resp_ready[{t}]), .u_resp_data(t_resp_data[{t}]),",
                  f"    .d_req_valid({nm}_dv), .d_req_ready({nm}_dr), .d_req_data({nm}_dd), .d_resp_valid({nm}_rv), .d_resp_ready({nm}_rr), .d_resp_data({nm}_rd));",
                  f"  fc_rst_sync u_crst_{nm} (.clk(clk_{fc}), .arst_n({ar}), .rst_n({nm}_crst_n));",
                  f"  fc_rst_sync u_trst_{nm} (.clk(clk_{tc}), .arst_n({ar}), .rst_n({nm}_trst_n));",
                  f"  fc_sync_2ff u_tok_{nm} (.clk(clk_{tc}), .rst_n({nm}_trst_n), .d(1'b1), .q({nm}_tok));   // far side out of reset",
                  f"  fc_sync_2ff u_tbk_{nm} (.clk(clk_{fc}), .rst_n({nm}_crst_n), .d({nm}_tok), .q({nm}_tbk));"]
            if pd["switchable"]:
                L += [f"  fc_sync_2ff u_pws_{nm} (.clk(clk_{fc}), .rst_n(rn_{fc}), .d(pwr_on_{pn}), .q({nm}_pws));",
                      f"  assign {nm}_rdy = {nm}_pws && {nm}_tbk;"]
            else:
                L.append(f"  assign {nm}_rdy = {nm}_tbk;")
            if pd["switchable"] and pd.get("qchannel") and not grouped:   # PWR-5 (grouped core: held at the arbiter instead): hold new requests while the domain is quiesced (Q_STOPPED)
                pn = pd["name"]
                L[iso_at + 1] = L[iso_at + 1].replace(f".u_req_valid(t_in_valid[{t}])", f".u_req_valid(t_in_valid[{t}] && !q_hold_{pn})").replace(
                    f".u_req_ready(t_in_ready[{t}])", f".u_req_ready({nm}_ur)")
                L.insert(iso_at, f"  logic {nm}_ur; assign t_in_ready[{t}] = {nm}_ur && !q_hold_{pn};")
        elif b.get("soft_reset") and M.get("soft_reset"):   # Phase 7C drain-before-reset controller
            from . import p7c
            L += p7c.ctrl_lines(M, b, t) + [f"  assign {nm}_crst_n = rn_{fc};", f"  assign {nm}_trst_n = rn_{fc};"]
        else:
            L += [f"  assign {nm}_dv = t_in_valid[{t}]; assign t_in_ready[{t}] = {nm}_dr; assign {nm}_dd = t_in_data;",
                  f"  assign t_resp_valid[{t}] = {nm}_rv; assign {nm}_rr = t_resp_ready[{t}]; assign t_resp_data[{t}] = {nm}_rd;",
                  f"  assign {nm}_crst_n = rn_{fc};"]
            L.append(f"  fc_rst_sync u_trst_{nm} (.clk(clk_{tc}), .arst_n(rn_{tc}), .rst_n({nm}_trst_n));" if b["async"] else f"  assign {nm}_trst_n = rn_{fc};")
        if pd.get("clock_gate"):
            L.append(f"  fc_icg u_icg_{nm} (.clk(clk_{tc}), .en({nm}_trst_n), .test_en(1'b0), .gclk({nm}_clk));")
        else:
            L.append(f"  assign {nm}_clk = clk_{tc};")
        if b["async"]:
            L += [f"  fc_cdc_fifo #(.W(69), .AW({QC})) u_cdcq_{nm} (.wclk(clk_{fc}), .wrst_n({nm}_crst_n), .in_valid({nm}_dv), .in_ready({nm}_dr), .in_data({nm}_dd),",
                  f"    .rclk({nm}_clk), .rrst_n({nm}_trst_n), .out_valid({nm}_lv), .out_ready({nm}_lr), .out_data({nm}_ld));",
                  f"  fc_cdc_fifo #(.W(35), .AW({QC})) u_cdcs_{nm} (.wclk({nm}_clk), .wrst_n({nm}_trst_n), .in_valid({nm}_bv), .in_ready({nm}_br), .in_data({nm}_bd),",
                  f"    .rclk(clk_{fc}), .rrst_n({nm}_crst_n), .out_valid({nm}_rv), .out_ready({nm}_rr), .out_data({nm}_rd));"]
        else:
            L += [f"  fc_fifo #(.W(69), .AW({QA})) u_q_{nm} (.clk({nm}_clk), .rst_n({nm}_crst_n), .in_valid({nm}_dv), .in_ready({nm}_dr), .in_data({nm}_dd),",
                  f"    .out_valid({nm}_lv), .out_ready({nm}_lr), .out_data({nm}_ld));",
                  f"  fc_fifo #(.W(35), .AW({QA})) u_s_{nm} (.clk({nm}_clk), .rst_n({nm}_crst_n), .in_valid({nm}_bv), .in_ready({nm}_br), .in_data({nm}_bd),",
                  f"    .out_valid({nm}_rv), .out_ready({nm}_rr), .out_data({nm}_rd));"]
        leaf_at = len(L)
        if b.get("kind") in ("external", "memory", "irq", "pmu", "perfmon", "firewall", "faultcap") or b.get("csr_module"):
            L += _p5_instance(M, b, AW)
            L = p7a.wrap_timeout(L, leaf_at, b, QA)
            if b.get("link_stages"):
                L[blk_start:] = _with_slices(L[blk_start:], b, t, fc, AW)
            if grouped or part:
                L[blk_start:] = [re.sub(r"\bt_in_data\b", f"t_in_data_g[{t}]", x) for x in L[blk_start:]]
            L[blk_start:] = _p9_dom(L[blk_start:], b, fc)
            continue
        sig = ", ".join(f"{nm}_{s}" for s, _ in leaf["signals"])
        L += ["  " + "; ".join(f"logic {'[%d:0] ' % (w - 1) if w > 1 else ''}{nm}_{s}" for s, w in leaf["signals"]) + ";",
              f"  {leaf['module']} u_leaf_{nm} (.clk({nm}_clk), .rst_n({nm}_trst_n), .req_valid({nm}_lv), .req_ready({nm}_lr), .req_data({nm}_ld),",
              f"    .resp_valid({nm}_bv), .resp_ready({nm}_br), .resp_data({nm}_bd),",
              "    " + ", ".join(f".{s}({nm}_{s})" for s, _ in leaf["signals"]) + ");",
              f"  {leaf['regs']} #(.NREGS({b['regs']}){_reg_params(b)}) u_regs_{nm} (.clk({nm}_clk), .rst_n({nm}_trst_n), " + ", ".join(f".{s}({nm}_{s})" for s, _ in leaf["signals"]) + ");"]
        del sig
        L = p7a.wrap_timeout(L, leaf_at, b, QA)
        if b.get("link_stages"):
            L[blk_start:] = _with_slices(L[blk_start:], b, t, fc, AW)
        if grouped or part:
            L[blk_start:] = [re.sub(r"\bt_in_data\b", f"t_in_data_g[{t}]", x) for x in L[blk_start:]]
        L[blk_start:] = _p9_dom(L[blk_start:], b, fc)
    L += p5b.qchannel_logic(M)
    L += p7a.tail_lines(M, grouped)
    L += _sec_checks(M, grouped, part)
    L.append("endmodule")
    from . import p7b, p7c
    return p7c.post_fabric(M, p7b.post_fabric(M, "\n".join(L) + "\n"))


def _sec_checks(M, grouped, part):
    """Wave 3: post-security checks that run in any simulator (+define+FC_SIM_ASSERT). Each check is derived from the
    spec (view range, perm, require_secure / require_privileged, firewall lock bit), not from the generated security
    stage, and checks the routed result (m_tgt / m_code after AxPROT and firewall) plus the target request valids."""
    if not M.get("security_stage"):
        return []
    T, B = len(M["blocks"]), M["blocks"]
    lay = (M.get("bundle") or {}).get("layout") or {}
    fw = M.get("firewall")
    L = ["BTifdef FC_SIM_ASSERT",
         "  // post-security checks (simulation only): a denied request goes to the local error leaf with a non-OKAY code",
         "  // and never raises a target request valid; an allowed request reaches its target."]
    chk = []
    for i, m in enumerate(M["masters"]):
        s = m.get("security") or {}
        if s.get("prot_ports"):
            pl = lay["prot"][0]
            ns, pv = f"m_req_data[{i}][{pl + 1}]", f"m_req_data[{i}][{pl}]"
        else:
            ns, pv = ("1'b0" if s.get("secure", False) else "1'b1"), ("1'b1" if s.get("privileged", False) else "1'b0")
        hi = ""
        if lay.get("addr_hi"):
            a0 = lay["addr_hi"][0]
            hi = f"(m_req_data[{i}][{a0 + 31}:{a0}] != 32'h{s.get('addr_hi', 0) & 0xFFFFFFFF:08x})"
        for v in m["map"]:
            b = B[v["tgt"]]
            terms = []
            if v.get("sec") or b.get("require_secure"):
                terms.append(ns)
            if v.get("priv") or b.get("require_privileged"):
                terms.append(f"!{pv}")
            k = fw["bits"].get(b["name"]) if fw else None
            if k is not None and not s.get("firewall_exempt"):
                terms.append(f"(m_we[{i}] ? fw_wlock[{k}] : fw_rlock[{k}])")
            if hi:
                terms.append(hi)
            rng = f"m_req_valid[{i}] && {_rng(i, v['lo'], v['hi'])}"
            ok_r, ok_w = PERM_RD[v["perm"]], PERM_WR[v["perm"]]
            perm = "1'b1" if ok_r and ok_w else f"!m_we[{i}]" if ok_r else f"m_we[{i}]" if ok_w else "1'b0"
            dn = " || ".join(terms) or "1'b0"
            tag = f"{m['name']}_{v['block']}_{v['lo']:x}"
            if terms:
                chk.append(f"    if ({rng} && ({dn}) && !(m_tgt[{i}] == TW'({T}) && m_code[{i}] != 2'b00)) $error(QFC_ASSERT_FAIL a_{tag}_denied: denial not routed to the error leafQ);")
                if not (grouped or part):
                    chk.append(f"    if (gnt[{i}] && {rng} && ({dn}) && (|t_in_valid[{T - 1}:0])) $error(QFC_ASSERT_FAIL a_{tag}_no_req_valid: denied request raised a target req_validQ);")
            if perm != "1'b0":
                chk.append(f"    if ({rng} && ({perm}) && !({dn}) && m_tgt[{i}] != TW'({v['tgt']})) $error(QFC_ASSERT_FAIL a_{tag}_allowed: allowed request not routed to {v['block']}Q);")
    fc = M["fabric_clock"]
    L += [f"  always @(posedge clk_{fc}) if (rn_{fc}) begin"] + chk + ["  end", "BTendif"]
    return [x.replace("BT", chr(96)).replace("Q);", chr(34) + ");").replace("$error(Q", "$error(" + chr(34)) for x in L]


def _pm_core(M):
    """Wave 3 flat core, N > 1 masters: per-master response return. Each master has its own order FIFO (target index of
    every request in flight, T = local error) and its own local-error FIFO; each target reached by more than one master
    has an owner FIFO (master index of every request in flight to it). Master i takes a response as soon as its oldest
    request's target answers and that target's oldest owner is i. Per-master order stays strict, a response costs no
    extra cycle, and a slow target only holds the masters that wait on it (no cross-master head-of-line blocking)."""
    fc, T, AW, N = M["fabric_clock"], len(M["blocks"]), M["aw"], len(M["masters"])
    reach = {}
    for i, m in enumerate(M["masters"]):
        for v in m["map"]:
            reach.setdefault(v["tgt"], set()).add(i)
    shared = sorted(t for t, ms in reach.items() if len(ms) > 1)
    tm = M.get("_pm_note")
    del tm
    L = [f"  logic [{T}:0] t_in_valid, t_in_ready, t_resp_valid, t_resp_ready;",
         f"  logic [68:0] t_in_data; logic [34:0] t_resp_data [0:{T}];",
         "  logic [N-1:0] arb_req, gnt; logic [7:0] gidx; logic ord_in_ready, any_gnt;",
         "  logic [TW-1:0] sel_tgt;",
         "  logic [N-1:0] om_ir, om_v, om_pop, em_ir, em_v; logic [TW-1:0] om_q [0:N-1]; logic [2:0] em_q [0:N-1];",
         f"  logic [{T}:0] ow_ok; logic [MW-1:0] t_own [0:{T}];",
         "  always_comb begin",
         "    for (int i = 0; i < N; i++) arb_req[i] = m_req_valid[i] && t_in_ready[m_tgt[i]] && om_ir[i] && em_ir[i] && ow_ok[m_tgt[i]];",
         "  end",
         f"  fc_arb #(.N(N), .RR(1'b{1 if M['arbitration'] == 'round_robin' else 0})) u_arb (.clk(clk_{fc}), .rst_n(rn_{fc}), .req(arb_req), .adv(any_gnt), .gnt(gnt), .gidx(gidx));",
         "  assign any_gnt = |gnt;",
         "  assign m_req_ready = gnt;",
         "  assign ord_in_ready = &((om_ir & em_ir) | ~gnt);",
         "  always_comb begin",
         "    sel_tgt = '0; t_in_data = '0;",
         "    for (int i = 0; i < N; i++) if (gnt[i]) begin",
         "      sel_tgt = m_tgt[i];",
         "      t_in_data = (m_tgt[i] == TW'(" + str(T) + ")) ? {m_we[i], 30'd0, m_code[i], 32'd0, 4'd0} : {m_we[i], m_off[i], m_req_data[i][35:0]};",
         *[f"      if (m_tgt[i] == TW'({t})) t_in_data[67:65] = m_prot[i] ^ 3'b010;   // {b['name']}: AXI4-Lite external, carry AxPROT" for t, b in enumerate(M["blocks"]) if b.get("ext_bus") == "axi4-lite"],
         "    end",
         f"    for (int t = 0; t <= {T}; t++) t_in_valid[t] = any_gnt && (sel_tgt == TW'(t));",
         "  end",
         f"  // per-master response return (Wave 3): order FIFO + local-error FIFO per master (depth {M['order_depth']}), owner FIFO per shared target",
         f"  assign t_in_ready[{T}] = 1'b1; assign t_resp_valid[{T}] = 1'b0; assign t_resp_data[{T}] = '0; assign ow_ok[{T}] = 1'b1; assign t_own[{T}] = '0;"]
    for i in range(N):
        L += [f"  fc_fifo #(.W(TW), .AW({AW})) u_order_m{i} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(gnt[{i}]), .in_ready(om_ir[{i}]), .in_data(sel_tgt),",
              f"    .out_valid(om_v[{i}]), .out_ready(om_pop[{i}]), .out_data(om_q[{i}]));",
              f"  fc_fifo #(.W(3), .AW({AW})) u_err_m{i} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(gnt[{i}] && t_in_valid[{T}]), .in_ready(em_ir[{i}]),",
              f"    .in_data({{t_in_data[68], t_in_data[37:36]}}), .out_valid(em_v[{i}]), .out_ready(om_pop[{i}] && (om_q[{i}] == TW'({T}))), .out_data(em_q[{i}]));"]
    for t in range(T):
        if t in shared:
            L += [f"  logic {M['blocks'][t]['name']}_owv;",
                  f"  fc_fifo #(.W(MW), .AW({AW})) u_towner_{t} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid(t_in_valid[{t}]), .in_ready(ow_ok[{t}]), .in_data(gidx[MW-1:0]),",
                  f"    .out_valid({M['blocks'][t]['name']}_owv), .out_ready(t_resp_valid[{t}] && t_resp_ready[{t}]), .out_data(t_own[{t}]));   // {M['blocks'][t]['name']}"]
        else:
            L.append(f"  assign ow_ok[{t}] = 1'b1; assign t_own[{t}] = MW'({min(reach.get(t, {0}))});   // {M['blocks'][t]['name']}: one master")
    L += ["  always_comb begin",
          "    for (int i = 0; i < N; i++) begin",
          "      m_resp_valid[i] = 1'b0; m_resp_data[i] = {em_q[i], 32'd0};",
          f"      if (om_v[i] && om_q[i] == TW'({T})) m_resp_valid[i] = em_v[i];",
          f"      else if (om_v[i]) begin m_resp_valid[i] = t_resp_valid[om_q[i]] && (t_own[om_q[i]] == MW'(i)); m_resp_data[i] = t_resp_data[om_q[i]]; end",
          "      om_pop[i] = m_resp_valid[i] && m_resp_ready[i];",
          "    end",
          f"    t_resp_ready = '0;",
          f"    for (int t = 0; t < {T}; t++)",
          "      for (int i = 0; i < N; i++) if (om_v[i] && om_q[i] == TW'(t) && t_own[t] == MW'(i)) t_resp_ready[t] = m_resp_ready[i];",
          "  end"]
    return L


def _prot_lines(M):
    """Wave 3: AxPROT of each master for AXI4-Lite external blocks (flat core only)."""
    if not any(b.get("ext_bus") == "axi4-lite" for b in M["blocks"]):
        return []
    L = ["  logic [2:0] m_prot [0:N-1];   // AxPROT per master (AXI4-Lite external blocks)"]
    lay = (M.get("bundle") or {}).get("layout")
    for i, m in enumerate(M["masters"]):
        if lay:
            pl = lay["prot"][0]
            L.append(f"  assign m_prot[{i}] = m_req_data[{i}][{pl + 2}:{pl}];")
        else:
            sec = m.get("security") or {}
            L.append(f"  assign m_prot[{i}] = 3'd{(0 if sec.get('secure', False) else 2) | (1 if sec.get('privileged', False) else 0)};   // static (no AxPROT ports)")
    return L


def _p9_dom(lines, b, fc):
    """Phase 9: a leaf inside a clocked / switchable partition runs in the partition domain (no per-leaf CDC)."""
    d = b.get("p9_dom")
    if not d:
        return lines
    return [re.sub(rf"\brn_{fc}\b", d["rst"], re.sub(rf"\bclk_{fc}\b", f"clk_{d['clk']}", x)) for x in lines]


def block_ports(b):
    """Phase 5A ports a block exports on the fabric top (without the instance prefix)."""
    from . import csrgen
    k = b.get("kind", "csr")
    if k in ("irq", "pmu", "perfmon"):
        from . import p5b
        return p5b.block_ports(b)
    if k == "external" and b.get("ext_bus") == "apb4":
        return [("output", 1, "ext_psel"), ("output", 1, "ext_penable"), ("output", 1, "ext_pwrite"), ("output", 32, "ext_paddr"),
                ("output", 32, "ext_pwdata"), ("output", 4, "ext_pstrb"), ("input", 32, "ext_prdata"), ("input", 1, "ext_pready"), ("input", 1, "ext_pslverr")]
    if k == "external" and b.get("ext_bus") == "axi4-lite":
        return [("output", 32, "ext_awaddr"), ("output", 3, "ext_awprot"), ("output", 1, "ext_awvalid"), ("input", 1, "ext_awready"),
                ("output", 32, "ext_wdata"), ("output", 4, "ext_wstrb"), ("output", 1, "ext_wvalid"), ("input", 1, "ext_wready"),
                ("input", 2, "ext_bresp"), ("input", 1, "ext_bvalid"), ("output", 1, "ext_bready"),
                ("output", 32, "ext_araddr"), ("output", 3, "ext_arprot"), ("output", 1, "ext_arvalid"), ("input", 1, "ext_arready"),
                ("input", 32, "ext_rdata"), ("input", 2, "ext_rresp"), ("input", 1, "ext_rvalid"), ("output", 1, "ext_rready")]
    if k == "external":
        return [("output", 1, "ext_req_valid"), ("input", 1, "ext_req_ready"), ("output", 1, "ext_req_write"), ("output", 32, "ext_req_addr"),
                ("output", 32, "ext_req_wdata"), ("output", 4, "ext_req_wstrb"), ("input", 1, "ext_resp_valid"), ("output", 1, "ext_resp_ready"),
                ("input", 32, "ext_resp_rdata"), ("input", 1, "ext_resp_err")]
    if k == "memory" and p7c.mem_core(b["memory"]):
        return p7c.mem_ports(b)
    if k == "memory":
        g = b["memory"]
        iw = max(1, (g["entries"] - 1).bit_length())
        w = g["width_bits"]
        p = [("output", 1, "mem_wr_en"), ("output", 1, "mem_rd_en"), ("output", iw, "mem_addr"), ("output", w, "mem_wdata"),
             ("output", w, "mem_wmask"), ("input", w, "mem_rdata"), ("input", 1, "mem_rvalid")]
        if g.get("hw_port"):
            p += [("input", 1, "hw_req_valid"), ("output", 1, "hw_req_ready"), ("input", 1, "hw_req_write"), ("input", iw, "hw_req_addr"),
                  ("input", w, "hw_req_wdata"), ("input", (w + 7) // 8, "hw_req_wstrb"), ("output", 1, "hw_resp_valid"), ("input", 1, "hw_resp_ready"),
                  ("output", w, "hw_resp_rdata")]
        return p
    if b.get("csr_module"):
        return csrgen.ports(b)
    return []


def _p5_instance(M, b, AW):
    nm = b["name"]
    k = b.get("kind", "csr")
    io = f".clk({nm}_clk), .rst_n({nm}_trst_n), .req_valid({nm}_lv), .req_ready({nm}_lr), .req_data({nm}_ld), .resp_valid({nm}_bv), .resp_ready({nm}_br), .resp_data({nm}_bd)"
    pp = ", ".join(f".{n}({nm}_{n})" for _, _, n in block_ports(b))
    if k in ("irq", "pmu", "perfmon"):
        from . import p5b
        return p5b.instance(M, b, AW, io)
    if k in ("firewall", "faultcap"):
        from . import p7a
        return p7a.instance(M, b, io)
    if k == "external" and b.get("ext_bus") == "apb4":
        return [f"  // external region, APB4 master port {nm}_ext_p* (one transfer at a time; PREADY wait states and PSLVERR pass through)",
                f"  fc_bus_apb4_m u_ext_{nm} ({io},", "    " + ", ".join(f".{n[4:]}({nm}_{n})" for _, _, n in block_ports(b)) + ");"]
    if k == "external" and b.get("ext_bus") == "axi4-lite":
        c = ", ".join(f".m_{n[4:]}({nm}_{n})" for _, _, n in block_ports(b) if n not in ("ext_awaddr", "ext_araddr", "ext_awprot", "ext_arprot"))
        return [f"  // external region, AXI4-Lite master port {nm}_ext_* (up to {1 << AW} in flight, in order). Offset bits 31:29 carry AxPROT ^ 3'b010",
                "  // from the fabric core (zero = non-secure, unprivileged, data: fail closed); the port sees them as AxPROT and a 29-bit offset.",
                f"  logic [31:0] {nm}_xaw, {nm}_xar;",
                f"  fc_p8_axil_m #(.OAW({AW})) u_ext_{nm} ({io},", f"    .m_awaddr({nm}_xaw), .m_araddr({nm}_xar), {c});",
                f"  assign {nm}_ext_awaddr = {{3'b000, {nm}_xaw[28:0]}}; assign {nm}_ext_awprot = {nm}_xaw[31:29] ^ 3'b010;",
                f"  assign {nm}_ext_araddr = {{3'b000, {nm}_xar[28:0]}}; assign {nm}_ext_arprot = {nm}_xar[31:29] ^ 3'b010;"]
    if k == "external":
        return [f"  // external region: no storage here; requests leave on {nm}_ext_req_*, in-order responses return on {nm}_ext_resp_*",
                f"  fc_ext_region #(.AW({AW})) u_ext_{nm} ({io},", f"    {pp});"]
    if k == "memory":
        g = b["memory"]
        w, iw = g["width_bits"], max(1, (g["entries"] - 1).bit_length())
        hwp = f", .HW_PORT(1'b1), .HW_PRIO({g['hw_prio_id']})" if g.get("hw_port") else ""
        hwp += (", .ATOM(1'b1)" if g.get("atom") else "") + (f", .MSC({g['max_stall_cycles']})" if g.get("max_stall_cycles") else "")   # Phase 7A
        if p7c.mem_core(g):
            return p7c.mem_instance(M, b, io, hwp)
        pre, tie = [], ""
        if not g.get("hw_port"):   # tie off the HW port (named nets, no empty pin connections)
            pre = [f"  logic {nm}_hw_nc_r, {nm}_hw_nc_v; logic [{w - 1}:0] {nm}_hw_nc_d;"]
            tie = (f", .hw_req_valid(1'b0), .hw_req_ready({nm}_hw_nc_r), .hw_req_write(1'b0), .hw_req_addr({iw}'d0), .hw_req_wdata({w}'d0),"
                   f" .hw_req_wstrb({(w + 7) // 8}'d0), .hw_resp_valid({nm}_hw_nc_v), .hw_resp_ready(1'b1), .hw_resp_rdata({nm}_hw_nc_d)")
        return [f"  // memory window: {g['entries']} x {g['width_bits']}b, stride {g['stride_bytes']} B ({g['align_bits']}-bit aligned), policy {g['commit_policy']}"
                + (f", HW port ({g['hw_sw_priority']})" if g.get("hw_port") else "") + (f", atomicity {g['atomicity']}" if g.get("atomicity") else "")
                + (f", max_stall_cycles {g['max_stall_cycles']}" if g.get("max_stall_cycles") else "")] + pre + [
                f"  fc_mem_coalesce #(.WIDTH({w}), .ENTRIES({g['entries']}), .STRIDE({g['stride_bytes']}), .POLICY({g['policy_id']}), .CTRL_OFF({g['ctrl_offset']}){hwp}) u_mem_{nm} ({io},",
                f"    {pp}{tie});"]
    if b.get("soft_reset") and M.get("soft_reset"):   # Phase 7C
        io = io.replace(f".rst_n({nm}_trst_n)", f".rst_n({nm}_trst_n), .warm_rst_n({nm}_wrst_n)")
    return [f"  {b['csr_module']} u_csr_{nm} ({io}" + (f",\n    {pp});" if pp else ");")]


def _reg_params(b):
    if not b.get("registers"):
        return ""
    from .rdl import sw_masks
    n = b["regs"]
    rst = wm = rm = 0
    for r in b["registers"]:
        i = r["offset"] // 4
        w, m = sw_masks(r)
        rst |= (r.get("reset", 0) & 0xFFFFFFFF) << (32 * i)
        wm |= w << (32 * i)
        rm |= m << (32 * i)
    hx = lambda v: f"{32 * n}'h{v:0{8 * n}x}"
    return f", .RST({hx(rst)}), .WMASK({hx(wm)}), .RMASK({hx(rm)})"


def _with_slices(lines, b, t, fc, AW):
    """Insert b['link_stages'] register slices each way between the fabric core and block t (distance-driven, Phase 3)."""
    nm, k = b["name"], b["link_stages"]
    subs = [(f"t_in_valid[{t}]", f"{nm}_lk_qv[{k}]"), (f"t_in_ready[{t}]", f"{nm}_lk_qr[{k}]"), ("t_in_data", f"{nm}_lk_qd[{k}]"),
            (f"t_resp_valid[{t}]", f"{nm}_lk_sv[0]"), (f"t_resp_ready[{t}]", f"{nm}_lk_sr[0]"), (f"t_resp_data[{t}]", f"{nm}_lk_sd[0]")]
    out = []
    for l in lines[1:]:
        for a, z in subs:
            l = l.replace(a, z)
        out.append(l)
    S = [lines[0], f"  // link: {k} register slice(s) each way (physical distance, see explain link.{b['family']})",
         f"  logic [{k}:0] {nm}_lk_qv, {nm}_lk_qr, {nm}_lk_sv, {nm}_lk_sr; logic [68:0] {nm}_lk_qd [0:{k}]; logic [34:0] {nm}_lk_sd [0:{k}];",
         f"  assign {nm}_lk_qv[0] = t_in_valid[{t}]; assign t_in_ready[{t}] = {nm}_lk_qr[0]; assign {nm}_lk_qd[0] = t_in_data;",
         f"  assign t_resp_valid[{t}] = {nm}_lk_sv[0]; assign {nm}_lk_sr[0] = t_resp_ready[{t}]; assign t_resp_data[{t}] = {nm}_lk_sd[0];"]
    for j in range(k):
        S += [f"  fc_fifo #(.W(69), .AW(1)) u_lkq_{nm}_{j} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid({nm}_lk_qv[{j}]), .in_ready({nm}_lk_qr[{j}]), .in_data({nm}_lk_qd[{j}]),",
              f"    .out_valid({nm}_lk_qv[{j + 1}]), .out_ready({nm}_lk_qr[{j + 1}]), .out_data({nm}_lk_qd[{j + 1}]));",
              f"  fc_fifo #(.W(35), .AW(1)) u_lks_{nm}_{j} (.clk(clk_{fc}), .rst_n(rn_{fc}), .in_valid({nm}_lk_sv[{j + 1}]), .in_ready({nm}_lk_sr[{j + 1}]), .in_data({nm}_lk_sd[{j + 1}]),",
              f"    .out_valid({nm}_lk_sv[{j}]), .out_ready({nm}_lk_sr[{j}]), .out_data({nm}_lk_sd[{j}]));"]
    # the block side now drives slice k of the response chain
    out = [l.replace(f"{nm}_lk_sv[0]", f"{nm}_lk_sv[{k}]").replace(f"{nm}_lk_sr[0]", f"{nm}_lk_sr[{k}]").replace(f"{nm}_lk_sd[0]", f"{nm}_lk_sd[{k}]") for l in out]
    return S + out


def emit_sva(M):
    ch, fc, T = M["chip"], M["fabric_clock"], len(M["blocks"])
    pds = M["power_domains"]
    L = [f"// Generated by {VER}. SVA for decode / reachability / permissions / power isolation (OUT-4).",
         f"// Bound into {ch}_fabric; assertion names are stable for agents and reviews.",
         f"module {ch}_fabric_sva #(parameter int N = {len(M['masters'])}, parameter int TW = {max(1, T.bit_length())}) (",
         "  input logic clk, input logic rst_n,",
         "  input logic [N-1:0] m_req_valid, input logic [N-1:0] m_we, input logic [N-1:0] gnt,",
         "  input logic [31:0] m_addr [0:N-1], input logic [TW-1:0] m_tgt [0:N-1], input logic [1:0] m_code [0:N-1],",
         f"  input logic ord_in_ready, input logic any_gnt" + "".join(f", input logic pwr_on_{p}" for p in sorted({b['power_domain'] for b in M['blocks'] if pds[b['power_domain']]['switchable']})) +
         "".join(f", input logic {b['name']}_dv" for b in M["blocks"] if pds[b["power_domain"]]["switchable"]) + ");"]
    for i, m in enumerate(M["masters"]):
        mapped = " || ".join(f"({_rng(i, v['lo'], v['hi'])})" for v in m["map"]) or "1'b0"
        L.append(f"  a_{m['name']}_unmapped_decerr: assert property (@(posedge clk) disable iff (!rst_n) m_req_valid[{i}] && !({mapped}) |-> m_tgt[{i}] == TW'({T}) && m_code[{i}] == 2'b11);")
        for k, v in enumerate(m["map"]):
            inr = f"m_req_valid[{i}] && {_rng(i, v['lo'], v['hi'])}"
            for we, ok in ((0, PERM_RD[v["perm"]]), (1, PERM_WR[v["perm"]])):
                exp = f"m_tgt[{i}] == TW'({v['tgt']}) && m_code[{i}] == 2'b00" if ok else f"m_tgt[{i}] == TW'({T}) && m_code[{i}] == 2'b10"
                L.append(f"  a_{m['name']}_{v['block']}_{k}_{'wr' if we else 'rd'}: assert property (@(posedge clk) disable iff (!rst_n) {inr} && m_we[{i}] == 1'b{we} |-> {exp});")
    L.append("  a_order_no_overflow: assert property (@(posedge clk) disable iff (!rst_n) any_gnt |-> ord_in_ready);")
    L.append("  a_onehot_grant: assert property (@(posedge clk) disable iff (!rst_n) $onehot0(gnt));")
    for b in M["blocks"]:
        if pds[b["power_domain"]]["switchable"]:
            L.append(f"  a_iso_{b['name']}_clamped: assert property (@(posedge clk) disable iff (!rst_n) !pwr_on_{b['power_domain']} |-> !{b['name']}_dv);")
    L.append("endmodule")
    sw = sorted({b['power_domain'] for b in M['blocks'] if pds[b['power_domain']]['switchable']})
    sd = "_d" if M.get("security_stage") else ""   # Phase 7A: decode assertions check the decode, before the security stage
    conn = [".clk(clk_%s)" % fc, ".rst_n(rn_%s)" % fc, ".m_req_valid(m_req_valid)", ".m_we(m_we)", ".gnt(gnt)", ".m_addr(m_addr)",
            f".m_tgt(m_tgt{sd})", f".m_code(m_code{sd})", ".ord_in_ready(ord_in_ready)", ".any_gnt(any_gnt)"]
    conn += [f".pwr_on_{p}(pwr_on_{p})" for p in sw] + [f".{b['name']}_dv({b['name']}_dv)" for b in M["blocks"] if pds[b["power_domain"]]["switchable"]]
    L.append(f"bind {ch}_fabric {ch}_fabric_sva u_sva ({', '.join(conn)});")
    from . import p7b
    L += p7b.sva_lines(M)
    return "\n".join(L) + "\n"


def emit_header(M, m):
    g = f"{M['chip'].upper()}_{m['name'].upper()}"
    L = [f"/* Generated by {VER}. Address map as seen by master '{m['name']}' ({m['bus']}, OT {m['ot_depth']}). */",
         f"#ifndef {g}_H", f"#define {g}_H", "", f"#define {g}_BASE_OFFSET 0x{m['base_offset']:08x}u",
         "#define FC_PERM_NONE 0u", "#define FC_PERM_RO 1u", "#define FC_PERM_WO 2u", "#define FC_PERM_RW 3u", ""]
    seen = set()
    for v in m["map"]:
        b = next(x for x in M["blocks"] if x["name"] == v["block"])
        n = f"{g}_{b['name'].upper()}"
        if b["name"] not in seen:
            seen.add(b["name"])
            L += [f"#define {n}_BASE 0x{v['view_base']:08x}u", f"#define {n}_SIZE 0x{b['span']:x}u", f"#define {n}_NREGS {b['regs']}u"]
            for r in b.get("registers", []):
                rn = f"{n}_{r['name']}"
                L += [f"#define {rn}_OFFSET 0x{r['offset']:x}u", f"#define {rn}_ADDR 0x{v['view_base'] + r['offset']:08x}u", f"#define {rn}_RESET 0x{r.get('reset', 0):08x}u"]
                for fl in r.get("fields", []):
                    L += [f"#define {rn}_{fl['name']}_LSB {fl['lsb']}u", f"#define {rn}_{fl['name']}_MASK 0x{((1 << fl['width']) - 1) << fl['lsb']:08x}u"]
        L.append(f"#define {n}_PERM_0x{v['lo'] - v['view_base']:x} FC_PERM_{v['perm']}  /* offset 0x{v['lo'] - v['view_base']:x}..0x{v['hi'] - v['view_base'] - 1:x} */")
    from . import p5b, p7a, p7b
    from . import p7c
    L += header_p5(M, m, g) + p5b.header_lines(M, m, g) + p7a.header_lines(M, m, g) + p7b.header_lines(M, m, g) + p7c.header_lines(M, m, g)
    L += ["", f"#endif /* {g}_H */", ""]
    return "\n".join(L)


def header_p5(M, m, g):
    """Phase 5A firmware helpers: O(1) indexed array macros, memory geometry + static inline burst helpers,
    register attributes, enums, ID ROM expected values. No runtime tables."""
    vb = {}
    for v in m["map"]:
        vb.setdefault(v["block"], v["view_base"])
    B = [b for b in M["blocks"] if b["name"] in vb]
    if not any(b.get("kind") or b.get("array") or b.get("csr_module") or b.get("id_rom") or b.get("count_family") for b in B) and \
            not any(f.get("enum") for b in B for r in b.get("registers", []) for f in r.get("fields", [])):
        fam_cnt = {}
        for b in B:
            fam_cnt[b["family"]] = fam_cnt.get(b["family"], 0) + 1
        if not any(c > 1 for c in fam_cnt.values()):
            return []
    L = ["", "/* ---- Phase 5A: O(1) indexed macros, memory windows, register attributes, enums (no runtime tables) ---- */",
         "#include <stdint.h>", f"#define {g}_REG32(a) (*(volatile uint32_t *)(uintptr_t)(a))"]
    fams = {}
    for b in B:
        fams.setdefault(b["family"], []).append(b)
    arrays = {}
    for f, bs in fams.items():
        b0 = bs[0]
        n = f"{g}_{f.upper()}"
        if b0.get("array"):
            a = b0["array"]
            arrays[a["name"]] = (vb[b0["name"]] - a["offset"] - a["index"] * a["stride"], a["stride"], a["count"])
            base = f"({g}_{a['name'].upper()}_BASE(i) + 0x{a['offset']:x}u)"
        elif len(bs) > 1:
            st = bs[1]["base"] - bs[0]["base"]
            base = f"(0x{vb[b0['name']]:08x}u + (uint32_t)(i) * 0x{st:x}u)"
            L.append(f"#define {n}_COUNT {len(bs)}u")
        else:
            base = f"0x{vb[b0['name']]:08x}u"
        idx = "(i)" if (b0.get("array") or len(bs) > 1) else ""
        if idx:
            L.append(f"#define {n}_BASE(i) {base}")
        bexpr = f"{n}_BASE(i)" if idx else f"{n}_BASE_ADDR"
        if not idx:
            L.append(f"#define {n}_BASE_ADDR {base}")
        args, args2 = ("(i)", "i, ") if idx else ("", "")
        if b0.get("kind") == "memory":
            gm = b0["memory"]
            mn = n
            L += [f"/* memory window {f}: {gm['entries']} x {gm['width_bits']}-bit entries, stride {gm['stride_bytes']} B ({gm['align_bits']}-bit aligned), "
                  f"{gm['nsub']} x 32-bit sub-words per entry, commit {gm['commit_policy']} */",
                  f"#define {mn}_WIDTH_BITS {gm['width_bits']}u", f"#define {mn}_ENTRIES {gm['entries']}u", f"#define {mn}_STRIDE {gm['stride_bytes']}u",
                  f"#define {mn}_ALIGN_BITS {gm['align_bits']}u", f"#define {mn}_NSUB {gm['nsub']}u",
                  f"#define {mn}_ENTRY_ADDR({args2}e) ({bexpr} + (uint32_t)(e) * {gm['stride_bytes']}u)",
                  f"#define {mn}_WORD_ADDR({args2}e, w) ({mn}_ENTRY_ADDR({args2}e) + 4u * (uint32_t)(w))",
                  f"#define {mn}_CTRL_ADDR{args} ({bexpr} + 0x{gm['ctrl_offset']:x}u)",
                  f"#define {mn}_TOP_WORD_MASK 0x{(1 << (gm['width_bits'] - 32 * (gm['nsub'] - 1))) - 1:08x}u"]
            ia = "uint32_t i, " if idx else ""
            ic = "i, " if idx else ""
            L += [f"/* burst write of one entry: sub-words in ascending order; the last one commits the whole entry atomically */",
                  f"static inline void {mn.lower()}_write_entry({ia}uint32_t e, const uint32_t *w) {{",
                  f"  volatile uint32_t *p = (volatile uint32_t *)(uintptr_t){mn}_ENTRY_ADDR({ic}e);"] + \
                 [f"  p[{k}] = w[{k}];" for k in range(gm["nsub"])] + ["}",
                  f"/* burst read of one entry: one wide SRAM read, remaining sub-words served from the staging register */",
                  f"static inline void {mn.lower()}_read_entry({ia}uint32_t e, uint32_t *w) {{",
                  f"  const volatile uint32_t *p = (const volatile uint32_t *)(uintptr_t){mn}_ENTRY_ADDR({ic}e);"] + \
                 [f"  w[{k}] = p[{k}];" for k in range(gm["nsub"])] + ["}"]
            if gm["commit_policy"] == "explicit_flush":
                L.append(f"static inline void {mn.lower()}_flush({ia.rstrip(', ')}) {{ {g}_REG32({mn}_CTRL_ADDR{('(i)' if idx else '')}) = 1u; }}")
        elif b0.get("kind") == "external":
            L.append(f"#define {n}_EXT_SIZE 0x{b0['size']:x}u  /* external region: accesses leave on {f}_ext_req_* */")
        for r in b0.get("registers", []):
            rn = f"{n}_{r['name']}"
            if idx:
                L.append(f"#define {rn}{args} ({bexpr} + 0x{r['offset']:x}u)")
            att = [k for k in ("external", "doorbell") if r.get(k)] + (["wide64 (read LO first, write LO then HI)"] if r.get("width", 32) > 32 else [])
            if att:
                L.append(f"#define {rn}_ATTR \"{', '.join(att)}\"")
            if r.get("width", 32) > 32:
                L += [f"#define {rn}_LO_OFFSET 0x{r['offset']:x}u", f"#define {rn}_HI_OFFSET 0x{r['offset'] + 4:x}u"]
                if not idx:
                    L += [f"static inline uint64_t {rn.lower()}_read64(void) {{ uint32_t lo = {g}_REG32({bexpr} + 0x{r['offset']:x}u); "
                          f"return ((uint64_t){g}_REG32({bexpr} + 0x{r['offset'] + 4:x}u) << 32) | lo; }}",
                          f"static inline void {rn.lower()}_write64(uint64_t v) {{ {g}_REG32({bexpr} + 0x{r['offset']:x}u) = (uint32_t)v; "
                          f"{g}_REG32({bexpr} + 0x{r['offset'] + 4:x}u) = (uint32_t)(v >> 32); }}"]
            for fl in r.get("fields", []):
                fa = [k for k in ("write_once", "swmod") if fl.get(k)] + ([f"lock_by {fl['lock_by']}"] if fl.get("lock_by") else []) + \
                     ([fl["onwrite"]] if fl.get("onwrite") else []) + ([fl["onread"]] if fl.get("onread") else []) + \
                     ([f"hw {fl['hw']} {fl.get('hw_precedence', 'hw_wins')}"] if "w" in (fl.get("hw") or "") else [])
                if fa:
                    L.append(f"#define {rn}_{fl['name']}_ATTR \"{', '.join(fa)}\"")
                for en, ev in sorted((fl.get("enum") or {}).items(), key=lambda x: x[1]):
                    L.append(f"#define {rn}_{fl['name']}_{en.upper()} {ev}u")
        if b0.get("id_rom"):
            for r in b0["registers"]:
                L.append(f"#define {g}_IDROM_{r['name']}_EXPECTED 0x{r['reset']:08x}u")
    for a, (base, st, cnt) in sorted(arrays.items()):
        L.insert(4, f"#define {g}_{a.upper()}_BASE(i) (0x{base:08x}u + (uint32_t)(i) * 0x{st:x}u)  /* composite array {a}[0..{cnt - 1}] */")
        L.insert(4, f"#define {g}_{a.upper()}_COUNT {cnt}u")
        L.insert(4, f"#define {g}_{a.upper()}_STRIDE 0x{st:x}u")
    return L


def sdc_cdc_lines(qi, si, tag, f, t, fn, tn, bk=None):
    """Wave 1: one async Gray FIFO pair (request qi: f -> t, response si: t -> f), constrained in both directions.
    No set_clock_groups covers these clocks (it would override the max-delay bounds). Gray pointer skew is bounded to the
    faster period, the FIFO storage -> read-side path to one destination period; hold is not checked on async paths."""
    per = min(f["period_ps"], t["period_ps"]) / 1000
    L = [f"set_max_delay $fc_cdc_opt {t['period_ps'] / 1000:.4f} -from [get_cells -hier *{qi}*mem*] -to [get_clocks {tn}]",
         f"set_max_delay $fc_cdc_opt {f['period_ps'] / 1000:.4f} -from [get_cells -hier *{si}*mem*] -to [get_clocks {fn}]",
         f"set_max_delay $fc_cdc_opt {per:.4f} -to [get_cells -hier *{tag}*_w1*]",
         f"set_max_delay $fc_cdc_opt {per:.4f} -to [get_cells -hier *{tag}*_r1*]",
         f"set_false_path -hold -from [get_cells -hier *{qi}*mem*] -to [get_clocks {tn}]",
         f"set_false_path -hold -from [get_cells -hier *{si}*mem*] -to [get_clocks {fn}]",
         f"set_false_path -hold -to [get_cells -hier *{tag}*_w1*]",
         f"set_false_path -hold -to [get_cells -hier *{tag}*_r1*]"]
    if bk:
        L.append(f"set_false_path -to [get_cells -hier *{bk}*q1*]   ;# far-side ready level -> 2-FF synchronizer (fc_sync_2ff)")
    return L


def emit_sdc(M):
    L = [f"# Generated by {VER}."]
    used = sorted({M["fabric_clock"]} | {b["clock"] for b in M["blocks"]})
    for c in used:
        L.append(f"create_clock -name {c} -period {M['clocks'][c]['period_ps'] / 1000:.4f} [get_ports clk_{c}]")
    gx = []
    for x in M["crossings"] + list((M.get("partitions") or {}).get("crossings", [])):
        if x["kind"] == "async_gray_fifo":
            gx.append(frozenset((M["clocks"][x["from"]]["group"], M["clocks"][x["to"]]["group"])))
    groups = {}
    for c in used:
        groups.setdefault(M["clocks"][c]["group"], []).append(c)
    gs = sorted(groups)
    for i, g1 in enumerate(gs):
        for g2 in gs[i + 1:]:
            if frozenset((g1, g2)) not in gx:   # no data crossing between these groups: plain asynchronous groups
                L.append(f"set_clock_groups -asynchronous -group {{{' '.join(groups[g1])}}} -group {{{' '.join(groups[g2])}}}")
    if gx:
        L += ["# Async CDC FIFO clock pairs are NOT declared with set_clock_groups: it would override the set_max_delay bounds below.",
              "# Max-delay option: -ignore_clock_latency (OpenSTA, PrimeTime, Genus; default) or -datapath_only (Vivado: set FC_SDC_TOOL=vivado).",
              "# Cell patterns need netlist flop names that keep the RTL register names (mem, *_w1, *_r1, q1). Yosys: run 'rename -wire' before dfflibmap.",
              "if {[info exists ::env(FC_SDC_TOOL)] && $::env(FC_SDC_TOOL) eq \"vivado\"} { set fc_cdc_opt -datapath_only } else { set fc_cdc_opt -ignore_clock_latency }"]
    for x in M["crossings"]:
        if x["kind"] != "async_gray_fifo":   # Phase 7B sync-ratio bridge: see p7b.sdc_lines
            continue
        nm = x["block"]
        L.append(f"# CDC {nm}: {x['from']} <-> {x['to']} {x.get('sync_stages', 2)}-FF Gray FIFO pair depth {x['depth']}")
        L += sdc_cdc_lines(f"u_cdcq_{nm}", f"u_cdcs_{nm}", f"u_cdc*_{nm}", M["clocks"][x["from"]], M["clocks"][x["to"]], x["from"], x["to"], f"u_tbk_{nm}")
    from . import p7b
    L += p7b.sdc_lines(M)
    if M.get("partitions"):   # Phase 9 partition-boundary crossings (empty for Phase 8 specs)
        from . import splitters
        L += splitters.sdc_lines(M)
    rst = [_rst_port(M["clocks"][c]) for c in used]
    pw = sorted({b["power_domain"] for b in M["blocks"] if M["power_domains"][b["power_domain"]]["switchable"]})
    L += ["# Reset, power-switch and DFT inputs are asynchronous / static: they only reach reset synchronizers (async assert,",
          "# synchronous release), 2-FF level synchronizers, clock-gate test enables and the DFT reset bypass.",
          f"set_false_path -from [get_ports {{{' '.join(rst)}}}]"]
    if pw:
        L.append(f"set_false_path -from [get_ports {{{' '.join('pwr_on_' + p for p in pw)}}}]")
    if M.get("dft"):
        L.append("set_false_path -from [get_ports test_mode]")
    return "\n".join(L) + "\n"


def ir(M):
    return json.dumps({k: v for k, v in M.items() if k != "_hier"}, indent=2, sort_keys=True) + "\n"


def analyze_model(M):
    """Phase 3: calibrated sizing (mutates link_stages into M) + performance model + explain."""
    from . import socperf, socsize
    sz = socsize.size(M)
    perf = socperf.analyze(M, sz)
    return sz, perf


def artifact_deps(M):
    """ITER-5 dependency graph: artifact -> hash of exactly the inputs it is generated from.
    Tool version + hand-written libraries feed everything; a per-block CSR module depends only on its block slice
    (and its RDL source); a master's C header / Python model only on that master's view and the blocks it reaches;
    fabric RTL, SVA, SDC, IR, perf/explain, docs and the viewer on the whole elaborated model."""
    tool = _h(VER, *[(HERE / "rtl_lib" / f).read_text() for f in sorted(p.name for p in (HERE / "rtl_lib").glob("*.sv"))])
    whole = _h(tool, ir(M))
    deps = {"rtl/fc_soc_lib.sv": tool}
    for k in p5_thunks(M):
        deps[k] = tool if "/fc_" in k else _h(tool, M["chip"], json.dumps(next(b for b in M["blocks"] if f"rtl/{b.get('csr_module')}.sv" == k), sort_keys=True))
    for k in (f"rtl/{M['chip']}_fabric.sv", f"sva/{M['chip']}_sva.sv", f"constraints/{M['chip']}.sdc", "ir.json", "perf.json", "explain.json"):
        deps[k] = whole
    from . import splitters
    for k in splitters.files(M):   # Phase 8 standalone splitters
        deps[k] = whole
    for m in M["masters"]:
        vis = sorted({v["block"] for v in m["map"]})
        view = _h(tool, M["chip"], json.dumps(m, sort_keys=True), json.dumps([b for b in M["blocks"] if b["name"] in vis], sort_keys=True),
                  json.dumps(M["power_domains"], sort_keys=True))
        deps[f"include/{M['chip']}_{m['name']}.h"] = view
        deps[f"sw/{M['chip']}_{m['name']}_regs.py"] = view
        deps[f"docs/{M['chip']}_{m['name']}.md"] = whole
    return deps, whole


def _h(*parts):
    x = hashlib.sha256()
    for p in parts:
        x.update(str(p).encode())
        x.update(b"\0")
    return x.hexdigest()


def compile_model(M, sz=None, perf=None, ex=None, extra=None, cache=None):
    """Generate every artifact. cache = {"dir": outdir, "deps": {...}, "extra_keys": [...]} from .fc_build_cache.json:
    artifacts whose dependency hash is unchanged (and whose file exists) are reused instead of regenerated (ITER-5)."""
    from . import p5b, socout, socperf
    if sz is None:
        sz, perf = analyze_model(M)
    if ex is None:
        ex = socperf.explain(M, sz, perf)
    ch = M["chip"]
    gens = {"rtl/fc_soc_lib.sv": lambda: (HERE / "rtl_lib/fc_soc_lib.sv").read_text(),
            f"rtl/{ch}_fabric.sv": lambda: emit_fabric(M),
            **__import__("fabric_compiler.splitters", fromlist=["files"]).files(M),
            **p5_thunks(M),
            f"sva/{ch}_sva.sv": lambda: emit_sva(M),
            f"constraints/{ch}.sdc": lambda: emit_sdc(M),
            "ir.json": lambda: ir(M),
            "perf.json": lambda: socout.perf_json({k: v for k, v in perf.items() if k != "findings"}),
            "explain.json": lambda: json.dumps({"explain": ex, "sizing": {k: v for k, v in sz.items() if k not in ("explain", "findings")}}, indent=2, sort_keys=True, default=str) + "\n"}
    for m in M["masters"]:
        gens[f"include/{ch}_{m['name']}.h"] = (lambda m=m: emit_header(M, m))
        gens[f"sw/{ch}_{m['name']}_regs.py"] = (lambda m=m: socout.emit_python(M, m, VER) + "".join(x + "\n" for x in p5b.python_lines(M, m) + p7a.python_lines(M, m)))
        gens[f"docs/{ch}_{m['name']}.md"] = (lambda m=m: socout.emit_markdown(M, m, sz, perf, ex, VER) + "".join(x + "\n" for x in p5b.markdown_lines(M, m) + p7a.markdown_lines(M, m) + p7b.markdown_lines(M, m)))
    deps, whole = artifact_deps(M)
    old = (cache or {}).get("deps", {})
    cdir = Path(cache["dir"]) if cache and cache.get("dir") else None

    def cached(k, h):
        return cdir is not None and old.get(k) == h and (cdir / k).is_file()
    files, rebuilt, hit = {}, [], []
    for k, g in gens.items():
        if cached(k, deps[k]):
            files[k] = (cdir / k).read_text()
            hit.append(k)
        else:
            files[k] = g()
            rebuilt.append(k)
    ek = (cache or {}).get("extra_keys")
    if extra is not None:
        if ek and all(cached(k, whole) for k in ek):
            for k in ek:
                files[k] = (cdir / k).read_text()
                hit.append(k)
                deps[k] = whole
        else:
            ex_files = extra() if callable(extra) else extra
            for k, v in ex_files.items():
                files[k] = v
                rebuilt.append(k)
                deps[k] = whole
            ek = sorted(ex_files)
    man = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in sorted(files.items())}
    if M.get("partitions"):   # Phase 8: the standalone splitters (module, file, parent, children, aperture, bus, depth)
        from . import splitters
        man["_splitters"] = splitters.ir_section(M)
    files["manifest.json"] = json.dumps(man, indent=2, sort_keys=True) + "\n"
    files = dict(sorted(files.items()))
    compile_model.last = {"deps": deps, "extra_keys": ek or [], "rebuilt": sorted(rebuilt), "cached": sorted(hit), "tool": VER}
    return files


def p5_files(M):
    return {k: g() for k, g in p5_thunks(M).items()}


def p5_thunks(M):
    from . import csrgen
    out = {}
    if any(b.get("kind") in ("external", "memory", "irq", "pmu", "perfmon") for b in M["blocks"]):
        out["rtl/fc_p5_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p5_lib.sv").read_text()
    grouped = (M.get("hierarchy") or {}).get("mode") == "grouped"
    if grouped or "rtl/fc_p5_lib.sv" in out:   # fc_skid (Phase 6 coalescer pipeline, tree nodes); fc_p5_lib always needs it to elaborate
        out["rtl/fc_asic_lib.sv"] = lambda: (HERE / "rtl_lib/fc_asic_lib.sv").read_text()
    if grouped:
        out["rtl/fc_p6_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p6_lib.sv").read_text()
    if any(b.get("kind") in ("irq", "pmu", "perfmon") for b in M["blocks"]) or any(p.get("qchannel") for p in M["power_domains"].values()):
        out["rtl/fc_p5b_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p5b_lib.sv").read_text()
    from . import p7a
    if p7a.needs_lib(M):
        out["rtl/fc_p7a_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p7a_lib.sv").read_text()
    from . import p7b
    if p7b.needs_lib(M):
        out["rtl/fc_p7b_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p7b_lib.sv").read_text()
    from . import p7c
    if p7c.needs_lib(M):
        out["rtl/fc_p7c_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p7c_lib.sv").read_text()
    if M.get("partitions") or any(b.get("ext_bus") == "axi4-lite" for b in M["blocks"]):   # Phase 8 / Wave 3 AXI4-Lite external (fc_p8_axil_m)
        out["rtl/fc_p8_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p8_lib.sv").read_text()
    if M.get("partitions"):   # Phase 8 (fc_p8_axil_m; splitters also use fc_soc_lib.sv)
        out["rtl/fc_p8_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p8_lib.sv").read_text()
        from . import splitters
        if splitters.needs_p9_lib(M):   # Phase 9 partition timeout
            out["rtl/fc_p9_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p9_lib.sv").read_text()
        if splitters.needs_p7b_lib(M) and "rtl/fc_p7b_lib.sv" not in out:
            out["rtl/fc_p7b_lib.sv"] = lambda: (HERE / "rtl_lib/fc_p7b_lib.sv").read_text()
    for b in M["blocks"]:
        if b.get("csr_module") and f"rtl/{b['csr_module']}.sv" not in out:
            out[f"rtl/{b['csr_module']}.sv"] = (lambda b=b: csrgen.emit_module(M["chip"], b, VER)[1])
    return out


def build(path, sets=(), variant=None, allow_override=False, baseline=None, emit=True, cache_dir=None):
    from . import socperf
    raw, fs, ovr = load(path, sets, variant, allow_override)
    if any(f.severity == "error" for f in fs):
        return {"ok": False, "findings": fs}
    M, f2 = elaborate(raw, variant, ovr)
    auto = {}
    if M is not None and not any(f.severity == "error" for f in f2) and any(m.get("ot_auto") for m in M["masters"]):
        sz0, perf0 = analyze_model(M)
        auto = socperf.auto_ot(M, perf0, {k: v["max_ot"] for k, v in BUSES.items()})
        raw["_auto_ot"] = {k: v["value"] for k, v in auto.items()}
        M, f2 = elaborate(raw, variant, ovr)
    fs += f2
    if M is not None and baseline is not None:
        fs += check_frozen_baseline(M, baseline, allow_override)
    if M is None or any(f.severity == "error" for f in fs):
        return {"ok": False, "findings": fs, "model": M}
    sz, perf = analyze_model(M)
    fs += sz["findings"] + perf["findings"]
    from . import p5b, p7a
    ex = socperf.explain(M, sz, perf, auto) + p5b.explain(M) + p7a.explain(M)
    ok = not any(f.severity == "error" for f in fs)
    r = {"ok": ok, "findings": fs, "model": M, "sizing": sz, "perf": perf, "explain": ex}
    if ok and emit:
        from . import viewer
        cache = load_cache(cache_dir) if cache_dir else None
        r["files"] = compile_model(M, sz, perf, ex, extra=lambda: viewer.compile_files(r, path, sets), cache=cache)
        r["build_cache"] = compile_model.last
    return r


CACHE_FILE = ".fc_build_cache.json"


def load_cache(d):
    p = Path(d) / CACHE_FILE
    try:
        c = json.loads(p.read_text())
    except (OSError, ValueError):
        return {"dir": str(d)}
    if c.get("tool") != VER:
        return {"dir": str(d)}
    c["dir"] = str(d)
    return c


def save_cache(d, last):
    p = Path(d) / CACHE_FILE
    p.write_text(json.dumps({k: last[k] for k in ("tool", "deps", "extra_keys")}, indent=1, sort_keys=True) + "\n")


def soc_diff(a, b):
    """Semantic diff of two Phase 2 IRs: blocks, masters/views, clocks, power, recorded overrides."""
    out = []
    for key in ("blocks", "masters"):
        A = {x["name"]: x for x in a.get(key, [])}
        B = {x["name"]: x for x in b.get(key, [])}
        for n in sorted(set(A) - set(B)):
            out.append({"op": "removed", "kind": key[:-1], "name": n})
        for n in sorted(set(B) - set(A)):
            out.append({"op": "added", "kind": key[:-1], "name": n})
        for n in sorted(set(A) & set(B)):
            for f in sorted(set(A[n]) | set(B[n])):
                if A[n].get(f) != B[n].get(f):
                    out.append({"op": "changed", "kind": key[:-1], "name": n, "field": f,
                                "frozen": bool(A[n].get("frozen") or B[n].get("frozen"))})
    for key in ("clocks", "power_domains"):
        for n in sorted(set(a.get(key, {})) | set(b.get(key, {}))):
            if a.get(key, {}).get(n) != b.get(key, {}).get(n):
                out.append({"op": "changed", "kind": key[:-1], "name": n})
    for o in b.get("overrides", []):
        out.append({"op": "override", **{k: o[k] for k in ("variant", "kind", "name", "field")}})
    return {"changes": out, "summary": [" ".join(str(c.get(k, "")) for k in ("op", "kind", "name", "field")).strip() for c in out]}
