"""Phase 5B quick ASAP7 OpenROAD check (post-global-route, 500 ps) of fc_mem_coalesce: divider vs divider-free index.
Usage: python spike/p5b_or_check.py  -> spike/results/p5b_or_check.json"""
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fabric_compiler.backends import openroad  # noqa: E402

W = ROOT / "spike/work_p5b_or"
LIB = ROOT / "fabric_compiler/rtl_lib"


def job(args):
    name, lib, width, entries, stride = args
    wd = W / name
    wd.mkdir(parents=True, exist_ok=True)
    top = wd / "top.sv"
    top.write_text(f"""module p5b_top (input logic clk, input logic rst_n, input logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data, output logic mem_en, output logic mem_we,
  output logic [$clog2({entries})-1:0] mem_addr, output logic [{width - 1}:0] mem_wdata, output logic [{width - 1}:0] mem_wmask,
  input logic [{width - 1}:0] mem_rdata, input logic mem_rvalid);
  fc_mem_coalesce #(.WIDTH({width}), .ENTRIES({entries}), .STRIDE({stride})) u (.*);
endmodule
""")
    res = openroad.run([str(LIB / "fc_soc_lib.sv"), str(lib), str(top)], "p5b_top", 500, str(wd), util=0.5, detail_route=False, timeout=1500)
    return name, res


if __name__ == "__main__":
    old = W / "fc_p5_lib_divider.sv"
    W.mkdir(parents=True, exist_ok=True)
    old.write_text(subprocess.run(["git", "show", "1c6c9c0:fabric_compiler/rtl_lib/fc_p5_lib.sv"], cwd=ROOT, capture_output=True, text=True).stdout)
    new = LIB / "fc_p5_lib.sv"
    jobs = [("w100_div", old, 100, 16, 16), ("w100_nodiv", new, 100, 16, 16), ("w192_div", old, 192, 16, 24), ("w192_nodiv", new, 192, 16, 24)]
    out = {}
    with ProcessPoolExecutor(4) as ex:
        for name, res in ex.map(job, jobs):
            out[name] = res
            print(name, json.dumps(res, default=str)[:400], flush=True)
    (ROOT / "spike/results").mkdir(parents=True, exist_ok=True)
    (ROOT / "spike/results/p5b_or_check.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
