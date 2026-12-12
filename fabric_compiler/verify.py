"""Seeded AXI transaction checks for the shipped soc9 profile."""
import random
import subprocess
import tempfile
from pathlib import Path

import yaml

from . import soc, tools

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "profiles/soc9.fab.yaml"


def transactions(spec, seed):
    """Return (operation, address, write data, prot, expected status, read data)."""
    rng = random.Random(seed)
    words = {}
    for block in spec["blocks"]:
        for index in range(block.get("count", 1)):
            base = block["base"] + index * block.get("stride", 0)
            for leaf in block.get("subblocks", [block]):
                for reg in range(leaf["regs"]):
                    words[base + leaf.get("offset", 0) + 4 * reg] = 0
    addresses = list(words)
    rng.shuffle(addresses)
    for addr in addresses:
        words[addr] = rng.getrandbits(32)
        yield 1, addr, words[addr], 1, 0, 0
    rng.shuffle(addresses)
    for addr in addresses:
        yield 0, addr, 0, 1, 0, words[addr]
    blocks = {b["name"]: b for b in spec["blocks"]}
    secure = blocks["sec"]["base"]
    yield 1, secure, ~words[secure] & 0xffffffff, 3, 2, 0
    yield 0, secure, 0, 3, 2, 0
    yield 0, secure, 0, 1, 0, words[secure]
    # Stop the slow clock for one read, then immediately read another slow leaf.
    yield 2, blocks["sub_ctrl"]["base"], 0, 1, 2, 0
    other = blocks["sub_dma"]["base"]
    yield 0, other, 0, 1, 0, words[other]

    # Ops 3..18 encode the four AXI byte enables. Complementing the current
    # word makes a faulty update visible on every selected or preserved lane.
    addr = blocks["tile"]["base"]
    for strobe in range(16):
        data = words[addr] ^ 0xffffffff
        byte_mask = sum(0xff << (8 * lane) for lane in range(4) if strobe & (1 << lane))
        words[addr] = (words[addr] & ~byte_mask) | (data & byte_mask)
        yield 3 + strobe, addr, data, 1, 0, 0
        yield 0, addr, 0, 1, 0, words[addr]


def recovery_expectations(spec, vectors):
    # The switched bank was initialized during the serial phase. On power-up
    # it resets, while the always-on bank must retain its seeded data.
    words = {addr: data for op, addr, data, _, status, _ in vectors if op == 1 and status == 0}
    bases = {block["name"]: block["base"] for block in spec["blocks"]}
    slow, cfg = bases["sub_ctrl"], bases["cfg"]
    cpu = [(0, slow, 0, 1, 2, 0)]
    cpu.extend((0, cfg + offset, 0, 1, 0, words[cfg + offset]) for offset in (0, 4, 8))
    cpu.append((0, slow, 0, 1, 0, 0))
    command = 0xc011abcd
    failed_write = (1, slow, command, 1, 2, 0)
    retry = (1, slow, command, 1, 0, 0)
    reset_read = (0, slow, 0, 1, 0, 0)
    command_read = (0, slow, 0, 1, 0, command)
    cpu.extend([failed_write, failed_write, reset_read, failed_write, reset_read,
                retry, command_read, failed_write, retry, command_read])
    debug_addr = bases["tile"] + 12
    dbg = [(0, addr, 0, 1, 0, words[addr]) for addr in (debug_addr, cfg + 12, cfg + 12)]
    return cpu, dbg


def stress_schedule(spec, vectors, seed):
    rng = random.Random(seed)
    bases = {block["name"]: block["base"] for block in spec["blocks"]}
    slow, cfg, tile = bases["sub_ctrl"], bases["cfg"], bases["tile"]
    words = {a: d for op, a, d, _, status, _ in vectors if op == 1 and status == 0}
    slow_value = 0xc011abcd  # written by the preceding retry sequence
    rows, reads, writes, debug = [], [], [], []
    for batch in range(64):
        offset = rng.randrange(3)
        off = batch % 8 == 7
        tag = rng.getrandbits(32)
        rows.append(f"{offset} {rng.randrange(2, 22)} {int(off)} {rng.randrange(1, 2**32):x} {tag:x}")
        if off:
            slow_value = 0
        reads.append((0, slow, 0, 1, 2 if off else 0, slow_value))
        for index in (offset, (offset + 1) % 3):
            addr = cfg + 4 * index
            reads.append((0, addr, 0, 1, 0, words[addr]))
        writes.append((1, cfg + 12, tag, 1, 0, 0))
        debug.extend([(0, tile + 12, 0, 1, 0, words[tile + 12]), (0, cfg + 12, 0, 1, 0, tag)])
    return rows, reads, writes, debug


