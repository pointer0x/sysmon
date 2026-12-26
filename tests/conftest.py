"""Shared test helpers: a fake /proc tree for collector/API tests."""
from pathlib import Path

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
    lo: 1000   10    0    0    0     0          0         0  1000   10    0    0    0     0       0          0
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