"""Pure-Python port of the obj2rld .rld writer.

IMPORTANT: the checked-in obj2rld.cpp source is STALE — it describes a layout
that the actual obj2rld binary does not produce. The binary's real format was
reverse-engineered from its output (verified byte-for-byte against
catboxlidCube.rld and synthetic polygons) on 2026-12-10:

FILE LAYOUT
  [0:302173]        fixed header (rld_header.bin, magic "\\x0fRDFILEVER8.0.01")
  [302173:302175]   u16 path count
  per path:
    {0,0,1,0,1,0,0}          7 bytes
    u16 path index (i+1)     2 bytes
    6 null bytes
    4 float64 bounds         (minH, maxH, minV, maxV)  32 bytes
    u8 flag = 1              1 byte
    3 null bytes
    u16 segment count        (= len(perimeter) - 1)    2 bytes
    per segment (74 bytes):
      4 null bytes
      d9 6e 9d 01            marker
      4 float64 coords       (x1, y1, x2, y2)          32 bytes
      34-byte constant blob
    188 null bytes           (path tail: 44 + 18*8)
  81 null bytes              (file tail: 45 + 8 + 28)

Axis selection mirrors the C++ bbox logic: unused axis = smallest extent,
primary (horizontal) = largest extent, secondary (vertical) = the remaining
one. Coordinates are written as float64 in the (horizontal, vertical) plane.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

_HEADER_PATH = Path(__file__).resolve().parent.parent.parent / "rld_header.bin"
_HEADER_LEN = 302173

_BLOB = bytes.fromhex(
    "00000000" "d4fa3100" "b72bd76e" "9d010100"
    "08000000" "1868c508" "4ed8a36c" "1868c508" "0000"
)
assert len(_BLOB) == 34

_MARKER = bytes.fromhex("d96e9d01")
_PATH_TAIL_NULLS = 44 + 18 * 8  # 188
_FILE_TAIL_NULLS = 45 + 8 + 28  # 81

# ---------------------------------------------------------------------------
# Header parameter patching (for wire-protocol experiments).
#
# VERIFIED by controlled RDWorks save-diff (experiments/rd_saves/, 2026-12-12):
# four .rld files saved from one base, differing only in speed (137/211) and
# power (61/71).  A float64 slot is a SPEED field iff it varies with the speed
# knob and is independent of power; a POWER field iff the converse.  The 302173-
# byte header holds TWO identical parameter regions.  Speed lives in 2 slots;
# power is replicated across 24 slots (6 blocks of 4 consecutive f64).  RDWorks
# writes the layer value to every slot, so we mirror that.  Values are verbatim
# float64 (e.g. 137.0, 61.0).  patch_header() is the write mechanism.
# ---------------------------------------------------------------------------
HDR_SPEED_OFFSETS = (0x19A, 0x499D4)
HDR_POWER_OFFSETS = (
    0x1A2, 0x1AA, 0x1B2, 0x1BA,          # region 1: block adjacent to speed
    0x21E, 0x226, 0x22E, 0x236,          # region 1: block 2
    0x276, 0x27E, 0x286, 0x28E,          # region 1: block 3
    0x499DC, 0x499E4, 0x499EC, 0x499F4,  # region 2: block adjacent to speed
    0x49A58, 0x49A60, 0x49A68, 0x49A70,  # region 2: block 2
    0x49AB0, 0x49AB8, 0x49AC0, 0x49AC8,  # region 2: block 3
)


def patch_header(header: bytearray, patches: dict[int, float]) -> None:
    """Write float64 values at the given header offsets (in place)."""
    for off, val in patches.items():
        struct.pack_into("<d", header, off, val)


def param_patches(speed: float | None = None, power: float | None = None,
                   extra: dict[int, float] | None = None) -> dict[int, float]:
    """Build an offset->value patch map from named speed/power (+ raw extras).

    Writes ``speed`` to every verified speed slot and ``power`` to every verified
    power slot (RDWorks replicates the values across all of them).  Defaults are
    None -> no patch -> byte-identical output.  ``extra`` is a raw {offset: value}
    dict for fields discovered later (e.g. frequency).
    """
    patches: dict[int, float] = {}
    if speed is not None:
        for o in HDR_SPEED_OFFSETS:
            patches[o] = float(speed)
    if power is not None:
        for o in HDR_POWER_OFFSETS:
            patches[o] = float(power)
    if extra:
        patches.update(extra)
    return patches


def load_header() -> bytes:
    data = _HEADER_PATH.read_bytes()
    if len(data) != _HEADER_LEN:
        raise ValueError(f"rld header is {len(data)} bytes, expected {_HEADER_LEN}")
    return data


@dataclass
class Point:
    x: float
    y: float
    z: float

    def loc(self, i: int) -> float:
        return (self.x, self.y, self.z)[i]


@dataclass
class Line:
    a: Point
    b: Point


@dataclass
class Face:
    perimeter: list[Point] = field(default_factory=list)


@dataclass
class Path:
    perimeter: list[Point] = field(default_factory=list)


NAN = float("nan")


class BBox:
    """Mirrors the C++ bbox: NaN-initialized bounds, extend() uses
    `!(r.x >= min.x)` semantics so NaN in the input replaces the bound."""

    def __init__(self) -> None:
        self.min = Point(NAN, NAN, NAN)
        self.max = Point(NAN, NAN, NAN)

    def size(self) -> Point:
        return Point(
            self.max.x - self.min.x,
            self.max.y - self.min.y,
            self.max.z - self.min.z,
        )

    def _extreme(self, want_max: bool) -> int:
        s = self.size()
        idx = 0
        for i in (1, 2):
            if (s.loc(idx) < s.loc(i)) if want_max else (s.loc(idx) > s.loc(i)):
                idx = i
        return idx

    def get_primary_axis(self) -> int:
        return self._extreme(True)

    def get_unused_axis(self) -> int:
        return self._extreme(False)

    def get_secondary_axis(self) -> int:
        return 3 - self.get_primary_axis() - self.get_unused_axis()

    def center(self) -> Point:
        return Point(
            (self.max.x + self.min.x) / 2,
            (self.max.y + self.min.y) / 2,
            (self.max.z + self.min.z) / 2,
        )

    def extend(self, p: Point) -> None:
        if not (p.x >= self.min.x):
            self.min.x = p.x
        if not (p.x <= self.max.x):
            self.max.x = p.x
        if not (p.y >= self.min.y):
            self.min.y = p.y
        if not (p.y <= self.max.y):
            self.max.y = p.y
        if not (p.z >= self.min.z):
            self.min.z = p.z
        if not (p.z <= self.max.z):
            self.max.z = p.z

    def extend_bbox(self, other: "BBox") -> None:
        self.extend(other.min)
        self.extend(other.max)


def _bounds_of(points: list[Point]) -> BBox:
    bb = BBox()
    for p in points:
        bb.extend(p)
    return bb


class Mesh:
    """Welds vertices and walks the link graph into paths.

    Mirrors the C++ mesh class: the `done` flag is per-LINK (not per-vertex),
    so a closed cycle is traversed fully and the closing point is appended
    (perimeter has n+1 points for an n-vertex cycle).
    """

    def __init__(self) -> None:
        self.vertices: list[Point] = []
        # each link is (vertex_a, vertex_b); adjacency stores link indices
        self.adj: list[list[int]] = []
        self.link_ends: list[tuple[int, int]] = []
        self.link_done: list[bool] = []

    def get_or_add(self, p: Point) -> int:
        for i, v in enumerate(self.vertices):
            if (
                abs(v.z - p.z) < 1e-3
                and abs(v.y - p.y) < 1e-5
                and abs(v.x - p.x) < 1e-5
            ):
                return i
        self.vertices.append(p)
        self.adj.append([])
        return len(self.vertices) - 1

    def add(self, line: Line) -> None:
        a = self.get_or_add(line.a)
        b = self.get_or_add(line.b)
        idx = len(self.link_ends)
        self.link_ends.append((a, b))
        self.link_done.append(False)
        self.adj[a].append(idx)
        self.adj[b].append(idx)

    def _pick_next(self, v: int) -> int | None:
        for lidx in self.adj[v]:
            if not self.link_done[lidx]:
                return lidx
        return None

    def _other_end(self, lidx: int, v: int) -> int:
        a, b = self.link_ends[lidx]
        return b if a == v else a

    def to_paths(self) -> list[Path]:
        paths: list[Path] = []
        for first_idx in range(len(self.link_ends)):
            if self.link_done[first_idx]:
                continue
            a, b = self.link_ends[first_idx]
            path = Path()
            path.perimeter.append(self.vertices[a])
            self.link_done[first_idx] = True
            v = b
            path.perimeter.append(self.vertices[v])
            while True:
                current = self._pick_next(v)
                if current is None:
                    break
                self.link_done[current] = True
                v = self._other_end(current, v)
                path.perimeter.append(self.vertices[v])
            paths.append(path)
        return paths


def parse_obj(text: str) -> tuple[list[Point], list[Line], list[Face]]:
    """Parse OBJ v/l/f. Vertex index 0 is a NaN placeholder (1-based OBJ indices).

    Note: this flattens all objects into one group. Use parse_obj_groups() to
    get per-object groups (matching the C++ processObject() behavior, which
    emits one .rld per `o` object).
    """
    vertices: list[Point] = [Point(NAN, NAN, NAN)]
    lines: list[Line] = []
    faces: list[Face] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v":
            x, y, z = (float(p) for p in parts[1:4])
            vertices.append(Point(x, y, z))
        elif tag == "l":
            a, b = int(parts[1]), int(parts[2])
            lines.append(Line(vertices[a], vertices[b]))
        elif tag == "f":
            face = Face()
            for tok in parts[1:]:
                idx = int(tok.split("/")[0])
                face.perimeter.append(vertices[idx])
            faces.append(face)
    return vertices, lines, faces


@dataclass
class ObjGroup:
    """One `o` object from an OBJ file: its vertices, lines, and faces."""

    name: str
    vertices: list[Point]
    lines: list[Line]
    faces: list[Face]


def parse_obj_groups(text: str) -> list[ObjGroup]:
    """Parse OBJ into per-object groups, mirroring the C++ behavior:
    vertices are global (shared across objects via 1-based indices), but
    each `o` line starts a new group of lines/faces. A group is emitted
    when the next `o` is hit or at EOF, if it has any geometry.
    """
    vertices: list[Point] = [Point(NAN, NAN, NAN)]
    groups: list[ObjGroup] = []
    cur_name = ""
    cur_lines: list[Line] = []
    cur_faces: list[Face] = []

    def flush() -> None:
        nonlocal cur_lines, cur_faces
        if cur_lines or cur_faces:
            groups.append(ObjGroup(cur_name, list(vertices), cur_lines, cur_faces))
        cur_lines = []
        cur_faces = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v":
            x, y, z = (float(p) for p in parts[1:4])
            vertices.append(Point(x, y, z))
        elif tag == "l":
            a, b = int(parts[1]), int(parts[2])
            cur_lines.append(Line(vertices[a], vertices[b]))
        elif tag == "f":
            face = Face()
            for tok in parts[1:]:
                idx = int(tok.split("/")[0])
                face.perimeter.append(vertices[idx])
            cur_faces.append(face)
        elif tag == "o":
            # C++: if(vs.size() > 1) processObject(); then set objName
            if len(vertices) > 1:
                flush()
            cur_name = parts[1] if len(parts) > 1 else ""
    flush()
    return groups


def _line_key(l: Line) -> tuple:
    a, b = l.a, l.b
    ka = (round(a.x, 5), round(a.y, 5), round(a.z, 3))
    kb = (round(b.x, 5), round(b.y, 5), round(b.z, 3))
    return (ka, kb) if ka <= kb else (kb, ka)


def obj_to_paths(
    vertices: list[Point], lines: list[Line], faces: list[Face], scale: float = 1.0
) -> tuple[list[Path], int, int, int]:
    """Flatten, cull, weld, walk — mirrors processObject() in obj2rld.cpp."""
    vertices = [Point(v.x * scale, v.y * scale, v.z * scale) for v in vertices]
    lines = [
        Line(
            Point(l.a.x * scale, l.a.y * scale, l.a.z * scale),
            Point(l.b.x * scale, l.b.y * scale, l.b.z * scale),
        )
        for l in lines
    ]
    faces = [
        Face([Point(p.x * scale, p.y * scale, p.z * scale) for p in f.perimeter])
        for f in faces
    ]

    bounds = BBox()
    for l in lines:
        bounds.extend(l.a)
        bounds.extend(l.b)
    for f in faces:
        bounds.extend_bbox(_bounds_of(f.perimeter))

    unused_axis = bounds.get_unused_axis()
    vertical_axis = bounds.get_secondary_axis()
    horizontal_axis = bounds.get_primary_axis()

    u = bounds.min.loc(unused_axis)

    def on_plane(p: Point) -> bool:
        return abs(p.loc(unused_axis) - u) <= 0.1

    lines = [l for l in lines if on_plane(l.a) and on_plane(l.b)]

    def face_on_plane(f: Face) -> bool:
        fb = _bounds_of(f.perimeter)
        return (
            fb.get_unused_axis() == unused_axis
            and abs(fb.center().loc(unused_axis) - u) <= 0.1
        )

    faces = [f for f in faces if face_on_plane(f)]

    for f in faces:
        per = f.perimeter
        for i in range(1, len(per)):
            lines.append(Line(per[i - 1], per[i]))
        lines.append(Line(per[-1], per[0]))

    from collections import Counter

    counts = Counter(_line_key(l) for l in lines)
    lines = [l for l in lines if counts[_line_key(l)] < 2]

    mesh = Mesh()
    for l in lines:
        mesh.add(l)
    paths = mesh.to_paths()
    def sort_key(p: Path) -> float:
        s = _bounds_of(p.perimeter).size()
        return s.loc(horizontal_axis) * s.loc(vertical_axis)

    paths.sort(key=sort_key)
    return paths, horizontal_axis, vertical_axis, unused_axis


def paths_to_rld(paths: list[Path], horizontal: int, vertical: int,
                 header_patches: dict[int, float] | None = None) -> bytes:
    out = bytearray(load_header())
    if header_patches:
        patch_header(out, header_patches)
    out += struct.pack("<H", len(paths))
    for i, path in enumerate(paths):
        bb = _bounds_of(path.perimeter)
        out += bytes([0, 0, 1, 0, 1, 0, 0])
        out += struct.pack("<H", i + 1)
        out += b"\x00" * 6
        out += struct.pack(
            "<4d",
            bb.min.loc(horizontal),
            bb.max.loc(horizontal),
            bb.min.loc(vertical),
            bb.max.loc(vertical),
        )
        out += b"\x01"  # flag
        out += b"\x00" * 3
        per = path.perimeter
        out += struct.pack("<H", len(per) - 1)
        for j in range(1, len(per)):
            out += b"\x00" * 4
            out += _MARKER
            out += struct.pack(
                "<4d",
                per[j - 1].loc(horizontal),
                per[j - 1].loc(vertical),
                per[j].loc(horizontal),
                per[j].loc(vertical),
            )
            out += _BLOB
        out += b"\x00" * _PATH_TAIL_NULLS
    out += b"\x00" * _FILE_TAIL_NULLS
    return bytes(out)


def obj_to_rld(obj_text: str, scale: float = 1.0,
               header_patches: dict[int, float] | None = None) -> bytes:
    """Convert OBJ text to .rld bytes. If the OBJ has multiple `o` objects,
    the groups are processed independently and their paths merged into one
    .rld (the C++ binary writes one .rld per object; use obj_to_rld_groups()
    for per-object output).
    """
    vertices, lines, faces = parse_obj(obj_text)
    paths, horizontal, vertical, _ = obj_to_paths(vertices, lines, faces, scale)
    return paths_to_rld(paths, horizontal, vertical, header_patches)


def obj_to_rld_groups(obj_text: str, scale: float = 1.0,
                      header_patches: dict[int, float] | None = None) -> dict[str, bytes]:
    """Convert OBJ text to a dict of {object_name: .rld bytes}, one per `o`
    object — matching the C++ binary's behavior of writing one .rld per object.
    """
    result: dict[str, bytes] = {}
    for group in parse_obj_groups(obj_text):
        paths, horizontal, vertical, _ = obj_to_paths(
            group.vertices, group.lines, group.faces, scale
        )
        name = group.name or "unnamed"
        result[name] = paths_to_rld(paths, horizontal, vertical, header_patches)
    return result


def write_rld(obj_text: str, out_path: Path, scale: float = 1.0) -> int:
    data = obj_to_rld(obj_text, scale)
    out_path.write_bytes(data)
    vertices, lines, faces = parse_obj(obj_text)
    paths, _, _, _ = obj_to_paths(vertices, lines, faces, scale)
    return len(paths)
