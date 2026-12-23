"""RD direct-send — speaks the controller's UDP protocol to transfer a job.

Bypasses RDWorks entirely. Replicates the exact wire sequence captured from
RDWorks (see experiments/caps/*.pcap):

    poll1  DA 00 0004            (get-setting / status)
    poll2  DA 00 001e            (get-setting / status)
    precmd E8 02 + E7 01 <name>  (file-open + set filename)
    design <RD stream>           (geometry + params)
    commit E7 00 + D7            (block-end + EOF)

Every datagram is framed  >H checksum(sum(swizzled)&0xFFFF) + swizzled payload
(rd_proto.frame). The controller answers each datagram with an 18-byte status
frame whose first byte is the ACK (wire 0xC6).

SAFETY: this transfers a job to the controller's buffer; it does NOT start the
cut. Starting is a separate, deliberate act on the machine panel. Always test on
scrap/air first. UDP is fire-and-forget, so a successful sendto does not prove
delivery — inspect the returned acks.
"""
from __future__ import annotations

import socket
import time

from .rd_proto import frame

LASER_IP = "10.16.1.30"
LASER_PORT = 50200
MAGIC = 0x88

# The controller answers every datagram from a FIXED source port (40200) to the
# host's port 40200 — it does NOT echo the command's actual source port. Confirmed
# by capture: a sender on ephemeral port 57413 (and again 35696) still drew every
# reply back to 40200. So we must bind our socket to 40200 or the ACKs land where
# nobody is listening. RDWorks does the same (its sport is 40200).
CONTROLLER_REPLY_PORT = 40200

# Byte-constant control packets (decoded from the capture).
POLL1 = bytes.fromhex("da000004")
POLL2 = bytes.fromhex("da00001e")
COMMIT = bytes.fromhex("e700d7")


def build_precmd(filename: str, magic: int = MAGIC) -> bytes:
    """E8 02 + E7 01 <null-terminated filename> — the file-open preamble.

    The controller truncates the name to 8 characters.
    """
    name = filename.encode("ascii", "replace")[:8]
    payload = b"\xe8\x02" + b"\xe7\x01" + name + b"\x00"
    return frame(payload, magic)


def _wait_ack(sock: socket.socket, timeout: float, ack_byte: int = 0xC6):
    """Wait for the controller's ACK — a datagram whose first byte is ack_byte.

    Each poll draws back TWO frames (a 0xC6 ack plus a 0xd4 status report) while
    the later steps draw only the ack, so frames must be consumed by identity,
    not by step. Anything that is not the ack (status frames, leftovers from a
    previous step) is discarded and we keep waiting until the deadline. Returns
    the ack byte, or None on timeout.
    """
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        sock.settimeout(remaining)
        try:
            data, _ = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            return None
        if data and data[0] == ack_byte:
            return data[0]


def send_rd_stream(rd_stream: bytes, filename: str = "RDIRECT",
                   laser_ip: str = LASER_IP, laser_port: int = LASER_PORT,
                   dry_run: bool = True, ack_timeout: float = 1.0,
                   step_delay: float = 0.02,
                   bind_port: int | None = CONTROLLER_REPLY_PORT) -> dict:
    """Transfer a prebuilt (unscrambled) RD stream to the controller buffer.

    Returns a dict:
      sent      : bool — whether datagrams actually went out (False on dry run)
      acks      : list of per-step ACK bytes (None where no answer arrived)
      packets   : list of {tag, bytes} datagram sizes
      log       : human-readable trace lines
      error     : str or None — set if a socket error occurred
    """
    log: list[str] = []
    design_pkt = frame(rd_stream, MAGIC)
    steps = [
        ("poll1 ", frame(POLL1, MAGIC)),
        ("poll2 ", frame(POLL2, MAGIC)),
        ("precmd", build_precmd(filename, MAGIC)),
        ("design", design_pkt),
        ("commit", frame(COMMIT, MAGIC)),
    ]
    packets = [{"tag": t, "bytes": len(p)} for t, p in steps]
    log.append(f"job name={filename!r} rd={len(rd_stream)}B "
               f"design_pkt={len(design_pkt)}B")
    for t, p in steps:
        log.append(f"  {t} ({len(p):4}B): "
                   f"{p[:20].hex(' ')}{'...' if len(p) > 20 else ''}")

    if dry_run:
        log.append("DRY RUN — nothing sent.")
        return {"sent": False, "acks": [], "packets": packets,
                "log": log, "error": None}

    acks = []
    error = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if bind_port is not None:
        # Bind to the port the controller replies to, so its ACKs reach us.
        try:
            sock.bind(("0.0.0.0", bind_port))
            log.append(f"  bound local port {bind_port} for controller replies")
        except OSError as e:
            log.append(f"  WARNING: could not bind {bind_port} ({e}); "
                       f"controller replies to that port will be missed")
    try:
        for tag, pkt in steps:
            sock.sendto(pkt, (laser_ip, laser_port))
            ack = _wait_ack(sock, ack_timeout)
            acks.append(ack)
            log.append(f"  -> {tag} sent, "
                       + (f"ack={ack:#04x}" if ack is not None
                          else f"NO ACK within {ack_timeout}s"))
            if step_delay:
                time.sleep(step_delay)
    except OSError as e:
        error = f"{type(e).__name__}: {e}"
        log.append(f"  SOCKET ERROR: {error}")
    finally:
        sock.close()

    if acks and all(a is not None for a in acks):
        log.append(f"transferred to {laser_ip}:{laser_port} (all steps acked)")
    return {"sent": True, "acks": acks, "packets": packets,
            "log": log, "error": error}