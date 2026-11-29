"""Diagnose which hosts-file write strategy the OS allows.

Writes back the file's OWN bytes (no content change) via each strategy and
reports success/failure + exact Win32 error:

  A: in-place open('w') + write          (pre-v0.1.94 behaviour)
  B: tmp file + os.replace               (v0.1.94+ "atomic" behaviour)
  C: MoveFileEx(MOVEFILE_REPLACE_EXISTING) via ctypes, for the raw error

Usage: python tools/diag_hosts_write.py [hosts_path]
Run elevated on Windows to be meaningful (checks IsUserAnAdmin and says so).
"""
import ctypes
import os
import sys
from pathlib import Path

if len(sys.argv) > 1:
    HOSTS = Path(sys.argv[1])
else:
    HOSTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def report(name: str, ok: bool, detail: str = "") -> None:
    print(f"{name}: {'OK' if ok else 'FAIL'} {detail}".strip())


def main() -> int:
    print(f"hosts path : {HOSTS}")
    print(f"elevated   : {is_admin()}")
    try:
        data = HOSTS.read_bytes()
    except OSError as e:
        print(f"read       : FAIL {e!r}")
        return 1
    print(f"size       : {len(data)} bytes")

    # A: in-place write of identical content
    try:
        with open(HOSTS, "w", encoding="utf-8", newline="") as f:
            f.write(data.decode("utf-8", errors="replace"))
        report("A inplace  ", True)
    except OSError as e:
        report("A inplace  ", False, repr(e))

    # B: tmp + os.replace (identical content)
    tmp = HOSTS.with_name(HOSTS.name + ".diagtmp")
    try:
        tmp.write_bytes(data)
        try:
            os.replace(tmp, HOSTS)
            report("B replace  ", True)
        except OSError as e:
            report("B replace  ", False, repr(e))
    except OSError as e:
        report("B replace  ", False, f"tmp write failed: {e!r}")
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass

    # C: raw MoveFileEx for the precise Win32 error code
    if os.name == "nt":
        tmp2 = HOSTS.with_name(HOSTS.name + ".diagtmp2")
        try:
            tmp2.write_bytes(data)
            MOVEFILE_REPLACE_EXISTING = 0x1
            ok = ctypes.windll.kernel32.MoveFileExW(
                str(tmp2), str(HOSTS), MOVEFILE_REPLACE_EXISTING)
            err = ctypes.get_last_error()
            report("C movefile ", bool(ok), f"(rc={ok}, Win32 error {err})")
        except OSError as e:
            report("C movefile ", False, repr(e))
        finally:
            try:
                if tmp2.exists():
                    tmp2.unlink()
            except OSError:
                pass

    # D: rename of our OWN file in the same directory — isolates a
    # hosts-specific lock from a directory-wide restriction.
    if os.name == "nt":
        d1 = HOSTS.parent / "dr3diag_a.txt"
        d2 = HOSTS.parent / "dr3diag_b.txt"
        try:
            d1.write_bytes(b"x")
            os.replace(d1, d2)
            report("D self-rename", True)
        except OSError as e:
            report("D self-rename", False, repr(e))
        finally:
            for p in (d1, d2):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass

    print(f"final size : {HOSTS.stat().st_size} bytes (must equal size above)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
