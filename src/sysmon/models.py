"""Pydantic schemas for the /proc-based monitor.

These are the API response models. Parsing happens in ``parsers`` and
state/delta computation in ``collectors``.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, computed_field


class CpuTimes(BaseModel):
    """Cumulative CPU jiffies reported by /proc/stat."""

    user: int = 0
    nice: int = 0
    system: int = 0
    idle: int = 0
    iowait: int = 0
    irq: int = 0
    softirq: int = 0
    steal: int = 0
    guest: int = 0
    guest_nice: int = 0

    @computed_field
    def total(self) -> int:
        # The kernel already includes guest and guest_nice inside user and
        # nice respectively, so adding them here would double-count them.
        return (
            self.user
            + self.nice
            + self.system
            + self.idle
            + self.iowait
            + self.irq
            + self.softirq
            + self.steal
        )

    @computed_field
    def busy(self) -> int:
        """Time not spent idle (and not waiting on I/O)."""
        return self.total - (self.idle + self.iowait)

    @classmethod
    def diff(cls, current: "CpuTimes", previous: "CpuTimes") -> "CpuTimes":
        """Absolute difference between two cumulative readings, clamped at 0."""
        return cls(
            user=max(0, current.user - previous.user),
            nice=max(0, current.nice - previous.nice),
            system=max(0, current.system - previous.system),
            idle=max(0, current.idle - previous.idle),
            iowait=max(0, current.iowait - previous.iowait),
            irq=max(0, current.irq - previous.irq),
            softirq=max(0, current.softirq - previous.softirq),
            steal=max(0, current.steal - previous.steal),
            guest=max(0, current.guest - previous.guest),
            guest_nice=max(0, current.guest_nice - previous.guest_nice),
        )


def busy_percent(delta: CpuTimes) -> float | None:
    """Percent of the interval spent non-idle, or None when undefined."""
    if delta.total <= 0:
        return None
    return round(100.0 * delta.busy / delta.total, 2)


class CpuCoreResponse(BaseModel):
    index: int
    usage_percent: float | None
    total: CpuTimes


class CpuResponse(BaseModel):
    timestamp: datetime
    model_name: str | None
    vendor_id: str | None
    physical_cores: int | None
    logical_cores: int
    cpu_mhz: float | None
    total: CpuTimes
    usage_percent: float | None
    cores: list[CpuCoreResponse]


class MemoryResponse(BaseModel):
    timestamp: datetime
    total_bytes: int
    used_bytes: int
    free_bytes: int
    available_bytes: int
    used_percent: float
    buffers_bytes: int
    cached_bytes: int
    swap_total_bytes: int
    swap_free_bytes: int
    swap_used_bytes: int
    swap_used_percent: float


class DiskStatResponse(BaseModel):
    name: str
    major: int
    minor: int
    reads_completed: int
    writes_completed: int
    reads_merged: int
    writes_merged: int
    sectors_read: int
    sectors_written: int
    read_time_ms: int
    write_time_ms: int
    io_in_progress_ticks: int
    time_in_queue_ms: int
    weighted_time_in_queue_ms: int


class NetInterfaceResponse(BaseModel):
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
    rx_bytes_per_sec: float | None
    tx_bytes_per_sec: float | None


class PortResponse(BaseModel):
    """A published port mapping of a container."""

    container_port: str | int | None = None
    host_ip: str = ""
    host_port: str = ""
    type: str = ""


class ContainerResponse(BaseModel):
    """One container as reported by the Docker Engine API."""

    id: str
    short_id: str
    name: str
    image: str
    status: str
    state: str
    created: int
    uptime_seconds: float | None
    restart_count: int
    ports: list[PortResponse]
    labels: dict[str, str] = Field(default_factory=dict)


class DockerOverviewResponse(BaseModel):
    """Result of a live Docker daemon query.

    Daemon/proxy errors never fail the endpoint: they are reported as
    ``available=false`` with an ``error`` message instead.
    """

    timestamp: datetime
    available: bool
    error: str | None = None
    containers: list[ContainerResponse] = Field(default_factory=list)
    total: int = 0
    running_count: int = 0


class SystemResponse(BaseModel):
    """System-level counters from /proc (all process-related fields are
    *tasks*, i.e. threads — /proc/loadavg and /proc/stat count threads,
    not userspace processes)."""

    timestamp: datetime
    uptime_seconds: float
    uptime_formatted: str
    load_1: float
    load_5: float
    load_15: float
    last_pid: int
    running_tasks: int | None
    blocked_tasks: int | None
    total_tasks: int | None


class OverviewResponse(BaseModel):
    timestamp: datetime
    cpu: CpuResponse
    memory: MemoryResponse
    system: SystemResponse
    disks: list[DiskStatResponse]
    network: list[NetInterfaceResponse]
    docker: DockerOverviewResponse | None = None


class RootResponse(BaseModel):
    service: str
    version: str
    proc_root: str
    docs: str
    endpoints: list[str]
