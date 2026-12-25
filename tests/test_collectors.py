"""Tests for the stateful collector, the sampler and the API, using a temporary fake /proc."""
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sysmon.api import create_app
from sysmon.collectors import Collector

STAT_V1 = """\
cpu  1000 0 0 9000 0 0 0 0 0 0
cpu0 100 0 0 900 0 0 0 0 0 0
cpu1 100 0 0 900 0 0 0 0 0 0
procs_running 1
procs_blocked 0
"""

STAT_V2 = """\
cpu  2000 0 0 10000 0 0 0 0 0 0
cpu0 200 0 0 1000 0 0 0 0 0 0
cpu1 200 0 0 1000 0 0 0 0 0 0
procs_running 2
procs_blocked 1
"""

CPUINFO = """\
processor\t: 0
vendor_id\t: GenuineIntel
model name\t: Test CPU
cpu MHz\t\t: 3000.0
physical id\t: 0
core id\t\t: 0
siblings\t: 2

processor\t: 1
vendor_id\t: GenuineIntel
model name\t: Test CPU
cpu MHz\t\t: 3000.0
physical id\t: 0
core id\t\t: 0
siblings\t: 2
"""

MEMINFO = """\
MemTotal:       1000000 kB
MemFree:         200000 kB
MemAvailable:    500000 kB
Buffers:          100000 kB
Cached:          300000 kB
SwapTotal:       2000000 kB
SwapFree:        1900000 kB
"""

LOADAVG = "0.50 0.40 0.30 2/100 1234\n"
UPTIME = "120.0 60.0\n"

DISKSTATS = """\
259       0 nvme0n1 100 10 1000 5 200 20 2000 10 0 50 75 0 0 0 0 25 35
"""

NETDEV_V1 = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 1000   10    0    0    0     0          0         0  1000   10    0    0    0     0       0          0
 wlan0: 500   5    0    0    0     0          0         0 300   3    0    0    0     0       0          0
"""

NETDEV_V2 = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 1000   10    0    0    0     0          0         0 1000   10    0    0    0     0       0          0
 wlan0: 1500   10    0    0    0     0          0         0 600   7    0    0    0     0       0          0
"""


def write_fake_proc(root: Path, stat: str = STAT_V1, netdev: str = NETDEV_V1) -> None:
    (root / "stat").write_text(stat)
    (root / "cpuinfo").write_text(CPUINFO)
    (root / "meminfo").write_text(MEMINFO)
    (root / "loadavg").write_text(LOADAVG)
    (root / "uptime").write_text(UPTIME)
    (root / "diskstats").write_text(DISKSTATS)
    (root / "net").mkdir(parents=True, exist_ok=True)
    (root / "net" / "dev").write_text(netdev)


@pytest.fixture
def proc_dir(tmp_path):
    write_fake_proc(tmp_path)
    return tmp_path


def test_cpu_first_sample_has_no_usage(proc_dir):
    collector = Collector(proc_dir)
    with pytest.raises(RuntimeError):
        collector.cpu()  # no sample taken yet

    collector.sample()
    result = collector.cpu()
    assert result.usage_percent is None
    assert result.logical_cores == 2
    assert result.physical_cores == 1
    assert result.model_name == "Test CPU"
    assert result.total.total == 10000
    assert [c.index for c in result.cores] == [0, 1]
    assert all(c.usage_percent is None for c in result.cores)


def test_cpu_usage_from_delta(proc_dir):
    collector = Collector(proc_dir)
    collector.sample()
    # bump the counters, then re-read: delta is now measurable
    (proc_dir / "stat").write_text(STAT_V2)
    collector.sample()

    result = collector.cpu()
    # delta: total 2000 (1000 user + 1000 idle), busy = 1000 -> 50%
    assert result.usage_percent == 50.0
    # cpu0 delta: 100 user, 100 idle -> 50%
    assert result.cores[0].usage_percent == 50.0
    # cpu1 delta: 100 user, 100 idle -> 50%
    assert result.cores[1].usage_percent == 50.0


def test_network_rates_after_second_sample(proc_dir):
    collector = Collector(proc_dir)
    collector.sample()
    assert all(iface.rx_bytes_per_sec is None for iface in collector.network())

    time.sleep(0.01)
    (proc_dir / "net" / "dev").write_text(NETDEV_V2)
    collector.sample()

    second = collector.network()
    by_name = {iface.name: iface for iface in second}
    # wlan0 received 1000->1500 bytes and 300->600 tx bytes
    assert by_name["wlan0"].rx_bytes_per_sec is not None
    assert by_name["wlan0"].rx_bytes_per_sec > 0
    # lo unchanged -> 0 rate
    assert by_name["lo"].rx_bytes_per_sec == 0


