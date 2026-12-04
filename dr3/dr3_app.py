"""DR3 — DiRT Rally 2.0 community server with GUI.

A tkinter GUI with START / STOP buttons that handles cert generation,
hosts file management, and the game server lifecycle.

PyInstaller compiles this file into a single executable via build_exe.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform == "linux"

if IS_WIN:
    import ctypes

DR2_STEAM_APPID = 690790

# Cap elevation calls at 5 minutes — if polkit/UAC hangs, surface it as a
# failure in the GUI log instead of leaving the worker thread stuck forever.
ELEVATION_TIMEOUT_SECONDS = 300

UI_FONT = "Segoe UI" if IS_WIN else "DejaVu Sans"
MONO_FONT = "Consolas" if IS_WIN else "DejaVu Sans Mono"

def _read_version() -> str:
    """Read version from VERSION file (bundled or local)."""
    for base in [Path(getattr(sys, "_MEIPASS", "")), Path(__file__).parent]:
        vf = base / "VERSION"
        if vf.is_file():
            return vf.read_text().strip()
    return "dev"

VERSION = _read_version()

# ---------------------------------------------------------------------------
# Resource-path helpers (PyInstaller bundle detection)
# ---------------------------------------------------------------------------

def _bundle_root() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).parent


def _data_dir() -> Path:
    return _bundle_root() / "data"


def _runtime_icon_path() -> Optional[Path]:
    """Return the 32x32 PNG used for the Tk window/taskbar icon."""
    for candidate in (
        _bundle_root() / "icon_32.png",
        Path(__file__).parent / "icon_32.png",
    ):
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

if IS_WIN:
    APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    DR3_DIR = APPDATA / "DR3"
    _DEFAULT_HOSTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
    HOSTS_NEWLINE = "\r\n"
else:
    _xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    DR3_DIR = Path(_xdg) / "dr3"
    _DEFAULT_HOSTS = Path("/etc/hosts")
    HOSTS_NEWLINE = "\n"

# Env override is honored on all platforms — used by CI integration tests so
# the elevation path can be exercised without touching the real system hosts
# file. Also useful for local dry-run testing.
HOSTS_FILE = Path(os.environ["DR3_HOSTS_FILE"]) if "DR3_HOSTS_FILE" in os.environ else _DEFAULT_HOSTS

CONFIG_PATH = DR3_DIR / "config.json"
CERTS_DIR = DR3_DIR / "certs"
CERT_PATH = CERTS_DIR / "dr2server-cert.pem"
KEY_PATH = CERTS_DIR / "dr2server-key.pem"
# Outgoing cert, saved before a regeneration so the elevated helper can drop
# its trust entry (self-rotation). Never loaded by the server.
PREV_CERT_PATH = CERTS_DIR / "dr2server-cert.prev.pem"
LOG_PATH = DR3_DIR / "debug.log"
LOGS_DIR = DR3_DIR / "logs"            # archived session logs (backlog #52)
CAPTURES_DIR = DR3_DIR / "captures"
LOG_ARCHIVE_KEEP = 10                  # retention cap for LOGS_DIR


class _TeeStream:
    """Forward writes to a file and (optionally) the original stream.

    Used to redirect sys.stdout / sys.stderr inside the PyInstaller --windowed
    build, where the original streams are None or point at NUL. The file is
    line-buffered so a crash still leaves us with everything up to the last
    newline.
    """

    def __init__(self, file_obj, original=None):
        self._file = file_obj
        self._original = original

    def write(self, data: str) -> int:
        try:
            if self._original is not None:
                self._original.write(data)
        except Exception:
            pass
        try:
            self._file.write(data)
            self._file.flush()
        except Exception:
            pass
        return len(data)

    def flush(self) -> None:
        for s in (self._original, self._file):
            if s is None:
                continue
            try:
                s.flush()
            except Exception:
                pass


_LOG_FILE = None  # set by _setup_file_logging() so log() can tee into it
_LOG_OPENED_AT: Optional[datetime] = None  # session start (backlog #52)


def _setup_file_logging() -> None:
    """Open debug.log and redirect stdout/stderr into it.

    Called once at process start so PyInstaller --windowed builds (where
    sys.stdout is None) still leave a debuggable trail on disk.
    """
    global _LOG_FILE, _LOG_OPENED_AT
    try:
        DR3_DIR.mkdir(parents=True, exist_ok=True)
        # Truncate per-launch so the file reflects the current session, not
        # months of accumulated history. The previous run is rotated to
        # debug.prev.log so we still have it if the user reports an issue
        # after restarting (crash fallback — clean exits archive the log
        # into logs/ instead, see _archive_debug_log).
        if LOG_PATH.exists():
            try:
                prev = LOG_PATH.with_name(f"{LOG_PATH.stem}.prev{LOG_PATH.suffix}")
                if prev.exists():
                    prev.unlink()
                LOG_PATH.rename(prev)
            except OSError:
                pass
        _LOG_FILE = open(LOG_PATH, "w", encoding="utf-8", buffering=1)
    except OSError:
        _LOG_FILE = None
        return

    _LOG_OPENED_AT = datetime.now()
    header = (
        f"=== DR3 debug.log opened "
        f"{_LOG_OPENED_AT.isoformat(timespec='seconds')} ===\n"
    )
    _LOG_FILE.write(header)
    _LOG_FILE.flush()

    sys.stdout = _TeeStream(_LOG_FILE, original=sys.stdout)
    sys.stderr = _TeeStream(_LOG_FILE, original=sys.stderr)


def _archive_debug_log(verbose: bool) -> Optional[Path]:
    """Archive this session's debug.log on clean exit (backlog #52).

    Only when Verbose Logging is ON and the log carries content beyond the
    startup header line. The file is MOVED into logs/ as
    <version>.<session-start timestamp>.debug.log (the timestamp marks when
    this session began); the per-launch rotation to debug.prev.log stays as
    the crash fallback for sessions that never reach a clean exit. Oldest
    archives beyond LOG_ARCHIVE_KEEP are pruned. Returns the archive path,
    or None when nothing was archived.
    """
    global _LOG_FILE
    if not verbose:
        return None
    try:
        if not LOG_PATH.exists() or LOG_PATH.stat().st_size == 0:
            return None
        text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        if lines and lines[0].startswith("=== DR3 debug.log opened"):
            lines = lines[1:]
        if not any(line.strip() for line in lines):
            return None
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = (_LOG_OPENED_AT or datetime.now()).strftime("%Y%m%d-%H%M%S")
        dest = LOGS_DIR / f"{VERSION}.{stamp}.debug.log"
        n = 1
        while dest.exists():
            n += 1
            dest = LOGS_DIR / f"{VERSION}.{stamp}-{n}.debug.log"
        LOG_PATH.replace(dest)
        # The open handle now points at the archived file — close it and drop
        # the reference so no further line (incl. the archive confirmation)
        # lands in the archive.
        if _LOG_FILE is not None:
            try:
                _LOG_FILE.close()
            except OSError:
                pass
            _LOG_FILE = None
    except OSError:
        return None
    try:
        archives = sorted(LOGS_DIR.glob("*.debug.log"),
                          key=lambda p: p.stat().st_mtime)
        for old in archives[:-LOG_ARCHIVE_KEEP]:
            old.unlink()
    except OSError:
        pass
    return dest

REDIRECT_DOMAINS = [
    "prod.egonet.codemasters.com",
    "qa.egonet.codemasters.com",
    "terms.codemasters.com",
    "aurora.codemasters.local",
]

HOSTS_BEGIN = "# BEGIN DR3"
HOSTS_END = "# END DR3"
SERVER_IP = "127.0.0.1"
DASHBOARD_URL = "https://byagersi.com/rally/dashboard"
API_URL = "https://byagersi.com/rally"
UPSTREAM_IP = "159.153.126.42"

# Update-banner source: the site's public client-version endpoint (latest
# version + download link). Empty = disabled.
VERSION_CHECK_URL = "https://byagersi.com/rally/api/client-version"
UPDATE_CHECK_INTERVAL_MS = 30 * 60 * 1000  # re-check while the app is open
UPDATES_DIR = DR3_DIR / "updates"          # staged auto-updater downloads

# The server JSON's download_url must point at our own domain — anything else
# is treated as "no update" (a compromised/phishing endpoint must not be able
# to steer the client at a foreign download).
UPDATE_DOWNLOAD_HOSTS = frozenset({"byagersi.com"})

# Ed25519 public key (PEM) that release zips are signed with. The private key
# lives only on the build machine (gitignored tools/keys/, see
# tools/generate_update_key.py). A download whose signature does not verify
# against this key is discarded — see _verify_update_signature(). Rotating
# the key requires shipping a new client.
UPDATE_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA9kSSlpvKZcZlM54yspcaHgHzsVWmvjW7QuZQVqB7+Zg=
-----END PUBLIC KEY-----
"""

# build_exe.py writes this file into every bundle: {"version": ..., "files":
# [relative paths]}. It is the ownership proof that _install_dir() requires
# before update/uninstall may touch the folder holding DR3.exe.
INSTALL_MANIFEST_NAME = "INSTALL_MANIFEST.json"


# ---------------------------------------------------------------------------
# Admin helpers
# ---------------------------------------------------------------------------

def is_admin() -> bool:
    if IS_WIN:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


def _self_invocation_args() -> list[str]:
    """Argv that re-launches this same program (for elevated helper calls).

    PyInstaller frozen build (onefile or onedir): sys.executable IS the app
    binary, no script arg needed.
    Source mode: sys.executable is python, so we need to pass our .py path.
    Critical: in PyInstaller mode the bootloader can't run a .py path passed as
    argv — that's the bug that left Win11 (and Win10, silently) without hosts
    configured, because the elevated child just re-opened the GUI instead of
    running the helper script.
    """
    # _is_pyinstaller_bundle is defined later; inline the same check here.
    if hasattr(sys, "_MEIPASS") or getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve())]


def _windows_elevate_admin_helper(op: str, timeout: int = ELEVATION_TIMEOUT_SECONDS) -> int:
    """Re-launch ourselves with `--admin-helper <op>` via UAC.

    Uses ShellExecuteExW("runas") directly rather than spawning a PowerShell
    child with a bypassed execution policy to do it: that spawn pattern is a
    textbook malware heuristic and contributed to Defender flagging the exe
    (the literal command string is deliberately not written anywhere here).
    Returns the elevated child's exit code, or a nonzero value if the
    UAC prompt was declined / the launch failed. Raises TimeoutExpired if
    the child doesn't finish within `timeout`. Callers still verify the side
    effect (hosts_configured) rather than trusting the return code.
    """
    import ctypes.wintypes as wt

    invocation = _self_invocation_args() + ["--admin-helper", op]
    file_path = invocation[0]
    params = " ".join(f'"{a}"' for a in invocation[1:])

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("fMask", wt.ULONG),
            ("hwnd", wt.HWND),
            ("lpVerb", wt.LPCWSTR),
            ("lpFile", wt.LPCWSTR),
            ("lpParameters", wt.LPCWSTR),
            ("lpDirectory", wt.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wt.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wt.LPCWSTR),
            ("hkeyClass", wt.HKEY),
            ("dwHotKey", wt.DWORD),
            ("hIconOrMonitor", wt.HANDLE),
            ("hProcess", wt.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x40
    SEE_MASK_NOASYNC = 0x100
    SW_HIDE = 0
    WAIT_TIMEOUT = 0x102
    INFINITE = 0xFFFFFFFF

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wt.BOOL
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel32.GetExitCodeProcess.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = file_path
    info.lpParameters = params
    info.lpDirectory = str(Path(file_path).parent)
    info.nShow = SW_HIDE

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        # Typically ERROR_CANCELLED (1223): user declined the UAC prompt.
        # ERROR_FILE_NOT_FOUND (2) shows up when the exe path can't be
        # resolved for elevation - e.g. the app sits in Downloads or another
        # OneDrive-synced/protected folder.
        return LAUNCH_FAILED_BASE + (ctypes.get_last_error() or 1)
    if not info.hProcess:
        return LAUNCH_FAILED_BASE + 1
    try:
        wait_ms = INFINITE if timeout is None else int(timeout * 1000)
        if kernel32.WaitForSingleObject(info.hProcess, wait_ms) == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired([file_path, *invocation[1:]], timeout)
        code = wt.DWORD(1)
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


# Exit codes of the elevated `--admin-helper` child. The parent reads these
# via _windows_elevate_admin_helper to explain partial failures to the user.
ADMIN_HELPER_OK = 0
ADMIN_HELPER_BAD_OP = 1
ADMIN_HELPER_EXCEPTION = 2
ADMIN_HELPER_CERT_FAILED = 3   # hosts written, but cert trust install failed
# Launch failures are reported as LAUNCH_FAILED_BASE + Win32 error code so a
# failed UAC launch can never be mistaken for the helper's own exit codes
# (0-3). E.g. ERROR_FILE_NOT_FOUND (2) used to collide with
# ADMIN_HELPER_EXCEPTION and logged an unhelpful "helper exit 2".
LAUNCH_FAILED_BASE = 1000


def _run_admin_helper(op: str) -> int:
    """Entry point for the elevated subprocess. Performs the privileged
    work (cert trust + hosts edits) and returns an exit code.
    """
    try:
        if op == "start":
            # Hosts first: it's the part the game can't work without. A cert
            # failure is reported separately so the parent can say so.
            add_hosts()
            if IS_WIN:
                # Self-rotation: setup_and_start saved the outgoing cert before
                # regenerating — drop its trust entry so the Root store never
                # accumulates stale DR3 copies. Best-effort: an orphaned entry
                # is inert without its private key, and install re-trusts below.
                if PREV_CERT_PATH.exists():
                    remove_dr3_trust(PREV_CERT_PATH)
                    try:
                        PREV_CERT_PATH.unlink()
                    except OSError:
                        pass
                if cert_exists() and not install_cert_trust():
                    return ADMIN_HELPER_CERT_FAILED
            return ADMIN_HELPER_OK
        if op == "stop":
            remove_hosts()
            return ADMIN_HELPER_OK
        if op == "uninstall":
            # Full cleanup: hosts (idempotent — STOP may have run already) plus
            # every DR3-issued cert in the Root store. The game needs the cert
            # while running, so STOP deliberately keeps it; only uninstall drops it.
            remove_hosts()
            if IS_WIN and not remove_dr3_trust():
                return ADMIN_HELPER_CERT_FAILED
            return ADMIN_HELPER_OK
    except Exception:
        # stderr is tee'd into this child's own debug.log (see
        # _setup_file_logging), so the traceback survives for diagnosis.
        import traceback
        traceback.print_exc()
        return ADMIN_HELPER_EXCEPTION
    return ADMIN_HELPER_BAD_OP


# ---------------------------------------------------------------------------
# TLS certificate
# ---------------------------------------------------------------------------

def generate_cert() -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    hosts = REDIRECT_DOMAINS + ["localhost"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "DR3"),
        x509.NameAttribute(NameOID.COMMON_NAME, hosts[0]),
    ])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), critical=False)
        # Not a CA: this cert only ever serves itself (hosts-redirected domains),
        # so it must never be usable to sign other certificates.
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    KEY_PATH.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ))


def cert_exists() -> bool:
    return CERT_PATH.exists() and KEY_PATH.exists()


def cert_needs_regen() -> bool:
    """True when there is no usable cert: missing, unreadable, expiring
    within 30 days, or still a legacy CA-flagged cert (pre-v0.1.94). A fresh
    key+cert pair is cheap to make, and START re-trusts it (self-rotation
    drops the previous entry from the Root store)."""
    if not cert_exists():
        return True
    try:
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(CERT_PATH.read_bytes())
        exp = getattr(cert, "not_valid_after_utc", None)
        if exp is None:  # cryptography < 42
            exp = cert.not_valid_after.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) + timedelta(days=30) >= exp:
            return True
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound:
            return True  # cannot verify constraints -> regenerate
        return bool(bc.ca)  # legacy CA-flagged cert -> migrate to a non-CA leaf
    except Exception:
        return True


