"""Low-level parsers for files under /proc.

Everything in this module performs a single-shot read + parse of a
/proc file. Nothing here keeps state between calls, so it is trivially
testable and thread-safe. Stateful deltas live in ``collectors``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import CpuTimes


@dataclass
class ParsedStat:
    overall: CpuTimes | None
    cores: dict[int, CpuTimes]
    procs_running: int | None
    procs_blocked: int | None


@dataclass
class CpuInfo:
    model_name: str | None
    vendor_id: str | None
    physical_cores: int | None
    logical_cores: int
    cpu_mhz: float | None


@dataclass
class LoadAvg:
    load_1: float
    load_5: float
    load_15: float
    running_tasks: int
    total_tasks: int
    last_pid: int


@dataclass
class Uptime:
    uptime_seconds: float
    idle_seconds: float


@dataclass
class DiskCounters:
    name: str
    major: int
    minor: int
    reads_completed: int
    reads_merged: int
    sectors_read: int
    read_time_ms: int
    writes_completed: int
    writes_merged: int
    sectors_written: int
    write_time_ms: int
    io_in_progress_ticks: int
    time_in_queue_ms: int
    weighted_time_in_queue_ms: int


@dataclass
class NetInterfaceCounters:
    name: str
    rx_bytes: int
    rx_packets: int
    rx_errs: int
    rx_drop: int
    rx_fifo: int
    rx_frame: int
    rx_compressed: int
    rx_multicast: int
    tx_bytes: int
    tx_packets: int
    tx_errs: int
    tx_drop: int
    tx_fifo: int
    tx_colls: int
    tx_carrier: int
    tx_compressed: int


def _times_from_parts(parts: list[str]) -> CpuTimes:
    try:
        vals = [int(p) for p in parts[1:]]
    except ValueError:
        return CpuTimes()

    def get(i: int) -> int:
        return vals[i] if i < len(vals) else 0

    return CpuTimes(
        user=get(0),
        nice=get(1),
        system=get(2),
        idle=get(3),
        iowait=get(4),
        irq=get(5),
        softirq=get(6),
        steal=get(7),
        guest=get(8),
        guest_nice=get(9),
    )


def parse_stat(text: str) -> ParsedStat:
    """Parse /proc/stat: overall line, per-core lines, procs_running/blocked."""
    overall: CpuTimes | None = None
    cores: dict[int, CpuTimes] = {}
    running: int | None = None
    blocked: int | None = None

    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        name = parts[0]
        if name == "cpu":
            overall = _times_from_parts(parts)
        elif name.startswith("cpu"):
            try:
                idx = int(name[3:])
            except ValueError:
                continue
            cores[idx] = _times_from_parts(parts)
        elif name == "procs_running" and len(parts) == 2:
            try:
                running = int(parts[1])
            except ValueError:
                pass
        elif name == "procs_blocked" and len(parts) == 2:
            try:
                blocked = int(parts[1])
            except ValueError:
                pass

    return ParsedStat(overall=overall, cores=cores, procs_running=running, procs_blocked=blocked)


def parse_cpuinfo(text: str) -> CpuInfo:
    """Parse /proc/cpuinfo (one block per logical processor)."""
    blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]

    model_name: str | None = None
    vendor_id: str | None = None
    cpu_mhz: float | None = None
    physical: set[tuple[str, str]] = set()
    logical = 0

    for block in blocks:
        kv: dict[str, str] = {}
        for line in block.splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            kv[key.strip()] = value.strip()
        if not kv:
            continue
        logical += 1
        if model_name is None:
            model_name = kv.get("model name")
        if vendor_id is None:
            vendor_id = kv.get("vendor_id")
        phys_id = kv.get("physical id")
        core_id = kv.get("core id")
        if phys_id is not None and core_id is not None:
            physical.add((phys_id, core_id))
        if cpu_mhz is None and kv.get("cpu MHz"):
            try:
                cpu_mhz = float(kv["cpu MHz"])
            except ValueError:
                pass

    return CpuInfo(
        model_name=model_name,
        vendor_id=vendor_id,
        physical_cores=len(physical) if physical else None,
        logical_cores=logical,
        cpu_mhz=cpu_mhz,
    )


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse /proc/meminfo into raw values keyed by field name.

    Values keep the unit reported by the kernel (usually kB), which the
    caller knows how to interpret per-field (e.g. ``HugePages_Total`` is
    a count, not kB).
    """
    out: dict[str, int] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, rest = line.split(":", 1)
        match = re.match(r"^\s*(-?\d+)\s*[A-Za-z]*\s*$", rest)
        if not match:
            continue
        out[key.strip()] = int(match.group(1))
    return out


def parse_loadavg(text: str) -> LoadAvg:
    parts = text.split()
    if len(parts) < 4:
        raise ValueError(f"unexpected loadavg format: {text!r}")
    running_total = parts[3].split("/")
    return LoadAvg(
        load_1=float(parts[0]),
        load_5=float(parts[1]),
        load_15=float(parts[2]),
        running_tasks=int(running_total[0]) if running_total else 0,
        total_tasks=int(running_total[1]) if len(running_total) > 1 else 0,
        last_pid=int(parts[4]) if len(parts) > 4 else 0,
    )


def parse_uptime(text: str) -> Uptime:
    parts = text.split()
    if len(parts) < 2:
        raise ValueError(f"unexpected uptime format: {text!r}")
    return Uptime(uptime_seconds=float(parts[0]), idle_seconds=float(parts[1]))


def parse_diskstats(text: str) -> list[DiskCounters]:
    out: list[DiskCounters] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 13:
            continue
        try:
            major, minor = int(parts[0]), int(parts[1])
            nums = [int(p) for p in parts[3:]]
        except ValueError:
            continue
        if len(nums) < 11:
            continue
        out.append(
            DiskCounters(
                name=parts[2],
                major=major,
                minor=minor,
                reads_completed=nums[0],
                reads_merged=nums[1],
                sectors_read=nums[2],
                read_time_ms=nums[3],
                writes_completed=nums[4],
                writes_merged=nums[5],
                sectors_written=nums[6],
                write_time_ms=nums[7],
                io_in_progress_ticks=nums[8],
                time_in_queue_ms=nums[9],
                weighted_time_in_queue_ms=nums[10] if len(nums) > 10 else 0,
            )
        )
    return out


def parse_netdev(text: str) -> list[NetInterfaceCounters]:
    out: list[NetInterfaceCounters] = []
    for line in text.splitlines():
        line = line.strip()
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        name = name.strip()
        if not name:
            continue
        parts = rest.split()
        if len(parts) < 16:
            continue
        try:
            v = [int(p) for p in parts[:16]]
        except ValueError:
            continue
        out.append(
            NetInterfaceCounters(
                name=name,
                rx_bytes=v[0],
                rx_packets=v[1],
                rx_errs=v[2],
                rx_drop=v[3],
                rx_fifo=v[4],
                rx_frame=v[5],
                rx_compressed=v[6],
                rx_multicast=v[7],
                tx_bytes=v[8],
                tx_packets=v[9],
                tx_errs=v[10],
                tx_drop=v[11],
                tx_fifo=v[12],
                tx_colls=v[13],
                tx_carrier=v[14],
                tx_compressed=v[15],
            )
        )
    return out
