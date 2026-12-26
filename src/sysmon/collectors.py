"""Stateful collectors: read /proc and keep the latest computed result.

The background sampler (see api.py) calls :meth:`Collector.sample` once
per second. Endpoints then only read the stored snapshots — they never
read /proc or compute deltas themselves.

CPU percentages and network rates are computed from the delta between the
two most recent samples, so the very first measurement reports cumulative
values only (percentages and rates are ``null``). Memory, disks and
system counters are stateless: endpoints read them from /proc live.
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict
from pathlib import Path

from . import parsers
from .models import DockerOverviewResponse
from .utils import format_uptime, utcnow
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


class Collector:
    """Keeps the last CPU/network snapshot; reads /proc for the rest."""

    def __init__(self, proc_root: str | Path = "/proc"):
        self.proc_root = Path(proc_root)
        self._lock = threading.Lock()
        self._cpu_prev: tuple[float, CpuTimes, dict[int, CpuTimes]] | None = None
        self._net_prev: tuple[float, dict[str, tuple[int, int]]] | None = None
        self._latest_cpu: CpuResponse | None = None
        self._latest_net: list[NetInterfaceResponse] | None = None

    def _read(self, name: str) -> str:
        return (self.proc_root / name).read_text(encoding="utf-8")

    # -- Measurement (called by the background loop only) ───────────────

    def sample(self) -> None:
        """Read CPU and network counters, compute deltas, store the result.

        Raises on /proc errors so the caller can keep the loop alive; the
        last good snapshot is left in place.
        """
        parsed = parsers.parse_stat(self._read("stat"))
        if parsed.overall is None:
            raise RuntimeError("no overall CPU line in /proc/stat")
        info = parsers.parse_cpuinfo(self._read("cpuinfo"))
        net_counters = parsers.parse_netdev(self._read("net/dev"))
        now = time.time()

        with self._lock:
            # -- CPU
            usage: float | None = None
            cores: list[CpuCoreResponse] = []
            prev = self._cpu_prev
            if prev is not None:
                usage = busy_percent(CpuTimes.diff(parsed.overall, prev[1]))
            for idx in sorted(parsed.cores):
                times = parsed.cores[idx]
                core_usage: float | None = None
                if prev is not None:
                    prev_core = prev[2].get(idx)
                    if prev_core is not None:
                        core_usage = busy_percent(CpuTimes.diff(times, prev_core))
                cores.append(CpuCoreResponse(index=idx, usage_percent=core_usage, total=times))
            cpu_snapshot = CpuResponse(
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

            # -- Network
            net_snapshot: list[NetInterfaceResponse] = []
            prev_net = self._net_prev
            for c in net_counters:
                rx_rate: float | None = None
                tx_rate: float | None = None
                if prev_net is not None:
                    prev_entry = prev_net[1].get(c.name)
                    if prev_entry is not None:
                        elapsed = now - prev_net[0]
                        if elapsed > 0 and c.rx_bytes >= prev_entry[0] and c.tx_bytes >= prev_entry[1]:
                            rx_rate = round((c.rx_bytes - prev_entry[0]) / elapsed, 2)
                            tx_rate = round((c.tx_bytes - prev_entry[1]) / elapsed, 2)
                net_snapshot.append(
                    NetInterfaceResponse(
                        **asdict(c),
                        rx_bytes_per_sec=rx_rate,
                        tx_bytes_per_sec=tx_rate,
                    )
                )

            self._cpu_prev = (now, parsed.overall, dict(parsed.cores))
            self._net_prev = (now, {c.name: (c.rx_bytes, c.tx_bytes) for c in net_counters})
            self._latest_cpu = cpu_snapshot
            self._latest_net = net_snapshot

    # -- Snapshot accessors for endpoints ────────────────────────────────

    def cpu(self) -> CpuResponse:
        with self._lock:
            if self._latest_cpu is None:
                raise RuntimeError("no CPU sample yet")
            return self._latest_cpu

    def network(self) -> list[NetInterfaceResponse]:
        with self._lock:
            if self._latest_net is None:
                raise RuntimeError("no network sample yet")
            return self._latest_net

    # -- Stateless reads (endpoints serve these live) ─────────────────────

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

    def disks(self) -> list[DiskStatResponse]:
        counters = parsers.parse_diskstats(self._read("diskstats"))
        return [DiskStatResponse(**asdict(c)) for c in counters]

    def system(self) -> SystemResponse:
        load = parsers.parse_loadavg(self._read("loadavg"))
        uptime = parsers.parse_uptime(self._read("uptime"))
        stat = parsers.parse_stat(self._read("stat"))

        return SystemResponse(
            timestamp=utcnow(),
            uptime_seconds=uptime.uptime_seconds,
            uptime_formatted=format_uptime(uptime.uptime_seconds),
            load_1=load.load_1,
            load_5=load.load_5,
            load_15=load.load_15,
            last_pid=load.last_pid,
            running_tasks=stat.procs_running,
            blocked_tasks=stat.procs_blocked,
            total_tasks=load.total_tasks,
        )

    # -- Overview: deltas from the snapshot, the rest read live ───────────

    def overview(self, docker: DockerOverviewResponse | None = None) -> OverviewResponse:
        """Assemble the full snapshot.

        The ``docker`` section comes from a different data source (the
        docker-socket-proxy) and is passed in by the caller; when absent
        (e.g. in tests without a docker collector) it stays ``None``.
        """
        return OverviewResponse(
            timestamp=utcnow(),
            cpu=self.cpu(),
            memory=self.memory(),
            system=self.system(),
            disks=self.disks(),
            network=self.network(),
            docker=docker,
        )
