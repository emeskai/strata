"""Phase 3: unified SoC sizing/explain, SystemRDL import, perf model, Python/cocotb model, Markdown docs,
CLI (--json everywhere, --dry-run, query, what-if), 64-tile full-chip benchmark + determinism."""
import asyncio
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

from fabric_compiler import soc
from edatools import eda as _eda, soc_lint
from fabric_compiler.cli import main
from fabric_compiler.emit import write_all
from fabric_compiler.rdl import import_rdl, sw_masks

ROOT = Path(__file__).resolve().parents[1]
SOC4 = ROOT / "examples/soc4/soc4.fab.yaml"
SOC4R = ROOT / "examples/soc4/soc4_rdl.fab.yaml"
SOC64 = ROOT / "examples/soc64/soc64.fab.yaml"
TB4 = ROOT / "tests/sim/tb_soc4.sv"


def codes(r):
    return {f.code for f in r["findings"]}


@pytest.fixture
def tmpspec(tmp_path):
    made = []

    def mk(base, fn):
        raw = yaml.safe_load(base.read_text())
        fn(raw)
        p = base.parent / f".t_{tmp_path.name}_{len(made)}.fab.yaml"   # same dir so relative rdl: paths resolve
        p.write_text(yaml.safe_dump(raw))
        made.append(p)
        return p
    yield mk
    for p in made:
        p.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def b64():
    r = soc.build(SOC64)
    assert r["ok"], [f.message for f in r["findings"] if f.severity == "error"]
    return r


