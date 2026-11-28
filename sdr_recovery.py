"""Release HackRF command-line processes and reset the device when possible."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time


HACKRF_PROCESSES = frozenset(("hackrf_sweep", "hackrf_transfer"))


@dataclass(frozen=True)
class RecoveryResult:
    terminated: tuple[int, ...]
    reset_attempted: bool
    reset_detail: str

    def summary(self):
        released = (f"Stopped {len(self.terminated)} HackRF process"
                    f"{'es' if len(self.terminated) != 1 else ''}."
                    if self.terminated else "No orphaned HackRF processes found.")
        return f"{released} {self.reset_detail}".strip()


def _matching_pids(proc_root="/proc"):
    root = Path(proc_root)
    own_pid = os.getpid()
    matches = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return matches
    for entry in entries:
        if not entry.name.isdecimal() or int(entry.name) == own_pid:
            continue
        try:
            name = (entry / "comm").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if name in HACKRF_PROCESSES:
            matches.append(int(entry.name))
    return sorted(matches)


def terminate_orphaned_hackrf(process_root="/proc", grace_sec=0.75):
    """Stop only HackRF sweep/transfer executables owned by any lingering shell."""
    pids = _matching_pids(process_root)
    root = Path(process_root)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
    deadline = time.monotonic() + grace_sec
    remaining = set(pids)
    while remaining and time.monotonic() < deadline:
        remaining = {pid for pid in remaining if (root / str(pid)).exists()}
        if remaining:
            time.sleep(.05)
    for pid in remaining:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    return tuple(pids)


def free_sdr(process_root="/proc"):
    """Terminate stale CLI clients, then ask the installed utility to reset HackRF."""
    terminated = terminate_orphaned_hackrf(process_root)
    reset = shutil.which("hackrf_reset")
    if reset is None:
        return RecoveryResult(terminated, False, "hackrf_reset is not installed.")
    try:
        result = subprocess.run([reset], capture_output=True, text=True, timeout=8, check=False)
        detail = (result.stdout or result.stderr).strip().splitlines()
        suffix = detail[-1] if detail else f"hackrf_reset exited {result.returncode}."
        return RecoveryResult(terminated, True, suffix)
    except (OSError, subprocess.TimeoutExpired) as error:
        return RecoveryResult(terminated, True, f"hackrf_reset: {error}")
