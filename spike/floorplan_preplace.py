# nextpnr --pre-place script: constrain cells to rectangular regions given as grid fractions.
# Reads the floorplan JSON path from FC_FLOORPLAN. Runs inside nextpnr's Python (ctx is predefined).
import json
import os

fp = json.load(open(os.environ["FC_FLOORPLAN"]))
mx = my = 0
for b in ctx.getBels():
    l = ctx.getBelLocation(b)
    mx, my = max(mx, l.x), max(my, l.y)
for name, (x0, y0, x1, y1) in sorted(fp["regions"].items()):
    ctx.createRectangularRegion(name, int(x0 * mx), int(y0 * my), int(x1 * mx), int(y1 * my))
counts = {}
for cname, cell in ctx.cells:
    for prefix, region in fp["assign"].items():
        if cname.startswith(prefix):
            ctx.constrainCellToRegion(cname, region)
            counts[region] = counts.get(region, 0) + 1
            break
print("FC_FLOORPLAN grid", mx, my, "constrained", json.dumps(counts, sort_keys=True))
with open(os.environ["FC_FLOORPLAN"] + ".applied.json", "w") as f:
    json.dump({"grid": [mx, my], "constrained": counts}, f, sort_keys=True)
