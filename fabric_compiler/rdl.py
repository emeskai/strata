"""SystemRDL 2.0 import (AGT-1) through the reference systemrdl-compiler front end.

One top addrmap (or the last one defined, or --top) becomes one fabric block's register list.
regfiles and arrays are unrolled into flat 32-bit registers named PATH_IDX_REG (upper case),
with absolute byte offsets inside the block. Output items validate against the 'registers'
schema of a block in soc_schema.json, so agents can paste them into a spec or reference the
.rdl directly with 'rdl:' on a block.

Supported: addrmap, regfile, reg, field, sw/hw access, reset, regwidth (32 only), arrays
(with stride), '@ offset', desc, name, onread/onwrite (recorded as metadata). Unsupported
constructs are rejected with FC70x findings, never silently dropped.
"""
from pathlib import Path

from .findings import Finding

SW_MAP = {"rw": "rw", "r": "r", "w": "w", "rw1": "rw1", "w1": "w1", "na": "na"}


def _f(code, path, msg, fix, sev="error"):
    return Finding(code, sev, path, msg, fix, "")


def _acc(a):
    return getattr(a, "name", str(a)).lower() if a is not None else "na"


def _ident(parts):
    return "_".join(parts).upper()


def import_rdl(path, top=None):
    """Return ({"name", "desc", "registers"}, findings)."""
    try:
        from systemrdl import RDLCompiler, RDLCompileError
        from systemrdl.messages import MessagePrinter
        from systemrdl.node import RegNode, RegfileNode, AddrmapNode, MemNode
    except ImportError:
        return None, [_f("FC700", "", "systemrdl-compiler is not installed", "pip install systemrdl-compiler into the project venv.")]
    msgs = []

    class _Collect(MessagePrinter):
        def print_message(self, severity, text, src_ref):
            msgs.append(f"{severity.name.lower()}: {text}" + (f" ({Path(src_ref.filename).name}:{src_ref.line})" if src_ref and getattr(src_ref, "filename", None) and getattr(src_ref, "line", None) else ""))

    rdlc = RDLCompiler(message_printer=_Collect())
    try:
        rdlc.compile_file(str(path))
        root = rdlc.elaborate(top_def_name=top) if top else rdlc.elaborate()
    except RDLCompileError:
        return None, [_f("FC701", str(path), "SystemRDL compile failed: " + "; ".join(msgs[:5]), "Fix the RDL source (see messages).")]
    except FileNotFoundError:
        return None, [_f("FC701", str(path), "RDL file not found", "Check the 'rdl:' path (relative to the spec file).")]
    tops = list(root.children())
    am = tops[0]
    fs, regs = [], []
    base = am.absolute_address
    skip = []   # subtrees owned by an external addrmap / mem (Phase 5A)
    mems, exts = [], []
    for node in am.descendants(unroll=True):
        if any(node.get_path().startswith(p + ".") or node.get_path().startswith(p + "[") for p in skip):
            continue
        if isinstance(node, MemNode):
            # Phase 5A: 'external mem' -> memory window (arbitrary memwidth, 64-bit aligned entries)
            mems.append({"name": node.inst_name, "offset": node.absolute_address - base,
                         "memory": {"entries": node.get_property("mementries"), "width_bits": node.get_property("memwidth")}})
            skip.append(node.get_path())
            continue
        if isinstance(node, AddrmapNode):
            if not node.external:
                fs.append(_f("FC702", node.get_path(), "nested non-external addrmap inside a block", "Mark it 'external' (external region) or import it separately."))
                continue
            exts.append({"name": node.inst_name, "offset": node.absolute_address - base, "size": node.size})
            skip.append(node.get_path())
            continue
        if not isinstance(node, RegNode):
            continue
        w = node.get_property("regwidth")
        if w not in (32, 64):
            fs.append(_f("FC703", node.get_path(), f"regwidth {w} not supported (fabric data path is 32-bit; 64 = atomic LO/HI)", "Use regwidth = 32 or 64."))
            continue
        rel = node.absolute_address - base
        parts, n = [], node
        while n is not am:
            seg = n.inst_name + ("".join(str(i) for i in n.current_idx) if getattr(n, "is_array", False) and n.current_idx else "")
            parts.append(seg)
            n = n.parent
        name = _ident(reversed(parts))
        fields, rst = [], 0
        for fl in node.fields():
            r = fl.get_property("reset")
            r = r if isinstance(r, int) else 0
            rst |= (r & ((1 << fl.width) - 1)) << fl.lsb
            item = {"name": fl.inst_name.upper(), "lsb": fl.lsb, "width": fl.width, "sw": SW_MAP.get(_acc(fl.get_property("sw")), "na"),
                    "hw": _acc(fl.get_property("hw")), "reset": r}
            d = fl.get_property("desc")
            if d:
                item["desc"] = " ".join(d.split())
            if fl.get_property("swmod"):
                item["swmod"] = True
            enc = fl.get_property("encode")
            if enc is not None:
                item["enum"] = {m.name.lower(): int(m.value) for m in enc}
            ow, orr = fl.get_property("onwrite"), fl.get_property("onread")
            if ow is not None:
                item["onwrite"] = _acc(ow)
            if orr is not None:
                item["onread"] = _acc(orr)
            fields.append(item)
        reg = {"name": name, "offset": rel, "reset": rst, "fields": sorted(fields, key=lambda x: x["lsb"])}
        if node.external:
            reg["external"] = True
        if w == 64:
            reg["width"] = 64
        d = node.get_property("desc")
        if d:
            reg["desc"] = " ".join(d.split())
        regs.append(reg)
    regs.sort(key=lambda r: r["offset"])
    seen = {}
    for r in regs:
        if r["offset"] % 4:
            fs.append(_f("FC704", r["name"], f"offset 0x{r['offset']:x} not 4-byte aligned", "Align registers to 4 bytes."))
        if r["name"] in seen:
            fs.append(_f("FC705", r["name"], "duplicate flattened register name", "Rename one instance."))
        seen[r["name"]] = 1
    out = {"name": am.inst_name, "registers": regs}
    if mems or exts:
        if regs or len(mems) + len(exts) > 1:
            fs.append(_f("FC706", am.inst_name, "a block mixes registers with an external mem/addrmap (or has several)",
                         "Give each external mem / addrmap its own fabric block (one addrmap per block)."))
        elif mems:
            out["memory"] = mems[0]["memory"]
        else:
            out["external_region"] = exts[0]
    d = am.get_property("desc")
    if d:
        out["desc"] = " ".join(d.split())
    return out, fs


def sw_masks(reg):
    """(write mask, readable mask) from field sw access; bits outside fields read 0 and ignore writes."""
    wm = rm = 0
    for f in reg.get("fields", []):
        m = ((1 << f["width"]) - 1) << f["lsb"]
        if f["sw"] in ("rw", "w", "rw1", "w1"):
            wm |= m
        if f["sw"] in ("rw", "r", "rw1"):
            rm |= m
    if not reg.get("fields"):
        wm = rm = 0xFFFFFFFF
    return wm, rm
