"""Byte-for-byte parity test: Python rld.py vs the user's C++ obj2rld binary.

Discovers ground-truth pairs empirically: for every .obj, run the C++ binary
and check whether its output matches any checked-in .rld. Cases where it
matches are ground truth; the Python port must reproduce them exactly.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path("/home/sid/projects/laser")
sys.path.insert(0, str(REPO / "laser-mcp"))

import rld  # noqa: E402


def find_cases() -> list[tuple[Path, Path]]:
    """Pair every .obj with a checked-in .rld that the C++ binary reproduces.

    Handles multi-object OBJs: the binary writes one .rld per `o` object,
    so we compare each produced file against every candidate .rld.
    """
    rls = {p.name: p for p in REPO.glob("*.rld")}
    cases = []
    for obj in sorted(REPO.glob("*.obj")):
        with tempfile.TemporaryDirectory() as td:
            prefix = Path(td) / "p_"
            subprocess.run(
                [str(REPO / "obj2rld" / "obj2rld"), str(obj), str(prefix)],
                capture_output=True,
            )
            for produced in Path(td).glob("*.rld"):
                cpp_bytes = produced.read_bytes()
                for name, ref in rls.items():
                    if ref.read_bytes() == cpp_bytes:
                        cases.append((obj, ref, produced.name))
                        break
    return cases


def main() -> int:
    cases = find_cases()
    print(f"{len(cases)} ground-truth cases found")
    failures = 0
    for obj, ref, produced_name in cases:
        # obj_to_rld_groups produces one .rld per object; find the matching one
        groups = rld.obj_to_rld_groups(obj.read_text())
        # produced_name is like "p_Back.rld" -> object name "Back"
        obj_name = produced_name[2:-4]  # strip "p_" and ".rld"
        py = groups.get(obj_name)
        if py is None:
            # fall back: maybe the group name differs; try single-object path
            py = rld.obj_to_rld(obj.read_text())
        ref_bytes = ref.read_bytes()
        if py == ref_bytes:
            print(f"PASS {obj.name} [{obj_name}] -> {ref.name}")
        else:
            failures += 1
            print(f"FAIL {obj.name} [{obj_name}]: py={len(py) if py else 0}B ref={len(ref_bytes)}B")
            if py:
                n = min(len(py), len(ref_bytes))
                for i in range(n):
                    if py[i] != ref_bytes[i]:
                        print(f"  first diff at {i} (0x{i:x}): py={py[i]:02x} ref={ref_bytes[i]:02x}")
                        print(f"  py ctx:  {py[max(0,i-8):i+8].hex(' ')}")
                        print(f"  ref ctx: {ref_bytes[max(0,i-8):i+8].hex(' ')}")
                        break
                else:
                    print("  prefix identical, length differs")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
