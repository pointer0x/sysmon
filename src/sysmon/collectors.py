"""Stateful collectors: read /proc and compute deltas / rates.

A :class:`Collector` is meant to be a singleton per process (shared by
the FastAPI endpoints). It keeps the previous sample in memory so the
first request can only report cumulative values; percentages and rates
are computed from the delta between successive requests.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import parsers
from .models import (
    CpuCoreResponse,
    CpuResponse,
    DiskStatResponse,
    MemoryResponse,
    NetInterfaceResponse,
    OverviewResponse,
    SystemResponse,
    CpuTimes,
    busy_percent,
)

KB = 1024


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def format_uptime(seconds: float) -> str:
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"


class Collector:
    def __init__(self, proc_root: str | Path = "/proc"):
        self.proc_root = Path(proc_root)
        self._lock = threading.Lock()
        self._cpu_prev: tuple[float, CpuTimes] | None = None
        self._core_prev: dict[int, tuple[float, CpuTimes]] = {}
        self._net_prev: dict[str, tuple[float, int, int]] = {}

    def _read(self, name: str) -> str:
        return (self.proc_root / name).read_text(encoding="utf-8")

    # -- CPU -------------------------------------------------------------

    def cpu(self) -> CpuResponse:
        parsed = parsers.parse_stat(self._read("stat"))
        info = parsers.parse_cpuinfo(self._read("cpuinfo"))
        now = time.time()

        if parsed.overall is None:
            raise RuntimeError("no overall CPU line in /proc/stat")

        with self._lock:
            prev = self._cpu_prev
            usage: float | None = None
            if prev is not None:
                delta = CpuTimes.diff(parsed.overall, prev[1])
                usage = busy_percent(delta)
            self._cpu_prev = (now, parsed.overall)

            cores: list[CpuCoreResponse] = []
            for idx in sorted(parsed.cores):
                times = parsed.cores[idx]
                core_prev = self._core_prev.get(idx)
                core_usage: float | None = None
                if core_prev is not None:
                    core_usage = busy_percent(CpuTimes.diff(times, core_prev[1]))
                cores.append(CpuCoreResponse(index=idx, usage_percent=core_usage, total=times))
                self._core_prev[idx] = (now, times)

            # drop per-core entries that no longer exist
            for idx in [i for i in self._core_prev if i not in parsed.cores]:
                del self._core_prev[idx]

        return CpuResponse(
            timestamp=utcnow(),
            model_name=info.model_name,
            vendor_id=info.vendor_id,
            physical_cores=info.physical_cores,
            logical_cores=info.logical_cores,
            cpu_mhz=info.cpu_mhz,
            total=parsed.overall,
            usage_percent=usage,
            cores=cores,
        )

    # -- Memory ------------------------------------------------------------

    def memory(self) -> MemoryResponse:
        values = parsers.parse_meminfo(self._read("meminfo"))

        def kb(key: str) -> int:
            return values.get(key, 0) * KB

        total = kb("MemTotal")
        free = kb("MemFree")
        available = kb("MemAvailable") or free
        buffers = kb("Buffers")
        cached = kb("Cached")
        swap_total = kb("SwapTotal")
        swap_free = kb("SwapFree")

        used = max(0, total - available)
        swap_used = max(0, swap_total - swap_free)

        return MemoryResponse(
            timestamp=utcnow(),
            total_bytes=total,
            used_bytes=used,
            free_bytes=free,
            available_bytes=available,
            used_percent=round(100.0 * used / total, 2) if total else 0.0,
            buffers_bytes=buffers,
            cached_bytes=cached,
            swap_total_bytes=swap_total,
            swap_free_bytes=swap_free,
            swap_used_bytes=swap_used,
            swap_used_percent=round(100.0 * swap_used / swap_total, 2) if swap_total else 0.0,
        )

    # -- Disks --------------------------------------------------------------

    def disks(self) -> list[DiskStatResponse]:
        counters = parsers.parse_diskstats(self._read("diskstats"))
        return [
            DiskStatResponse(
                name=c.name,
                major=c.major,
                minor=c.minor,
                reads_completed=c.reads_completed,
                writes_completed=c.writes_completed,
                reads_merged=c.reads_merged,
                writes_merged=c.writes_merged,
                sectors_read=c.sectors_read,
                sectors_written=c.sectors_written,
                read_time_ms=c.ms_reading,
                write_time_ms=c.ms_writing,
                io_in_progress_ticks=c.io_in_progress_ticks,
                time_in_queue_ms=c.time_in_queue_ms,
                weighted_time_in_queue_ms=c.weighted_time_in_queue_ms,
            )
            for c in counters
        ]

    # -- Network -----------------------------------------------------------

    def network(self) -> list[NetInterfaceResponse]:
        counters = parsers.parse_netdev(self._read("net/dev"))
        now = time.time()

        with self._lock:
            out: list[NetInterfaceResponse] = []
            for c in counters:
                prev = self._net_prev.get(c.name)
                rx_rate: float | None = None
                tx_rate: float | None = None
                if prev is not None:
                    prev_ts, prev_rx, prev_tx = prev
                    elapsed = now - prev_ts
                    if elapsed > 0 and c.rx_bytes >= prev_rx and c.tx_bytes >= prev_tx:
                        rx_rate = round((c.rx_bytes - prev_rx) / elapsed, 2)
                        tx_rate = round((c.tx_bytes - prev_tx) / elapsed, 2)

                out.append(
                    NetInterfaceResponse(
                        name=c.name,
                        rx_bytes=c.rx_bytes,
                        rx_packets=c.rx_packets,
                        rx_errs=c.rx_errs,
                        rx_drop=c.rx_drop,
                        rx_fifo=c.rx_fifo,
                        rx_frame=c.rx_frame,
                        rx_compressed=c.rx_compressed,
                        rx_multicast=c.rx_multicast,
                        tx_bytes=c.tx_bytes,
                        tx_packets=c.tx_packets,
                        tx_errs=c.tx_errs,
                        tx_drop=c.tx_drop,
                        tx_fifo=c.tx_fifo,
                        tx_colls=c.tx_colls,
                        tx_carrier=c.tx_carrier,
                        tx_compressed=c.tx_compressed,
                        rx_bytes_per_sec=rx_rate,
                        tx_bytes_per_sec=tx_rate,
                    )
                )
            self._net_prev = {c.name: (now, c.rx_bytes, c.tx_bytes) for c in counters}
        return out

    # -- System -------------------------------------------------------------

    def system(self) -> SystemResponse:
        load = parsers.parse_loadavg(self._read("loadavg"))
        uptime = parsers.parse_uptime(self._read("uptime"))
        stat_text = self._read("stat")
        procs_running = None
        procs_blocked = None
        for line in stat_text.splitlines():
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "procs_running" and len(parts) == 2:
                try:
                    procs_running = int(parts[1])
                except ValueError:
                    pass
            elif parts[0] == "procs_blocked" and len(parts) == 2:
                try:
                    procs_blocked = int(parts[1])
                except ValueError:
                    pass

        return SystemResponse(
            timestamp=utcnow(),
            uptime_seconds=uptime.uptime_seconds,
            uptime_formatted=format_uptime(uptime.uptime_seconds),
            load_1=load.load_1,
            load_5=load.load_5,
            load_15=load.load_15,
            last_pid=load.last_pid,
            running_processes=procs_running,
            blocked_processes=procs_blocked,
            total_processes=load.total_procs,
        )

    # -- Overview -------------------------------------------------------------

    def overview(self) -> OverviewResponse:
        return OverviewResponse(
            timestamp=utcnow(),
            cpu=self.cpu(),
            memory=self.memory(),
            system=self.system(),
            disks=self.disks(),
            network=self.network(),
        )
