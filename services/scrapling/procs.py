"""What a browser leaves running, found and ended (Linux; nothing to do elsewhere).

A closed browser is supposed to take its processes with it. One that crashed, hung or
never finished launching does not always, and the container's process limit pays: on
2026-12-24 no Chromium could start a thread any more, and every fetch failed for 2.5 h.

Playwright starts each browser in a process group of its own, so the group finds every
child, orphans of a crash included.
"""

from __future__ import annotations

import os
import signal


def _table() -> dict[int, tuple[int, int]]:
    """pid -> (parent pid, process group) of every live process."""
    out: dict[int, tuple[int, int]] = {}
    try:
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat") as f:
                # "pid (name) state ppid pgrp …": the name may hold spaces and parentheses.
                state, ppid, group = f.read().rpartition(")")[2].split()[:3]
        except (OSError, ValueError):
            continue  # it ended meanwhile
        if state != "Z":
            out[pid] = (int(ppid), int(group))
    return out


def drivers() -> set[int]:
    """Our children that are Playwright drivers: one per browser session."""
    found = set()
    for pid, (ppid, _) in _table().items():
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if ppid == os.getpid() and b"run-driver" in f.read():
                    found.add(pid)
        except OSError:
            pass
    return found


def groups(drivers: set[int]) -> set[int]:
    """The process groups of the browsers these drivers started."""
    return {group for ppid, group in _table().values() if ppid in drivers} - {os.getpgid(0)}


def kill(drivers: set[int], groups: set[int]) -> int:
    """End what is still there of both; how many processes that was."""
    left = [pid for pid, (_, group) in _table().items() if pid in drivers or group in groups]
    for pid in left:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return len(left)
