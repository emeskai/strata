"""Phase 6 ASAP7 OpenROAD check (post-global-route, typical corner, 500 ps) of the pipelined fc_mem_coalesce,
SW-only and with the HW port (round-robin HW/SW arbitration). Usage: python spike/p6_or_check.py [names...]
-> spike/results/p6_or_check.json"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fabric_compiler.backends import openroad  # noqa: E402

W = ROOT / "spike/work_p6_or"
LIB = ROOT / "fabric_compiler/rtl_lib"
JOBS = {"w100_s16": (100, 16, 16, 0), "w192_s24": (192, 16, 24, 0), "w100_s16_hw": (100, 16, 16, 1), "w192_s24_hw": (192, 16, 24, 1)}


def job(name):
    width, entries, stride, hw = JOBS[name]
    iw = max(1, (entries - 1).bit_length())
    nby = (width + 7) // 8
    wd = W / name
    wd.mkdir(parents=True, exist_ok=True)
    top = wd / "top.sv"
    top.write_text(f"""module p6_top (input logic clk, input logic rst_n, input logic req_valid, output logic req_ready, input logic [68:0] req_data,
  output logic resp_valid, input logic resp_ready, output logic [34:0] resp_data, output logic mem_wr_en, output logic mem_rd_en,
  output logic [{iw - 1}:0] mem_addr, output logic [{width - 1}:0] mem_wdata, output logic [{width - 1}:0] mem_wmask,
  input logic [{width - 1}:0] mem_rdata, input logic mem_rvalid,
  input logic hw_req_valid, output logic hw_req_ready, input logic hw_req_write, input logic [{iw - 1}:0] hw_req_addr,
  input logic [{width - 1}:0] hw_req_wdata, input logic [{nby - 1}:0] hw_req_wstrb,
  output logic hw_resp_valid, input logic hw_resp_ready, output logic [{width - 1}:0] hw_resp_rdata);
  fc_mem_coalesce #(.WIDTH({width}), .ENTRIES({entries}), .STRIDE({stride}), .CTRL_OFF({entries * stride}), .HW_PORT(1'b{hw}), .HW_PRIO(2)) u (.*);
endmodule
""")
    res = openroad.run([str(LIB / "fc_soc_lib.sv"), str(LIB / "fc_asic_lib.sv"), str(LIB / "fc_p5_lib.sv"), str(top)], "p6_top", 500, str(wd),
                       util=0.5, detail_route=False, timeout=3000)
    return name, res


if __name__ == "__main__":
    names = sys.argv[1:] or list(JOBS)
    out_f = ROOT / "spike/results/p6_or_check.json"
    out = json.loads(out_f.read_text()) if out_f.exists() else {}
    with ProcessPoolExecutor(len(names)) as ex:
        for name, res in ex.map(job, names):
            out[name] = res
            print(name, json.dumps({k: res.get(k) for k in ("wns_ps", "tns_ps", "fmax_mhz", "cell_area_um2", "error")}, default=str), flush=True)
    out_f.parent.mkdir(parents=True, exist_ok=True)
    out_f.write_text(json.dumps(out, indent=2, default=str) + "\n")
