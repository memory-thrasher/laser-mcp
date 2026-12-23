"""laser-mcp: MCP server for authoring laser-cut designs and driving Ruida
controllers directly over UDP — no RDWorks required.

One declarative spec (mm, Y-up), two interchangeable outputs:
  design -> OBJ -> .rld                       RDWorks-compatible interchange
                                             (pure-Python writer verified
                                             byte-for-byte vs the obj2rld C++
                                             oracle; see tests/test_parity.py)
  design -> RD stream -> framed UDP -> controller buffer     (direct send)

Tools:
  - laser_design      author a design from a declarative shape list -> .obj/.rld
  - laser_convert     convert an existing .obj file to .rld
  - laser_preview     render a design (or .obj) to a PNG preview
  - laser_info        report bounds/contour/path counts for a design
  - laser_build_job   build an on-disk RD job (geometry + speed/power + wire bytes)
  - laser_render_job  render a built job to PNG for visual validation
  - laser_send_job    transfer a built job to the controller over UDP

Safety: laser_send_job transfers a job to the controller's buffer but never
starts the cut — starting is a separate manual act on the machine panel. Pass
dry_run=True to log datagrams without transmitting. Test on scrap/air first.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from laser_mcp import design as design_mod
from laser_mcp import rld
from laser_mcp import rd_build
from laser_mcp import rd_proto
from laser_mcp import rd_send

# designs/ lives at the project root (one level above src/laser_mcp)
DESIGNS_DIR = Path(__file__).resolve().parent.parent.parent / "designs"
DESIGNS_DIR.mkdir(exist_ok=True)

# jobs/ holds the on-disk RD job copies produced by laser_build_job and
# consumed by laser_render_job / laser_send_job.
JOBS_DIR = Path(__file__).resolve().parent.parent.parent / "jobs"
JOBS_DIR.mkdir(exist_ok=True)

mcp = MCPServer("laser-mcp")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _resolve_design(spec: dict[str, Any]) -> design_mod.Design:
    """Build a Design from a declarative spec.

    Spec format:
      {
        "name": "my_design",
        "shapes": [
          {"type": "rect", "x": 0, "y": 0, "w": 50, "h": 30},
          {"type": "circle", "cx": 25, "cy": 15, "r": 8, "n": 64},
          {"type": "polygon", "points": [[0,0],[10,0],[10,10]]},
          {"type": "rounded_rect", "x":0,"y":0,"w":40,"h":20,"r":3},
          {"type": "slot", "cx":20,"cy":10,"length":20,"width":5,"angle":0},
          {"type": "text", "text": "HI", "x":0, "y":0, "size":10}
        ]
      }
    """
    name = spec.get("name", "design")
    d = design_mod.Design(name=name)
    for shape in spec.get("shapes", []):
        t = shape.get("type")
        if t == "rect":
            d.contours.append(design_mod.rect(shape["x"], shape["y"], shape["w"], shape["h"]))
        elif t == "circle":
            d.contours.append(design_mod.circle(shape["cx"], shape["cy"], shape["r"], shape.get("n", 64)))
        elif t == "polygon":
            d.contours.append(design_mod.Contour([tuple(p) for p in shape["points"]]))
        elif t == "rounded_rect":
            d.contours.append(design_mod.rounded_rect(shape["x"], shape["y"], shape["w"], shape["h"], shape["r"], shape.get("seg", 8)))
        elif t == "slot":
            d.contours.append(design_mod.slot(shape["cx"], shape["cy"], shape["length"], shape["width"], shape.get("angle", 0.0)))
        elif t == "text":
            for c in design_mod.text(shape["text"], shape.get("x", 0.0), shape.get("y", 0.0), shape.get("size", 10.0)):
                d.contours.append(c)
        else:
            raise ValueError(f"unknown shape type: {t}")
    return d


def _bounds_str(d: design_mod.Design) -> str:
    xmin, ymin, xmax, ymax = d.bounds()
    return f"{xmin:.2f}..{xmax:.2f} x {ymin:.2f}..{ymax:.2f} mm ({xmax-xmin:.1f} x {ymax-ymin:.1f})"


def _close_contour(points):
    """Close a contour for RD cutting: append the first point if not closed."""
    pts = list(points)
    if len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    return pts


def _resolve_job_path(job: str) -> Path:
    """Resolve a job argument: an existing path, or a name under jobs/."""
    p = Path(job)
    if p.exists():
        return p
    for cand in (JOBS_DIR / f"{job}.json", JOBS_DIR / job):
        if cand.exists():
            return cand
    raise FileNotFoundError(f"job not found: {job}")


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
@mcp.tool()
def laser_design(spec: dict[str, Any], save: bool = True) -> dict[str, Any]:
    """Author a cut design from a declarative shape list and export to .rld.

    Args:
        spec: {"name": str, "shapes": [ {"type": "rect"|"circle"|"polygon"|
              "rounded_rect"|"slot"|"text", ...params} ]}
        save: also write the .obj and .rld to the designs/ directory

    Returns: bounds, contour count, path count, and output file paths.
    """
    d = _resolve_design(spec)
    obj_text = d.to_obj()
    groups = rld.obj_to_rld_groups(obj_text)
    # single-object designs produce one group keyed by name
    rld_bytes = next(iter(groups.values())) if groups else rld.obj_to_rld(obj_text)

    result: dict[str, Any] = {
        "name": d.name,
        "bounds_mm": _bounds_str(d),
        "contours": len(d.contours),
        "rld_bytes": len(rld_bytes),
        "objects": list(groups.keys()),
    }

    if save:
        obj_path = DESIGNS_DIR / f"{d.name}.obj"
        obj_path.write_text(obj_text)
        result["obj"] = str(obj_path)
        # write one .rld per object group
        rld_paths = []
        for obj_name, data in groups.items():
            p = DESIGNS_DIR / f"{d.name}_{obj_name}.rld" if len(groups) > 1 else DESIGNS_DIR / f"{d.name}.rld"
            p.write_bytes(data)
            rld_paths.append(str(p))
        result["rld"] = rld_paths if len(rld_paths) > 1 else rld_paths[0]

    return result


@mcp.tool()
def laser_convert(obj_path: str, scale: float = 1.0, save: bool = True) -> dict[str, Any]:
    """Convert an existing .obj file to .rld (subsumes the obj2rld step).

    Args:
        obj_path: path to the .obj file
        scale: output scale factor (default 1.0)
        save: write the .rld next to the .obj

    Returns: per-object path counts, bounds, and output paths.
    """
    p = Path(obj_path)
    if not p.exists():
        raise FileNotFoundError(obj_path)
    text = p.read_text()
    groups = rld.obj_to_rld_groups(text, scale)
    if not groups:
        # fall back to flat parse (no `o` lines)
        data = rld.obj_to_rld(text, scale)
        out = p.with_suffix(".rld")
        if save:
            out.write_bytes(data)
        return {"objects": {"(flat)": {"rld_bytes": len(data), "rld": str(out) if save else None}}}

    result: dict[str, Any] = {"objects": {}}
    for obj_name, data in groups.items():
        out_name = f"{p.stem}_{obj_name}.rld" if len(groups) > 1 else f"{p.stem}.rld"
        out = p.parent / out_name
        if save:
            out.write_bytes(data)
        # compute bounds for reporting
        vertices, lines, faces = rld.parse_obj(text)
        result["objects"][obj_name] = {
            "rld_bytes": len(data),
            "rld": str(out) if save else None,
        }
    return result


@mcp.tool()
def laser_preview(spec: dict[str, Any] | None = None, obj_path: str | None = None,
                  scale: int = 8, pad: int = 20) -> dict[str, Any]:
    """Render a design to a PNG preview so it can be eyeballed before cutting.

    Provide either a `spec` (same as laser_design) or an `obj_path`.
    Returns the path to the PNG and the design bounds.
    """
    from PIL import Image, ImageDraw

    if spec is not None:
        d = _resolve_design(spec)
        contours = d.contours
        name = d.name
    elif obj_path is not None:
        p = Path(obj_path)
        vertices, lines, faces = rld.parse_obj(p.read_text())
        paths, h, v, _ = rld.obj_to_paths(vertices, lines, faces, 1.0)
        contours = [design_mod.Contour([(pt.loc(h), pt.loc(v)) for pt in path.perimeter]) for path in paths]
        name = p.stem
    else:
        raise ValueError("provide either spec or obj_path")

    if not contours:
        raise ValueError("design has no contours")

    xmin, ymin, xmax, ymax = design_mod.Design(name=name, contours=contours).bounds()
    W = int((xmax - xmin) * scale) + 2 * pad
    H = int((ymax - ymin) * scale) + 2 * pad
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    for c in contours:
        pts = [((px - xmin) * scale + pad, H - ((py - ymin) * scale + pad)) for (px, py) in c.points]
        dr.line(pts, fill="black", width=1)
    out = DESIGNS_DIR / f"{name}_preview.png"
    img.save(out)
    return {
        "png": str(out),
        "bounds_mm": _bounds_str(design_mod.Design(name=name, contours=contours)),
        "contours": len(contours),
        "width_px": W,
        "height_px": H,
    }


@mcp.tool()
def laser_info(spec: dict[str, Any]) -> dict[str, Any]:
    """Report bounds, contour count, and estimated path/segment counts for a
    design spec — without writing any files. Useful for sanity checks.
    """
    d = _resolve_design(spec)
    obj_text = d.to_obj()
    vertices, lines, faces = rld.parse_obj(obj_text)
    paths, h, v, u = rld.obj_to_paths(vertices, lines, faces, 1.0)
    total_segments = sum(len(p.perimeter) - 1 for p in paths)
    return {
        "name": d.name,
        "bounds_mm": _bounds_str(d),
        "contours": len(d.contours),
        "paths": len(paths),
        "segments": total_segments,
        "axes": {"horizontal": h, "vertical": v, "unused": u},
    }


# ---------------------------------------------------------------------------
# RD direct-send tools: build -> render -> send, for any arbitrary geometry
# ---------------------------------------------------------------------------
@mcp.tool()
def laser_build_job(spec: dict[str, Any], speed_mm_s: float, power_pct: float,
                    name: str = "", e732: int = 0,
                    save: bool = True) -> dict[str, Any]:
    """Build an on-disk RD job copy from a declarative shape spec.

    This produces the sendable artifact. laser_render_job draws it for
    validation; laser_send_job transmits it. The job file (JSON) stores the
    closed cut paths, the cut parameters, and the computed RD stream, so the
    exact bytes that will go on the wire are inspectable before sending.

    Shape vocabulary is the same as laser_design (rect, circle, polygon,
    rounded_rect, slot, text). Coordinates are millimetres, Y-up.

    Args:
        spec: {"name": str, "shapes": [ {...}, ... ]}
        speed_mm_s: cut speed in mm/s.
        power_pct: laser power percent (0-100).
        name: job name (defaults to spec["name"], else "job").
        e732: per-session E7 32 byte (0x00 or 0x0b; both observed ACKed).
        save: write the job file under jobs/.

    Returns: job path, bounds, shape/path/point counts, RD stream size, and
    whether the design packet fits a single UDP datagram.
    """
    d = _resolve_design(spec)
    job_name = (name or spec.get("name") or "job").strip() or "job"
    paths = [_close_contour(c.points) for c in d.contours]
    rd = rd_build.build_path_rd_stream(paths, speed_mm_s, power_pct, e732=e732)
    design_pkt = rd_proto.frame(rd)
    xmin, ymin, xmax, ymax = d.bounds()
    result: dict[str, Any] = {
        "name": job_name,
        "shapes": len(d.contours),
        "paths": len(paths),
        "points": sum(len(p) for p in paths),
        "bounds_mm": _bounds_str(d),
        "speed_mm_s": speed_mm_s,
        "power_pct": power_pct,
        "e732": e732,
        "rd_stream_bytes": len(rd),
        "design_packet_bytes": len(design_pkt),
        "fits_single_datagram": len(design_pkt) <= 1472,
    }
    if save:
        job_path = JOBS_DIR / f"{job_name}.json"
        job = {
            "version": 1,
            "name": job_name,
            "speed_mm_s": speed_mm_s,
            "power_pct": power_pct,
            "e732": e732,
            "rd_filename": job_name[:8],
            "paths": [[[x, y] for (x, y) in p] for p in paths],
            "bounds_mm": [xmin, ymin, xmax, ymax],
            "rd_stream_hex": rd.hex(),
        }
        job_path.write_text(json.dumps(job, indent=2))
        result["job"] = str(job_path)
    return result


@mcp.tool()
def laser_render_job(job: str, scale: int = 8, pad: int = 24) -> dict[str, Any]:
    """Render an on-disk RD job copy to a PNG for visual validation.

    Reads the job file produced by laser_build_job and draws its cut paths
    (one colour per path) plus the job parameters. Use this to eyeball the
    geometry before sending.

    Args:
        job: path to the job file, or a job name (resolved under jobs/).
        scale: pixels per millimetre.
        pad: margin in pixels.

    Returns: PNG path, bounds, and path/point counts.
    """
    from PIL import Image, ImageDraw, ImageFont

    job_path = _resolve_job_path(job)
    data = json.loads(job_path.read_text())
    paths = [[(p[0], p[1]) for p in path] for path in data["paths"]]
    name = data.get("name", "job")
    xmin, ymin, xmax, ymax = data["bounds_mm"]
    W = int(round((xmax - xmin) * scale)) + 2 * pad
    H = int(round((ymax - ymin) * scale)) + 2 * pad
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)

    palette = ["#d62728", "#1f77b4", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b"]
    for i, path in enumerate(paths):
        pts = [((px - xmin) * scale + pad, H - ((py - ymin) * scale + pad))
               for (px, py) in path]
        dr.line(pts, fill=palette[i % len(palette)], width=2)

    try:
        font = ImageFont.load_default(size=max(12, scale))
    except TypeError:
        font = ImageFont.load_default()
    label = (f"{name}  {xmax-xmin:.2f} x {ymax-ymin:.2f} mm  "
             f"spd {data.get('speed_mm_s')}  pwr {data.get('power_pct')}%")
    dr.text((pad, 4), label, fill="black", font=font)

    out = JOBS_DIR / f"{name}_render.png"
    img.save(out)
    return {
        "png": str(out),
        "job": str(job_path),
        "name": name,
        "bounds_mm": f"{xmin:.2f}..{xmax:.2f} x {ymin:.2f}..{ymax:.2f}",
        "paths": len(paths),
        "points": sum(len(p) for p in paths),
        "width_px": W,
        "height_px": H,
    }


@mcp.tool()
def laser_send_job(job: str, dry_run: bool = False,
                   laser_ip: str = rd_send.LASER_IP,
                   laser_port: int = rd_send.LASER_PORT,
                   ack_timeout: float = 1.0) -> dict[str, Any]:
    """Send an on-disk RD job copy to the laser controller.

    Reads the job file produced by laser_build_job and transfers it over UDP
    (poll -> pre-cmd -> design -> commit). This buffers the job on the
    controller; it does NOT start the cut — starting is a separate manual act
    on the machine panel. Test on scrap/air first, and only from a host that
    can reach the laser.

    Args:
        job: path to the job file, or a job name (resolved under jobs/).
        dry_run: if True, build and log the datagrams without transmitting.
        laser_ip / laser_port: controller endpoint (default 10.16.1.30:50200).
        ack_timeout: seconds to wait for each controller ACK.

    Returns: sent, per-step ACKs, packet sizes, a log trace, and any error.
    """
    job_path = _resolve_job_path(job)
    data = json.loads(job_path.read_text())
    rd = bytes.fromhex(data["rd_stream_hex"])
    result = rd_send.send_rd_stream(
        rd,
        filename=data.get("rd_filename", data.get("name", "RDIRECT")[:8]),
        laser_ip=laser_ip, laser_port=laser_port,
        dry_run=dry_run, ack_timeout=ack_timeout,
    )
    result["job"] = str(job_path)
    result["name"] = data.get("name")
    return result


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
