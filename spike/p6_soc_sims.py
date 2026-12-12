"""Phase 6: build soc4/soc5/soc6 flat and grouped, Verilator -Wall lint, run the unchanged hand-written TBs."""
import subprocess, time, re, pathlib, sys
from fabric_compiler import soc
from fabric_compiler.emit import write_all
from fabric_compiler import tools


class _E(str):
    """E + "tool" -> path of the tool (FC_<TOOL>, FC_EDA_BIN, PATH)."""
    def __add__(self, name):
        return tools.find(name) or name


E = _E()
CASES = [("soc4", "tb_soc4.sv"), ("soc5", "tb_soc5.sv"), ("soc6", "tb_soc6.sv")]
modes = sys.argv[1:] or ["flat", "grouped"]
for ex, tb in CASES:
    for mode in modes:
        t = time.time()
        r = soc.build(f"examples/{ex}/{ex}.fab.yaml", sets=[f"hierarchy={mode}"])
        bt = time.time() - t
        d = pathlib.Path(f"spike/work_p6_soc/{ex}_{mode}"); d.mkdir(parents=True, exist_ok=True)
        write_all(r["files"], d)
        src = sorted(str(p) for p in (d / "rtl").glob("*.sv"))
        lint = subprocess.run([E + "verilator", "--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-UNUSEDPARAM", "--top-module", f"{ex}_fabric"] + src, capture_output=True, text=True)
        nw = lint.stderr.count("%Warning"); ne = lint.stderr.count("%Error")
        dfn = []
        if ex == "soc5":
            b = next(b for b in r["model"]["blocks"] if b["name"] == "id_rom")
            ids = {x["name"]: x["reset"] for x in b["registers"]}
            dfn = [f"-DIDH_LO=32'h{ids['HASH_LO']:08x}", f"-DIDH_HI=32'h{ids['HASH_HI']:08x}"]
        c = subprocess.run([E + "iverilog", "-g2012"] + dfn + ["-o", str(d / "t.vvp")] + src + [f"tests/sim/{tb}"], capture_output=True, text=True)
        out = subprocess.run([E + "vvp", "-n", str(d / "t.vvp")], capture_output=True, text=True, timeout=900).stdout if c.returncode == 0 else "COMPILE " + c.stderr[-1500:]
        fails = [l for l in out.splitlines() if "FAIL" in l][:8]
        summ = [l for l in out.splitlines() if re.search(r"checks|PASS|COMPILE", l)][-2:]
        print(ex, mode, f"build {bt:.2f}s", "levels", r["model"]["hierarchy"].get("levels"), f"lint W={nw} E={ne}", summ, fails, flush=True)
        if nw or ne: print(lint.stderr[:1500])