def test_requests_do_not_change_the_result(proc_dir):
    """Two consecutive requests serve the stored snapshot; they don't shift the window."""
    collector = Collector(proc_dir)
    app = create_app(proc_dir, collector=collector)
    client = TestClient(app)

    collector.sample()
    (proc_dir / "stat").write_text(STAT_V2)
    collector.sample()

    first = client.get("/api/v1/cpu").json()
    second = client.get("/api/v1/cpu").json()
    assert first == second
    assert first["usage_percent"] == 50.0

    first = client.get("/api/v1/network").json()
    second = client.get("/api/v1/network").json()
    assert first == second


def test_failed_sample_keeps_the_last_good_snapshot(proc_dir):
    collector = Collector(proc_dir)
    collector.sample()
    good = collector.cpu()

    # sabotage /proc, then try to sample again
    (proc_dir / "stat").write_text("not a cpu line:\n")
    with pytest.raises(RuntimeError):
        collector.sample()

    assert collector.cpu() is good


def test_lifespan_serves_first_sample_immediately(proc_dir):
    """The lifespan's initial sample runs before serving, so the endpoint works at startup."""
    app = create_app(proc_dir)
    with TestClient(app) as client:
        resp = client.get("/api/v1/cpu")
        assert resp.status_code == 200
        # first measurement only: usage is still null
        assert resp.json()["usage_percent"] is None
        resp = client.get("/api/v1/network")
        assert resp.status_code == 200
        assert all(iface["rx_bytes_per_sec"] is None for iface in resp.json())


def test_memory(proc_dir):
    collector = Collector(proc_dir)
    memory = collector.memory()
    assert memory.total_bytes == 1000000 * 1024
    assert memory.available_bytes == 500000 * 1024
    assert memory.used_bytes == 500000 * 1024
    assert memory.used_percent == 50.0
    assert memory.swap_total_bytes == 2000000 * 1024
    assert memory.swap_free_bytes == 1900000 * 1024
    assert memory.swap_used_bytes == 100000 * 1024


def test_disks(proc_dir):
    collector = Collector(proc_dir)
    disks = collector.disks()
    assert len(disks) == 1
    assert disks[0].name == "nvme0n1"
    assert disks[0].reads_completed == 100
    assert disks[0].sectors_written == 2000
    assert disks[0].time_in_queue_ms == 50


def test_system(proc_dir):
    collector = Collector(proc_dir)
    system = collector.system()
    assert system.load_1 == 0.50
    assert system.load_15 == 0.30
    assert system.running_tasks == 1
    assert system.blocked_tasks == 0
    assert system.total_tasks == 100
    assert system.uptime_seconds == 120.0
    assert system.uptime_formatted == "0d 00:02:00"


def test_api_endpoints(proc_dir):
    collector = Collector(proc_dir)
    app = create_app(proc_dir, collector=collector)
    client = TestClient(app)

    collector.sample()

    assert client.get("/health").status_code == 200

    root = client.get("/").json()
    assert root["service"] == "sysmon"
    assert root["proc_root"] == str(proc_dir)

    cpu = client.get("/api/v1/cpu").json()
    assert cpu["logical_cores"] == 2
    assert cpu["total"]["user"] == 1000

    memory = client.get("/api/v1/memory").json()
    assert memory["total_bytes"] == 1000000 * 1024

    disks = client.get("/api/v1/disks").json()
    assert disks[0]["name"] == "nvme0n1"

    network = client.get("/api/v1/network").json()
    assert network[0]["name"] == "lo"

    system = client.get("/api/v1/system").json()
    assert system["load_1"] == 0.50

    overview = client.get("/api/v1/overview").json()
    assert overview["cpu"]["total"]["total"] == 10000
    assert overview["memory"]["used_bytes"] == 500000 * 1024
    assert overview["system"]["uptime_formatted"] == "0d 00:02:00"
    assert overview["disks"][0]["name"] == "nvme0n1"
    assert len(overview["network"]) == 2


def test_health_fails_without_proc(tmp_path):
    app = create_app(tmp_path / "nonexistent")
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 503