def load_py(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- SystemRDL import -------------------------------------------------------------------------
def test_rdl_import_regfile_arrays_resets():
    b, fs = import_rdl(ROOT / "examples/soc4/regs/dma.rdl")
    assert not fs and b["name"] == "dma"
    regs = {r["name"]: r for r in b["registers"]}
    assert [r["name"] for r in b["registers"]] == ["CFG", "CH0_SRC", "CH0_DST", "CH0_CTL", "CH1_SRC", "CH1_DST", "CH1_CTL"]
    assert regs["CH1_CTL"]["offset"] == 0x28 and regs["CH0_SRC"]["offset"] == 0x10
    assert regs["CFG"]["reset"] == 0x300
    ver = next(f for f in regs["CFG"]["fields"] if f["name"] == "VER")
    assert (ver["lsb"], ver["width"], ver["sw"], ver["hw"]) == (8, 8, "r", "w")
    for r in b["registers"]:
        jsonschema.validate(r, {"$defs": soc.SCHEMA["$defs"], "$ref": "#/$defs/register"})


def test_rdl_import_desc_and_masks():
    b, _ = import_rdl(ROOT / "examples/soc4/regs/uart.rdl")
    r = {x["name"]: x for x in b["registers"]}
    assert b["desc"].startswith("Generic 16550") and r["CTRL"]["desc"] == "Line control."
    assert r["CTRL"]["reset"] == 27 << 16
    assert sw_masks(r["TXDATA"]) == (0xFF, 0)            # write-only: reads 0
    assert sw_masks(r["STATUS"]) == (0, 0x3)             # read-only: writes ignored
    assert sw_masks(r["CTRL"]) == (0xFFFF000F, 0xFFFF000F)


def test_rdl_import_errors(tmp_path):
    bad = tmp_path / "bad.rdl"
    bad.write_text("addrmap x { reg { field { sw = rw; } A[7:0] = 0 } R @ 0x0; };")   # missing ';'
    b, fs = import_rdl(bad)
    assert b is None and fs[0].code == "FC701"
    w16 = tmp_path / "w16.rdl"
    w16.write_text("addrmap y { reg { regwidth = 16; field { sw = rw; } A[7:0] = 0; } R @ 0x0; };")
    b, fs = import_rdl(w16)
    assert "FC703" in {f.code for f in fs}
    assert import_rdl(tmp_path / "missing.rdl")[1][0].code == "FC701"


def test_rdl_import_cli(capsys):
    assert main(["rdl-import", str(ROOT / "examples/soc64/regs/tile.rdl"), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and [r["name"] for r in out["block"]["registers"]][:4] == ["CTRL", "STATUS", "DESC0", "DESC1"]
    assert main(["rdl-import", str(ROOT / "examples/soc64/regs/tile.rdl")]) == 0
    y = yaml.safe_load(capsys.readouterr().out)
    assert y["name"] == "tile" and y["registers"][5]["reset"] == 0x5A5A0000


def test_rdl_spec_errors(tmpspec):
    p = tmpspec(SOC4R, lambda r: r["blocks"][1].update(registers=[{"name": "X", "offset": 0}]))
    assert "FC116" in codes(soc.build(p))
    p = tmpspec(SOC4R, lambda r: r["blocks"][1].update(rdl="regs/nope.rdl"))
    assert "FC701" in codes(soc.build(p))
    p = tmpspec(SOC4, lambda r: r["blocks"][0].pop("regs"))
    assert "FC115" in codes(soc.build(p))
    p = tmpspec(SOC4, lambda r: r["blocks"][0].update(registers=[{"name": "A", "offset": 0, "fields": [
        {"name": "F", "lsb": 0, "width": 8, "sw": "rw"}, {"name": "G", "lsb": 4, "width": 8, "sw": "rw"}]}]))
    assert "FC119" in codes(soc.build(p))


def test_rdl_to_rtl_header_python_agree(tmp_path):
    r = soc.build(SOC4R)
    assert r["ok"]
    write_all(r["files"], tmp_path)
    M = r["model"]
    uart = next(b for b in M["blocks"] if b["name"] == "uart")
    assert uart["rdl"] == "regs/uart.rdl" and uart["regs"] == 4
    rtl = r["files"]["rtl/soc4r_fabric.sv"]
    m = re.search(r"fc_apb_regs #\(\.NREGS\(4\), \.RST\(128'h([0-9a-f]+)\), \.WMASK\(128'h([0-9a-f]+)\), \.RMASK\(128'h([0-9a-f]+)\)\) u_regs_uart", rtl)
    assert m
    rst, wm, rm = (int(x, 16) for x in m.groups())
    hdr = r["files"]["include/soc4r_host.h"]
    py = load_py(tmp_path / "sw/soc4r_host_regs.py", "soc4r_host_regs")
    for reg in uart["registers"]:
        i = reg["offset"] // 4
        w, rmask = sw_masks(reg)
        assert (rst >> 32 * i) & 0xFFFFFFFF == reg["reset"]
        assert (wm >> 32 * i) & 0xFFFFFFFF == w and (rm >> 32 * i) & 0xFFFFFFFF == rmask
        a = int(re.search(rf"#define SOC4R_HOST_UART_{reg['name']}_ADDR 0x([0-9a-f]+)u", hdr).group(1), 16)
        assert py.REGISTERS[f"uart.{reg['name']}"][0] == a == 0x2000 + reg["offset"]
        assert py.REGISTERS[f"uart.{reg['name']}"][1] == reg["reset"]
        for f in reg["fields"]:
            hm = int(re.search(rf"#define SOC4R_HOST_UART_{reg['name']}_{f['name']}_MASK 0x([0-9a-f]+)u", hdr).group(1), 16)
            assert getattr(py, f"UART_{reg['name']}_{f['name']}_MASK") == hm == ((1 << f["width"]) - 1) << f["lsb"]
    assert soc_lint(tmp_path, "soc4r_fabric")["exit"] == 0


def test_rdl_register_semantics_in_sim(tmp_path):
    """fc_apb_regs with the RDL-derived RST/WMASK/RMASK: reset values, RO/WO masking, against the Python model mirror."""
    iv, vvp = _eda("iverilog"), _eda("vvp")
    if not iv:
        pytest.skip("iverilog missing")
    r = soc.build(SOC4R)
    write_all(r["files"], tmp_path)
    py = load_py(tmp_path / "sw/soc4r_debug_regs.py", "soc4r_debug_regs")
    uart = next(b for b in r["model"]["blocks"] if b["name"] == "uart")
    params = re.search(r"fc_apb_regs #\((\.NREGS\(4\).*?)\) u_regs_uart", r["files"]["rtl/soc4r_fabric.sv"]).group(1)
    model = py.RegisterModel(None)
    chk = []
    for reg in uart["registers"]:
        k = f"uart.{reg['name']}"
        chk.append(f"rd(32'h{reg['offset']:x}, 32'h{model.expected(k):08x});")
        model.mirror[k] = (model.mirror[k] & ~py.REGISTERS[k][3]) | (0xFFFFFFFF & py.REGISTERS[k][3])
        chk.append(f"wr(32'h{reg['offset']:x}, 32'hffffffff); rd(32'h{reg['offset']:x}, 32'h{model.expected(k):08x});")
    tb = tmp_path / "tb_regs.sv"
    tb.write_text(f"""module tb; logic clk=0, rst_n=0; always #5 clk=~clk;
logic [31:0] paddr=0, pwdata=0; logic psel=0, penable=0, pwrite=0; logic [3:0] pstrb=4'hf; wire [31:0] prdata; wire pready, pslverr;
fc_apb_regs #({params}) dut(.*); integer err=0;
task wr(input [31:0] a, input [31:0] d); @(posedge clk) #1 paddr=a; pwdata=d; psel=1; pwrite=1; @(posedge clk) #1 penable=1; @(posedge clk) #1 psel=0; penable=0; pwrite=0; endtask
task rd(input [31:0] a, input [31:0] e); @(posedge clk) #1 paddr=a; psel=1; @(posedge clk) #1 penable=1; #1 if (prdata !== e) begin err++; $display("FAIL %h got %h exp %h", a, prdata, e); end @(posedge clk) #1 psel=0; penable=0; endtask
initial begin #12 rst_n=1; {' '.join(chk)} if (err==0) $display("PASS"); $finish; end endmodule
""")
    exe = tmp_path / "t.vvp"
    subprocess.run([iv, "-g2012", "-o", str(exe), str(tmp_path / "rtl/fc_soc_lib.sv"), str(tb)], check=True, capture_output=True)
    out = subprocess.run([vvp, "-n", str(exe)], capture_output=True, text=True).stdout
    assert "PASS" in out and "FAIL" not in out, out


# ---- unified sizing + explain -----------------------------------------------------------------
def test_soc_sizing_links_and_area(b64):
    sz = b64["sizing"]
    assert sz["link_stages"]["tilee0"] == 5 and sz["link_stages"]["tilew31"] == 2 and sz["link_stages"]["uart"] == 1
    assert "sysctrl" not in sz["link_stages"]
    rtl = b64["files"]["rtl/soc64_fabric.sv"]
    assert rtl.count("u_lkq_tilee5_") == 5 and rtl.count("u_lks_tilew0_") == 2
    assert sz["calibration"]["t_gate_ps"] == 35.0 and sz["calibration"]["wire_ps_per_um"] == 0.74
    assert 0 < sz["area_um2"] < sz["area_budget_um2"]


def test_fc402_area_budget(tmpspec):
    p = tmpspec(SOC64, lambda r: r["physical"].update(area_budget_um2=10000))
    r = soc.build(p)
    assert not r["ok"] and "FC402" in codes(r)


def test_fc403_flat_core_depth(b64):
    # Phase 6: soc64 now builds the grouped core by default (hierarchy: auto) and clears FC403; the flat core
    # (hierarchy=flat) must still be flagged by the model.
    assert b64["model"]["hierarchy"]["mode"] == "grouped" and not [x for x in b64["findings"] if x.code == "FC403"]
    flat = soc.build(SOC64, sets=["hierarchy=flat"])
    f = {x.path: x for x in flat["findings"] if x.code == "FC403"}
    assert "/fabric/resp_mux" in f and f["/fabric/resp_mux"].severity == "warning"
    assert "groups of <=" in f["/fabric/resp_mux"].fix
    r4 = soc.build(SOC4)
    assert "/fabric/resp_mux" not in {x.path for x in r4["findings"] if x.code == "FC403"}


def test_explain_cites_binding_constraints(b64, capsys):
    ex = {e["item"]: e for e in b64["explain"]}
    for item in ("ot_depth.cpu", "ot_depth.dma", "ot_depth.debug", "order_fifo", "cdc.uart", "cdc.pmu", "bridge.leaf.tilee", "bridge.iso.tilew",
                 "link.tilee", "hierarchy.mode", "hierarchy.tree", "decode.cpu.l1", "decode.cpu.l2", "area", "bottleneck", "boot", "bridge.master.mcu"):
        assert item in ex and ex[item]["binding"], item
    assert ex["ot_depth.debug"]["binding"] == "apb4 max_ot 1"
    assert "bandwidth-delay" in ex["ot_depth.dma"]["binding"]
    assert "group 'aon' != fabric group 'core'" in ex["cdc.pmu"]["binding"]
    assert ex["link.tilee"]["value"] == 5 and "2400 um" in ex["link.tilee"]["binding"]
    assert main(["soc", "explain", str(SOC64), "--item", "cdc", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {e["item"] for e in out["explain"]} == {"cdc.uart", "cdc.pmu"}


def test_auto_ot_sizing(b64):
    dma = next(m for m in b64["model"]["masters"] if m["name"] == "dma")
    # Phase 6: soc64 is grouped (4 tree levels) -> longer round trip -> bandwidth-delay OT grows from 4 to 6.
    assert dma["ot_auto"] and dma["ot_depth"] == 6
    assert b64["model"]["order_depth"] == 32
    fl = soc.build(SOC64, sets=["hierarchy=flat"], emit=False)["model"]
    assert next(m for m in fl["masters"] if m["name"] == "dma")["ot_depth"] == 4 and fl["order_depth"] == 16   # 8+4+2+1 -> 16


# ---- performance model ------------------------------------------------------------------------
def test_unloaded_latency_and_cdc_penalty():
    r = soc.build(SOC4)
    P = {(p["master"], p["block"]): p for p in r["perf"]["paths"]}
    assert P[("host", "ctrl")]["unloaded_ps"] == 3500.0 and P[("host", "ctrl")]["unloaded_fabric_cycles"] == 7
    u = P[("host", "uart")]
    assert u["cdc_penalty"]["req"] == {"src_cycles": 1, "src_clock": "core", "dst_cycles": 2, "dst_clock": "periph", "ps": 4500.0}
    assert u["cdc_penalty"]["resp"]["dst_clock"] == "core" and u["cdc_penalty"]["total_ps"] == 8000.0
    assert r["perf"]["bottleneck"]["kind"] == "latency" and "cdc" in r["perf"]["bottleneck"]["constraint"]


def test_loaded_mean_p99_hol_ot(b64):
    P = b64["perf"]
    cpu_tile = next(p for p in P["paths"] if p["master"] == "cpu" and p["block"] == "tilew0")
    assert cpu_tile["hol_mean_ps"] > 0 and cpu_tile["hol_blocker"] is not None
    assert cpu_tile["p99_ps"] >= cpu_tile["mean_ps"] >= cpu_tile["unloaded_ps"]
    for n, x in P["masters"].items():
        if x["offered_mops"]:
            assert abs(x["ot_occupancy_mean"] - x["offered_mops"] * 1e-6 * x["mean_latency_ps"]) < 1e-2
    assert P["resources"]["arbiter"]["offered_mops"] == 440.0 and P["resources"]["arbiter"]["capacity_mops"] == 2000.0
    assert P["bottleneck"]["kind"] == "throughput" and P["bottleneck"]["component"] == "master:dma.ot_depth"
    assert P["boot"]["writes"] == 5 + 4 + 8 + 64 * 6 and P["boot"]["time_us"] < 2.0


def test_ot_bound_saturation_and_budgets(tmpspec):
    p = tmpspec(SOC64, lambda r: r["masters"][1].update(ot_depth=1))
    r = soc.build(p)
    assert "FC503" in codes(r) and r["perf"]["masters"]["dma"]["ot_bound"]
    assert r["perf"]["masters"]["dma"]["achieved_mops"] < 300
    p = tmpspec(SOC64, lambda r: r["masters"][0]["traffic"].update(rate_mops=900, targets={"uart": 1}))
    r = soc.build(p)
    assert "FC502" in codes(r) and r["perf"]["bottleneck"]["component"] == "leaf:uart"
    p = tmpspec(SOC64, lambda r: r["perf_budgets"].update(boot_us=0.1))
    r = soc.build(p)
    assert not r["ok"] and "FC501" in codes(r)


def test_what_if_sweep(capsys):
    assert main(["soc", "perf", str(SOC64), "--sweep", "masters.dma.ot_depth=1,2,8", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    runs = {x["set"]: x for x in out["runs"]}
    assert runs["masters.dma.ot_depth=1"]["metrics"]["masters"]["dma"]["ot_bound"]
    assert runs["masters.dma.ot_depth=1"]["delta"]["masters"]["dma"]["achieved_mops"] < 0
    assert runs["masters.dma.ot_depth=8"]["delta"]["area_um2"] > 0
    assert main(["soc", "what-if", str(SOC4), "--sweep", "clocks.core.freq=1000MHz", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["runs"][0]["delta"]["boot_us"] > 0


# ---- Python / cocotb model and Markdown -------------------------------------------------------
class FakeBus:
    """Behaves like the RTL leaf: RST/WMASK/RMASK semantics per register (from the model's own masks)."""
    def __init__(self, py):
        self.mem = {v[0]: v[1] for v in py.REGISTERS.values()}
        self.w = {v[0]: v[3] for v in py.REGISTERS.values()}
        self.r = {v[0]: v[4] for v in py.REGISTERS.values()}

    async def read(self, a):
        return self.mem[a] & self.r[a]

    async def write(self, a, d):
        self.mem[a] = (self.mem[a] & ~self.w[a]) | (d & self.w[a])


def test_python_cocotb_model(b64, tmp_path):
    write_all(b64["files"], tmp_path)
    py = load_py(tmp_path / "sw/soc64_mcu_regs.py", "soc64_mcu_regs")
    assert py.BASE_OFFSET == 0x10000000 and py.TILEW0_CTRL_ADDR == 0x10100000
    assert "tilee0.CTRL" not in py.REGISTERS                     # not in mcu's view
    assert py.REGISTERS["tilew3.CTRL"][2] == "RO"
    assert py.pack("tilew0.CTRL", EN=1, MODE=5) == 0b1011 and py.unpack("tilew0.CTRL", 0x8B) == {"EN": 1, "MODE": 5, "PRIO": 8}
    with pytest.raises(ValueError):
        py.pack("tilew0.CTRL", MODE=8)
    m = py.RegisterModel(FakeBus(py))

    async def run():
        assert await m.read("sysctrl.CHIP_ID") == 0xFAB00064
        await m.write_field("sysctrl.CLK_EN", "CE", 0x5A)
        assert await m.read_field("sysctrl.CLK_EN", "CE") == 0x5A == m.expected("sysctrl.CLK_EN")
        with pytest.raises(PermissionError):
            await m.write("tilew0.CTRL", 1)
        await m.write("uart.TXDATA", 0x41)
        assert await m.read("uart.TXDATA") == 0 == m.expected("uart.TXDATA")
    asyncio.run(run())
    cpu = load_py(tmp_path / "sw/soc64_cpu_regs.py", "soc64_cpu_regs")
    assert cpu.REGISTERS["sysctrl.CHIP_ID"][2] == "RO" and cpu.REGISTERS["sysctrl.SOFT_RST"][2] == "RW"   # region perm per register
    assert cpu.TILEE31_SCRATCH_ADDR == 0x200000 + 31 * 0x100 + 0x14


def test_markdown_docs(b64):
    md = b64["files"]["docs/soc64_mcu.md"]
    for s in ("# soc64: register map as seen by master `mcu`", "## Address map", "## Registers", "## Clock and power domains",
              "## Performance (pre-RTL model)", "## Tuning decisions (explain)", "Source: SystemRDL `regs/tile.rdl`", "| CTRL.PRIO | [7:4] | rw |"):
        assert s in md, s
    assert "tilee" not in md.split("## Clock")[0]
    assert "| 0x10100000-0x101000ff | tilew0 | RO |" in md
    assert "pd_east | True | value 0xdeadbeef" in md


# ---- CLI: --json everywhere, --dry-run, query -------------------------------------------------
@pytest.mark.parametrize("argv", [
    ["validate", "SOC64"], ["perf", "SOC64"], ["explain", "SOC64"], ["query", "SOC64", "--what", "masters"],
    ["query", "SOC64", "--what", "registers", "--block", "uart", "--master", "cpu"], ["query", "SOC64", "--what", "reach", "--master", "dma"],
    ["query", "SOC64", "--what", "paths", "--master", "cpu", "--block", "uart"], ["query", "SOC64", "--what", "bottleneck"],
    ["query", "SOC64", "--what", "addr", "--master", "mcu", "--addr", "0x10001008"], ["variants", "SOC64"], ["rdl-import", "RDL"],
    ["schema"], ["schema", "--soc"], ["soc", "schema"], ["soc", "validate", "SOC64"], ["soc", "variants", "SOC64"],
    ["soc", "query", "SOC64", "--what", "blocks", "--block", "tilee"], ["compile", "SOC64", "-o", "OUT", "--dry-run"],
    ["soc", "compile", "SOC64", "-o", "OUT", "--dry-run"]])
def test_json_on_every_command(argv, tmp_path, capsys):
    a = [str(SOC64) if x == "SOC64" else str(ROOT / "examples/soc64/regs/uart.rdl") if x == "RDL" else str(tmp_path / "o") if x == "OUT" else x for x in argv]
    assert main(a + ["--json"]) == 0
    json.loads(capsys.readouterr().out)
    assert not (tmp_path / "o").exists()


def test_query_answers(capsys):
    main(["query", str(SOC64), "--what", "addr", "--master", "mcu", "--addr", "0x10001008", "--json"])
    q = json.loads(capsys.readouterr().out)
    assert (q["block"], q["register"], q["perm"]) == ("uart", "CTRL", "RW")
    main(["query", str(SOC64), "--what", "addr", "--master", "dma", "--addr", "0x1000", "--json"])
    assert "DECERR" in json.loads(capsys.readouterr().out)["response"]
    main(["query", str(SOC64), "--what", "reach", "--master", "dma", "--json"])
    assert len(json.loads(capsys.readouterr().out)["reach"]["dma"]) == 64


def test_dry_run_reports_states(tmp_path, capsys):
    out = tmp_path / "o"
    assert main(["soc", "compile", str(SOC4), "-o", str(out), "--json"]) == 0
    capsys.readouterr()
    (out / "ir.json").write_text("{}")
    assert main(["soc", "compile", str(SOC4), "-o", str(out), "--dry-run", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    st = {x["path"]: x["state"] for x in d["would_write"]}
    assert st["ir.json"] == "changed" and st["rtl/soc4_fabric.sv"] == "unchanged"
    assert (out / "ir.json").read_text() == "{}"


def test_soc_ir_diff_via_top_level(tmp_path, capsys):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(soc.build(SOC64)["files"]["ir.json"])
    b.write_text(soc.build(SOC64, variant="half")["files"]["ir.json"])
    assert main(["diff", str(a), str(b), "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert sum(1 for c in d["changes"] if c["op"] == "removed") == 32


# ---- link slices are functionally transparent (Phase 2 testbench, soc4 + floorplan) ----------
def test_sim_soc4_with_link_slices(tmpspec, tmp_path):
    iv = _eda("iverilog")
    if not iv:
        pytest.skip("iverilog missing")
    p = tmpspec(SOC4, lambda r: r.update(physical={"distance_um": {"uart": 900, "tile": 1200, "aux": 700, "ctrl": 500}}))
    r = soc.build(p)
    assert r["ok"] and r["sizing"]["link_stages"] == {"ctrl": 1, "uart": 1, "aux": 1, "tile0": 2, "tile1": 2, "tile2": 2, "tile3": 2}
    write_all(r["files"], tmp_path)
    assert soc_lint(tmp_path, "soc4_fabric")["exit"] == 0
    exe = tmp_path / "tb.vvp"
    src = sorted(str(x) for x in (tmp_path / "rtl").glob("*.sv")) + [str(TB4)]
    subprocess.run([iv, "-g2012", "-o", str(exe)] + src, check=True, capture_output=True)
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=600).stdout
    assert "PASS:" in out and "FAIL" not in out, out[-3000:]


# ---- 64-tile full-chip benchmark ------------------------------------------------------------
def test_fullchip_benchmark_under_a_minute_and_deterministic(tmp_path):
    from spike.bench_phase3 import run_once
    a = run_once(SOC64, tmp_path / "a")
    b = run_once(SOC64, tmp_path / "b")
    if a["lint"].get("skipped"):
        pytest.skip(a["lint"]["reason"])
    assert a["ok"] and a["lint"]["exit"] == 0 and a["lint"]["count"] == 0
    assert a["total_s"] < 60.0
    assert a["manifest_sha256"] == b["manifest_sha256"] and a["files"] == b["files"] >= 20
    for k in ("rtl/soc64_fabric.sv", "sva/soc64_sva.sv", "constraints/soc64.sdc", "include/soc64_cpu.h", "sw/soc64_cpu_regs.py",
              "docs/soc64_cpu.md", "ir.json", "perf.json", "explain.json"):
        assert (tmp_path / "a" / k).read_bytes() == (tmp_path / "b" / k).read_bytes()


def test_perf_model_unloaded_latency_matches_sim(tmp_path):
    """Model vs Icarus: host reads to a synchronous block (exact) and through the 2 GHz -> 500 MHz CDC (within 1 core cycle)."""
    iv = _eda("iverilog")
    if not iv:
        pytest.skip("iverilog missing")
    r = soc.build(SOC4)
    write_all(r["files"], tmp_path)
    exe = tmp_path / "lat.vvp"
    subprocess.run([iv, "-g2012", "-o", str(exe)] + sorted(str(x) for x in (tmp_path / "rtl").glob("*.sv")) + [str(ROOT / "tests/sim/tb_soc4_latency.sv")],
                   check=True, capture_output=True)
    out = subprocess.run([_eda("vvp"), "-n", str(exe)], capture_output=True, text=True, timeout=120).stdout
    meas = {}
    for line in out.splitlines():
        if line.startswith("LAT "):
            _, blk, c = line.split()
            meas.setdefault(blk, []).append(int(c))
    P = {p["block"]: p for p in r["perf"]["paths"] if p["master"] == "host"}
    assert set(meas["ctrl"]) == {P["ctrl"]["unloaded_fabric_cycles"]}
    assert all(abs(c - P["uart"]["unloaded_fabric_cycles"]) <= 1 for c in meas["uart"]), (meas, P["uart"]["unloaded_fabric_cycles"])