def _open_root_store(crypt32):
    """Open the machine-wide ROOT store (elevated context). Returns a handle or None."""
    import ctypes.wintypes as wt
    X509_ASN_ENCODING = 0x1
    CERT_STORE_PROV_SYSTEM_W = 10
    # Same store `certutil -addstore Root` targets: HKLM, trusted for every
    # user on the machine (CertOpenSystemStore would pick the elevating
    # admin's per-user store, which isn't necessarily the player's).
    CERT_SYSTEM_STORE_LOCAL_MACHINE = 0x00020000

    crypt32.CertOpenStore.argtypes = [
        ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.LPCWSTR,
    ]
    crypt32.CertOpenStore.restype = ctypes.c_void_p
    crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, wt.DWORD]
    crypt32.CertCloseStore.restype = wt.BOOL

    return crypt32.CertOpenStore(
        ctypes.c_void_p(CERT_STORE_PROV_SYSTEM_W), 0, None,
        CERT_SYSTEM_STORE_LOCAL_MACHINE, "ROOT",
    )


def _cert_thumbprint(pem_path) -> str | None:
    """Uppercase SHA-1 thumbprint of the PEM cert at pem_path — the name of
    its registry key under SystemCertificates\\Root\\Certificates. None when
    the file is missing or unreadable."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        cert = x509.load_pem_x509_certificate(Path(pem_path).read_bytes())
        return hashlib.sha1(
            cert.public_bytes(serialization.Encoding.DER)
        ).hexdigest().upper()
    except Exception:
        return None


def remove_dr3_trust(cert_pem_path=None) -> bool:
    """Elevated: drop the DR3 cert (read from disk) from the machine Root store.

    No store enumeration — we always know our own cert's SHA-1 thumbprint, and
    CertEnumCertificatesInStore proved unreliable on at least one Windows build
    (access violation while enumerating a non-empty system store). Returns True
    when the entry is gone (or was never there); False when nothing could be
    determined or the registry rejected the delete."""
    import winreg

    tp = _cert_thumbprint(cert_pem_path or CERT_PATH)
    if not tp:
        return False
    key = r"Software\Microsoft\SystemCertificates\Root\Certificates\\" + tp
    try:
        winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, key)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def install_cert_trust() -> bool:
    """Install the current cert into the Windows machine Root store.
    Returns True on success. Must run elevated (the helper child is).

    Uses crypt32 directly instead of shelling out to `certutil -addstore Root`,
    which is a common malware behavior that AV heuristics weigh against us.

    Self-rotation: the caller (admin-helper "start") removes the outgoing cert's
    trust entry first — see PREV_CERT_PATH — so the Root store never accumulates
    stale copies of ours."""
    import ssl
    import ctypes.wintypes as wt

    X509_ASN_ENCODING = 0x1
    CERT_STORE_ADD_REPLACE_EXISTING = 3

    try:
        der = ssl.PEM_cert_to_DER_cert(CERT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    store = _open_root_store(crypt32)
    if not store:
        return False
    try:
        crypt32.CertAddEncodedCertificateToStore.argtypes = [
            ctypes.c_void_p, wt.DWORD, ctypes.c_char_p, wt.DWORD, wt.DWORD, ctypes.c_void_p,
        ]
        crypt32.CertAddEncodedCertificateToStore.restype = wt.BOOL
        return bool(crypt32.CertAddEncodedCertificateToStore(
            store, X509_ASN_ENCODING, der, len(der),
            CERT_STORE_ADD_REPLACE_EXISTING, None,
        ))
    finally:
        crypt32.CertCloseStore(store, 0)


# ---------------------------------------------------------------------------
# Linux: cert trust into DR2's Proton prefix
# ---------------------------------------------------------------------------

def _find_dr2_proton_prefix() -> Optional[Path]:
    home = Path.home()
    candidates = [
        home / ".steam" / "steam" / "steamapps" / "compatdata" / str(DR2_STEAM_APPID) / "pfx",
        home / ".local" / "share" / "Steam" / "steamapps" / "compatdata" / str(DR2_STEAM_APPID) / "pfx",
        home / ".steam" / "root" / "steamapps" / "compatdata" / str(DR2_STEAM_APPID) / "pfx",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return None


def _find_proton_wine() -> Optional[Path]:
    """Locate the newest Proton-bundled wine binary."""
    home = Path.home()
    roots = [
        home / ".steam" / "steam" / "steamapps" / "common",
        home / ".local" / "share" / "Steam" / "steamapps" / "common",
    ]
    matches: list[Path] = []
    for r in roots:
        if not r.is_dir():
            continue
        for entry in sorted(r.iterdir()):
            if not entry.name.startswith("Proton"):
                continue
            wine = entry / "files" / "bin" / "wine"
            if wine.is_file():
                matches.append(wine)
    if not matches:
        return None
    # Sort by parent dir name (e.g. "Proton 10.0") so newer Proton wins.
    matches.sort(key=lambda p: p.parent.parent.parent.name)
    return matches[-1]


def install_cert_into_dr2_prefix(cert_path: Path) -> tuple[bool, str]:
    """Trust the cert inside DR2's Proton/Wine prefix. Returns (ok, message).

    The message is either a success summary or a copy-pasteable manual command.
    """
    # Prefer protontricks-launch when available — it handles prefix discovery
    # and picks the correct Proton wine for this AppID automatically.
    if shutil.which("protontricks-launch"):
        try:
            result = subprocess.run(
                [
                    "protontricks-launch", "--appid", str(DR2_STEAM_APPID),
                    "certutil", "-addstore", "Root", str(cert_path),
                ],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode == 0:
                return True, "Cert trusted via protontricks-launch."
        except subprocess.TimeoutExpired:
            pass  # Fall through to the wine-direct path below.

    pfx = _find_dr2_proton_prefix()
    if pfx is None:
        manual = (
            "Could not locate DR2's Proton prefix at "
            "~/.steam/steam/steamapps/compatdata/690790/pfx. "
            "Launch DiRT Rally 2.0 once via Steam (Proton) to create it, then click START again. "
            f"Manual command:\n  WINEPREFIX=<dr2-pfx> wine certutil -addstore Root {cert_path}"
        )
        return False, manual

    wine = _find_proton_wine()
    if wine is None:
        wine_path = shutil.which("wine")
        if wine_path:
            wine = Path(wine_path)
    if wine is None:
        manual = (
            "No Proton wine binary found under ~/.steam/.../common/Proton*/files/bin/wine "
            "and no system 'wine' on PATH. "
            f"Manual command:\n  WINEPREFIX={pfx} wine certutil -addstore Root {cert_path}"
        )
        return False, manual

    env = os.environ.copy()
    env["WINEPREFIX"] = str(pfx)
    env["WINEDLLOVERRIDES"] = "mscoree=,mshtml="
    env.setdefault("WINEDEBUG", "-all")
    result = subprocess.run(
        [str(wine), "certutil", "-addstore", "Root", str(cert_path)],
        env=env, capture_output=True, text=True, timeout=120,
    )
    if result.returncode == 0:
        return True, f"Cert trusted in {pfx} via {wine}."
    err = (result.stderr or result.stdout or "").strip().splitlines()[-1:] or [""]
    manual = (
        f"wine certutil failed ({err[0]}). Try manually:\n"
        f"  WINEPREFIX={pfx} '{wine}' certutil -addstore Root {cert_path}"
    )
    return False, manual


# ---------------------------------------------------------------------------
# Hosts file
# ---------------------------------------------------------------------------

def _read_hosts() -> tuple[str, str]:
    """(content, encoding) — the encoding that actually decoded the file is
    remembered so writes preserve it (a latin-1 hosts file must not come back
    as utf-8 and confuse other tools)."""
    try:
        return HOSTS_FILE.read_text(encoding="utf-8"), "utf-8"
    except FileNotFoundError:
        # A missing hosts file (removed by AV or a "PC optimizer") behaves
        # like an empty one for name resolution; treat it as such so
        # add_hosts recreates it instead of crashing the elevated helper.
        return "", "utf-8"
    except UnicodeDecodeError:
        return HOSTS_FILE.read_text(encoding="latin-1"), "latin-1"


def _our_redirect_lines() -> set[str]:
    """Stripped forms of the hostname lines DR3 writes (tab or single space)."""
    out = set()
    for d in REDIRECT_DOMAINS:
        out.add(f"{SERVER_IP}\t{d}")
        out.add(f"{SERVER_IP} {d}")
    return out


def _strip_block(content: str) -> str:
    """Remove DR3's hosts block.

    Both markers present  -> drop the whole block (markers included), as before.
    Otherwise (manually edited / half-removed) -> drop ONLY our own lines:
    the four hostname redirects and any orphaned marker — never arbitrary
    content, so a missing END can no longer eat the rest of the file."""
    lines = content.splitlines(keepends=True)
    has_begin = any(l.strip() == HOSTS_BEGIN for l in lines)
    has_end = any(l.strip() == HOSTS_END for l in lines)
    ours = _our_redirect_lines()
    out, inside = [], False
    for line in lines:
        s = line.strip()
        if s == HOSTS_BEGIN or s == HOSTS_END:
            # Our own marker line — always dropped (with the block when both
            # are present, on its own when orphaned).
            if has_begin and has_end:
                inside = (s == HOSTS_BEGIN)
            continue
        if has_begin and has_end and inside:
            continue
        if s in ours:
            continue
        out.append(line)
    return "".join(out)


def _write_hosts_atomic(text: str, encoding: str) -> None:
    """Write via a temp file + os.replace so a crash mid-write can never leave
    a truncated hosts file behind.

    Windows real-time antivirus (Defender) scans the freshly written tmp file
    and briefly holds it with an exclusive handle; a rename started inside
    that window fails with ACCESS_DENIED even for an elevated process — and
    whether we win the race is timing-dependent (intermittent failures). On a
    fresh PC the initial full-scan load can hold the hosts file itself for
    several seconds, so retry the replace over a ~12 s window, then fall back
    to the in-place rewrite the pre-v0.1.94 client used — retried as well,
    because a lock on hosts denies it just as hard as the replace. The tmp
    file is removed either way."""
    data = text.encode(encoding)
    tmp = HOSTS_FILE.with_name(HOSTS_FILE.name + ".dr3tmp")
    tmp.write_bytes(data)
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, HOSTS_FILE)
                return
            except PermissionError:
                if attempt < 9:
                    time.sleep(min(0.3 * (attempt + 1), 1.5))
        # Replace refused through the whole retry window — in-place fallback.
        for attempt in range(4):
            try:
                with open(HOSTS_FILE, "wb") as f:
                    f.write(data)
                break
            except PermissionError:
                if attempt < 3:
                    time.sleep(0.75)
                else:
                    raise
    finally:
        # On a successful replace the tmp file is gone already (renamed);
        # unlink only matters on the fallback paths.
        try:
            tmp.unlink()
        except OSError:
            pass


def hosts_configured() -> bool:
    try:
        content, _enc = _read_hosts()
    except OSError:
        return False
    return HOSTS_BEGIN in content and REDIRECT_DOMAINS[0] in content


def add_hosts() -> None:
    existing, enc = _read_hosts()
    cleaned = _strip_block(existing).rstrip("\r\n")
    nl = HOSTS_NEWLINE
    block = [HOSTS_BEGIN] + [f"{SERVER_IP}\t{d}" for d in REDIRECT_DOMAINS] + [HOSTS_END]
    new = (cleaned + nl + nl + nl.join(block) + nl) if cleaned else (nl.join(block) + nl)
    _write_hosts_atomic(new, enc)


def remove_hosts() -> None:
    if not HOSTS_FILE.exists():
        return  # nothing to remove (hosts file missing, e.g. removed by AV)
    existing, enc = _read_hosts()
    cleaned = _strip_block(existing)
    _write_hosts_atomic(cleaned, enc)


# ---------------------------------------------------------------------------
# Linux: port-443 capability via setcap
# ---------------------------------------------------------------------------

def _is_pyinstaller_bundle() -> bool:
    return hasattr(sys, "_MEIPASS") or getattr(sys, "frozen", False)


def _read_install_manifest(bundle_dir: Path) -> Optional[dict]:
    """Parse the bundle's INSTALL_MANIFEST.json (written by build_exe.py).

    Returns the manifest dict, or None when it is missing, unreadable, or not
    in the expected shape ({"version": str, "files": [non-empty strs]})."""
    try:
        data = json.loads(
            (bundle_dir / INSTALL_MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    files = data.get("files")
    if not isinstance(files, list) or not files:
        return None
    if not all(isinstance(x, str) and x for x in files):
        return None
    return data


def _install_dir() -> Optional[Path]:
    """The folder holding DR3.exe in an installed (bundled) build.

    None for source runs (`python dr3_app.py`) or any layout we cannot prove
    is our own: the folder must be named DR3 and carry a valid INSTALL_MANIFEST
    whose version matches the running exe, so update/uninstall can never point
    at a repo checkout or a foreign directory (e.g. a loose extract on the
    Desktop)."""
    if not _is_pyinstaller_bundle():
        return None
    exe = Path(sys.executable)
    if exe.name.lower() != "dr3.exe":
        return None
    install_dir = exe.parent
    if install_dir.name.lower() != "dr3":
        return None
    manifest = _read_install_manifest(install_dir)
    if manifest is None or str(manifest.get("version", "")) != VERSION:
        return None
    return install_dir


def _elevation_target_binary() -> Path:
    """The binary that needs cap_net_bind_service.

    For a PyInstaller frozen build this is sys.executable — the app binary
    (the ELF inside the bundle folder for the Linux --onedir layout). For
    source runs (`python dr3_app.py`) this is the python interpreter. Either
    way: setcap on `sys.executable` is correct and scoped, and grants only
    cap_net_bind_service (no CAP_SYS_PTRACE — that was a --onefile artifact).
    """
    return Path(sys.executable).resolve()


def _system_python_for_helper() -> Optional[Path]:
    """A real Python interpreter to run the elevated helper script.

    sys.executable is unsuitable in PyInstaller mode because it's the bundled
    bootloader, not a python that can run an arbitrary .py file. Find the
    system python3 instead. In source mode sys.executable is fine.
    """
    if not _is_pyinstaller_bundle():
        return Path(sys.executable)
    for cand in ("python3", "python"):
        path = shutil.which(cand)
        if path:
            return Path(path)
    for cand in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if Path(cand).is_file():
            return Path(cand)
    return None


def _relaunch_with_auto_start(extra_env: Optional[dict] = None) -> None:
    """Re-exec ourselves so a freshly-granted cap_net_bind_service applies.

    File capabilities only attach to a process at execve() time, so a setcap
    we just performed via pkexec doesn't help the currently-running GUI. We
    pass DR3_AUTO_START so the new instance auto-clicks START. extra_env lets a
    caller tag the relaunch (e.g. DR3_BIND443_RETRY) to bound recovery loops."""
    env = {**os.environ, "DR3_AUTO_START": "1", **(extra_env or {})}
    # Frozen: [exe]. Source: [python, dr3_app.py]. Passing sys.argv[1:]
    # alone would drop the script path and re-exec a bare interpreter.
    argv = [*_self_invocation_args(), *sys.argv[1:]]
    os.execve(argv[0], argv, env)


def has_port_capability(binary: Path) -> bool:
    """True if the file carries cap_net_bind_service WITH the effective bit.

    A permitted-only cap does not let a process bind :443, so require the
    effective flag (getcap prints e.g. `...DR3-linux-x86_64: cap_net_bind_service+ep`)."""
    getcap = shutil.which("getcap")
    if not getcap:
        return False
    out = subprocess.run([getcap, str(binary)], capture_output=True, text=True).stdout or ""
    for tok in out.split():
        if tok.startswith("cap_net_bind_service") and "+" in tok:
            return "e" in tok.split("+", 1)[1].lower()
    return False


def _process_has_net_bind_service() -> bool:
    """True if THIS running process can bind :443 (cap_net_bind_service is in its
    effective set). Reads /proc/self/status CapEff; bit 10 = the capability.

    Authoritative for whether the current process can bind, unlike a getcap check
    on the file: a process started before the cap was applied (or from a
    permitted-only cap) still lacks it even though getcap says the file has it.
    Fail open to True on any read error so we preserve prior behavior."""
    if IS_WIN:
        return True
    try:
        with open("/proc/self/status", "r") as fh:
            for line in fh:
                if line.startswith("CapEff:"):
                    return bool(int(line.split()[1], 16) & (1 << 10))
    except (OSError, ValueError, IndexError):
        pass
    return True


def _bind443_mount_note(exe: Path) -> str:
    """Detect a capability-suppressing mount under the running binary and turn it
    into an actionable note. Removable/media drives are commonly mounted `nosuid`,
    which makes the kernel ignore file capabilities at execve: setcap writes the
    xattr fine (getcap shows +ep) but the process still starts with CapEff=0 and
    cannot bind :443. Returns '' when the mount can't be resolved (or on Windows)."""
    try:
        target = str(exe)
        best_mnt, best_opts = "", ""
        with open("/proc/self/mountinfo", "r") as fh:
            for line in fh:
                fields = line.split()
                if len(fields) < 6 or " - " not in line:
                    continue
                mnt = fields[4]
                tail = line.rsplit(" - ", 1)[1].strip()
                opts = tail.split()[-1] if tail else ""
                if target == mnt or target.startswith(mnt.rstrip("/") + "/"):
                    if len(mnt) >= len(best_mnt):
                        best_mnt, best_opts = mnt, opts
        if not best_mnt:
            return ""
        note = f"mount {best_mnt} opts={best_opts}"
        if "nosuid" in best_opts.split(","):
            home = Path.home()
            note += (f" | nosuid mount SUPPRESSES file capabilities - setcap lands on the "
                     f"file but the kernel ignores it at launch. Move DR3 to your home "
                     f"filesystem (e.g. {home}/DR3), re-run setcap there, and start; or "
                     f"remount {best_mnt} without nosuid.")
        return note
    except OSError:
        return ""


