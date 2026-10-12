"""serve/hardware.py - what the Loader's computed safe values need to know about this PC's CPU: its performance and
efficiency cores (a hybrid CPU), counted as the engine's pool counts them.  The same rules as setup.py's cpu_cores,
linux_core_classes and hybrid_pool_workers (#642, #798), kept here so the server does not import the installer.
"""
from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path


def cpu_cores() -> tuple[int, int] | None:
    """(performance cores, efficiency cores) of a hybrid CPU (Intel 12th gen+, AMD Zen 5 + Zen 5c): physical cores,
    by Windows' EfficiencyClass or Linux's PMU lists / cpu_capacity; None on a CPU whose cores are all alike, or when
    the OS does not say."""
    classes = []
    try:
        if os.name == "nt":
            k32 = ctypes.windll.kernel32
            n = ctypes.c_ulong(0)
            k32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(n))   # RelationProcessorCore: the size
            if not n.value:
                return None
            buf = ctypes.create_string_buffer(n.value)
            if not k32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(n)):
                return None
            raw, at = buf.raw[:n.value], 0
            while at + 10 <= len(raw):   # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX: Relationship, Size, then
                rel, size = struct.unpack_from("<II", raw, at)               # PROCESSOR_RELATIONSHIP (Flags,
                if size <= 0:                                                # EfficiencyClass, ...)
                    break
                if rel == 0:
                    classes.append(raw[at + 9])
                at += size
        else:
            classes = linux_core_classes()
            if classes is None:
                return None
    except (OSError, ValueError, AttributeError):
        return None
    if not classes or max(classes) == min(classes):
        return None
    p = sum(1 for c in classes if c == max(classes))
    return p, len(classes) - p


def physical_cores() -> int | None:
    try:
        import psutil
        return psutil.cpu_count(logical=False)
    except Exception:  # noqa: BLE001 - no psutil
        return None


def _cpulist(text: str) -> set:
    out = set()
    for part in text.strip().split(","):
        lo, _, hi = part.strip().partition("-")
        if lo.isdigit():
            out.update(range(int(lo), int(hi or lo) + 1))
    return out


def linux_core_classes(sys_root: str = "/sys"):
    """One class per physical core on Linux: 1 for a P-core, 0 for an E-core; None when the kernel does not say."""
    pmu = None
    try:
        p = _cpulist((Path(sys_root) / "devices" / "cpu_core" / "cpus").read_text(encoding="utf-8"))
        e = _cpulist((Path(sys_root) / "devices" / "cpu_atom" / "cpus").read_text(encoding="utf-8"))
        pmu = (p, e) if p and e else None
    except OSError:
        pmu = None
    seen = {}
    cpus = sorted((Path(sys_root) / "devices" / "system" / "cpu").glob("cpu[0-9]*"), key=lambda q: int(q.name[3:]))
    for cpu in cpus:
        cap = cpu / "cpu_capacity"
        pkg, core = cpu / "topology" / "physical_package_id", cpu / "topology" / "core_id"
        if not cap.exists() and pmu is None:
            return None
        key = (pkg.read_text(encoding="utf-8").strip(), core.read_text(encoding="utf-8").strip()) \
            if pkg.exists() and core.exists() else cpu.name
        if pmu is not None:
            seen.setdefault(key, 0 if int(cpu.name[3:]) in pmu[1] else 1)
        else:
            seen.setdefault(key, int(cap.read_text(encoding="utf-8").strip()))
    classes = list(seen.values())
    if pmu is None:
        top = max(classes, default=0)
        classes = [1 if c * 10 >= top * 9 else 0 for c in classes]
    return classes or None


def hybrid_pool_workers(cores) -> int | None:
    """setup.py #642: on a hybrid CPU with more E-cores than P-cores the expert pool runs best on the P-cores but
    the host loop's one plus HALF of the E-cores (an E-core runs the expert kernels ~2.2x slower and each layer waits
    for its slowest part).  None: the engine's own default (one worker per physical core but the host's)."""
    if not cores:
        return None
    p, e = cores
    if e <= p:
        return None
    return max(1, p - 1 + e // 2)
