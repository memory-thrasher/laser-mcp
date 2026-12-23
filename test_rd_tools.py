#!/usr/bin/env python3
"""End-to-end test of the RD job tools with the circle+rect test case.

Test case:
  - circle radius = 1/4 inch = 6.35 mm
  - rectangle 13 x 20 mm
  - centers aligned on the rectangle's long axis (the 20 mm / vertical axis)
  - extremities (circle bottom vs rect top) separated by 5 mm
"""
import sys, math
sys.path.insert(0, '/home/sid/projects/laser/laser-mcp/src')
from laser_mcp import server, rd_build, rd_proto

QUARTER_IN = 25.4 / 4          # 6.35 mm
RECT_W, RECT_H = 13.0, 20.0
GAP = 5.0

# Layout: rect lower-left at origin, long axis (20mm) vertical, circle above.
rect = server.__dict__  # noqa  (just to ensure module loaded)
spec = {
    "name": "circle_rect_test",
    "shapes": [
        {"type": "rect", "x": 0, "y": 0, "w": RECT_W, "h": RECT_H},
        {"type": "circle", "cx": RECT_W / 2, "cy": RECT_H + GAP + QUARTER_IN,
         "r": QUARTER_IN, "n": 64},
    ],
}

print("=== BUILD ===")
b = server.laser_build_job(spec, speed_mm_s=4, power_pct=100)
for k in ("name", "shapes", "paths", "points", "bounds_mm", "rd_stream_bytes",
          "design_packet_bytes", "fits_single_datagram", "job"):
    print(f"  {k}: {b[k]}")
job_path = b["job"]

print("\n=== GEOMETRY CHECK ===")
import json
data = json.loads(open(job_path).read())
paths = [ [(p[0], p[1]) for p in path] for path in data["paths"] ]
# path[0] = rect, path[1] = circle (spec order)
rect_pts, circ_pts = paths[0], paths[1]
rxs = [p[0] for p in rect_pts]; rys = [p[1] for p in rect_pts]
print(f"  rect  : {len(rect_pts)} pts, x[{min(rxs):.2f},{max(rxs):.2f}] "
      f"y[{min(rys):.2f},{max(rys):.2f}]  (expect 13 x 20)")
cx = sum(p[0] for p in circ_pts)/len(circ_pts)
cy = sum(p[1] for p in circ_pts)/len(circ_pts)
radii = [math.hypot(p[0]-RECT_W/2, p[1]-(RECT_H+GAP+QUARTER_IN)) for p in circ_pts]
print(f"  circle: {len(circ_pts)} pts, center~({cx:.3f},{cy:.3f}), "
      f"radius min/max {min(radii):.3f}/{max(radii):.3f} (expect {QUARTER_IN})")
rect_top = max(rys)
circ_bot = min(p[1] for p in circ_pts)
print(f"  gap rect-top({rect_top:.2f}) -> circ-bottom({circ_bot:.2f}) = "
      f"{circ_bot-rect_top:.3f} mm  (expect {GAP})")
print(f"  centers on long axis: rect_cx={RECT_W/2}, circ_cx={cx:.3f} "
      f"(expect equal)")

print("\n=== RD STREAM ROUND-TRIP ===")
rd = bytes.fromhex(data["rd_stream_hex"])
sw, rd2 = rd_proto.unframe(rd_proto.frame(rd))
assert rd2 == rd, "round-trip mismatch"
cmds = rd_proto.parse_commands(rd)
n_cut = sum(1 for op,_ in cmds if op == 0xA8)
n_move = sum(1 for op,_ in cmds if op == 0x88)
print(f"  rd={len(rd)}B round-trip OK; commands: {n_move} moves + {n_cut} cuts")

print("\n=== RENDER ===")
r = server.laser_render_job(job_path)
print(f"  png: {r['png']}  ({r['width_px']}x{r['height_px']}px, "
      f"{r['paths']} paths, {r['points']} pts)")

print("\n=== SEND (dry run) ===")
s = server.laser_send_job(job_path, dry_run=True)
print(f"  sent={s['sent']} error={s['error']}")
for line in s["log"]:
    print("   ", line)

print("\nALL CHECKS COMPLETE")