def _bind443_diagnostics() -> str:
    """One-shot facts about why binding :443 may fail, appended to the error.

    The GUI log is the only artifact we get back from a player's box, so on a
    privileged-port bind failure we dump the ground truth that distinguishes the
    three real causes: (a) this process lacks an effective cap (timing / permitted-
    only), (b) the running binary has no cap at all (setcap never landed on it), or
    (c) the OS refuses the bind despite a valid cap (SELinux/AppArmor/FS)."""
    if IS_WIN:
        return ""
    parts = []
    try:
        with open("/proc/self/status", "r") as fh:
            for line in fh:
                if line.startswith("CapEff:"):
                    parts.append(f"CapEff={line.split()[1]} (bit10=cap_net_bind_service)")
                    break
    except OSError:
        pass
    exe = Path(sys.executable).resolve()
    getcap = shutil.which("getcap")
    if getcap:
        out = subprocess.run([getcap, str(exe)], capture_output=True, text=True)
        cap_txt = (out.stdout or "").strip() or "(no capability set on the running binary)"
        parts.append(f"getcap {exe} -> {cap_txt}")
    else:
        parts.append("getcap not installed")
    try:
        with open("/sys/fs/selinux/enforce", "r") as fh:
            parts.append(f"SELinux enforce={fh.read().strip()} (1=enforcing)")
    except OSError:
        parts.append("no /sys/fs/selinux (AppArmor or no LSM)")
    mount_note = _bind443_mount_note(exe)
    if mount_note:
        parts.append(mount_note)
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Single instance
#
# Only one DR3 client may run at a time. A second launch detects the running
# instance, brings its window to the foreground, and exits without touching
# debug.log — the check runs BEFORE _setup_file_logging on purpose, since
# rotating the log here would scatter the live session into debug.prev.log.
# The `--apply-update` / `--admin-helper` children bypass the lock: they run
# while the GUI is alive and must never be blocked by it.
# ---------------------------------------------------------------------------

SINGLE_INSTANCE_MUTEX = "DR3.SingleInstance.Mutex"
_ERROR_ALREADY_EXISTS = 183
# A just-killed instance's handles can linger in the kernel object namespace
# for a short window after its process object is signaled (observed <50 ms).
# Without this retry, a relaunch right after close (or the auto-updater's
# relaunch while the old instance tears down) would see the dying mutex and
# exit with "another instance is already running".
SINGLE_INSTANCE_RETRY_DELAY_SECONDS = 0.25

_single_instance_handle = None    # Windows mutex handle (kept for the process lifetime)
_single_instance_lock_file = None  # Linux flock file (kept open)


def _acquire_single_instance_lock() -> bool:
    """Claim the single-instance handle. True when this process owns it,
    False when another DR3 instance already runs. Fails open (True) on any
    platform hiccup so a lock glitch can never leave the user without a GUI."""
    if IS_WIN:
        kernel32 = ctypes.windll.kernel32
        for _attempt in range(2):
            # Clear the thread's last-error first: CreateMutexW does not set
            # one on success, so a stale ERROR_ALREADY_EXISTS from an earlier
            # Win32 call would masquerade as a live second instance.
            kernel32.SetLastError(0)
            handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
            if not handle:
                return True  # fail open — don't block the GUI on a Win32 hiccup
            if kernel32.GetLastError() != _ERROR_ALREADY_EXISTS:
                global _single_instance_handle
                _single_instance_handle = handle
                return True
            kernel32.CloseHandle(handle)
            time.sleep(SINGLE_INSTANCE_RETRY_DELAY_SECONDS)
        return False
    import fcntl
    global _single_instance_lock_file
    try:
        DR3_DIR.mkdir(parents=True, exist_ok=True)
        _single_instance_lock_file = open(DR3_DIR / "single-instance.lock", "a+")
        fcntl.flock(_single_instance_lock_file.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        return False
    return True


def _focus_existing_instance() -> bool:
    """Bring the running DR3 window to the foreground. Best effort — returns
    False when no candidate window is found (the caller just exits)."""
    if IS_WIN:
        user32 = ctypes.windll.user32
        found = {"hwnd": None}

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum(hwnd, _lparam):
            if found["hwnd"]:
                return False
            length = user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.startswith("DR3 v"):
                found["hwnd"] = hwnd
                return False
            return True

        try:
            user32.EnumWindows(_enum, None)
        except OSError:
            return False
        if not found["hwnd"]:
            return False
        user32.ShowWindow(found["hwnd"], 9)  # SW_RESTORE (un-minimizes too)
        user32.SetForegroundWindow(found["hwnd"])
        return True
    for tool in ("xdotool",):
        if not shutil.which(tool):
            continue
        try:
            subprocess.run([tool, "search", "--name", "^DR3 v", "windowactivate"],
                           capture_output=True, timeout=5)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


# ---------------------------------------------------------------------------
# Auto-updater (backlog #51)
#
# The Windows build is a PyInstaller --onedir bundle: DR3.exe plus _internal/
# are locked while the process runs, so files can only be swapped AFTER exit.
# Flow: the GUI checks VERSION_CHECK_URL at startup and every 30 minutes and
# auto-downloads a newer zip into UPDATES_DIR. When a download lands in THIS
# session the app closes itself (server stop flow first if it's up) and a
# detached child of itself (`DR3.exe --apply-update <zip> <parent_pid>
# relaunch`) waits for the parent to die, swaps the install folder (the
# previous one is kept as DR3.bak-<oldver>, like the VPS keeps .bak zips),
# and relaunches DR3.exe — so an auto-start user lands back in the new
# version without touching anything. A zip staged by an EARLIER session
# (e.g. a previous install attempt that failed) is still installed on exit,
# but WITHOUT relaunch or auto-close: a repeatedly failing swap must not loop
# close->install forever.
# ---------------------------------------------------------------------------

def _version_tuple(tag: str) -> Optional[tuple]:
    """Digit segments of a version tag; None when it carries no digits."""
    parts = tuple(int(x) for x in str(tag).lstrip("v").split(".") if x.isdigit())
    return parts or None


def _staged_update() -> Optional[tuple]:
    """Best staged download: ``(path, version_tuple)`` of the newest
    ``DR3-windows-<ver>.zip`` in UPDATES_DIR whose version is NEWER than the
    running one; None when nothing installable is staged."""
    local = _version_tuple(VERSION)
    best: Optional[tuple] = None
    try:
        entries = list(UPDATES_DIR.glob("DR3-windows-*.zip"))
    except OSError:
        return None
    for p in entries:
        ver = _version_tuple(p.name[len("DR3-windows-"):-len(".zip")])
        if not ver or (local is not None and not ver > local):
            continue
        if best is None or ver > best[1]:
            best = (p, ver)
    return best


def _validate_update_zip(path: Path) -> bool:
    """A client zip must be a real archive carrying the onedir bundle —
    top-level ``DR3/`` with ``DR3.exe`` AND ``INSTALL_MANIFEST.json`` inside
    (build_exe.py's layout)."""
    import zipfile
    try:
        if not zipfile.is_zipfile(path):
            return False
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        return "DR3/DR3.exe" in names and \
            f"DR3/{INSTALL_MANIFEST_NAME}" in names
    except Exception:
        return False


def _update_url_allowed(url: str) -> bool:
    """C3: only https URLs on our own domain may host client downloads.

    Loopback hosts are tolerated so the local e2e test server can be
    exercised; production always serves https from byagersi.com."""
    import urllib.parse
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if host in ("127.0.0.1", "localhost"):
        return True
    return host in UPDATE_DOWNLOAD_HOSTS and parsed.scheme == "https"


def _verify_update_signature(zip_bytes: bytes, sig_bytes: bytes) -> bool:
    """True when ``sig_bytes`` is a valid Ed25519 signature over
    ``zip_bytes`` by our release key (UPDATE_PUBLIC_KEY_PEM)."""
    try:
        from cryptography.hazmat.primitives import serialization
        public_key = serialization.load_pem_public_key(UPDATE_PUBLIC_KEY_PEM)
        public_key.verify(sig_bytes, zip_bytes)
        return True
    except Exception:
        return False


def _download_update(url: str, version: str, progress_cb) -> Optional[Path]:
    """Download ``url`` into UPDATES_DIR as ``DR3-windows-<version>.zip``.

    ``progress_cb(done_bytes, total_bytes_or_None)`` is called per chunk from
    the calling thread (the GUI hops to Tk with root.after). Returns the final
    path, or None — a partial/invalid file is removed."""
    import urllib.request
    safe = "".join(c for c in str(version) if c.isalnum() or c in "._-")
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    final = UPDATES_DIR / f"DR3-windows-{safe}.zip"
    part = final.with_name(final.name + ".part")
    try:
        from dr2server.tls_doctor import robust_urlopen
        req = urllib.request.Request(url, headers={"User-Agent": "DR3"})
        with robust_urlopen(req, timeout=15) as resp:
            total = int(resp.headers.get("Content-Length") or 0) or None
            done = 0
            with open(part, "wb") as out:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    progress_cb(done, total)
        # Signature gate (C3): the release zip must carry a valid Ed25519
        # signature, fetched as <url>.sig, before it is accepted. A missing or
        # bad signature is treated exactly like a failed download.
        try:
            sig_req = urllib.request.Request(f"{url}.sig", headers={"User-Agent": "DR3"})
            with robust_urlopen(sig_req, timeout=15) as sig_resp:
                sig = sig_resp.read()
        except Exception:
            return None
        if not _verify_update_signature(part.read_bytes(), sig):
            return None
        if not _validate_update_zip(part):
            return None
        part.replace(final)
        return final
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def _wait_for_pid_exit(pid: int, timeout_s: float = 600.0) -> bool:
    """True once the given process has exited (or is already gone)."""
    if pid <= 0:
        return True
    if IS_WIN:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        WAIT_TIMEOUT = 0x102
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return True  # already gone (or inaccessible — treat as gone)
        try:
            return kernel32.WaitForSingleObject(handle, int(timeout_s * 1000)) != WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.5)
    return False


def _apply_update(zip_path: Path, install_dir: Path, parent_pid: int,
                  log=None) -> int:
    """Swap ``install_dir`` for the staged zip (runs as a detached child).

    Returns 0 on success; any nonzero code leaves the install in place so the
    next exit can retry. Takes explicit paths so tests can drive it with temp
    dirs instead of the real bundle. ``log(msg)`` (optional) receives the same
    failure lines that are printed, so a detached child can persist them to
    update.log — its stdout goes to DEVNULL."""
    import zipfile

    def fail(code: int, msg: str) -> int:
        line = (f"[UPDATE] {datetime.now().isoformat(timespec='seconds')} "
                f"failed ({code}): {msg}")
        try:
            print(line)
        except Exception:
            pass
        if log is not None:
            try:
                log(f"failed ({code}): {msg}")
            except Exception:
                pass
        return code

    if not install_dir.exists():
        return fail(4, f"install dir gone ({install_dir}) — uninstalled?")
    ver_str = zip_path.name[len("DR3-windows-"):-len(".zip")]
    if not _wait_for_pid_exit(parent_pid):
        return fail(5, "parent process still running after timeout — aborting swap")
    if not _validate_update_zip(zip_path):
        return fail(6, f"staged zip invalid: {zip_path.name}")

    staging = install_dir.parent / f"DR3.update-{ver_str}"
    try:
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(staging)
        new_root = staging / "DR3"
        if not (new_root / "DR3.exe").is_file():
            return fail(7, "extracted zip is missing DR3/DR3.exe")
        # The new bundle must carry its own ownership manifest, and it must
        # agree with the version the zip file name advertises — a mismatch
        # means the staged file was tampered with or mis-paired.
        manifest = _read_install_manifest(new_root)
        if manifest is None or str(manifest.get("version", "")) != ver_str:
            return fail(10, f"extracted bundle's {INSTALL_MANIFEST_NAME} is "
                            f"missing or does not match v{ver_str}")

        # Keep exactly one backup of the previous install (the VPS keeps
        # .bak-<oldver> zips for the same reason).
        for old_bak in install_dir.parent.glob("DR3.bak-*"):
            if old_bak.is_dir():
                shutil.rmtree(old_bak, ignore_errors=True)
        bak = install_dir.parent / f"DR3.bak-{VERSION}"
        install_dir.rename(bak)
        try:
            new_root.rename(install_dir)
        except OSError:
            bak.rename(install_dir)  # roll back, then report
            raise
    except Exception as exc:
        return fail(8, f"swap failed: {exc}")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    try:
        zip_path.unlink()
    except OSError:
        pass
    print(f"[UPDATE] installed v{ver_str} (previous kept as DR3.bak-{VERSION})")
    return 0


