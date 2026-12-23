#!/usr/bin/env python3
"""
RD protocol encoder — Ruida/RDWorks wire format.

Reverse-engineered from live RDWorks captures (experiments/caps/*.pcap) and
cross-validated against meerk40t's rdjob.py (github.com/meerk40t/meerk40t).

Wire model (every host->laser UDP datagram):
    payload = [ u16-be checksum = sum(swizzled) & 0xFFFF ] + [ swizzled RD stream ]

RD stream = sequence of commands. Each command: opcode byte >= 0x80, followed by
data bytes < 0x80 until the next opcode.

Numeric encodings (all confirmed byte-for-byte against captures + meerk40t):
    encode32(v)   -> 5 x 7-bit groups, MSB first        (35-bit unsigned)
    encode14(v)   -> 2 x 7-bit groups, MSB first
    speed mm/s    -> encode32(mm/s * 1000)              (um/s)
    power  %      -> encode14(int(% * 16383 / 100))
    coord  mm     -> encode32(mm * 1000)                (um)

Scramble ("swizzle"): per byte  b = swap(bit0,bit7) of ((b ^ magic) + 1)
Unscramble:           b = ((b - 1) ^ magic), then swap(bit0,bit7)
Magic for this controller: 0x88 (detect via modal-byte - 1).
"""
import struct

# --------------------------------------------------------------------------
# Numeric encodings
# --------------------------------------------------------------------------
def encode32(v):
    v = int(v)
    return bytes([(v >> 28) & 0x7F, (v >> 21) & 0x7F, (v >> 14) & 0x7F,
                  (v >> 7) & 0x7F, v & 0x7F])

def encode14(v):
    v = int(v)
    return bytes([(v >> 7) & 0x7F, v & 0x7F])

def encode_speed(mm_s):
    return encode32(round(mm_s * 1000))

def encode_power(pct):
    return encode14(int(pct * 16383 / 100.0))

def encode_coord(mm):
    return encode32(round(mm * 1000))

# --------------------------------------------------------------------------
# Scrambling
# --------------------------------------------------------------------------
def _swap(b):
    return ((b & 0x80) >> 7) | ((b & 0x01) << 7) | (b & 0x7E)

def swizzle_byte(b, magic):
    # order: swap bits, XOR magic, +1  (inverse of unswizzle)
    b = _swap(b)
    b ^= magic
    b = (b + 1) & 0xFF
    return b

def unswizzle_byte(b, magic):
    # order: -1, XOR magic, swap bits
    b = (b - 1) & 0xFF
    b ^= magic
    return _swap(b)

def encode_bytes(data, magic=0x88):
    return bytes(swizzle_byte(b, magic) for b in data)

def decode_bytes(data, magic=0x88):
    return bytes(unswizzle_byte(b, magic) for b in data)

def determine_magic(data):
    """Magic = most-frequent byte - 1 (RDWorks ~50% of bytes are 0)."""
    hist = [0] * 256
    prev = -1
    for d in data:
        hist[d] += 5 if prev == d else 1
        prev = d
    best = 0
    magic = None
    for i in range(256):
        if hist[i] > best:
            best = hist[i]
            magic = i - 1
    return magic

# --------------------------------------------------------------------------
# Framing
# --------------------------------------------------------------------------
def frame(rd_stream_unscrambled, magic=0x88):
    """Return the full UDP payload: checksum(2, BE) + swizzled stream."""
    sw = encode_bytes(rd_stream_unscrambled, magic)
    return struct.pack(">H", sum(sw) & 0xFFFF) + sw

def unframe(udp_payload, magic=0x88):
    """Given a UDP payload, return (swizzled, unscrambled). Verifies checksum."""
    declared = struct.unpack(">H", udp_payload[:2])[0]
    sw = udp_payload[2:]
    if (sum(sw) & 0xFFFF) != declared:
        raise ValueError(f"checksum mismatch: declared {declared:#06x} "
                         f"actual {sum(sw) & 0xFFFF:#06x}")
    return sw, decode_bytes(sw, magic)

# --------------------------------------------------------------------------
# Command framing helpers (for decode / inspection)
# --------------------------------------------------------------------------
def parse_commands(rd_stream):
    """Split an unscrambled RD stream into (opcode, data) chunks."""
    frames = []
    i = 0
    n = len(rd_stream)
    while i < n:
        if rd_stream[i] & 0x80:
            op = rd_stream[i]
            i += 1
            data = bytearray()
            while i < n and not (rd_stream[i] & 0x80):
                data.append(rd_stream[i])
                i += 1
            frames.append((op, bytes(data)))
        else:
            i += 1
    return frames

def decode_coord35(b):
    v = 0
    for x in b[:5]:
        v = (v << 7) | (x & 0x7F)
    return v

def decode_power14(b):
    return ((b[0] & 0x7F) << 7) | (b[1] & 0x7F)