def compare(trace, vectors, channel="TX"):
    rows = [line.split()[1:] for line in trace.splitlines() if line.startswith(channel + " ")]
    for i, (op, addr, _, _, status, data) in enumerate(vectors):
        expected = [f"{status:x}", f"{data:08x}"]
        actual = rows[i] if i < len(rows) else []
        if actual != expected:
            return {"index": i, "address": f"0x{addr:08x}", "operation": ("masked write" if op >= 3 else ["read", "write", "timeout read"][op]),
                    "expected": expected, "observed": actual}
    if len(rows) != len(vectors) or "DONE" not in trace.splitlines():
        return {"error": "unexpected completion or incomplete simulation", "observed_count": len(rows)}
    return {}


def verify(path, seed):
    report = {"ok": False, "seed": seed}
    try:
        spec = yaml.safe_load(Path(path).read_text())
        if spec != yaml.safe_load(PROFILE.read_text()):
            return dict(report, error="verify currently supports the shipped soc9 specification only")
        iv, vvp = tools.find("iverilog"), tools.find("vvp")
        if not (iv and vvp):
            return dict(report, error="iverilog and vvp are required")
        built = soc.build(path)
        if not built["ok"]:
            return dict(report, error="fabric generation failed", findings=[f.to_dict() for f in built["findings"]])
        vectors = list(transactions(spec, seed))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rtl = []
            for name, content in built["files"].items():
                if name.startswith("rtl/") and name.endswith(".sv"):
                    dest = root / Path(name).name
                    dest.write_text(content)
                    rtl.append(str(dest))
            (root / "vectors.txt").write_text("".join(
                f"{op} {addr:x} {data:x} {prot:x}\n" for op, addr, data, prot, _, _ in vectors))
            schedule, reads, writes, debug = stress_schedule(spec, vectors, seed)
            (root / "stress.txt").write_text("\n".join(schedule) + "\n")
            subprocess.run([iv, "-g2012", "-s", "verify_soc9", "-o", "sim.vvp",
                            str(HERE / "verify_soc9.sv"), *rtl], cwd=root, capture_output=True,
                           text=True, timeout=90, check=True)
            sim = subprocess.run([vvp, "-n", "sim.vvp"], cwd=root, capture_output=True, text=True, timeout=90)
            cpu, dbg = recovery_expectations(spec, vectors)
            failure = compare(sim.stdout, vectors + cpu + reads)
            if failure:
                failure["master"] = "cpu"
            else:
                failure = compare(sim.stdout, dbg + debug, "DBG")
                if failure:
                    failure["master"] = "dbg"
            if not failure:
                failure = compare(sim.stdout, writes, "STW")
                if failure:
                    failure["master"] = "cpu-write"
            if sim.returncode or failure:
                return dict(report, **failure, diagnostic=(sim.stdout + sim.stderr)[-600:])
            coverage = next(line for line in sim.stdout.splitlines() if line.startswith("COVER "))
            names = ("inverted_batches", "power_cut_inversions", "read_stall_cycles", "write_stall_cycles")
            return dict(report, ok=True, transactions=len(vectors) + len(cpu) + len(dbg) + len(reads)
                        + len(debug) + len(writes), coverage=dict(zip(names, map(int, coverage.split()[1:]))))
    except subprocess.CalledProcessError as err:
        return dict(report, error=f"RTL compile exited {err.returncode}", diagnostic=(err.stdout + err.stderr)[-2000:])
    except (OSError, ValueError, yaml.YAMLError, subprocess.TimeoutExpired) as err:
        return dict(report, error=str(err))