def _run_apply_update(zip_arg: str, pid_arg: str, relaunch: bool = False) -> int:
    """Entry point for the detached `--apply-update` child.

    Runs BEFORE _setup_file_logging() on purpose: the parent GUI is still
    alive holding debug.log open, and rotating it here would scatter the tail
    of the parent session into debug.prev.log. Logs to update.log instead.
    ``relaunch`` (the optional 4th CLI arg) means this session downloaded the
    zip — the close was an install restart, so start the new DR3.exe after a
    successful swap."""
    log_path = DR3_DIR / "update.log"

    def note(msg: str) -> None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}\n")
        except OSError:
            pass

    note(f"apply-update start zip={zip_arg} parent_pid={pid_arg}")
    install_dir = _install_dir()
    if install_dir is None:
        note("not an installed DR3.exe bundle — nothing to update")
        return 0
    # Our CWD may be inside install_dir (inherited from the GUI, which was
    # launched by double-clicking DR3.exe) — Windows refuses to rename a
    # directory that is any process's current working directory.
    try:
        os.chdir(install_dir.parent)
    except OSError:
        pass
    try:
        rc = _apply_update(Path(zip_arg), install_dir, int(pid_arg), log=note)
    except Exception as exc:
        note(f"unexpected error: {exc}")
        return 9
    note(f"apply-update done rc={rc}")
    if rc == 0 and os.name == "nt":
        exe = install_dir / "DR3.exe"
        if relaunch:
            # The app closed itself to install this update — start the new
            # version so the user lands back in DR3 (auto-start applies there).
            # Start it like a double-click would: CWD is the install dir.
            try:
                subprocess.Popen(
                    [str(exe)], cwd=str(install_dir),
                    creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                note(f"relaunched {exe}")
            except OSError as exc:
                note(f"relaunch failed ({exc}) — opening install folder instead")
                try:
                    subprocess.Popen(["explorer", str(install_dir)])
                except OSError:
                    pass
        else:
            # Staged by an earlier session — the user closed DR3 normally, so
            # just point at the new install (legacy behavior).
            try:
                subprocess.Popen(["explorer", str(install_dir)])
                note("install folder opened in Explorer")
            except OSError as exc:
                note(f"could not open install folder: {exc}")
    return rc


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

# Every key the app reads or writes; anything else in config.json is a
# leftover from a removed feature and gets pruned on load.
KNOWN_CONFIG_KEYS = frozenset({
    "cert_path",
    "key_path",
    "game_token",
    "api_url",
    "easy_setup",
    "streaming_enabled",
    "streaming_interval_seconds",
    "streaming_output_dir",
    "streaming_exit_behavior",
    "streaming_files",
    "verbose_logging",
    "telemetry_enabled",
    "upstream_ip",
    "auto_start_server",
})


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(config, dict):
                stale = [k for k in config if k not in KNOWN_CONFIG_KEYS]
                if stale:
                    for k in stale:
                        del config[k]
                    save_config(config)
                return config
        except Exception:
            pass
    return {}


def save_config(config: dict) -> None:
    DR3_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")


# DR3's own UDP telemetry port — fixed. ensure_game_udp_for_dr3() makes the
# game send a dedicated stream here, so there is no user setting for it.
TELEMETRY_PORT = 20999


# ---------------------------------------------------------------------------
# Elevated helper-script content (Linux: invoked via pkexec).
# Windows uses the in-process `--admin-helper` re-launch path instead.
# ---------------------------------------------------------------------------


def _linux_admin_script(add: bool, setcap_target: Optional[Path],
                        hosts: bool = True) -> str:
    """Python source for the elevated pkexec child — passed via
    `pkexec python3 -c <script>` (C9), so no world-readable helper file is
    ever written to disk.

    add=True  : grant cap_net_bind_service (when setcap_target given), then
                write the hosts block (when hosts=True).
    add=False : remove the hosts block only.
    hosts=False: setcap ONLY — used by manual mode, where /etc/hosts is left
                exactly as the user configured it.

    Hosts logic mirrors _strip_block()/_write_hosts_atomic() (C7): the block
    is stripped only when BOTH markers are present, otherwise just our own
    lines; the file's original encoding is preserved; the write is atomic
    (temp file + os.replace)."""
    L: list[str] = []
    if add and setcap_target is not None:
        L += [
            "import subprocess",
            f"target = {str(setcap_target)!r}",
            "r = subprocess.run(['setcap', 'cap_net_bind_service=+ep', target], capture_output=True, text=True)",
            "print('setcap:', 'ok' if r.returncode == 0 else 'fail ' + (r.stderr or '').strip())",
        ]
    if not hosts:
        return "\n".join(L) + "\n"
    L += [
        "import os",
        f"hosts = {str(HOSTS_FILE)!r}",
        f"BEGIN, END = {HOSTS_BEGIN!r}, {HOSTS_END!r}",
        f"DOMAINS = {REDIRECT_DOMAINS!r}",
        f"IP = {SERVER_IP!r}",
        "try:",
        "    content, enc = open(hosts, encoding='utf-8').read(), 'utf-8'",
        "except FileNotFoundError:",
        "    content, enc = '', 'utf-8'",
        "except UnicodeDecodeError:",
        "    content, enc = open(hosts, encoding='latin-1').read(), 'latin-1'",
        "lines = content.splitlines(True)",
        "has_b = any(l.strip() == BEGIN for l in lines)",
        "has_e = any(l.strip() == END for l in lines)",
        "ours = {IP + '\\t' + d for d in DOMAINS} | {IP + ' ' + d for d in DOMAINS}",
        "out, inside = [], False",
        "for l in lines:",
        "    s = l.strip()",
        "    if s == BEGIN or s == END:",
        "        if has_b and has_e:",
        "            inside = (s == BEGIN)",
        "        continue",
        "    if has_b and has_e and inside:",
        "        continue",
        "    if s in ours:",
        "        continue",
        "    out.append(l)",
        "cleaned = ''.join(out)",
    ]
    if add:
        L += [
            "block = [BEGIN] + [IP + '\\t' + d for d in DOMAINS] + [END]",
            "c2 = cleaned.rstrip('\\r\\n')",
            "new = (c2 + '\\n\\n' + '\\n'.join(block) + '\\n') if c2 else ('\\n'.join(block) + '\\n')",
        ]
    else:
        L += ["new = cleaned"]
    L += [
        "data = new.encode(enc)",
        "tmp = hosts + '.dr3tmp'",
        "with open(tmp, 'wb') as f:",
        "    f.write(data)",
        "os.replace(tmp, hosts)",
        "print('hosts: ok')" if add else "print('ok')",
    ]
    return "\n".join(L) + "\n"


def _game_process_running() -> bool:
    """True while the game client process is running — tasklist on Windows,
    pgrep on Linux (under Proton the exe's path appears in the cmdline)."""
    if IS_WIN:
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq dirtrally2.exe", "/NH"],
                capture_output=True, text=True, timeout=5)
            return "dirtrally2" in (out.stdout or "").lower()
        except Exception:
            return False
    try:
        out = subprocess.run(["pgrep", "-f", "dirtrally2"],
                             capture_output=True, timeout=5)
        return out.returncode == 0
    except Exception:
        return False


