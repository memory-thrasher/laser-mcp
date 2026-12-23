#!/usr/bin/env python3
"""
RD stream builder — turns a design (paths + speed + power) into the exact
446-byte RD command stream RDWorks emits for a rectangular cut.

Strategy: the captured stream is a fixed 62-command sequence with a handful of
variable fields. We reproduce that sequence byte-for-byte, substituting:
  - bbox X/Y  (µm)      -> E7 07/51/53/62/17 coordinate slots
  - speed (mm/s)        -> C9 04 / C9 02  (encode32(speed*1000))
  - power (%)           -> C6 31/32/41/42 + C6 01/02/21/22 (encode14)
  - E7 37/08 prefix     -> encode32(2^35 - bbox_x)   [signed-35 complement]
  - cut path            -> 0x88 move + 0xA8 cuts (encode32 coords, µm)

Validated against caps/laser_capture.pcap sq20 (predicted == captured bytes).
"""
import math

from .rd_proto import encode32, encode14, encode_speed, encode_power, encode_coord

BBOX_SLOT = 5  # bytes per coord35


def circle_path(radius_mm, sides=64, center=(0.0, 0.0), start_angle_deg=0.0):
    """Approximate a circle with an n-gon. Returns a CLOSED path [(x,y),...] in mm.

    The first point is repeated at the end so the cut closes the loop.
    """
    cx, cy = center
    a0 = math.radians(start_angle_deg)
    pts = [(cx + radius_mm * math.cos(a0 + 2 * math.pi * i / sides),
            cy + radius_mm * math.sin(a0 + 2 * math.pi * i / sides))
           for i in range(sides)]
    pts.append(pts[0])
    return pts


def rect_path(width_mm, height_mm, origin=(0.0, 0.0)):
    """Closed rectangular path (lower-left at origin)."""
    ox, oy = origin
    return [(ox, oy), (ox + width_mm, oy), (ox + width_mm, oy + height_mm),
            (ox, oy + height_mm), (ox, oy)]

def _c35(um):
    return encode32(int(round(um)))


def _emit_boilerplate(s, cmd, X0, Y0, X1, Y1, bx, by, prefix, speed, power,
                      e732, da_v):
    """Emit the fixed job-setup/param/flag blocks (phases 1-4) + footer opener.

    `cmd(op, data)` appends one command. Everything here is geometry-independent
    except the bbox slots, which are precomputed by the caller.
    """
    # ---- Phase 1: job/file setup ----
    cmd(0xD8, bytes([0x12]))                       # ref point: current position
    # E7 32 "file property": the two 0x00/0x0b bytes are a per-session constant
    # (observed 0x00 in capture round 1, 0x0b in round 2); NOT design-dependent.
    cmd(0xE7, b"\x32\x01\x50\x30\x28" + bytes([e732]) +
           b"\x01\x50\x30\x28" + bytes([e732]))          # file property
    cmd(0xD8, bytes([0x00]))                       # start process
    cmd(0xE7, bytes.fromhex("0600000000000000000000"))  # feed repeat (0)
    cmd(0xE7, bytes.fromhex("3800"))               # feed auto pause
    cmd(0xE7, b"\x03" + _c35(X0) + _c35(Y0))       # process top-left (min)
    cmd(0xE7, b"\x07" + bx + by)                   # process bottom-right (max)
    cmd(0xE7, b"\x50" + _c35(X0) + _c35(Y0))       # document min point (min)
    cmd(0xE7, b"\x51" + bx + by)                   # document max point (max)
    cmd(0xE7, bytes.fromhex("040001000100000000000000000000"))  # process repeat
    cmd(0xE7, b"\x05\x00")                         # array direction

    # ---- Phase 2: layer speed + per-part power ----
    cmd(0xC9, b"\x04\x00" + speed)                 # part speed (part=0)
    cmd(0xC6, b"\x31\x00" + power)                 # part1 power min
    cmd(0xC6, b"\x32\x00" + power)                 # part1 power max
    cmd(0xC6, b"\x41\x00" + power)                 # part2 power min
    cmd(0xC6, b"\x42\x00" + power)                 # part2 power max

    # ---- Phase 3: layer flags + part/document extents ----
    cmd(0xCA, bytes.fromhex("06000000000000"))     # layer color part
    cmd(0xCA, bytes.fromhex("410000"))             # work mode part
    cmd(0xE7, b"\x52\x00" + _c35(X0) + _c35(Y0))   # part min point (min)
    cmd(0xE7, b"\x53\x00" + bx + by)               # part max point (max)
    cmd(0xE7, b"\x61\x00" + _c35(X0) + _c35(Y0))   # part min point ex (min)
    cmd(0xE7, b"\x62\x00" + bx + by)               # part max point ex (max)
    cmd(0xCA, b"\x22\x00")                         # max layer
    cmd(0xE7, bytes.fromhex("54000000000000"))     # pen offset axis0
    cmd(0xE7, bytes.fromhex("54010000000000"))     # pen offset axis1
    cmd(0xE7, bytes.fromhex("55000000000000"))     # layer offset axis0
    cmd(0xE7, bytes.fromhex("55010000000000"))     # layer offset axis1
    cmd(0xE7, bytes.fromhex("0a0000000000"))       # feed info
    cmd(0xEA, b"\x00")                             # array start
    cmd(0xE7, b"\x60\x00")                         # set current element index
    cmd(0xE7, b"\x0b\x00")                         # array en mirror cut
    cmd(0xE7, b"\x13" + _c35(X0) + _c35(Y0))       # array min point (min)
    cmd(0xE7, b"\x17" + bx + by)                   # array max point (max)
    cmd(0xE7, bytes.fromhex("2300000000000000000000"))  # array add (0,0)
    cmd(0xE7, b"\x24\x00")                         # array mirror
    cmd(0xE7, b"\x37" + prefix + bx)               # array even distance
    cmd(0xE7, b"\x08" + bytes.fromhex("00010001") + prefix + bx)  # array repeat

    # ---- Phase 4: device flags + global speed/power ----
    cmd(0xCA, b"\x01\x00")                         # layer end
    cmd(0xCA, b"\x02\x00")                         # layer number
    cmd(0xCA, b"\x01\x30")                         # en laser2 offset 0
    cmd(0xCA, b"\x01\x10")                         # laser device 0
    cmd(0xCA, b"\x01\x13")                         # air assist on
    cmd(0xC9, b"\x02" + speed)                     # laser1 speed
    cmd(0xC6, bytes.fromhex("120000000000"))       # laser on delay
    cmd(0xC6, bytes.fromhex("130000000000"))       # laser off delay
    cmd(0xC6, b"\x50\x3f\x7f")                     # through power 1 (50%)
    cmd(0xC6, b"\x51\x3f\x7f")                     # through power 2 (50%)
    cmd(0xC6, b"\x01" + power)                     # power1 min
    cmd(0xC6, b"\x02" + power)                     # power1 max
    cmd(0xC6, b"\x21" + power)                     # power2 min
    cmd(0xC6, b"\x22" + power)                     # power2 max
    cmd(0xCA, b"\x03\x3f")                         # en laser tube start
    cmd(0xCA, b"\x10\x00")                         # en ex io


