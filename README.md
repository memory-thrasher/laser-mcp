# laser-mcp

**MCP server for authoring laser-cut designs and driving Ruida controllers directly over UDP — no RDWorks required.**

Let an AI assistant (Claude, [pi](https://github.com/earendil-works/pi), or any MCP client) author cut designs from a declarative shape spec, preview them, and transfer jobs straight to the laser cutter's controller. It bypasses RDWorks — the bundled Windows-only software — entirely by speaking the controller's native UDP protocol.

The wire protocol was reverse-engineered from captured RDWorks traffic. The encoder reproduces every captured design **byte-for-byte**, and the full pipeline is proven end-to-end on real hardware (a quarter-inch circle cut to spec and verified with calipers).

## Pipeline

One declarative spec (millimetres, Y-up), two interchangeable outputs:

```
                     ┌─→ OBJ → .rld ────────────────→  RDWorks-compatible interchange
spec (shapes, mm) ───┤
                     └─→ RD stream → framed UDP ────→  controller buffer → [manual] start cut
```

- **`.rld` path** — `laser_design` / `laser_convert` produce the `.rld` files RDWorks expects. The pure-Python writer is verified byte-for-byte against a C++ `obj2rld` oracle.
- **Direct-send path** — `laser_build_job` → `laser_render_job` → `laser_send_job` builds a controller-native job, renders it for validation, and transfers it over UDP.

## Tools

| Tool | Purpose |
|---|---|
| `laser_design` | Author a design from a shape list; export `.obj` + `.rld`. |
| `laser_convert` | Convert an existing `.obj` file to `.rld`. |
| `laser_preview` | Render a design (or `.obj`) to a PNG preview. |
| `laser_info` | Report bounds / contours / paths / segments — writes no files. |
| `laser_build_job` | Build an on-disk RD job (geometry + speed/power + exact wire bytes). |
| `laser_render_job` | Render a built job to a PNG for visual validation. |
| `laser_send_job` | Transfer a built job to the controller over UDP. |

## Shape vocabulary

All coordinates are **millimetres, Y-up**.

| Type | Parameters |
|---|---|
| `rect` | `x, y, w, h` |
| `circle` | `cx, cy, r, n=64` — `r` is the **radius** |
| `polygon` | `points: [[x,y], …]` |
| `rounded_rect` | `x, y, w, h, r, seg=8` |
| `slot` | `cx, cy, length, width, angle=0` |
| `text` | `text, x, y, size=10` |

```json
{
  "name": "bracket",
  "shapes": [
    {"type": "rect", "x": 0, "y": 0, "w": 13, "h": 20},
    {"type": "circle", "cx": 6.5, "cy": 28.175, "r": 3.175, "n": 64}
  ]
}
```

> **Heads-up:** `circle.r` is the **radius**, not the diameter. A quarter-*inch diameter* circle is `r: 3.175`.

## Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/memory-thrasher/laser-mcp.git
cd laser-mcp
uv sync
uv run laser-mcp        # starts the MCP server (stdio)
```

## MCP client config

**Generic stdio MCP client:**

```json
{
  "mcpServers": {
    "laser-mcp": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/laser-mcp", "laser-mcp"]
    }
  }
}
```

**pi** (`~/.pi/agent/mcp.json`):

```json
{
  "mcpServers": {
    "laser-mcp": {
      "command": "/home/you/.local/bin/uv",
      "args": ["run", "--directory", "/path/to/laser-mcp", "laser-mcp"],
      "exposure": "direct"
    }
  }
}
```

## Direct send to the laser

`laser_send_job` transfers a job to the Ruida controller over UDP:

- Default endpoint `10.16.1.30:50200` (override with `laser_ip` / `laser_port`).
- Transfer sequence `poll → precmd → design → commit`; each step is acknowledged by the controller.
- The client binds local port **40200** — the controller sends every reply to that fixed port regardless of the command's source port, so a client that doesn't bind it will miss all ACKs.

### Safety

- **It never starts the cut.** A successful send only *buffers* the job on the controller; starting is a separate, deliberate act on the machine panel.
- Pass `dry_run: true` to log the exact datagrams without transmitting. (Note: the tool's default is `dry_run=false`, i.e. it transmits.)
- **Test on scrap or in air first.**

## How the wire protocol works

Every host→controller UDP datagram is:

```
> H  checksum (sum(swizzled) & 0xFFFF)  +  swizzled payload
```

The payload is an RD command stream scrambled by a byte-wise swizzle
(`swap(bit0, bit7)` of `((b ^ 0x88) + 1)`) under magic `0x88`. Coordinates are
35-bit fixed-point micrometres; speed and power are integer/fixed-point. The
controller answers each datagram with an 18-byte status frame whose first byte
`0xC6` is the ACK.

The full opcode table and field decoding live in the private `experiments/` RE
lab; the scheme is corroborated by the meerk40t Ruida driver.

## Repository layout

```
src/laser_mcp/
  server.py     MCP server + tool definitions
  design.py     declarative shapes → OBJ
  rld.py        OBJ → .rld writer (byte-parity vs the C++ oracle)
  rd_proto.py   protocol primitives (swizzle, framing, checksum)
  rd_build.py   generalized RD stream builder
  rd_send.py    UDP sender (binds 40200, latches 0xC6 acks by identity)
tests/          .rld byte-parity harness
```

## Tests

Standalone scripts (no pytest required):

```bash
uv run python test_rd_tools.py          # RD-tool encoder round-trip
uv run python tests/test_parity.py      # .rld byte parity vs the C++ obj2rld oracle
```

`test_parity.py` needs the compiled `obj2rld` binary from the RE workspace.

## Credits

Wire protocol reverse-engineered from captured RDWorks UDP traffic and
corroborated against the meerk40t Ruida driver. The `.rld` format is validated
byte-for-byte against a C++ `obj2rld` oracle.