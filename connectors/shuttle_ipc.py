#!/usr/bin/env python3
"""Shared stdin/stdout JSON protocol helpers for Shuttle sidecars."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def log(prefix: str, msg: str) -> None:
    sys.stderr.write(f"[{prefix}] {msg}\n")
    sys.stderr.flush()


_send_lock = threading.Lock()


def send(msg: dict[str, Any]) -> None:
    line = json.dumps(msg, default=str) + "\n"
    with _send_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def read_line() -> Optional[dict[str, Any]]:
    line = sys.stdin.readline()
    if not line:
        return None
    line = line.strip()
    if not line:
        return {}
    return json.loads(line)


def data_dir() -> Path:
    override = os.environ.get("SHUTTLE_DATA_DIR")
    if override:
        p = Path(override)
    else:
        p = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "shuttle"
    secure_mkdir(p)
    return p


def account_dir(connector_id: str, account_id: str) -> Path:
    p = data_dir() / "connectors" / connector_id / account_id
    secure_mkdir(p)
    return p


def account_media_dir(account_id: str, sub: str) -> Path:
    """The app's per-account cache folder (`media/`, `thumbs/`); the app only reads files from there."""
    root = os.environ.get("SHUTTLE_FILES_ROOT")
    safe = "".join(c if (c.isascii() and (c.isalnum() or c in "_-")) else "_" for c in account_id)
    folder = (Path(root) if root else data_dir() / "media_cache") / safe / sub
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def secure_mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(stat.S_IRWXU)
    except OSError:
        pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_rfc3339(value: Any) -> str:
    """Normalize API timestamps (unix seconds/ms, datetime, ISO strings) to RFC 3339."""
    if value is None or value == "":
        return now_iso()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (int, float)):
        n = float(value)
        if abs(n) > 1e12:
            n /= 1000.0
        try:
            return datetime.fromtimestamp(n, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return now_iso()
    s = str(value).strip()
    if not s:
        return now_iso()
    try:
        return to_rfc3339(int(s))
    except ValueError:
        pass
    try:
        return to_rfc3339(float(s))
    except ValueError:
        pass
    if "T" not in s and " " in s:
        s = s.replace(" ", "T", 1)
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return to_rfc3339(dt)
    except ValueError:
        return now_iso()


_MIN_VALID_YEAR = 2000
_MAX_FUTURE_SECONDS = 3 * 24 * 3600


def parse_timestamp_strict(value: Any) -> Optional[datetime]:
    """Parse an API timestamp into an aware UTC datetime, or None when it is missing or invalid.

    Unlike ``to_rfc3339`` this never substitutes "now". Zero/negative epochs, zero dates
    such as ``0001-01-01``, years before 2000 and times far in the future are invalid.
    """
    if value is None or isinstance(value, bool):
        return None
    dt: Optional[datetime] = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        dt = _epoch_to_dt(float(value))
    else:
        s = str(value).strip()
        if not s:
            return None
        try:
            dt = _epoch_to_dt(float(s))
        except ValueError:
            if "T" not in s and " " in s:
                s = s.replace(" ", "T", 1)
            if s.endswith(("Z", "z")):
                s = s[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(s)
            except ValueError:
                dt = None
    if dt is None:
        return None
    try:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        if dt.year < _MIN_VALID_YEAR:
            return None
        if dt.timestamp() > time.time() + _MAX_FUTURE_SECONDS:
            return None
    except (OverflowError, OSError, ValueError):
        # e.g. a zero date with a positive UTC offset
        return None
    return dt


def _epoch_to_dt(n: float) -> Optional[datetime]:
    if n != n or n in (float("inf"), float("-inf")) or n <= 0:
        return None
    if abs(n) > 1e12:
        n /= 1000.0
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def to_rfc3339_strict(value: Any) -> Optional[str]:
    """RFC 3339 string for a valid timestamp, else None (never "now")."""
    dt = parse_timestamp_strict(value)
    return dt.isoformat() if dt else None


def emit_event(account_id: str, event: str, payload: dict[str, Any]) -> None:
    send(
        {
            "type": "event",
            "event": event,
            "account_id": account_id,
            "payload": payload,
        }
    )


def emit_status(account_id: str, status: str, identity: Optional[str] = None) -> None:
    send(
        {
            "type": "status",
            "account_id": account_id,
            "status": status,
            "identity": identity,
        }
    )


def emit_auth(
    method: str,
    qr_data: Optional[str] = None,
    url: Optional[str] = None,
    message: Optional[str] = None,
    account_id: Optional[str] = None,
) -> None:
    payload: dict[str, Any] = {
        "type": "auth_required",
        "method": method,
        "qr_data": qr_data,
        "url": url,
        "message": message,
    }
    if account_id:
        payload["account_id"] = account_id
    send(payload)


def emit_error(message: str, account_id: Optional[str] = None) -> None:
    payload: dict[str, Any] = {"type": "error", "message": message}
    if account_id:
        payload["account_id"] = account_id
    send(payload)


def req_account_id(req: dict[str, Any], fallback: Optional[str] = None) -> Optional[str]:
    aid = req.get("account_id") or fallback
    return str(aid) if aid else None


def emit_telemetry(
    event: str,
    connector_type: str,
    *,
    duration_ms: Optional[int] = None,
    items_processed: Optional[int] = None,
    errors: Optional[int] = None,
) -> None:
    """Emit a privacy-safe connector telemetry line validated by the Shuttle host."""
    payload: dict[str, Any] = {
        "type": "telemetry",
        "event": event,
        "connector_type": connector_type,
    }
    if duration_ms is not None:
        payload["duration_ms"] = int(duration_ms)
    if items_processed is not None:
        payload["items_processed"] = int(items_processed)
    if errors is not None:
        payload["errors"] = int(errors)
    send(payload)


def creds(req: dict[str, Any]) -> dict[str, Any]:
    raw = req.get("credentials") or {}
    return raw if isinstance(raw, dict) else {}


def file_lock_exclusive(f) -> None:
    """Cross-platform exclusive lock on an open lock file."""
    if sys.platform == "win32":
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        return
    try:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    except ImportError:
        pass


def file_unlock(f) -> None:
    if sys.platform == "win32":
        import msvcrt

        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    try:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except ImportError:
        pass


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        # os.kill(pid, 0) is CTRL_C_EVENT on Windows: it would interrupt this very process.
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_uint32()
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def terminate_pid(pid: int) -> None:
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(30):
        if not pid_alive(pid):
            return
        time.sleep(0.1)
    try:
        # Windows has no SIGKILL; os.kill(SIGTERM) already terminates hard there.
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError:
        pass


def find_processes_matching(
    *needles: str,
    binary_name: Optional[str] = None,
) -> list[int]:
    """Return PIDs whose command line contains all needles (Linux, macOS, Windows)."""
    needles_l = [n.lower() for n in needles if n]
    if not needles_l:
        return []

    if sys.platform == "linux":
        proc_root = Path("/proc")
        if not proc_root.exists():
            return []
        pids: list[int] = []
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            cmd = raw.replace(b"\x00", b" ").decode(errors="ignore").lower()
            if all(n in cmd for n in needles_l):
                if binary_name and binary_name.lower() not in cmd:
                    continue
                pids.append(int(entry.name))
        return pids

    if sys.platform == "darwin":
        import subprocess

        try:
            out = subprocess.check_output(["ps", "-ax", "-o", "pid=,command="], text=True)
        except (OSError, subprocess.CalledProcessError):
            return []
        pids: list[int] = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            pid_s, cmd = parts
            cmd_l = cmd.lower()
            if all(n in cmd_l for n in needles_l):
                if binary_name and binary_name.lower() not in cmd_l:
                    continue
                try:
                    pids.append(int(pid_s))
                except ValueError:
                    continue
        return pids

    if sys.platform == "win32":
        import subprocess

        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress",
                ],
                text=True,
                **no_window_kwargs(),
            )
            data = json.loads(out)
        except (OSError, subprocess.CalledProcessError, json.JSONDecodeError):
            return []
        rows = data if isinstance(data, list) else [data]
        pids: list[int] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            cmd = str(row.get("CommandLine") or "").lower()
            if not all(n in cmd for n in needles_l):
                continue
            if binary_name and binary_name.lower() not in cmd:
                continue
            try:
                pids.append(int(row["ProcessId"]))
            except (KeyError, TypeError, ValueError):
                continue
        return pids

    return []