def _emit_footer(s, cmd, da_v):
    cmd(0xEB)                                      # array end
    cmd(0xE7, b"\x00")                             # block end
    cmd(0xDA, b"\x01\x06\x20" + da_v + da_v)       # set setting (bbox/250um)
    cmd(0xD7)                                      # end of file


def build_path_rd_stream(paths, speed_mm_s, power_pct, e732=0x00):
    """
    Build the RD stream for one or more cut paths.

    paths : list of paths; each path is a list of (x_mm, y_mm) points. A path is
            cut continuously; consecutive paths are separated by a rapid move.
    speed_mm_s : cut speed
    power_pct  : laser power percent
    e732       : per-session E7 32 byte (0x00 round1 / 0x0b round2)

    Returns the unscrambled RD stream as bytes.
    """
    # Flatten to µm integer points, grouped per path.
    um_paths = [[(int(round(x * 1000)), int(round(y * 1000))) for (x, y) in p]
                for p in paths]
    all_pts = [pt for p in um_paths for pt in p]
    if not all_pts:
        raise ValueError("build_path_rd_stream: no points")
    X0 = min(p[0] for p in all_pts); Y0 = min(p[1] for p in all_pts)
    X1 = max(p[0] for p in all_pts); Y1 = max(p[1] for p in all_pts)

    bx, by = _c35(X1), _c35(Y1)
    speed = encode_speed(speed_mm_s)
    power = encode_power(power_pct)
    prefix = _c35((2**35 - X1) & 0x7FFFFFFFF)      # signed-35 complement of max-X
    da_val = int(round(max(X1, Y1) / 250))         # bbox max dim in 250µm units
    da_v = _c35(da_val)

    s = bytearray()
    def cmd(op, data=b""):
        s.append(op)
        s.extend(data)

    _emit_boilerplate(s, cmd, X0, Y0, X1, Y1, bx, by, prefix, speed, power,
                      e732, da_v)

    # ---- Phase 5: the cut path (rapid move to start, then cuts) ----
    for path in um_paths:
        cmd(0x88, _c35(path[0][0]) + _c35(path[0][1]))   # rapid move to start
        for (px, py) in path[1:]:
            cmd(0xA8, _c35(px) + _c35(py))               # cut to point

    _emit_footer(s, cmd, da_v)
    return bytes(s)


def build_rect_rd_stream(width_mm, height_mm, speed_mm_s, power_pct,
                         origin=(0.0, 0.0), e732=0x00):
    """Rectangular cut, expressed via the general path builder."""
    ox, oy = origin
    pts = [(ox, oy), (ox + width_mm, oy), (ox + width_mm, oy + height_mm),
           (ox, oy + height_mm), (ox, oy)]
    return build_path_rd_stream([pts], speed_mm_s, power_pct, e732=e732)


