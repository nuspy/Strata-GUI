"""serve/hardware.py - what the Loader's computed values and the configuration wizard need to know about this PC: the
CPU's performance and efficiency cores (a hybrid CPU), counted as the engine's pool counts them (the same rules as
setup.py's cpu_cores, linux_core_classes and hybrid_pool_workers, #642 #798, kept here so the server does not import
the installer); the NVIDIA GPUs (NVML: name, compute capability, VRAM, display active); Windows' display devices
(EnumDisplayDevices: which adapter the primary monitor and the other monitors are attached to).

Another PC for the tests and the demos: STRATA_FAKE_SYSTEM, STRATA_FAKE_GPU, STRATA_FAKE_CPU and STRATA_FAKE_DISPLAYS
(JSON, or the path of a JSON file), read only while STRATA_FAKE_OK=1, so a stray variable never changes a real run:
  STRATA_FAKE_SYSTEM    {"ram_total_gb", "ram_available_gb", "commit_limit_gb", "commit_available_gb"}
  STRATA_FAKE_GPU       [{"name", "cc": [12, 0], "vram_total_mib", "vram_free_mib", "display_active": bool,
                          "processes": [{"pid", "name", "mib"}]}, ...]   ([] = no NVIDIA GPU / no NVML)
  STRATA_FAKE_CPU       {"p_cores", "e_cores"} (e_cores 0: all cores alike), "physical", "logical"
  STRATA_FAKE_DISPLAYS  [{"adapter": "<name>", "attached": bool, "primary": bool}, ...]  one per display output
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
from pathlib import Path

GIB = 1 << 30


def fake(name: str):
    """The fake reading `name` (STRATA_FAKE_*), or None: only with STRATA_FAKE_OK=1."""
    if os.environ.get("STRATA_FAKE_OK") != "1" or not os.environ.get(name):
        return None
    raw = os.environ[name].strip()
    try:
        return json.loads(raw if raw[:1] in "[{" else Path(raw).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def fake_memory() -> dict | None:
    """memory_status() of the fake PC, in bytes (serve/loader.py memory_status)."""
    f = fake("STRATA_FAKE_SYSTEM")
    if not isinstance(f, dict):
        return None
    total = int(float(f.get("ram_total_gb", 64)) * GIB)
    limit = int(float(f.get("commit_limit_gb", f.get("ram_total_gb", 64) * 1.125)) * GIB)
    return {"total_phys": total, "avail_phys": int(float(f.get("ram_available_gb", f.get("ram_total_gb", 64) * 0.8)) * GIB),
            "commit_limit": limit,
            "commit_avail": int(float(f.get("commit_available_gb", f.get("commit_limit_gb", 72) * 0.8)) * GIB)}


def cpu_cores() -> tuple[int, int] | None:
    """(performance cores, efficiency cores) of a hybrid CPU (Intel 12th gen+, AMD Zen 5 + Zen 5c): physical cores,
    by Windows' EfficiencyClass or Linux's PMU lists / cpu_capacity; None on a CPU whose cores are all alike, or when
    the OS does not say."""
    f = fake("STRATA_FAKE_CPU")
    if isinstance(f, dict):
        p, e = int(f.get("p_cores") or 0), int(f.get("e_cores") or 0)
        return (p, e) if p and e else None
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
    f = fake("STRATA_FAKE_CPU")
    if isinstance(f, dict):
        return int(f.get("physical") or (f.get("p_cores") or 0) + (f.get("e_cores") or 0) or 0) or None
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


# ------------------------------------------------------------------------------------------------ GPUs and monitors
def _fake_gpus(f) -> list[dict] | None:
    lst = f if isinstance(f, list) else [f]
    out = []
    for i, g in enumerate(x for x in lst if isinstance(x, dict)):
        cc = g.get("cc")
        out.append({"index": i, "name": g.get("name") or f"GPU {i}", "cc": list(cc) if cc else None,
                    "vram_total_mib": g.get("vram_total_mib"), "vram_free_mib": g.get("vram_free_mib"),
                    "display_active": g.get("display_active"), "processes": list(g.get("processes") or [])})
    return out or None


def gpus() -> list[dict] | None:
    """The NVIDIA GPUs in nvidia-smi's order (NVML): index, name, cc (CUDA compute capability), vram_total_mib,
    vram_free_mib, display_active (NVML: a display is initialised on the card - also said for a monitor that is off or
    is not part of the desktop, so the wizard asks), processes (the other programs on it: serve/loader.py
    nvml_processes).  None when NVML cannot be read (no NVIDIA driver, an AMD card)."""
    f = fake("STRATA_FAKE_GPU")
    if f is not None:
        return _fake_gpus(f)
    try:
        from serve.telemetry import _Nvml   # noqa: PLC0415
        from serve import loader            # noqa: PLC0415 - loader imports this module lazily too
        first = _Nvml(0)
        if not first.ok():
            return None
        n = ctypes.c_uint(0)
        count = getattr(first.lib, "nvmlDeviceGetCount_v2", None) or first.lib.nvmlDeviceGetCount
        if count(ctypes.byref(n)) != 0 or not n.value:
            n.value = 1
        out = []
        for i in range(n.value):
            nv = first if i == 0 else _Nvml(i)
            if not nv.ok():
                continue
            m = nv.Mem()
            total = free = None
            if nv.lib.nvmlDeviceGetMemoryInfo(nv.dev, ctypes.byref(m)) == 0:
                total, free = int(m.total >> 20), int(m.free >> 20)
            ma, mi = ctypes.c_int(0), ctypes.c_int(0)
            try:
                cc = [ma.value, mi.value] if nv.lib.nvmlDeviceGetCudaComputeCapability(
                    nv.dev, ctypes.byref(ma), ctypes.byref(mi)) == 0 else None
            except (AttributeError, OSError):
                cc = None
            da = nv._uint("nvmlDeviceGetDisplayActive")
            out.append({"index": i, "name": nv.name() or f"GPU {i}", "cc": cc, "vram_total_mib": total,
                        "vram_free_mib": free, "display_active": None if da is None else bool(da),
                        "processes": loader.nvml_processes(i, skip={os.getpid()}) or []})
        return out or None
    except Exception:  # noqa: BLE001 - no NVIDIA driver
        return None


def displays() -> list[dict] | None:
    """Windows' display outputs (EnumDisplayDevices): {"device": "\\\\.\\DISPLAY1", "adapter": the card's name,
    "attached": part of the desktop now, "primary": the main monitor}; an adapter lists one entry per output, with or
    without a monitor.  None off Windows or when they cannot be read."""
    f = fake("STRATA_FAKE_DISPLAYS")
    if isinstance(f, list):
        return [{"device": d.get("device") or f"\\\\.\\DISPLAY{i + 1}", "adapter": d.get("adapter") or "",
                 "attached": bool(d.get("attached")), "primary": bool(d.get("primary"))}
                for i, d in enumerate(x for x in f if isinstance(x, dict))]
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class DD(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                        ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                        ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]
        out, i = [], 0
        while i < 64:
            d = DD()
            d.cb = ctypes.sizeof(DD)
            if not ctypes.windll.user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
                break
            # DISPLAY_DEVICE_ATTACHED_TO_DESKTOP 0x1, DISPLAY_DEVICE_PRIMARY_DEVICE 0x4, MIRRORING_DRIVER 0x8
            if not d.StateFlags & 0x8:
                out.append({"device": d.DeviceName, "adapter": d.DeviceString, "attached": bool(d.StateFlags & 0x1),
                            "primary": bool(d.StateFlags & 0x4)})
            i += 1
        return out
    except (OSError, AttributeError, ValueError):
        return None
