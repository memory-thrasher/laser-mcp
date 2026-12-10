"""laser-mcp: MCP server for authoring and exporting laser cut designs.

Hooks into the user's flow: design (declarative shapes) -> OBJ -> .rld.
The .rld writer is a pure-Python port verified byte-for-byte against the
user's obj2rld binary (see tests/test_parity.py).

Tools:
  - laser_design      author a design from a declarative shape list
  - laser_convert     convert an existing .obj file to .rld
  - laser_preview     render a design (or .obj/.rld) to a PNG preview
  - laser_info        report bounds/contour/path counts for a design

Safety: nothing here touches the laser hardware. Transfer (send to machine)
is deliberately NOT implemented in this server yet (Phase 2).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from laser_mcp import design as design_mod
from laser_mcp import rld

# designs/ lives at the project root (one level above src/laser_mcp)
DESIGNS_DIR = Path(__file__).resolve().parent.parent.parent / "designs"
DESIGNS_DIR.mkdir(exist_ok=True)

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


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
