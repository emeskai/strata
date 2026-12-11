"""Elaborate a validated spec into one typed model and run the static checks."""
from dataclasses import dataclass, field

from .findings import Finding
from .units import is_pow2, log2i, parse_freq_hz


@dataclass
class Reg:
    name: str
    offset: int
    access: str
    reset: int
    hw: bool


@dataclass
class Block:
    name: str
    size: int
    regs: list


@dataclass
class Leaf:
    name: str
    inst: str
    index: int  # -1 for scalar instances
    block: str
    group: str
    base: int = -1
    size: int = 0


@dataclass
class Group:
    name: str
    leaves: list = field(default_factory=list)
    ranges: list = field(default_factory=list)  # aligned (base, size) blocks


@dataclass
class Model:
    chip: str
    aw: int
    dw: int
    clock: str
    freq_hz: float
    master: str
    blocks: dict
    leaves: list
    groups: list
    pins: dict
    objective: list
    traffic: dict
    budgets: list

    def leaf(self, name):
        return next(l for l in self.leaves if l.name == name)

    def group(self, name):
        return next(g for g in self.groups if g.name == name)


def aligned_blocks(lo, hi):
    out = []
    while lo < hi:
        size = (lo & -lo) if lo else 1 << 40
        while size > hi - lo:
            size //= 2
        out.append((lo, size))
        lo += size
    return out


def _param(params, v, path, out):
    if isinstance(v, int):
        return v
    if v in params:
        return params[v]
    out.append(Finding("FC102", "error", path, f"unknown parameter {v!r}", f"Declare {v} under params or use an integer.", ""))
    return 1


def expand_target(model, ref):
    """'tile[*].CFG' -> [(leaf, reg)], 'mgmt.ID' -> [(leaf, reg)]. Raises KeyError with a message."""
    inst, _, reg = ref.partition(".")
    if inst.endswith("[*]"):
        leaves = [l for l in model.leaves if l.inst == inst[:-3] and l.index >= 0]
    elif "[" in inst:
        n, i = inst[:-1].split("[")
        leaves = [l for l in model.leaves if l.inst == n and l.index == int(i)]
    else:
        leaves = [l for l in model.leaves if l.inst == inst and l.index < 0]
    if not leaves:
        raise KeyError(f"no instance matches {inst!r}")
    out = []
    for l in leaves:
        r = next((r for r in model.blocks[l.block].regs if r.name == reg), None)
        if r is None:
            raise KeyError(f"block {l.block!r} has no register {reg!r}")
        out.append((l, r))
    return out


