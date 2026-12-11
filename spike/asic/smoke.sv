module smoke(input logic clk, input logic rst_n, input logic [7:0] a, b, output logic [7:0] y);
  logic [7:0] ra, rb;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) begin ra <= 0; rb <= 0; y <= 0; end else begin ra <= a; rb <= b; y <= ra + rb; end
endmodule