def tel_status_text(server_up: bool, enabled: bool, holder: dict, listener,
                    game=None, restart_needed: bool = False) -> Optional[tuple]:
    """(text, color-key) for the Main-tab telemetry row; None hides it.

    States: server stopped (None), disabled in config.json, bind failed
    (holder carries the busy port), connected (fresh packets within 20 s), or —
    with no recent data — a game-aware hint from ``game`` (the parsed
    hardware_settings_config.xml ``<udp>`` elements as read_game_udp() returns,
    all enabled ports in ``game["ports"]``): file missing/unreadable, no
    stream enabled, DR3's port among the game's streams, or only foreign
    streams present. ``restart_needed`` (set when DR3 added/changed the game's
    UDP stream while the game was already running) shows a restart-the-game
    warning ahead of the other hints — the game reads its config at boot only.
    ``listener`` may be any object exposing .port /
    .packets_seen / .last_packet_wall (the TelemetryListener does); ``game``
    may be None.
    """
    if not server_up:
        return None
    if not enabled:
        return ("Telemetry disabled in config.json", "muted")
    if listener is None:
        port = holder.get("port") or "?"
        return (f"\u2717 Telemetry unavailable \u2014 UDP :{port} in use", "bad")
    port = listener.port
    fresh = (time.time() - listener.last_packet_wall) <= 20.0
    if fresh:
        return (f"\u2713 Telemetry connected on :{port}", "good")
    if restart_needed:
        return ("DR3 updated the game's UDP settings \u2014 restart the game to enable telemetry",
                "warn")
    if listener.packets_seen > 0:
        return (f"Telemetry listening on :{port} \u2014 no recent data", "muted")
    # No data yet and never seen any — give a game-aware hint.
    if game is None or not game.get("present"):
        return (f"Telemetry waiting for data on :{port}", "muted")
    ports = game.get("ports") or []
    if port in ports:
        return (f"Listening on the game's port :{port} \u2014 start a stage to see data",
                "muted")
    if not ports:
        return ("Game UDP disabled \u2014 DR3 enabled it; restart the game", "warn")
    other = ", ".join(f":{p}" for p in ports)
    return (f"Game sends UDP to {other}, DR3 listens on :{port} \u2014 restart DR3 "
            f"so it adds its own stream",
            "warn")


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox

    config = load_config()
    server_thread: Optional[threading.Thread] = None
    server_running = threading.Event()
    shutdown_flag = threading.Event()
    # Mutable holder so closures defined before the writer exists can still
    # reach it after server_worker() instantiates one.
    streaming_writer: dict = {"instance": None}
    # Same trick for the dispatcher — we need to flip verbose_logging on
    # the live instance when the user toggles the checkbox in the Logs tab.
    dispatcher_holder: dict = {"instance": None}
    # And for the App, so the same toggle can gate request-capture saving
    # (app.capturing) on the live server instance.
    app_holder: dict = {"instance": None}
    # Telemetry listener state for the status indicator — which port we tried
    # and whether the bind failed, so "disabled in config" can be told apart
    # from "port busy".
    telemetry_holder: dict = {"port": None, "failed": False}

    # Colors (dark tool window; the website uses the retro rally poster theme)
    BG = "#181C14"
    BG_CARD = "#3C3D37"
    BG_ELEVATED = "#3C3D37"
    ACCENT = "#ECDFCC"
    ACCENT_BRIGHT = "#697565"
    GREEN = "#ECDFCC"
    RED = "#697565"
    TEXT = "#ECDFCC"
    MUTED = "#697565"
    BORDER = "#697565"
    WARN = "#afff95"
    _TEL_COLORS = {"good": GREEN, "bad": RED, "muted": MUTED, "warn": WARN}

    # --- Window setup ---
    root = tk.Tk()
    root.title(f"DR3 v{VERSION}")
    root.resizable(False, False)
    root.configure(bg=BG)

    runtime_icon_file = _runtime_icon_path()
    if runtime_icon_file is not None:
        try:
            root._app_icon = tk.PhotoImage(file=str(runtime_icon_file))
            root.iconphoto(True, root._app_icon)
        except tk.TclError:
            pass

    # Center on screen. Tall enough that EVERY tab — including the Overlay
    # tab's full card stack — fits without forcing a scrollbar.
    w, h = 440, 630
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 2
    root.geometry(f"{w}x{h}+{x}+{y}")

    style = ttk.Style()
    try:
        style.theme_use("default")
    except tk.TclError:
        pass
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        background=BG_ELEVATED,
        foreground=MUTED,
        padding=(14, 6),
        font=(UI_FONT, 9, "bold"),
        borderwidth=0,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", BG)],
        foreground=[("selected", ACCENT)],
    )

    # --- Auto-updater (backlog #51) ---
    # Gold bar above the tabs. Installed Windows builds: a newer version is
    # downloaded automatically; when the download lands the app closes itself
    # and a detached child swaps the install on exit + relaunches DR3.exe
    # (see _apply_update / _run_apply_update). Source runs keep the old
    # click-to-download banner. The bar is only clickable in the manual
    # fallback state — while downloading or ready there is nothing to fetch,
    # so clicking does nothing.
    GOLD = ACCENT
    update_bar = tk.Frame(root, bg=GOLD)
    update_label = tk.Label(update_bar, text="", font=(UI_FONT, 9, "bold"),
                            fg=BG, bg=GOLD, cursor="hand2")
    update_label.pack(padx=10, pady=4)
    update_state = {
        "mode": "idle",          # idle | downloading | ready | manual
        "pending": False,         # an update is being fetched/installed
        "first_check_done": False,  # the startup check finished (any outcome)
        "autoclose_at": None,     # epoch s when the app closes to install
        "relaunch_after_install": False,  # this session downloaded the zip
    }

    def _set_update_bar(text: str, url: Optional[str] = None):
        def show():
            if not text:
                return
            update_label.configure(text=text)
            if url:
                update_label.bind("<Button-1>", lambda e: webbrowser.open(url))
                update_label.configure(cursor="hand2")
            else:
                update_label.unbind("<Button-1>")
                update_label.configure(cursor="arrow")
            if not update_bar.winfo_ismapped():
                update_bar.pack(fill="x", padx=20, pady=(5, 0), before=notebook)
        try:
            root.after(0, show)
        except RuntimeError:
            pass  # Tk event loop already gone (shutdown race) — skip the UI update

    def _check_for_updates():
        import urllib.request
        try:
            if not VERSION_CHECK_URL:
                return
            from dr2server.tls_doctor import robust_urlopen
            req = urllib.request.Request(
                VERSION_CHECK_URL, headers={"User-Agent": "DR3"})
            with robust_urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read())
            remote_tag = str(data.get("version", "")).lstrip("v")
            # The endpoint advertises one download per platform; the Linux
            # build is only advertised once it has been published, so a missing
            # key simply means "no update for this platform".
            dl_url = data.get(
                "download_url_linux" if IS_LINUX else "download_url", "")
            if not remote_tag or not dl_url:
                return
            # C3: only our own domain may host client downloads — a foreign
            # URL (compromised endpoint, MITM) is treated as "no update".
            if not _update_url_allowed(dl_url):
                return
            remote = _version_tuple(remote_tag)
            local = _version_tuple(VERSION)
            if not (remote and local and remote > local):
                return
            manual_text = f"Update available: v{remote_tag}  —  click to download"
            if _install_dir() is None:
                # Source run / foreign layout — nothing to auto-install into.
                update_state["mode"] = "manual"
                _set_update_bar(manual_text, dl_url)
                return
            staged = _staged_update()
            if staged and staged[1] == remote:
                # Staged by an EARLIER session (this one only auto-closes for
                # downloads it fetched itself — a repeatedly failing install
                # must not loop close->install). The install happens on exit,
                # so the bar is informational only (no click action).
                update_state["mode"] = "ready"
                _set_update_bar(
                    f"Update v{remote_tag} ready — installs when DR3 closes")
                return

            def on_progress(done, total):
                pct = f"{int(done * 100 / total)}%" if total else ""
                _set_update_bar(f"Downloading update v{remote_tag} — {pct}")

            def download():
                path = _download_update(dl_url, remote_tag, on_progress)
                if path is None:
                    update_state["mode"] = "manual"
                    update_state["pending"] = False
                    _set_update_bar(manual_text, dl_url)
                    return
                # Only the newest staged zip can install — drop older ones.
                for old in UPDATES_DIR.glob("DR3-windows-*.zip"):
                    if old != path:
                        try:
                            old.unlink()
                        except OSError:
                            pass
                update_state["mode"] = "ready"
                # The download landed in THIS session — close shortly so the
                # detached child can swap + relaunch (auto-start applies in
                # the new instance). A failed download clears `pending` so a
                # gated auto-start is not held hostage by a bad update.
                update_state["relaunch_after_install"] = True
                update_state["autoclose_at"] = time.time() + 2.0
                _set_update_bar(
                    f"Update v{remote_tag} ready — closing to install")

            update_state["mode"] = "downloading"
            update_state["pending"] = True
            threading.Thread(target=download, daemon=True).start()
        except Exception:
            pass  # Silent fail — update check is best-effort
        finally:
            update_state["first_check_done"] = True

    update_tick = {"id": None}

    def _update_check_tick():
        if update_state["mode"] != "downloading":
            threading.Thread(target=_check_for_updates, daemon=True).start()
        update_tick["id"] = root.after(UPDATE_CHECK_INTERVAL_MS, _update_check_tick)

    threading.Thread(target=_check_for_updates, daemon=True).start()
    update_tick["id"] = root.after(UPDATE_CHECK_INTERVAL_MS, _update_check_tick)

    # A download that lands while the app is open ends in a self-close: the
    # detached child then swaps the install after exit and relaunches DR3.exe,
    # so an auto-start user lands back in the new version untouched. (The
    # names resolved at call time — closing/_stop_cleanup/log are defined
    # further down in run_gui, all before mainloop runs.)
    update_autoclose_tick = {"id": None}

    def _close_for_update():
        if closing["in_progress"]:
            return
        log("Update downloaded — closing to install it. DR3 will reopen shortly.")
        if server_running.is_set():
            # Same stop flow as the STOP button — restores hosts, then closes.
            closing["in_progress"] = True
            stop_btn.configure(state="disabled")
            shutdown_flag.set()
            _stop_cleanup(_finish_close)
        else:
            _finish_close()

    def _update_autoclose_poll():
        at = update_state.get("autoclose_at")
        if at is not None and time.time() >= at:
            update_state["autoclose_at"] = None
            _close_for_update()
            return
        update_autoclose_tick["id"] = root.after(1000, _update_autoclose_poll)

    update_autoclose_tick["id"] = root.after(1000, _update_autoclose_poll)

    # --- Tabbed layout (each tab is scrollable so long content stays
    #     reachable at the fixed window size) ---
    def _scroll_tab(parent):
        """Return ``(outer, inner)``: ``inner`` is where a tab's widgets pack
        into; it sits on a Canvas with a vertical scrollbar (shown only when
        the content is taller than the window) so long tabs stay reachable at
        the fixed window size."""
        outer = tk.Frame(parent, bg=BG)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        inner = tk.Frame(canvas, bg=BG)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.pack(side="left", fill="both", expand=True)

        def _sync_width(_e):
            # Keep the content frame as wide as the visible canvas so
            # fill="x" children span the whole tab (not just their natural width).
            canvas.itemconfigure(win_id, width=canvas.winfo_width())

        def _update_scrollbar():
            # Show the scrollbar only while the content overflows the visible
            # area. Toggling changes the canvas width and re-triggers this
            # check; the outcome is stable because content height never shrinks
            # as the frame narrows (wrapped labels only grow).
            bbox = canvas.bbox("all")
            needs = bool(bbox) and bbox[3] > canvas.winfo_height() + 2
            if needs and not sb.winfo_ismapped():
                sb.pack(side="right", fill="y")
            elif not needs and sb.winfo_ismapped():
                sb.pack_forget()

        def _on_inner_cfg(_e):
            canvas.configure(scrollregion=canvas.bbox("all"))
            _sync_width(_e)
            _update_scrollbar()

        inner.bind("<Configure>", _on_inner_cfg)
        canvas.bind("<Configure>", _sync_width)

        def _wheel(event):
            # Only scroll when the tab actually overflows (scrollbar shown);
            # a fitting tab has nothing to scroll and must not move.
            if not sb.winfo_ismapped():
                return
            delta = getattr(event, "delta", 0) or \
                (120 if getattr(event, "num", 0) == 4 else
                 -120 if getattr(event, "num", 0) == 5 else 0)
            if delta:
                canvas.yview_scroll(-1 if delta > 0 else 1, "units")

        for w in (canvas, inner):
            w.bind("<MouseWheel>", _wheel)
            w.bind("<Button-4>", _wheel)
            w.bind("<Button-5>", _wheel)

        def _bind_wheel_everywhere():
            # Tk only looks up bindings on the event widget itself, its class,
            # the toplevel and "all" — never intermediate frames — so wheeling
            # over a card/row (children of `inner`) never reached the binding
            # above. Bind every descendant once all tab content exists.
            def _rec(w):
                w.bind("<MouseWheel>", _wheel)
                w.bind("<Button-4>", _wheel)
                w.bind("<Button-5>", _wheel)
                for c in w.winfo_children():
                    _rec(c)
            _rec(inner)
        return outer, inner, _bind_wheel_everywhere

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True)
    main_tab_outer, main_tab, _main_wheel = _scroll_tab(notebook)
    streaming_tab_outer, streaming_tab, _streaming_wheel = _scroll_tab(notebook)
    advanced_tab_outer, advanced_tab, _advanced_wheel = _scroll_tab(notebook)
    notebook.add(main_tab_outer, text="Main")
    notebook.add(streaming_tab_outer, text="Overlay")
    notebook.add(advanced_tab_outer, text="Logs")

    # --- Header ---
    header = tk.Frame(main_tab, bg=BG)
    header.pack(fill="x", padx=20, pady=(20, 5))
    tk.Label(header, text="DR3", font=(UI_FONT, 18, "bold"),
              fg=ACCENT, bg=BG).pack(side="left")
    tk.Label(header, text="Community rally server — byagersi.com", font=(UI_FONT, 9),
             fg=MUTED, bg=BG).pack(side="left", padx=(10, 0), pady=(6, 0))

    # --- Token config ---
    token_frame = tk.Frame(main_tab, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
    token_frame.pack(fill="x", padx=20, pady=(10, 5))

    tk.Label(token_frame, text="GAME TOKEN", font=(UI_FONT, 8, "bold"),
             fg=MUTED, bg=BG_CARD).pack(anchor="w", padx=12, pady=(8, 2))

    token_input_frame = tk.Frame(token_frame, bg=BG_CARD)
    token_input_frame.pack(fill="x", padx=12, pady=(0, 8))

    token_var = tk.StringVar(value=config.get("game_token", ""))
    token_entry = tk.Entry(
        token_input_frame, textvariable=token_var, font=(MONO_FONT, 9),
        bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat",
        highlightbackground=BORDER, highlightthickness=1,
        show="•",
    )
    token_entry.pack(side="left", fill="x", expand=True, ipady=4)

    def toggle_token_visibility():
        if token_entry.cget("show") == "":
            token_entry.configure(show="•")
            show_btn.configure(text="Show")
        else:
            token_entry.configure(show="")
            show_btn.configure(text="Hide")

    def save_token():
        t = token_var.get().strip()
        config["game_token"] = t
        config.setdefault("api_url", API_URL)
        if not t:
            # No token -> auto-start can't be enabled; force it off.
            auto_start_var.set(False)
            config["auto_start_server"] = False
        save_config(config)
        if not t:
            token_status_label.configure(text="No token", fg=ACCENT)
            auto_cb.configure(state="disabled")
            return
        auto_cb.configure(state="normal")
        token_status_label.configure(text="Testing token...", fg=MUTED)
        save_btn.configure(state="disabled")

        def verify():
            from dr2server.api_client import UpstreamClient
            client = UpstreamClient(base_url=config.get("api_url", API_URL), api_token=t)
            username = client.test_token()
            if username:
                root.after(0, lambda u=username: token_status_label.configure(
                    text=f"\u2713 Token working \u2014 linked to {u}", fg=GREEN))
            else:
                root.after(0, lambda: token_status_label.configure(
                    text="\u2717 Token invalid or server unreachable", fg=RED))
            root.after(0, lambda: save_btn.configure(state="normal"))

        threading.Thread(target=verify, daemon=True).start()

    save_btn = tk.Button(
        token_input_frame, text="Save", font=(UI_FONT, 8, "bold"),
        bg=ACCENT, fg=BG, activebackground=ACCENT_BRIGHT, activeforeground=BG,
        relief="flat", cursor="hand2", padx=10, pady=2,
        command=save_token,
    )
    save_btn.pack(side="right", padx=(5, 0))

    show_btn = tk.Button(
        token_input_frame, text="Show", font=(UI_FONT, 8, "bold"),
        bg=BG_ELEVATED, fg=TEXT, activebackground=BORDER, activeforeground=TEXT,
        relief="flat", cursor="hand2", padx=10, pady=2,
        command=toggle_token_visibility,
    )
    show_btn.pack(side="right", padx=(5, 0))

    token_status_label = tk.Label(token_frame, text="", font=(UI_FONT, 8), fg=MUTED, bg=BG_CARD)
    token_status_label.pack(anchor="w", padx=12, pady=(0, 6))

    if config.get("game_token"):
        token_status_label.configure(text="Token configured", fg=GREEN)
    else:
        token_status_label.configure(text="Get token at byagersi.com/rally/dashboard", fg=MUTED)

    # --- Status ---
    status_frame = tk.Frame(main_tab, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
    status_frame.pack(fill="x", padx=20, pady=5)

    status_row = tk.Frame(status_frame, bg=BG_CARD)
    status_row.pack(fill="x")

    status_dot = tk.Label(status_row, text="\u25cf", font=(UI_FONT, 14),
                          fg=MUTED, bg=BG_CARD)
    status_dot.pack(side="left", padx=(15, 5), pady=10)

    status_label = tk.Label(status_row, text="Stopped", font=(UI_FONT, 12, "bold"),
                            fg=TEXT, bg=BG_CARD)
    status_label.pack(side="left", pady=10)

    status_detail = tk.Label(status_row, text="", font=(UI_FONT, 9),
                             fg=MUTED, bg=BG_CARD)
    status_detail.pack(side="right", padx=15, pady=10)

    # Telemetry row — visible while the server runs; surfaces the silent
    # failure modes (port busy / no data arriving) that used to only show up
    # as missing splits.
    tel_label = tk.Label(status_frame, text="", font=(UI_FONT, 9),
                         fg=MUTED, bg=BG_CARD, anchor="w", justify="left")

    def _tel_wrap(_e):
        # Wrap to the label's full width so long status messages (e.g. the
        # game-port hint) wrap to a second line instead of clipping — the window
        # is fixed-size, so this width is stable once packed with fill="x".
        w = tel_label.winfo_width()
        if w > 20:
            tel_label.configure(wraplength=w)

    tel_label.bind("<Configure>", _tel_wrap)

    tel_tick = {"id": None}
    _game_udp_cache = {"ts": 0.0, "val": None}
    _ensure_retry = {"ts": 0.0}
    _restart_hint = {"needed": False}

    def _game_udp():
        # Re-read the game's <udp> element at most once every 10 s — the file is
        # stable while the game runs and we don't want to touch disk each tick.
        now = time.time()
        if now - _game_udp_cache["ts"] > 10.0:
            from dr2server.telemetry import read_game_udp
            _game_udp_cache["val"] = read_game_udp()
            _game_udp_cache["ts"] = now
        return _game_udp_cache["val"]

    def _update_tel_indicator():
        app = app_holder.get("instance")
        listener = (getattr(app.dispatcher, "telemetry", None)
                    if app is not None else None)
        # Self-heal a fresh install: at boot the game's
        # hardware_settings_config.xml may not exist yet (the game creates it on
        # its first launch), so the one-shot normalization found nothing. While
        # the server runs, retry until our stream is in — throttled to the same
        # 10 s cadence as _game_udp(), and skipped entirely once the port is
        # present (steady state costs nothing). On Linux the config lives inside
        # the Proton prefix; game_config_path() resolves it.
        if (server_running.is_set()
                and bool(config.get("telemetry_enabled", True))):
            game = _game_udp()
            if TELEMETRY_PORT not in ((game or {}).get("ports") or []):
                now = time.time()
                if now - _ensure_retry["ts"] >= 10.0:
                    _ensure_retry["ts"] = now
                    from dr2server.telemetry import ensure_game_udp_for_dr3
                    action = ensure_game_udp_for_dr3(TELEMETRY_PORT, log=log)
                    if action:
                        _game_udp_cache["ts"] = 0.0   # re-read this tick
                        if _game_process_running():
                            _restart_hint["needed"] = True
        state = tel_status_text(
            server_up=server_running.is_set(),
            enabled=bool(config.get("telemetry_enabled", True)),
            holder=telemetry_holder,
            listener=listener,
            game=_game_udp() if server_running.is_set() else None,
            restart_needed=_restart_hint["needed"],
        )
        if state is None:
            tel_label.pack_forget()
        else:
            text, color = state
            if color == "good":
                _restart_hint["needed"] = False
            tel_label.configure(text=text, fg=_TEL_COLORS[color])
            tel_label.pack(fill="x", padx=15, pady=(0, 8))
        tel_tick["id"] = root.after(2000, _update_tel_indicator)

    tel_tick["id"] = root.after(2000, _update_tel_indicator)

    # --- Log area ---
    log_frame = tk.Frame(main_tab, bg=BG)
    log_frame.pack(fill="both", expand=True, padx=20, pady=(5, 5))

    log_text = tk.Text(log_frame, height=5, bg=BG, fg=MUTED,
                       font=(MONO_FONT, 8), relief="flat", wrap="word",
                       state="disabled", borderwidth=0)
    log_text.pack(fill="both", expand=True)

    def log(msg: str):
        log_text.configure(state="normal")
        log_text.insert("end", msg + "\n")
        log_text.see("end")
        log_text.configure(state="disabled")
        if _LOG_FILE is not None:
            try:
                from datetime import datetime as _dt
                _LOG_FILE.write(f"[GUI {_dt.now().strftime('%H:%M:%S')}] {msg}\n")
                _LOG_FILE.flush()
            except Exception:
                pass

    def _normalize_game_udp():
        """Make sure the game sends telemetry to DR3's port by adding a
        dedicated <udp> stream when none points there (existing streams for
        SimHub & co are never touched; writes a .bak backup + a log line only
        when something actually changes)."""
        if not bool(config.get("telemetry_enabled", True)):
            return
        from dr2server.telemetry import ensure_game_udp_for_dr3
        ensure_game_udp_for_dr3(TELEMETRY_PORT, log=log)

    # Run once shortly after boot so the game config is already correct by the
    # time the user launches the game (no restart needed for a fresh fix).
    root.after(600, _normalize_game_udp)

    def _cert_store_scan():
        from dr2server.tls_doctor import (expired_let_encrypt_certs,
                                          removal_commands,
                                          scan_windows_cert_store)
        try:
            bad = expired_let_encrypt_certs(scan_windows_cert_store())
        except Exception:
            return
        if not bad:
            return
        lines = [
            "WARNING: your Windows certificate store contains EXPIRED Let's Encrypt",
            f"certificates ({len(bad)} found) that break Python's TLS. DR3 falls back to its",
            "built-in Let's Encrypt roots so clubs keep working, but clean up the store:",
        ]
        for e in bad:
            lines.append(f"  {e['subject']} (expired {e['not_after']:%Y-%m-%d})"
                         f" in {e['store']}")
        lines.extend("  " + c for c in removal_commands(bad))
        lines.append("Details: https://byagersi.com/rally/install#cert-troubleshooting")

        def show():
            for line in lines:
                log(line)
        try:
            root.after(0, show)
        except Exception:
            pass  # window already gone (shutdown race) - debug.log still gets it
        for line in lines:
            print(f"[TLS] {line}")

    threading.Thread(target=_cert_store_scan, daemon=True).start()

    # --- Buttons ---
    btn_frame = tk.Frame(main_tab, bg=BG)
    btn_frame.pack(fill="x", padx=20, pady=(5, 8))

    easy_setup_var = tk.BooleanVar(value=config.get("easy_setup", True))
    easy_cb = tk.Checkbutton(
        btn_frame, text="Easy Setup Mode (Requires Admin)",
        variable=easy_setup_var,
        bg=BG, fg=TEXT, activebackground=BG, activeforeground=TEXT,
        selectcolor=BG, font=(UI_FONT, 9),
        highlightthickness=0, bd=0, anchor="w",
    )
    easy_cb.pack(fill="x", pady=(0, 2))

    manual_link = tk.Label(
        btn_frame, text="Manual setup instructions \u2192",
        font=(UI_FONT, 8, "underline"),
        fg=ACCENT, bg=BG, cursor="hand2", anchor="w",
    )
    manual_link.bind(
        "<Button-1>",
        lambda e: webbrowser.open("https://byagersi.com/rally/install#manual"),
    )

    def _update_easy_setup():
        if easy_setup_var.get():
            manual_link.pack_forget()
        else:
            manual_link.pack(fill="x", pady=(0, 5), before=start_btn)
        config["easy_setup"] = easy_setup_var.get()
        save_config(config)

    easy_cb.configure(command=_update_easy_setup)

    start_btn = tk.Button(
        btn_frame, text="START", font=(UI_FONT, 11, "bold"),
        bg=GREEN, fg=BG, activebackground=ACCENT_BRIGHT, activeforeground=BG,
        relief="flat", cursor="hand2", padx=20, pady=10,
    )
    start_btn.pack(fill="x", pady=(0, 5))

    # Show link below checkbox if starting unchecked
    if not easy_setup_var.get():
        manual_link.pack(fill="x", pady=(0, 5), before=start_btn)

    stop_btn = tk.Button(
        btn_frame, text="STOP", font=(UI_FONT, 10, "bold"),
        bg=BG_ELEVATED, fg=MUTED, activebackground=BORDER, activeforeground=TEXT,
        relief="flat", cursor="hand2", padx=20, pady=8,
        state="disabled",
    )
    stop_btn.pack(side="left")

    # Shares STOP's row (side packing) so the Main tab gains no height.
    # Auto-start is opt-in (off by default on a fresh install) and can only be
    # enabled once a game token is configured — without one the server has
    # nothing to connect to, so auto-starting would just open the dashboard.
    _has_token = bool(config.get("game_token"))
    auto_start_var = tk.BooleanVar(
        value=bool(config.get("auto_start_server", False)) and _has_token)
    auto_cb = tk.Checkbutton(
        btn_frame, text="Start automatically when DR3 opens",
        variable=auto_start_var, bg=BG, fg=TEXT,
        activebackground=BG, activeforeground=TEXT, selectcolor=BG,
        font=(UI_FONT, 9), highlightthickness=0, bd=0, anchor="w",
    )
    auto_cb.pack(side="right")
    if not _has_token:
        auto_cb.configure(state="disabled")

    def _update_auto_start():
        config["auto_start_server"] = auto_start_var.get()
        save_config(config)

    auto_cb.configure(command=_update_auto_start)

    # --- Footer ---
    footer = tk.Frame(main_tab, bg=BG)
    footer.pack(fill="x", padx=20, pady=(0, 12))

    dash_link = tk.Label(footer, text="byagersi.com/rally/dashboard", font=(UI_FONT, 8, "underline"),
                          fg=ACCENT, bg=BG, cursor="hand2")
    dash_link.pack(side="right")
    dash_link.bind("<Button-1>", lambda e: webbrowser.open(DASHBOARD_URL))

    # --- Overlay tab ---
    # Overlay output folder. Defaults to ~/dr3, but the user can
    # repoint it on this tab; the choice is persisted in config.json under
    # "streaming_output_dir" so it survives restarts.
    DEFAULT_OVERLAY_DIR = Path.home() / "dr3"
    _saved_overlay_dir = str(config.get("streaming_output_dir") or "").strip()
    streaming_dir_var = tk.StringVar(
        value=_saved_overlay_dir or str(DEFAULT_OVERLAY_DIR))

    def _overlay_dir() -> Path:
        val = (streaming_dir_var.get() or "").strip()
        return Path(val).expanduser() if val else DEFAULT_OVERLAY_DIR

    stream_header = tk.Frame(streaming_tab, bg=BG)
    stream_header.pack(fill="x", padx=20, pady=(20, 5))
    tk.Label(stream_header, text="Text Files", font=(UI_FONT, 16, "bold"),
             fg=ACCENT, bg=BG).pack(side="left")
    tk.Label(stream_header, text="For use in OBS or Simhub", font=(UI_FONT, 9),
             fg=MUTED, bg=BG).pack(side="left", padx=(10, 0), pady=(5, 0))

    stream_card = tk.Frame(streaming_tab, bg=BG_CARD,
                           highlightbackground=BORDER, highlightthickness=1)
    stream_card.pack(fill="x", padx=20, pady=(10, 5))

    streaming_enabled_var = tk.BooleanVar(
        value=bool(config.get("streaming_enabled", False)))
    enable_cb = tk.Checkbutton(
        stream_card, text="Generate overlay files while server is running",
        variable=streaming_enabled_var,
        bg=BG_CARD, fg=TEXT, activebackground=BG_CARD, activeforeground=TEXT,
        selectcolor=BG, font=(UI_FONT, 10),
        highlightthickness=0, bd=0, anchor="w",
    )
    enable_cb.pack(fill="x", padx=12, pady=(10, 4))

    interval_row = tk.Frame(stream_card, bg=BG_CARD)
    interval_row.pack(fill="x", padx=12, pady=(2, 8))
    tk.Label(interval_row, text="Update interval (seconds, min 2):",
             font=(UI_FONT, 9), fg=TEXT, bg=BG_CARD).pack(side="left")
    streaming_interval_var = tk.IntVar(
        value=max(2, int(config.get("streaming_interval_seconds", 5) or 5)))
    interval_spin = tk.Spinbox(
        interval_row, from_=2, to=60, increment=1, width=5,
        textvariable=streaming_interval_var,
        font=(MONO_FONT, 10), bg=BG, fg=TEXT, insertbackground=TEXT,
        relief="flat", highlightbackground=BORDER, highlightthickness=1,
        buttonbackground=BG_ELEVATED,
    )
    interval_spin.pack(side="left", padx=(8, 0), ipady=2)

    # Exit behavior: what happens to the overlay files when the server stops.
    # "clear" blanks them in place (OBS flags missing files as an error on
    # startup, see issue #36), "delete" removes them. Persisted in config.json
    # under "streaming_exit_behavior"; default is "clear".
    from dr2server.streaming import DEFAULT_EXIT_BEHAVIOR, EXIT_BEHAVIOR_DELETE

    _EXIT_BEHAVIOR_LABELS = {
        DEFAULT_EXIT_BEHAVIOR: "Clear files (leave them blank)",
        EXIT_BEHAVIOR_DELETE: "Delete files",
    }
    _EXIT_LABEL_TO_VALUE = {v: k for k, v in _EXIT_BEHAVIOR_LABELS.items()}
    _saved_exit = str(config.get("streaming_exit_behavior") or "").strip()
    if _saved_exit not in _EXIT_BEHAVIOR_LABELS:
        _saved_exit = DEFAULT_EXIT_BEHAVIOR
    streaming_exit_var = tk.StringVar(value=_EXIT_BEHAVIOR_LABELS[_saved_exit])

    def _exit_behavior() -> str:
        return _EXIT_LABEL_TO_VALUE.get(
            streaming_exit_var.get(), DEFAULT_EXIT_BEHAVIOR)

    exit_row = tk.Frame(stream_card, bg=BG_CARD)
    exit_row.pack(fill="x", padx=12, pady=(0, 10))
    tk.Label(exit_row, text="When the server stops:",
             font=(UI_FONT, 9), fg=TEXT, bg=BG_CARD).pack(side="left")
    exit_menu = tk.OptionMenu(
        exit_row, streaming_exit_var, *_EXIT_BEHAVIOR_LABELS.values())
    exit_menu.configure(
        font=(UI_FONT, 9), bg=BG_ELEVATED, fg=TEXT,
        activebackground=BORDER, activeforeground=TEXT,
        relief="flat", cursor="hand2",
        highlightthickness=1, highlightbackground=BORDER,
    )
    exit_menu["menu"].configure(
        font=(UI_FONT, 9), bg=BG_ELEVATED, fg=TEXT,
        activebackground=ACCENT, activeforeground=BG,
    )
    exit_menu.pack(side="left", padx=(8, 0))

    path_card = tk.Frame(streaming_tab, bg=BG_CARD,
                         highlightbackground=BORDER, highlightthickness=1)
    path_card.pack(fill="x", padx=20, pady=5)
    tk.Label(path_card, text="OUTPUT FOLDER", font=(UI_FONT, 8, "bold"),
             fg=MUTED, bg=BG_CARD).pack(anchor="w", padx=12, pady=(8, 2))
    tk.Label(path_card, textvariable=streaming_dir_var, font=(MONO_FONT, 9),
             fg=TEXT, bg=BG_CARD, anchor="w", justify="left",
             wraplength=345).pack(fill="x", padx=12, pady=(0, 4))
    path_row = tk.Frame(path_card, bg=BG_CARD)
    path_row.pack(fill="x", padx=12, pady=(0, 8))

    def _open_overlay_dir():
        out_dir = _overlay_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            if IS_WIN:
                os.startfile(str(out_dir))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(out_dir)])
        except Exception as exc:
            log(f"Could not open overlay folder: {exc}")

    def _choose_overlay_dir():
        from tkinter import filedialog
        chosen = filedialog.askdirectory(
            parent=streaming_tab,
            initialdir=str(_overlay_dir()),
            title="Choose overlay output folder",
            mustexist=False,
        )
        if chosen:
            # Setting the var fires the trace -> _apply_streaming_state, which
            # persists the new path and repoints a running writer.
            streaming_dir_var.set(str(Path(chosen)))

    tk.Button(
        path_row, text="Open folder", font=(UI_FONT, 8, "bold"),
        bg=ACCENT, fg=BG, activebackground=ACCENT_BRIGHT, activeforeground=BG,
        relief="flat", cursor="hand2", padx=10, pady=2,
        command=_open_overlay_dir,
    ).pack(side="right")
    tk.Button(
        path_row, text="Change...", font=(UI_FONT, 8, "bold"),
        bg=BG_ELEVATED, fg=TEXT, activebackground=BORDER, activeforeground=TEXT,
        relief="flat", cursor="hand2", padx=10, pady=2,
        command=_choose_overlay_dir,
    ).pack(side="right", padx=(0, 6))

    from dr2server.streaming import FILES as STREAMING_FILES

    files_card = tk.Frame(streaming_tab, bg=BG_CARD,
                          highlightbackground=BORDER, highlightthickness=1)
    files_card.pack(fill="x", padx=20, pady=5)
    tk.Label(files_card, text="FILES GENERATED", font=(UI_FONT, 8, "bold"),
             fg=MUTED, bg=BG_CARD).pack(anchor="w", padx=12, pady=(8, 4))
    _file_rows = [
        ("club",        "Club name you're racing in"),
        ("club_owner",  "Creator of the current club"),
        ("members",     "Member count, e.g. '123 members'"),
        ("stages",      "Stage progress, e.g. '5 of 12' (whole event)"),
        ("stage_name",  "Current stage name, e.g. 'SS3 Pirkkalaharju'"),
        ("location",    "Event location, e.g. 'Spain'"),
        ("car",         "Selected vehicle name"),
        ("car_class",   "Event class, e.g. 'Group B'"),
        ("leaderboard", "Top 10 leaderboard (polls API)"),
    ]
    saved_files_cfg = config.get("streaming_files") or {}
    streaming_file_vars: dict = {}
    for key, desc in _file_rows:
        var = tk.BooleanVar(value=bool(saved_files_cfg.get(key, True)))
        streaming_file_vars[key] = var
        row = tk.Frame(files_card, bg=BG_CARD)
        row.pack(fill="x", padx=12, pady=1)
        tk.Checkbutton(
            row, variable=var,
            bg=BG_CARD, fg=TEXT,
            activebackground=BG_CARD, activeforeground=TEXT,
            selectcolor=BG, highlightthickness=0, bd=0,
        ).pack(side="left")
        tk.Label(row, text=STREAMING_FILES[key], font=(MONO_FONT, 9),
                 fg=TEXT, bg=BG_CARD, width=22, anchor="w").pack(side="left")
        tk.Label(row, text=desc, font=(UI_FONT, 8),
                 fg=MUTED, bg=BG_CARD, anchor="w", justify="left",
                 wraplength=190).pack(side="left")

    streaming_status_label = tk.Label(
        streaming_tab,
        text=("Writing every {}s".format(
                   max(2, int(config.get("streaming_interval_seconds", 5) or 5)))
               if config.get("streaming_enabled", False) else "Idle"),
        font=(UI_FONT, 9), fg=MUTED, bg=BG, anchor="w",
    )
    streaming_status_label.pack(fill="x", padx=20, pady=(8, 12))

    def _enabled_files_set() -> set:
        return {k for k, v in streaming_file_vars.items() if v.get()}

    def _apply_streaming_state(*_):
        enabled = bool(streaming_enabled_var.get())
        try:
            interval = max(2, int(streaming_interval_var.get() or 5))
        except (tk.TclError, ValueError):
            interval = 5
        files_enabled = _enabled_files_set()
        out_dir = _overlay_dir()
        exit_behavior = _exit_behavior()
        config["streaming_enabled"] = enabled
        config["streaming_interval_seconds"] = interval
        config["streaming_output_dir"] = str(out_dir)
        config["streaming_exit_behavior"] = exit_behavior
        config["streaming_files"] = {k: (k in files_enabled) for k in streaming_file_vars}
        save_config(config)
        inst = streaming_writer["instance"]
        if inst is not None:
            inst.set_enabled(files_enabled)
            inst.set_exit_behavior(exit_behavior)
        if enabled:
            if inst is not None:
                if inst.is_running():
                    inst.set_interval(interval)
                    inst.set_output_dir(out_dir)
                else:
                    inst.start(interval=interval, output_dir=out_dir)
                streaming_status_label.configure(
                    text=f"Writing every {interval}s ({len(files_enabled)} files)",
                    fg=GREEN)
            else:
                streaming_status_label.configure(
                    text=f"Enabled, will start with server (every {interval}s)",
                    fg=MUTED)
        else:
            if inst is not None and inst.is_running():
                inst.stop()
            streaming_status_label.configure(text="Idle", fg=MUTED)

    streaming_enabled_var.trace_add("write", _apply_streaming_state)
    streaming_interval_var.trace_add("write", _apply_streaming_state)
    streaming_dir_var.trace_add("write", _apply_streaming_state)
    streaming_exit_var.trace_add("write", _apply_streaming_state)
    for _var in streaming_file_vars.values():
        _var.trace_add("write", _apply_streaming_state)

    # --- Advanced tab ---
    def _reveal_in_explorer(path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if IS_WIN and path.is_file():
                subprocess.Popen(["explorer", "/select,", str(path)])
            elif IS_WIN:
                path.mkdir(parents=True, exist_ok=True)
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                target = str(path if path.is_dir() else path.parent)
                subprocess.Popen(["xdg-open", target])
        except Exception as exc:
            log(f"Could not open {path}: {exc}")

    adv_header = tk.Frame(advanced_tab, bg=BG)
    adv_header.pack(fill="x", padx=20, pady=(20, 5))
    tk.Label(adv_header, text="Logs", font=(UI_FONT, 16, "bold"),
             fg=ACCENT, bg=BG).pack(side="left")
    tk.Label(adv_header, text="Diagnostic file locations", font=(UI_FONT, 9),
             fg=MUTED, bg=BG).pack(side="left", padx=(10, 0), pady=(5, 0))

    def _path_card(parent, label: str, path: Path, button_text: str) -> None:
        card = tk.Frame(parent, bg=BG_CARD,
                        highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=20, pady=5)
        tk.Label(card, text=label, font=(UI_FONT, 8, "bold"),
                 fg=MUTED, bg=BG_CARD).pack(anchor="w", padx=12, pady=(8, 2))
        tk.Label(card, text=str(path), font=(MONO_FONT, 9),
                 fg=TEXT, bg=BG_CARD, anchor="w", wraplength=350,
                 justify="left").pack(anchor="w", fill="x", padx=12)
        tk.Button(
            card, text=button_text, font=(UI_FONT, 8, "bold"),
            bg=ACCENT, fg=BG, activebackground=ACCENT_BRIGHT, activeforeground=BG,
            relief="flat", cursor="hand2", padx=10, pady=2,
            command=lambda p=path: _reveal_in_explorer(p),
        ).pack(anchor="w", padx=12, pady=(4, 8))

    _path_card(advanced_tab, "DEBUG LOG", LOG_PATH, "Show in folder")
    _path_card(advanced_tab, "CAPTURES DIR", CAPTURES_DIR, "Open folder")
    _path_card(advanced_tab, "CONFIG", CONFIG_PATH, "Show in folder")

    verbose_logging_var = tk.BooleanVar(
        value=bool(config.get("verbose_logging", False)))
    verbose_card = tk.Frame(advanced_tab, bg=BG_CARD,
                            highlightbackground=BORDER, highlightthickness=1)
    verbose_card.pack(fill="x", padx=20, pady=5)
    tk.Checkbutton(
        verbose_card,
        text="Verbose logging (for support)",
        variable=verbose_logging_var,
        bg=BG_CARD, fg=TEXT, activebackground=BG_CARD, activeforeground=TEXT,
        selectcolor=BG, font=(UI_FONT, 10),
        highlightthickness=0, bd=0, anchor="w",
    ).pack(fill="x", padx=12, pady=(8, 2))
    tk.Label(
        verbose_card,
        text=("ON: request captures are saved and extra diagnostics go to "
              "debug.log. OFF: no captures, only error and lifecycle lines."),
        font=(UI_FONT, 8), fg=MUTED, bg=BG_CARD, wraplength=350,
        justify="left", anchor="w",
    ).pack(fill="x", padx=12, pady=(0, 8))

    def _apply_verbose_logging(*_):
        val = bool(verbose_logging_var.get())
        config["verbose_logging"] = val
        save_config(config)
        disp = dispatcher_holder.get("instance")
        if disp is not None:
            disp.verbose_logging = val
        app = app_holder.get("instance")
        if app is not None:
            app.capturing = val
        log(f"Verbose logging {'ON' if val else 'OFF'} — "
            + ("request captures saved to the captures dir, extra "
               "diagnostics in debug.log"
               if val else
               "no request captures; debug.log keeps error and lifecycle "
               "lines only"))

    verbose_logging_var.trace_add("write", _apply_verbose_logging)

    uninstall_link = tk.Label(advanced_tab, text="Uninstall DR3", font=(UI_FONT, 8, "underline"),
                              fg=ACCENT, bg=BG, cursor="hand2")
    uninstall_link.pack(anchor="w", padx=20, pady=(14, 12))
    uninstall_link.bind("<Button-1>", lambda e: on_uninstall())

    # --- Server control ---
    def set_status(running: bool, detail: str = ""):
        if running:
            status_dot.configure(fg=GREEN)
            status_label.configure(text="Running")
            status_detail.configure(text=detail or "Launch DR2 to play")
            start_btn.configure(state="disabled", bg=BG_ELEVATED, fg=MUTED)
            stop_btn.configure(state="normal", bg=RED, fg=BG)
        else:
            status_dot.configure(fg=MUTED)
            status_label.configure(text="Stopped")
            status_detail.configure(text=detail)
            start_btn.configure(state="normal", bg=GREEN, fg=BG)
            stop_btn.configure(state="disabled", bg=BG_ELEVATED, fg=MUTED)

    def server_worker():
        """Run the game server in a background thread."""
        try:
            # Import and configure server
            cert = config.get("cert_path", str(CERT_PATH))
            key = config.get("key_path", str(KEY_PATH))
            api_url = config.get("api_url", API_URL)
            api_token = config.get("game_token")
            upstream_ip = str(config.get("upstream_ip", UPSTREAM_IP) or "")
            data_root = str(_data_dir())

            sys.argv = [sys.argv[0],
                        "--ssl-cert", cert,
                        "--ssl-key", key,
                        "--data-dir", data_root,
                        "--capture-dir", str(CAPTURES_DIR)]
            if api_url:
                sys.argv += ["--api-url", api_url]
            if api_token:
                sys.argv += ["--api-token", api_token]
            if upstream_ip:
                sys.argv += ["--upstream-ip", upstream_ip]

            from dr2server.httpd import build_arg_parser, App, create_server
            import ssl
            import time

            args = build_arg_parser().parse_args()
            from dr2server.api_client import UpstreamClient
            api_client = None
            if args.api_url:
                api_client = UpstreamClient(
                    base_url=args.api_url,
                    api_token=getattr(args, 'api_token', None),
                )

            app = App(
                data_root=Path(args.data_dir),
                capture_root=Path(args.capture_dir),
                upstream_ip=args.upstream_ip,
                api_url=args.api_url,
                api_token=getattr(args, "api_token", None),
                proxy_default_except_clubs=bool(args.upstream_ip),
                capturing=bool(verbose_logging_var.get()),
                app_version=VERSION,
            )
            app_holder["instance"] = app
            if api_client:
                app.dispatcher.api_client = api_client
            app.dispatcher.verbose_logging = bool(verbose_logging_var.get())
            dispatcher_holder["instance"] = app.dispatcher

            # UDP telemetry listener (real per-segment stage splits). Enabled by
            # default; binds DR3's fixed telemetry port (TELEMETRY_PORT, 20999).
            # At startup ensure_game_udp_for_dr3 makes sure the game sends to
            # that port by adding a dedicated <udp> stream when none points
            # there — existing streams (SimHub & co) are never touched, and the
            # game delivers to every enabled stream at once. A bind failure just
            # leaves telemetry off (with an actionable log line) — the server
            # still runs and splits fall back to the even profile.
            from dr2server.telemetry import TelemetryListener
            telemetry_listener = None
            if bool(config.get("telemetry_enabled", True)):
                tel_port = TELEMETRY_PORT
                candidate = TelemetryListener(
                    port=tel_port,
                    logger=lambda m: root.after(0, lambda msg=m: log(msg)),
                )
                if candidate.start():
                    app.dispatcher.telemetry = candidate
                    telemetry_listener = candidate
                    telemetry_holder["port"] = tel_port
                    telemetry_holder["failed"] = False
                    root.after(0, lambda p=tel_port: log(
                        f"Telemetry listener started on UDP :{p}"))
                else:
                    app.dispatcher.telemetry = None
                    telemetry_holder["port"] = tel_port
                    telemetry_holder["failed"] = True

            from dr2server.streaming import StreamingWriter
            streaming_writer["instance"] = StreamingWriter(
                app.dispatcher,
                logger=lambda m: root.after(0, lambda msg=m: log(msg)),
                verbose=lambda: bool(verbose_logging_var.get()),
            )
            streaming_writer["instance"].set_enabled(_enabled_files_set())
            streaming_writer["instance"].set_exit_behavior(
                str(config.get("streaming_exit_behavior") or "clear"))
            if config.get("streaming_enabled", False):
                _si = max(2, int(config.get("streaming_interval_seconds", 5) or 5))
                _odir = _overlay_dir()
                streaming_writer["instance"].start(
                    interval=_si, output_dir=_odir,
                )
                root.after(0, lambda iv=_si, d=_odir: log(
                    f"Streaming writer started, {d} every {iv}s"))

            servers = []
            http_server = create_server(args.host, args.port, app)
            servers.append(http_server)

            if args.ssl_cert and args.ssl_key:
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ssl_context.load_cert_chain(certfile=args.ssl_cert, keyfile=args.ssl_key)
                try:
                    https_server = create_server(args.host, args.https_port, app, ssl_context=ssl_context)
                except PermissionError:
                    # Privileged port (443). Release the :8080 socket we just bound and
                    # say exactly what fixes it instead of a bare traceback. Distinguish
                    # "no capability" from "capability present but the OS still refuses"
                    # (SELinux/AppArmor, or a filesystem without file-capability support).
                    http_server.server_close()
                    _diag = f"\n[bind443 diagnostics] {_bind443_diagnostics()}" if not IS_WIN else ""
                    if _process_has_net_bind_service():
                        raise RuntimeError(
                            f"Cannot bind HTTPS port {args.https_port} even though this process "
                            "has the cap_net_bind_service capability - the OS is refusing the "
                            "bind (usually SELinux or AppArmor, or a filesystem without file-"
                            f"capability support). Check your distro's security module and see "
                            f"byagersi.com/rally/install#manual.{_diag}") from None
                    raise RuntimeError(
                        f"Cannot bind HTTPS port {args.https_port} - it is a privileged "
                        "port that this user may not use. Enable Easy Setup and press "
                        "START again (it grants the permission automatically), or run "
                        f"once:\n    sudo setcap cap_net_bind_service=+ep <path to the DR3 "
                        f"binary>\nthen restart DR3.{_diag}") from None
                servers.append(https_server)

            for s in servers:
                threading.Thread(target=s.serve_forever, daemon=True).start()

            server_running.set()
            root.after(0, lambda: set_status(True))
            root.after(0, lambda: log("Server listening on HTTPS :443 and HTTP :8080"))

            # Wait until shutdown is requested
            while not shutdown_flag.is_set():
                shutdown_flag.wait(timeout=1.0)

            if streaming_writer["instance"] is not None:
                _writer = streaming_writer["instance"]
                _writer.stop()
                # Clear overlay files on shutdown so streamers' OBS / SimHub
                # text sources go blank when DR3 isn't running, rather
                # than holding the last race's values. Blanks or deletes the
                # files per the Overlay tab's exit-behavior setting.
                _writer.clear_files()
                streaming_writer["instance"] = None

            if telemetry_listener is not None:
                try:
                    telemetry_listener.stop()
                except Exception:
                    pass
                if app.dispatcher is not None:
                    app.dispatcher.telemetry = None
                telemetry_listener = None
            telemetry_holder["port"] = None
            telemetry_holder["failed"] = False

            app_holder["instance"] = None

            for s in servers:
                s.shutdown()
                s.server_close()

        except Exception:
            import traceback
            err = traceback.format_exc()
            root.after(0, lambda e=err: log(f"Server error:\n{e}"))
        finally:
            server_running.clear()
            root.after(0, lambda: set_status(False))

    def on_start():
        nonlocal config, server_thread
        config = load_config()
        _normalize_game_udp()
        start_btn.configure(state="disabled")
        log("Starting DR3...")

        def setup_and_start():
            nonlocal config
            try:
                easy_setup = easy_setup_var.get()

                # Generate cert if missing or near expiry (needed in both modes — server loads it).
                if not cert_exists() or cert_needs_regen():
                    root.after(0, lambda: log("Generating TLS certificate..."))
                    if CERT_PATH.exists():
                        try:  # keep the outgoing cert for trust self-rotation
                            PREV_CERT_PATH.write_bytes(CERT_PATH.read_bytes())
                        except OSError:
                            pass
                    generate_cert()
                    config["cert_path"] = str(CERT_PATH)
                    config["key_path"] = str(KEY_PATH)
                    save_config(config)

                if not easy_setup:
                    root.after(0, lambda: log(
                        "Easy Setup off - assuming hosts & cert trust are configured manually. "
                        "See byagersi.com/rally/install#manual"))
                    if not IS_WIN:
                        # Port 443 is privileged on Linux even in manual mode. Gate on
                        # whether THIS process can bind (not just the file): a process
                        # started before the cap was applied still lacks it and must
                        # relaunch to pick it up. Grant cap_net_bind_service WITHOUT
                        # touching /etc/hosts (leaving hosts alone = Easy Setup off).
                        target_bin = _elevation_target_binary()
                        if not _process_has_net_bind_service():
                            file_capped = has_port_capability(target_bin)
                            if not file_capped:
                                helper_python = _system_python_for_helper()
                                if helper_python is None:
                                    root.after(0, lambda b=target_bin: log(
                                        "WARNING: no python3 on PATH - cannot grant the port-443 "
                                        f"permission. Run it yourself: sudo setcap "
                                        f"cap_net_bind_service=+ep {b} (then restart DR3)."))
                                else:
                                    root.after(0, lambda: log(
                                        "Authentication required to allow binding port 443..."))
                                    script = _linux_admin_script(
                                        add=True, setcap_target=target_bin, hosts=False)
                                    try:
                                        result = subprocess.run(
                                            ["pkexec", str(helper_python), "-c", script],
                                            capture_output=True, text=True,
                                            timeout=ELEVATION_TIMEOUT_SECONDS,
                                        )
                                    except subprocess.TimeoutExpired:
                                        root.after(0, lambda: log(
                                            "WARNING: polkit prompt timed out after 5 minutes."))
                                        result = None
                                    if result is not None and result.returncode == 0:
                                        file_capped = has_port_capability(target_bin)
                                    elif result is not None:
                                        err = ((result.stderr or result.stdout or "no output")
                                               .strip().splitlines()[-1:] or [""])[0]
                                        root.after(0, lambda e=err, b=target_bin: log(
                                            f"WARNING: port-443 setup failed ({e}). Run it manually: "
                                            f"sudo setcap cap_net_bind_service=+ep {b}"))
                            # The file carries the effective cap -> a fresh exec will have
                            # it. Relaunch once; if we already retried and still can't bind,
                            # the OS is refusing it (SELinux/AppArmor/FS) - say so.
                            if file_capped:
                                if os.environ.get("DR3_BIND443_RETRY"):
                                    root.after(0, lambda: log(
                                        "WARNING: port-443 capability is set on the binary but this "
                                        "system still won't let DR3 bind :443 (SELinux/AppArmor or a "
                                        "filesystem without file-capability support). See install docs."))
                                else:
                                    root.after(0, lambda: log(
                                        "Relaunching DR3 to apply port-443 permission..."))
                                    root.after(1500, _relaunch_with_auto_start, {"DR3_BIND443_RETRY": "1"})
                                    return
                elif IS_WIN:
                    if not hosts_configured():
                        root.after(0, lambda: log("Setting up hosts & cert trust (admin required)..."))
                        rc: Optional[int] = None
                        try:
                            rc = _windows_elevate_admin_helper("start")
                        except subprocess.TimeoutExpired:
                            root.after(0, lambda: log(
                                "WARNING: UAC prompt timed out after 5 minutes."))

                        if rc is not None and rc >= LAUNCH_FAILED_BASE:
                            root.after(0, lambda e=rc - LAUNCH_FAILED_BASE: log(
                                f"WARNING: Could not launch the elevated helper "
                                f"(Windows error {e}). If DR3 is installed in "
                                "Downloads or a OneDrive-synced folder, move it to a plain "
                                "folder such as C:\\DR3 and start again; also check the "
                                "Windows Defender quarantine for the exe."))
                        elif not hosts_configured():
                            root.after(0, lambda r=rc: log(
                                f"WARNING: Could not configure hosts (helper exit {r}). The "
                                "admin prompt worked, but writing the hosts file was blocked "
                                "- often antivirus scan activity on a fresh PC. Press STOP then "
                                "START to retry; if it keeps failing, temporarily disable "
                                "real-time protection and try again."))
                        elif rc == ADMIN_HELPER_CERT_FAILED:
                            root.after(0, lambda: log(
                                "WARNING: Hosts configured, but installing the cert into the "
                                "Windows Root store failed. The game will not trust the "
                                "server; see byagersi.com/rally/install#manual."))
                        elif rc != ADMIN_HELPER_OK:
                            root.after(0, lambda: log(
                                f"WARNING: Hosts configured, but the admin helper exited "
                                f"with code {rc}."))
                        else:
                            root.after(0, lambda: log("Hosts configured, cert trusted."))
                else:
                    # Linux Easy Setup ON. Gate the port-443 capability on THIS process
                    # (not just the file): a process started before the cap was applied
                    # still can't bind and must relaunch to pick it up. One pkexec can
                    # setcap + write /etc/hosts in a single prompt.
                    target_bin = _elevation_target_binary()
                    proc_capped = _process_has_net_bind_service()
                    file_capped = has_port_capability(target_bin)
                    needs_hosts = not hosts_configured()
                    if (not proc_capped) or needs_hosts:
                        # Elevation only if we must (re)apply the cap or write hosts.
                        if (not file_capped) or needs_hosts:
                            helper_python = _system_python_for_helper()
                            if helper_python is None:
                                root.after(0, lambda: log(
                                    "WARNING: no python3 on PATH. Install python3 or run setcap "
                                    "and the /etc/hosts edit manually - see install docs."))
                            else:
                                steps = []
                                if not file_capped:
                                    steps.append("port-443 capability")
                                if needs_hosts:
                                    steps.append("/etc/hosts")
                                root.after(0, lambda s=", ".join(steps): log(
                                    f"Authentication required to set up {s}..."))
                                script = _linux_admin_script(add=True, setcap_target=target_bin)
                                try:
                                    result = subprocess.run(
                                        ["pkexec", str(helper_python), "-c", script],
                                        capture_output=True, text=True,
                                        timeout=ELEVATION_TIMEOUT_SECONDS,
                                    )
                                except subprocess.TimeoutExpired:
                                    root.after(0, lambda: log(
                                        "WARNING: polkit prompt timed out after 5 minutes."))
                                    result = None
                                if result is not None:
                                    out = (result.stdout or "").strip()
                                    if result.returncode != 0:
                                        err = (result.stderr or out or "no output").strip().splitlines()[-1:] or [""]
                                        root.after(0, lambda e=err[0]: log(
                                            f"WARNING: elevated setup failed ({e}). "
                                            "You can configure /etc/hosts and setcap manually - see install docs."))
                                    else:
                                        if out:
                                            root.after(0, lambda o=out: log(o))
                                        root.after(0, lambda: log("Hosts and port-443 capability configured."))
                        # If this process still can't bind but the file now carries the
                        # cap, a fresh exec will have it -> relaunch (bounded to one retry).
                        if (not proc_capped) and has_port_capability(target_bin):
                            if os.environ.get("DR3_BIND443_RETRY"):
                                root.after(0, lambda: log(
                                    "WARNING: port-443 capability is set on the binary but this system "
                                    "still won't let DR3 bind :443 (SELinux/AppArmor or a filesystem "
                                    "without file-capability support). See install docs."))
                            else:
                                root.after(0, lambda: log(
                                    "Relaunching DR3 to apply port-443 capability..."))
                                root.after(1500, _relaunch_with_auto_start, {"DR3_BIND443_RETRY": "1"})
                                return

                    # Cert into DR2 prefix (no elevation; user owns the prefix).
                    root.after(0, lambda: log("Installing TLS cert into DR2 Proton prefix..."))
                    ok, msg = install_cert_into_dr2_prefix(CERT_PATH)
                    if ok:
                        root.after(0, lambda m=msg: log(m))
                    else:
                        root.after(0, lambda m=msg: log(f"Cert install: {m}"))

                # Check for token
                if not config.get("game_token"):
                    root.after(0, lambda: log("No game token. Get one at byagersi.com/rally/dashboard"))
                    webbrowser.open(DASHBOARD_URL)
                    # We'll still start the server - it works without token (local mode)

                # Start server
                shutdown_flag.clear()
                server_thread = threading.Thread(target=server_worker, daemon=True)
                server_thread.start()

            except Exception as exc:
                root.after(0, lambda: log(f"Setup error: {exc}"))
                root.after(0, lambda: set_status(False))

        threading.Thread(target=setup_and_start, daemon=True).start()

    def _stop_cleanup(after):
        """The STOP flow: wait for the server thread to exit, remove the hosts
        entries (elevation), update the status, then call after()."""
        def cleanup():
            # Wait for server to stop
            if server_thread:
                server_thread.join(timeout=5)

            if not easy_setup_var.get():
                root.after(0, lambda: log(
                    "Easy Setup off - leaving hosts unchanged. Remove them manually if desired."))
                root.after(0, lambda: set_status(False, "Stopped"))
                root.after(0, after)
                return

            # Remove hosts (needs elevation)
            root.after(0, lambda: log("Removing hosts entries (admin required)..."))
            try:
                if IS_WIN:
                    rc = _windows_elevate_admin_helper("stop")
                    if rc != ADMIN_HELPER_OK:
                        detail = (f"could not launch the elevated helper "
                                  f"(Windows error {rc - LAUNCH_FAILED_BASE})"
                                  if rc >= LAUNCH_FAILED_BASE else
                                  f"admin helper exited with code {rc}")
                        root.after(0, lambda d=detail: log(
                            f"WARNING: {d}; hosts entries may still be present."))
                else:
                    helper_python = _system_python_for_helper()
                    if helper_python is None:
                        root.after(0, lambda: log(
                            "WARNING: no python3 on PATH; cannot remove hosts entries."))
                    else:
                        script = _linux_admin_script(add=False, setcap_target=None)
                        subprocess.run(
                            ["pkexec", str(helper_python), "-c", script],
                            capture_output=True, text=True,
                            timeout=ELEVATION_TIMEOUT_SECONDS,
                        )
            except subprocess.TimeoutExpired:
                root.after(0, lambda: log(
                    "WARNING: elevation prompt timed out after 5 minutes."))

            if hosts_configured():
                root.after(0, lambda: log(
                    "WARNING: Stopped, but hosts entries are still present; the game "
                    "will not reach RaceNet until they are removed."))
                root.after(0, lambda: set_status(False, "Hosts NOT restored"))
            else:
                root.after(0, lambda: log("Stopped. Game will use RaceNet servers now."))
                root.after(0, lambda: set_status(False, "Hosts restored"))
            root.after(0, after)

        threading.Thread(target=cleanup, daemon=True).start()

    def on_stop():
        stop_btn.configure(state="disabled")
        log("Stopping server...")
        shutdown_flag.set()
        _stop_cleanup(lambda: None)

    def on_uninstall():
        install_dir = _install_dir()
        if install_dir is None:
            log("Uninstall is only available in the installed DR3.exe build.")
            return
        if server_running.is_set():
            log("Press STOP first, then uninstall.")
            return
        if not messagebox.askyesno(
                "DR3",
                f"This removes:\n\n"
                f"  {install_dir}\n"
                f"  {DR3_DIR}   (settings, logs, captures)\n\n"
                "It also restores the hosts file and removes DR3's certificate "
                "from the Windows trust store.\n\nUninstall DR3?",
                icon="warning",
                default="no",
        ):
            return
        if not IS_WIN:
            log("Automatic uninstall is only available on Windows — delete the DR3 folder "
                f"and {DR3_DIR} manually.")
            return
        # Drop cert trust + any leftover hosts entries (elevation). Done before
        # the folders go so a failed cleanup can still be retried from the GUI.
        try:
            rc = _windows_elevate_admin_helper("uninstall")
        except subprocess.TimeoutExpired:
            log("WARNING: the admin prompt timed out after 5 minutes; the certificate "
                "may still be in the Windows trust store.")
            rc = None
        if rc is not None and rc >= LAUNCH_FAILED_BASE:
            log(f"WARNING: could not launch the elevated cleanup (Windows error "
                f"{rc - LAUNCH_FAILED_BASE}); the certificate may still be in the "
                "Windows trust store.")
        elif rc == ADMIN_HELPER_CERT_FAILED:
            log("WARNING: hosts restored, but removing DR3's certificate from the "
                "Windows trust store failed. You can delete it manually under "
                "certlm.msc → Trusted Root Certification Authorities.")
        elif rc is not None and rc != ADMIN_HELPER_OK:
            log(f"WARNING: cleanup helper exited with code {rc}; hosts or the "
                "certificate may still be present.")
        # Drop staged auto-updates so no installer child can race the removal.
        shutil.rmtree(UPDATES_DIR, ignore_errors=True)
        # Delete exactly the files this install owns (per its manifest) — never
        # rmdir /s an arbitrary folder. Everything unlocked goes now; whatever
        # is still locked by the running exe (DR3.exe + loaded DLLs) is handed
        # to a detached child that finishes the job after this process exits.
        manifest = _read_install_manifest(install_dir)
        if manifest is None:
            log("Uninstall aborted — the install folder no longer carries a "
                f"valid {INSTALL_MANIFEST_NAME}; please delete it manually.")
            return
        locked: list[str] = []
        for rel in manifest["files"]:
            target = install_dir / rel
            try:
                target.relative_to(install_dir)  # refuse any traversal, ever
            except ValueError:
                continue
            try:
                if target.is_file():
                    target.unlink()
            except OSError:
                locked.append(str(target))
        # Empty subdirectories, deepest first — rmdir fails on non-empty, so
        # anything left behind (locked files or foreign content) stays.
        for dirpath, _dirnames, _filenames in os.walk(install_dir, topdown=False):
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
        child_lines = ["timeout /t 2 >nul"]
        for f in locked:
            child_lines.append(f'del /q "{f}"')
        # Directories that held locked files (full chain up to install_dir),
        # deepest first — empty by the time the child runs.
        lock_dirs = set()
        for f in locked:
            p = Path(f).parent
            while p != install_dir and p.anchor != p:
                lock_dirs.add(p)
                p = p.parent
        for d in sorted(lock_dirs, key=len, reverse=True):
            child_lines.append(f'rmdir "{d}"')
        child_lines.append(f'rmdir "{install_dir}"')
        for old_bak in install_dir.parent.glob("DR3.bak-*"):
            if old_bak.is_dir():
                # Backup folders are always ours (created by _apply_update).
                child_lines.append(f'rmdir /s /q "{old_bak}"')
        child_lines.append(f'rmdir /s /q "{DR3_DIR}"')
        script = " & ".join(child_lines)
        try:
            subprocess.Popen(
                ["cmd", "/c", script],
                creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            log(f"Uninstall failed to start: {exc}")
            return
        log("Uninstalling — the DR3 files will be removed in a few seconds.")
        root.destroy()

    start_btn.configure(command=on_start)
    stop_btn.configure(command=on_stop)

    # Auto-click START when we were just relaunched after a successful setcap,
    # or when the "start automatically" option is on AND a token is set (it's
    # off by default on a fresh install). on_start disables the START button
    # first, so a manual click can't double-start. An update that is still
    # downloading at boot holds auto-start until it settles: if it lands, the
    # app self-closes to install + relaunch instead (the new instance then
    # auto-starts on its own).
    if os.environ.pop("DR3_AUTO_START", "") == "1" \
            or (config.get("auto_start_server", False) and config.get("game_token")):

        def _auto_start_gate():
            deadline = time.time() + 30.0
            while not update_state.get("first_check_done") \
                    and time.time() < deadline:
                time.sleep(0.2)
            while update_state.get("pending") and time.time() < deadline:
                time.sleep(0.5)
            if update_state.get("pending") or update_state.get("autoclose_at") is not None:
                root.after(0, lambda: log(
                    "Update in progress — skipping auto-start; DR3 will reopen after the install."))
                return
            root.after(0, on_start)

        threading.Thread(target=_auto_start_gate, daemon=True).start()

    def _spawn_update_on_exit():
        """Hand a staged update to a detached child that swaps the install
        folder once this process has fully exited (backlog #51). The `relaunch`
        arg is only passed when THIS session downloaded the zip — then the
        close was an install restart, so the child starts the new DR3.exe;
        otherwise (stale zip from a failed earlier attempt) it just points at
        the install folder."""
        staged = _staged_update()
        install_dir = _install_dir()
        if not staged or install_dir is None:
            return
        zip_path, ver = staged
        args = [*_self_invocation_args(), "--apply-update", str(zip_path),
                str(os.getpid())]
        if update_state.get("relaunch_after_install"):
            args.append("relaunch")
        try:
            subprocess.Popen(
                args,
                creationflags=(0x00000008 | 0x00000200) if IS_WIN else 0,
                # Windows refuses to rename a directory that is any process's
                # current working directory — the GUI's CWD is usually the
                # install dir itself (double-clicked exe), so start the child
                # one level up.
                cwd=str(install_dir.parent),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            print(f"[UPDATE] failed to start installer child: {exc}")
            return
        log(f"Update v{'.'.join(map(str, ver))} will be installed in the "
            "background after exit.")

    def _finish_close():
        # Cancel the pending status-tick so teardown has no queued callback
        # left (Tkinter prints a Tcl error for events that outlive their
        # Python wrapper).
        for tick in (tel_tick, update_tick, update_autoclose_tick):
            if tick["id"] is not None:
                try:
                    root.after_cancel(tick["id"])
                except tk.TclError:
                    pass
        # Clean exit → archive this session's log (verbose mode only, #52).
        archived = _archive_debug_log(bool(verbose_logging_var.get()))
        if archived is not None:
            print(f"[LOG] session archived to {archived}")
        _spawn_update_on_exit()
        root.destroy()

    def _ask_close(question: str, proceed_label: str) -> bool:
        """Modal close-confirmation dialog with a labeled proceed button and
        Cancel. Returns True when the user chose to proceed."""
        dlg = tk.Toplevel(root)
        dlg.title("DR3")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        answer = {"proceed": False}

        def _finish(val: bool):
            if not dlg.winfo_exists():
                return
            answer["proceed"] = val
            dlg.destroy()

        tk.Label(dlg, text=question, font=(UI_FONT, 9), fg=TEXT, bg=BG,
                 wraplength=320, justify="left", anchor="w").pack(
            fill="x", padx=16, pady=(14, 10))

        btns = tk.Frame(dlg, bg=BG)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        tk.Button(btns, text="Cancel", font=(UI_FONT, 9, "bold"),
                  bg=BG_ELEVATED, fg=TEXT, activebackground=BORDER,
                  activeforeground=TEXT, relief="flat", cursor="hand2",
                  padx=14, pady=6, command=lambda: _finish(False)).pack(side="left")
        tk.Button(btns, text=proceed_label, font=(UI_FONT, 9, "bold"),
                  bg=ACCENT, fg=BG, activebackground=ACCENT_BRIGHT,
                  activeforeground=BG, relief="flat", cursor="hand2",
                  padx=14, pady=6, command=lambda: _finish(True)).pack(side="right")

        x = root.winfo_rootx() + max((root.winfo_width() - 360) // 2, 0)
        y = root.winfo_rooty() + max((root.winfo_height() - 200) // 2, 0)
        dlg.geometry(f"360x170+{x}+{y}")
        dlg.transient(root)
        dlg.grab_set()
        dlg.bind("<Escape>", lambda e: _finish(False))
        dlg.bind("<Return>", lambda e: _finish(True))
        root.wait_window(dlg)
        return answer["proceed"]

    closing = {"in_progress": False}

    def on_close():
        # Quitting with the server up leaves the hosts redirect in place, so
        # the game keeps trying to reach the DR3 proxy and can't talk
        # to RaceNet. Offer to run the full STOP flow (which restores the
        # hosts file) before exiting.
        if closing["in_progress"]:
            return
        leftover_hosts = easy_setup_var.get() and hosts_configured()
        server_up = server_running.is_set()
        if not (server_up or leftover_hosts):
            _finish_close()
            return
        if server_up:
            question = ("The server is still running, and your hosts file still points the "
                        "game at the DR3 proxy.\n\n"
                        "\"Stop and Close\" stops the server, restores your hosts file (an "
                        "admin prompt may appear), and quits.")
            proceed_label = "Stop and Close"
        else:
            question = ("Your hosts file still points the game at the DR3 proxy.\n\n"
                        "If you exit now, the game won't connect to RaceNet until you reopen "
                        "DR3 and press Stop (or edit your hosts file by hand).")
            proceed_label = "Close anyway"
        if not _ask_close(question, proceed_label):
            return
        if server_up:
            # Same stop flow as the STOP button — restores hosts, then closes.
            closing["in_progress"] = True
            stop_btn.configure(state="disabled")
            log("Stopping server...")
            shutdown_flag.set()
            _stop_cleanup(_finish_close)
        else:
            _finish_close()

    root.protocol("WM_DELETE_WINDOW", on_close)
    for _bind_wheel in (_main_wheel, _streaming_wheel, _advanced_wheel):
        _bind_wheel()  # all tab content exists now — cover every child widget
    root.mainloop()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # Auto-updater child (backlog #51): must run BEFORE _setup_file_logging —
    # the parent GUI is still alive holding debug.log open, and rotating it
    # here would scatter the tail of the parent session into debug.prev.log.
    if len(sys.argv) >= 4 and sys.argv[1] == "--apply-update":
        sys.exit(_run_apply_update(
            sys.argv[2], sys.argv[3],
            len(sys.argv) >= 5 and sys.argv[4] == "relaunch"))
    # Elevated-helper child: re-launched via UAC while the GUI parent is alive
    # and holding the single-instance mutex, so it must bypass that lock too —
    # otherwise the guard below focuses the parent and exits 0 without doing
    # any privileged work (hosts never configured). File logging still runs:
    # the helper tees its stderr into debug.log for diagnosis.
    if len(sys.argv) >= 3 and sys.argv[1] == "--admin-helper":
        _setup_file_logging()
        sys.exit(_run_admin_helper(sys.argv[2]))
    # Single instance: a duplicate launch focuses the running client and
    # exits. Runs BEFORE _setup_file_logging on purpose — rotating debug.log
    # here would scatter the live session into debug.prev.log; the two child
    # branches above already bypass it.
    if not _acquire_single_instance_lock():
        print("[DR3] another instance is already running — focusing it")
        _focus_existing_instance()
        sys.exit(0)
    _setup_file_logging()

    run_gui()