def no_window_kwargs() -> dict[str, Any]:
    """subprocess kwargs that stop Windows flashing a console for each child (empty elsewhere)."""
    if sys.platform != "win32":
        return {}
    import subprocess

    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}


def child_pdeathsig() -> None:
    """Linux preexec_fn: child gets SIGTERM when its parent process dies."""
    if sys.platform != "linux":
        return
    import signal

    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_PDEATHSIG = 1
        if libc.prctl(PR_SET_PDEATHSIG, int(signal.SIGTERM)) != 0:
            return
        if os.getppid() == 1:
            os.kill(os.getpid(), signal.SIGTERM)
    except Exception:
        pass


def spawn_parent_death_watchdog() -> None:
    """Exit the sidecar when Shuttle (or our parent) dies — macOS/Windows/Linux fallback."""
    import threading

    parent = os.getppid()

    def watch() -> None:
        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.WaitForSingleObject.restype = ctypes.c_uint32
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, parent)
            if not handle:
                os._exit(1)
            try:
                WAIT_OBJECT_0 = 0x00000000
                WAIT_FAILED = 0xFFFFFFFF
                while True:
                    result = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 1000)
                    if result == WAIT_OBJECT_0:
                        break
                    if result == WAIT_FAILED:
                        time.sleep(1.0)  # don't spin if the wait itself is failing
            finally:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
            os._exit(1)

        while True:
            time.sleep(1.0)
            if os.getppid() != parent:
                os._exit(1)

    threading.Thread(target=watch, name="shuttle-parent-watchdog", daemon=True).start()
