// fabric-compiler Phase 5B library (hand-written, generic): interrupt aggregation (IRQ-1..4), PMU counters
// (PMU-1/2), fabric performance monitors (PERF-9) and the ARM Q-channel quiescence controller (PWR-5).
// The CSR-bearing modules use one simple register port (one request at a time, response one cycle later):
// rq_* comes from fc_ext_region inside the generated fabric, so permissions, OT, CDC and isolation still apply.

// Interrupt aggregator. Word map (byte offset = 4*word):
//  0 RAW (RO, polarity-corrected synchronised inputs)   1 STATUS (edge: sticky; level: raw | sw-set; W1C)
//  2 ENABLE (RW)   3 SET (W1S software set, reads 0)   4 PENDING (RO, STATUS & ENABLE)
//  5 GROUP (RO, per-group rollup)   6 OUT (RO, output lines)   7 INFO (RO {8'NG, 8'NOUT, 16'N})
module fc_irq_agg #(parameter int N = 4, parameter int NOUT = 1, parameter int NG = 1,
                    parameter logic [31:0] EDGE = 32'h0, parameter logic [31:0] ACTLOW = 32'h0,
                    parameter logic [NOUT*32-1:0] ROUTE = {NOUT{32'hffffffff}},
                    parameter logic [NG*32-1:0] GROUP = {NG{32'hffffffff}}) (
  input  logic clk, input logic rst_n,
  input  logic [N-1:0] src,
  output logic [NOUT-1:0] irq, output logic [NG-1:0] irq_group,
  input  logic rq_valid, output logic rq_ready, input logic rq_write, input logic [31:0] rq_addr, input logic [31:0] rq_wdata,
  output logic rs_valid, input logic rs_ready, output logic [31:0] rs_rdata, output logic rs_err
);
  localparam logic [N-1:0] EM = EDGE[N-1:0];
  localparam logic [N-1:0] PM = ACTLOW[N-1:0];
  logic [N-1:0] s1, s2, s3, sticky, en, raw, status, pend;
  logic [N-1:0] set_w, clr_w;
  logic acc;
  logic [2:0] w;
  assign raw = s2 ^ PM;
  assign status = sticky | (raw & ~EM);
  assign pend = status & en;
  assign rq_ready = !rs_valid;
  assign acc = rq_valid && rq_ready;
  assign w = rq_addr[4:2];
  assign set_w = (acc && rq_write && w == 3'd3) ? rq_wdata[N-1:0] : '0;
  assign clr_w = (acc && rq_write && w == 3'd1) ? rq_wdata[N-1:0] : '0;
  assign rs_err = 1'b0;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      s1 <= PM; s2 <= PM; s3 <= PM; sticky <= '0; en <= '0; irq <= '0; irq_group <= '0; rs_valid <= 1'b0; rs_rdata <= '0;
    end else begin
      s1 <= src; s2 <= s1; s3 <= s2;
      // set wins over clear in the same cycle (no lost interrupt)
      sticky <= (sticky & ~clr_w) | ((raw & ~(s3 ^ PM)) & EM) | set_w;
      for (int o = 0; o < NOUT; o++) irq[o] <= |(pend & ROUTE[o*32 +: N]);
      for (int g = 0; g < NG; g++) irq_group[g] <= |(pend & GROUP[g*32 +: N]);
      if (acc && rq_write && w == 3'd2) en <= rq_wdata[N-1:0];
      if (rs_valid && rs_ready) rs_valid <= 1'b0;
      if (acc) begin
        rs_valid <= 1'b1;
        case (w)
          3'd0: rs_rdata <= 32'(raw);
          3'd1: rs_rdata <= 32'(status);
          3'd2: rs_rdata <= 32'(en);
          3'd4: rs_rdata <= 32'(pend);
          3'd5: rs_rdata <= 32'(irq_group);
          3'd6: rs_rdata <= 32'(irq);
          3'd7: rs_rdata <= {8'(NG), 8'(NOUT), 16'(N)};
          default: rs_rdata <= '0;
        endcase
      end
    end
  end
endmodule

// PMU: NC programmable 64-bit event counters over NEV event inputs. Word map:
//  0 CTRL (bit0 enable RW; bit1 W1 clear-all pulse; enable=0 freezes)   1 OVF (W1C)   2 OVF_EN (RW)   3 INFO {16'NEV,16'NC}
//  4+4c: EVSEL_c (RW)   5+4c: CNT_LO_c (read snapshots HI atomically; write presets LO)   6+4c: CNT_HI_c (reads the snapshot; write presets HI)
module fc_pmu #(parameter int NC = 4, parameter int NEV = 8, parameter int EW = (NEV > 1) ? $clog2(NEV) : 1,
                parameter int CW = (NC > 1) ? $clog2(NC) : 1) (
  input  logic clk, input logic rst_n,
  input  logic [NEV-1:0] ev,
  output logic ovf_irq,
  input  logic rq_valid, output logic rq_ready, input logic rq_write, input logic [31:0] rq_addr, input logic [31:0] rq_wdata,
  output logic rs_valid, input logic rs_ready, output logic [31:0] rs_rdata, output logic rs_err
);
  logic [63:0] cnt [0:NC-1];
  logic [EW-1:0] sel [0:NC-1];
  logic [31:0] shadow;
  logic [NC-1:0] ovf, ovf_en;
  logic en, acc;
  logic [7:0] w; logic [5:0] c; logic [1:0] f; logic [CW-1:0] ci;
  assign rq_ready = !rs_valid;
  assign acc = rq_valid && rq_ready;
  assign w = rq_addr[9:2];
  assign c = w[7:2] - 6'd1;
  assign ci = c[CW-1:0];
  assign f = w[1:0];
  assign rs_err = 1'b0;
  assign ovf_irq = |(ovf & ovf_en);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      for (int i = 0; i < NC; i++) begin cnt[i] <= '0; sel[i] <= '0; end
      shadow <= '0; ovf <= '0; ovf_en <= '0; en <= 1'b0; rs_valid <= 1'b0; rs_rdata <= '0;
    end else begin
      for (int i = 0; i < NC; i++)
        if (en && ev[sel[i]]) begin
          cnt[i] <= cnt[i] + 64'd1;
          if (&cnt[i]) ovf[i] <= 1'b1;
        end
      if (rs_valid && rs_ready) rs_valid <= 1'b0;
      if (acc) begin
        rs_valid <= 1'b1; rs_rdata <= '0;
        if (rq_write) begin
          if (w == 8'd0) begin
            en <= rq_wdata[0];
            if (rq_wdata[1]) begin for (int i = 0; i < NC; i++) cnt[i] <= '0; ovf <= '0; end
          end else if (w == 8'd1) ovf <= ovf & ~rq_wdata[NC-1:0];
          else if (w == 8'd2) ovf_en <= rq_wdata[NC-1:0];
          else if (w >= 8'd4 && 32'(c) < NC) begin
            if (f == 2'd0) sel[ci] <= rq_wdata[EW-1:0];
            else if (f == 2'd1) cnt[ci][31:0] <= rq_wdata;
            else if (f == 2'd2) cnt[ci][63:32] <= rq_wdata;
          end
        end else begin
          if (w == 8'd0) rs_rdata <= {31'd0, en};
          else if (w == 8'd1) rs_rdata <= 32'(ovf);
          else if (w == 8'd2) rs_rdata <= 32'(ovf_en);
          else if (w == 8'd3) rs_rdata <= {16'(NEV), 16'(NC)};
          else if (w >= 8'd4 && 32'(c) < NC) begin
            if (f == 2'd0) rs_rdata <= 32'(sel[ci]);
            else if (f == 2'd1) begin rs_rdata <= cnt[ci][31:0]; shadow <= cnt[ci][63:32]; end
            else if (f == 2'd2) rs_rdata <= shadow;
          end
        end
      end
    end
  end
endmodule

// Fabric performance monitor (PERF-9): taps each master's request/response handshakes. Word map:
//  4m+0 TXN_m (accepted requests)  4m+1 STALL_m (cycles req_valid && !req_ready)  4m+2 PEAK_OT_m  4m+3 MAX_LAT_m (cycles, req accept -> resp accept)
//  4N+0 CTRL (W bit0: clear all)  4N+1 CYCLES (free-running)  4N+2 INFO {16'D, 16'N}
// Latency assumes in-order responses per master (true for this fabric: responses return in grant order).
module fc_perf_mon #(parameter int N = 2, parameter int D = 8, parameter int DW = (D > 1) ? $clog2(D) : 1,
                     parameter int MW = (N > 1) ? $clog2(N) : 1) (
  input  logic clk, input logic rst_n,
  input  logic [N-1:0] req_valid, input logic [N-1:0] req_ready, input logic [N-1:0] resp_valid, input logic [N-1:0] resp_ready,
  input  logic rq_valid, output logic rq_ready, input logic rq_write, input logic [31:0] rq_addr, input logic [31:0] rq_wdata,
  output logic rs_valid, input logic rs_ready, output logic [31:0] rs_rdata, output logic rs_err
);
  logic [31:0] txn [0:N-1]; logic [31:0] stall [0:N-1]; logic [31:0] mlat [0:N-1];
  logic [15:0] ot [0:N-1]; logic [15:0] pk [0:N-1];
  logic [31:0] ts [0:N-1][0:D-1];
  logic [DW-1:0] wp [0:N-1]; logic [DW-1:0] rp [0:N-1];
  logic [31:0] cyc;
  logic acc, clr;
  logic [7:0] w; logic [5:0] m; logic [1:0] f; logic [MW-1:0] mi;
  assign rq_ready = !rs_valid;
  assign acc = rq_valid && rq_ready;
  assign w = rq_addr[9:2];
  assign m = w[7:2];
  assign mi = m[MW-1:0];
  assign f = w[1:0];
  assign rs_err = 1'b0;
  assign clr = acc && rq_write && w == 8'(4 * N) && rq_wdata[0];
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      cyc <= '0; rs_valid <= 1'b0; rs_rdata <= '0;
      for (int i = 0; i < N; i++) begin
        txn[i] <= '0; stall[i] <= '0; mlat[i] <= '0; ot[i] <= '0; pk[i] <= '0; wp[i] <= '0; rp[i] <= '0;
        for (int j = 0; j < D; j++) ts[i][j] <= '0;
      end
    end else begin
      cyc <= cyc + 32'd1;
      for (int i = 0; i < N; i++) begin
        automatic logic rq = req_valid[i] && req_ready[i];
        automatic logic rs = resp_valid[i] && resp_ready[i];
        automatic logic [15:0] nxt = ot[i] + 16'(rq) - 16'(rs);
        if (rq) begin ts[i][wp[i]] <= cyc; wp[i] <= wp[i] + 1'b1; end
        if (rs) begin
          rp[i] <= rp[i] + 1'b1;
          if (!clr && cyc - ts[i][rp[i]] > mlat[i]) mlat[i] <= cyc - ts[i][rp[i]];
        end
        ot[i] <= nxt;
        if (clr) begin txn[i] <= '0; stall[i] <= '0; pk[i] <= nxt; mlat[i] <= '0; end
        else begin
          if (rq) txn[i] <= txn[i] + 32'd1;
          if (req_valid[i] && !req_ready[i]) stall[i] <= stall[i] + 32'd1;
          if (nxt > pk[i]) pk[i] <= nxt;
        end
      end
      if (rs_valid && rs_ready) rs_valid <= 1'b0;
      if (acc) begin
        rs_valid <= 1'b1; rs_rdata <= '0;
        if (!rq_write) begin
          if (32'(m) < N) begin
            case (f)
              2'd0: rs_rdata <= txn[mi];
              2'd1: rs_rdata <= stall[mi];
              2'd2: rs_rdata <= 32'(pk[mi]);
              default: rs_rdata <= mlat[mi];
            endcase
          end else if (w == 8'(4 * N + 1)) rs_rdata <= cyc;
          else if (w == 8'(4 * N + 2)) rs_rdata <= {16'(D), 16'(N)};
        end
      end
    end
  end
endmodule

// ARM Q-channel device-side controller (PWR-5). Out of reset in Q_RUN (qacceptn=1, qdeny=0).
//  Q_REQUEST (qreqn falls): deny (qdeny=1) if transactions are in flight, a request is waiting or the device reports
//  qactive; otherwise accept (qacceptn=0, Q_STOPPED). While stopped, 'hold' keeps new requests out of the domain
//  (they wait, they are not errored) and qactive asks the power controller to wake it; qreqn rising -> Q_EXIT -> Q_RUN.
//  Denied: qreqn rising -> Q_CONTINUE (qdeny drops) -> Q_RUN.  fc_iso keeps answering if power is actually removed.
module fc_qchannel (
  input  logic clk, input logic rst_n,
  input  logic qreqn, output logic qacceptn, output logic qdeny, output logic qactive,
  input  logic busy, input logic wake_req, input logic dev_active,
  output logic hold
);
  assign qactive = busy || wake_req || dev_active;
  assign hold = !qacceptn;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin qacceptn <= 1'b1; qdeny <= 1'b0; end
    else if (qacceptn && !qdeny) begin
      if (!qreqn) begin
        if (qactive) qdeny <= 1'b1;
        else qacceptn <= 1'b0;
      end
    end else if (!qacceptn) begin
      if (qreqn) qacceptn <= 1'b1;
    end else if (qreqn) qdeny <= 1'b0;
  end
endmodule