def elaborate(spec):
    out = []
    params = spec.get("params", {})
    bus = spec["bus"]
    aw, dw = bus.get("addr_width", 32), bus.get("data_width", 32)
    clock = next(iter(spec["clocks"]))
    blocks = {}
    for bn, b in spec["blocks"].items():
        p = f"/blocks/{bn}"
        if not is_pow2(b["size"]):
            out.append(Finding("FC110", "error", p + "/size", f"block size {b['size']:#x} is not a power of two", f"Use {1 << b['size'].bit_length():#x}; non-power-of-2 windows are post-spike (FAB-6).", ""))
        regs, seen = [], {}
        for i, r in enumerate(b["regs"]):
            rp = f"{p}/regs/{i}"
            if r["offset"] % 4:
                out.append(Finding("FC111", "error", rp + "/offset", f"{r['name']} offset {r['offset']:#x} is not 4-byte aligned", f"Use {r['offset'] & ~3:#x} or {(r['offset'] | 3) + 1:#x}.", ""))
            if r["offset"] + 4 > b["size"]:
                out.append(Finding("FC112", "error", rp + "/offset", f"{r['name']} offset {r['offset']:#x} is outside the {b['size']:#x}-byte block", "Grow the block size or move the register.", ""))
            if r["offset"] in seen:
                out.append(Finding("FC113", "error", rp + "/offset", f"{r['name']} overlaps {seen[r['offset']]} at {r['offset']:#x}", "Give each register its own offset.", ""))
            seen[r["offset"]] = r["name"]
            regs.append(Reg(r["name"], r["offset"], r["access"], r.get("reset", 0), r.get("hw", False)))
        blocks[bn] = Block(bn, b["size"], sorted(regs, key=lambda r: r.offset))

    leaves = []
    for i, inst in enumerate(spec["instances"]):
        p = f"/instances/{i}"
        if inst["block"] not in blocks:
            out.append(Finding("FC101", "error", p + "/block", f"unknown block {inst['block']!r}", f"Use one of: {', '.join(sorted(blocks))}.", ""))
            continue
        if "count" in inst:
            n = _param(params, inst["count"], p + "/count", out)
            for k in range(n):
                if "group_by" in inst:
                    gs = _param(params, inst["group_by"]["size"], p + "/group_by/size", out)
                    g = f"{inst['group_by']['prefix']}{k // gs}"
                else:
                    g = inst["group"]
                leaves.append(Leaf(f"{inst['name']}{k}", inst["name"], k, inst["block"], g))
        else:
            leaves.append(Leaf(inst["name"], inst["name"], -1, inst["block"], inst.get("group") or inst["group_by"]["prefix"] + "0"))

    masters = list(spec["masters"])
    if len(masters) != 1:
        out.append(Finding("FC120", "error", "/masters", f"spike supports exactly one master, got {len(masters)}", "Keep one master; multi-master views are MVP work (MM-1).", ""))
    master = masters[0]
    view = spec["views"].get(master)
    if view is None:
        out.append(Finding("FC121", "error", "/views", f"no view for master {master!r}", f"Add views.{master}.map.", ""))
        view = {"map": {}}
    insts = {l.inst for l in leaves}
    for iname, m in view["map"].items():
        p = f"/views/{master}/map/{iname}"
        if iname not in insts:
            out.append(Finding("FC122", "error", p, f"view maps unknown instance {iname!r}", f"Use one of: {', '.join(sorted(insts))}.", ""))
            continue
        for l in [l for l in leaves if l.inst == iname]:
            size = blocks[l.block].size
            stride = m.get("stride", size)
            if l.index >= 0 and stride < size:
                out.append(Finding("FC123", "error", p + "/stride", f"stride {stride:#x} is smaller than block size {size:#x}", f"Use stride >= {size:#x}.", ""))
            l.base = m["base"] + (stride * l.index if l.index >= 0 else 0)
            l.size = size
            if l.base % size:
                out.append(Finding("FC124", "error", p + "/base", f"{l.name} base {l.base:#x} is not aligned to its size {size:#x}", f"Use base {(l.base // size + 1) * size:#x} (or {l.base // size * size:#x}).", ""))
            if l.base + size > 1 << aw:
                out.append(Finding("FC125", "error", p + "/base", f"{l.name} window ends beyond the {aw}-bit address space", "Lower the base.", ""))
    for l in leaves:
        if l.base < 0:
            out.append(Finding("FC126", "error", f"/views/{master}/map", f"instance {l.inst!r} is not mapped in master {master!r}'s view", f"Add views.{master}.map.{l.inst} with a base (spike: one master must reach every block).", ""))
    mapped = sorted([l for l in leaves if l.base >= 0], key=lambda l: l.base)
    for a, b in zip(mapped, mapped[1:]):
        if a.base + a.size > b.base:
            out.append(Finding("FC130", "error", f"/views/{master}/map/{b.inst}", f"{b.name} at {b.base:#x} overlaps {a.name} [{a.base:#x}, {a.base + a.size:#x})", f"Move {b.inst} to {a.base + a.size:#x} or later.", ""))

    groups = {}
    for l in leaves:
        groups.setdefault(l.group, Group(l.group)).leaves.append(l)
    glist = sorted(groups.values(), key=lambda g: min(l.base for l in g.leaves))
    for g in glist:
        iv = []
        for l in sorted(g.leaves, key=lambda l: l.base):
            if l.base < 0:
                continue
            if iv and iv[-1][1] == l.base:
                iv[-1][1] = l.base + l.size
            else:
                iv.append([l.base, l.base + l.size])
        for lo, hi in iv:
            g.ranges += aligned_blocks(lo, hi)

    c = spec["constraints"]
    freq = c["freq"].get(clock)
    if freq is None:
        out.append(Finding("FC140", "error", "/constraints/freq", f"no target frequency for clock {clock!r}", f"Add constraints.freq.{clock}: 100MHz.", ""))
        freq = "100MHz"
    pins = c.get("pins", {})
    valid_pins = {"decode_reg"} | {f"port_slice.{g.name}" for g in glist} | {f"leaf_rdreg.{g.name}" for g in glist}
    for k in pins:
        if k not in valid_pins:
            out.append(Finding("FC141", "error", f"/constraints/pins/{k}", f"unknown cut point {k!r}", f"Use one of: {', '.join(sorted(valid_pins))}.", ""))
    model = Model(spec["chip"], aw, dw, clock, parse_freq_hz(freq), master, blocks, leaves, glist,
                  {k: v for k, v in pins.items() if k in valid_pins}, c.get("objective", ["latency", "area"]),
                  spec.get("traffic", {}), spec.get("budgets", []))
    for mname, profs in model.traffic.items():
        for pn, prof in profs.items():
            for j, step in enumerate(prof["sequence"]):
                ref = next(iter(step.values()))
                try:
                    expand_target(model, ref)
                except (KeyError, ValueError) as e:
                    out.append(Finding("FC150", "error", f"/traffic/{mname}/{pn}/sequence/{j}", f"bad target {ref!r}: {e}", "Use inst[*].REG, inst[k].REG or inst.REG with a declared register.", ""))
    for j, b in enumerate(model.budgets):
        m, _, pn = b["profile"].partition(".")
        if pn not in model.traffic.get(m, {}):
            out.append(Finding("FC151", "error", f"/budgets/{j}/profile", f"unknown profile {b['profile']!r}", "Use master.profile from traffic.", ""))
    return model, out
