"""Unit tests for the /proc parsers."""
import pytest

from sysmon.parsers import (
    parse_cpuinfo,
    parse_diskstats,
    parse_loadavg,
    parse_meminfo,
    parse_netdev,
    parse_stat,
    parse_uptime,
)

SAMPLE_STAT = """\
cpu  622322 1311 168114 29057863 21289 62014 20960 0 0 0
cpu0 109570 254 31876 1945294 2365 35691 7298 0 0 0
cpu1 60627 56 12893 2062312 1238 2925 1618 0 0 0
intr 106525868 0 49868 0 0 0 0 0 0
ctxt 103675324
btime 1798030210
procs_running 2
procs_blocked 0
"""

SAMPLE_CPUINFO = """\
processor\t: 0
vendor_id\t: GenuineIntel
model name\t: Intel(R) Core(TM) Ultra 5 125U
cpu MHz\t\t: 4301.554
physical id\t: 0
core id\t\t: 8
siblings\t: 14
cpu cores\t: 12

processor\t: 1
vendor_id\t: GenuineIntel
model name\t: Intel(R) Core(TM) Ultra 5 125U
cpu MHz\t\t: 4312.101
physical id\t: 0
core id\t\t: 8
siblings\t: 14
cpu cores\t: 12
"""

SAMPLE_MEMINFO = """\
MemTotal:       15851536 kB
MemFree:         7219664 kB
MemAvailable:   10928760 kB
Buffers:          263288 kB
Cached:          4279092 kB
Active(anon):    2988104 kB
SwapTotal:      26800120 kB
SwapFree:       26800112 kB
HugePages_Total:       0
Hugepagesize:       2048 kB
"""

SAMPLE_LOADOV = "0.18 0.22 0.34 2/1197 226629\n"
SAMPLE_UPTIME = "80303.72 286741.56\n"
SAMPLE_DISKSTATS = """\
 259       0 nvme0n1 95879 43509 7948203 46072 189269 175555 15225205 629599 0 244702 719541 0 0 0 0 18575 43869
 253       0 zram0 109 0 4120 1 1 0 8 0 0 1 1 0 0 0 0 0 0
"""
SAMPLE_NETDEV = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 2563827   16315    0    0    0     0          0         0  2563827   16315    0    0    0     0       0          0
 wlan0: 1619317523 1394289    0    0    0     0          0         0 86210610  445252    0   82    0     0       0          0
"""


def test_parse_stat_overall_and_cores():
    parsed = parse_stat(SAMPLE_STAT)
    assert parsed.overall is not None
    assert parsed.overall.user == 622322
    assert parsed.overall.idle == 29057863
    assert parsed.overall.total == 622322 + 1311 + 168114 + 29057863 + 21289 + 62014 + 20960
    assert set(parsed.cores) == {0, 1}
    assert parsed.cores[0].user == 109570
    assert parsed.procs_running == 2
    assert parsed.procs_blocked == 0


def test_parse_cpuinfo():
    info = parse_cpuinfo(SAMPLE_CPUINFO)
    assert info.logical_cores == 2
    assert info.physical_cores == 1
    assert info.model_name == "Intel(R) Core(TM) Ultra 5 125U"
    assert info.vendor_id == "GenuineIntel"
    assert info.cpu_mhz == 4301.554


def test_parse_meminfo():
    values = parse_meminfo(SAMPLE_MEMINFO)
    assert values["MemTotal"] == 15851536
    assert values["MemFree"] == 7219664
    assert values["MemAvailable"] == 10928760
    assert values["Buffers"] == 263288
    assert values["Cached"] == 4279092
    assert values["SwapTotal"] == 26800120
    assert values["SwapFree"] == 26800112
    assert values["Active(anon)"] == 2988104
    assert values["HugePages_Total"] == 0


def test_parse_loadavg():
    load = parse_loadavg(SAMPLE_LOADOV)
    assert load.load_1 == 0.18
    assert load.load_5 == 0.22
    assert load.load_15 == 0.34
    assert load.running_tasks == 2
    assert load.total_tasks == 1197
    assert load.last_pid == 226629


def test_parse_uptime():
    uptime = parse_uptime(SAMPLE_UPTIME)
    assert uptime.uptime_seconds == pytest.approx(80303.72)
    assert uptime.idle_seconds == pytest.approx(286741.56)


def test_parse_diskstats():
    disks = parse_diskstats(SAMPLE_DISKSTATS)
    by_name = {d.name: d for d in disks}
    nvme = by_name["nvme0n1"]
    assert nvme.major == 259
    assert nvme.minor == 0
    assert nvme.reads_completed == 95879
    assert nvme.writes_completed == 189269
    assert nvme.sectors_written == 15225205
    assert nvme.write_time_ms == 629599
    assert nvme.time_in_queue_ms == 244702
    assert nvme.weighted_time_in_queue_ms == 719541
    assert by_name["zram0"].reads_completed == 109


def test_parse_netdev():
    ifaces = parse_netdev(SAMPLE_NETDEV)
    by_name = {i.name: i for i in ifaces}
    lo = by_name["lo"]
    assert lo.rx_bytes == 2563827
    assert lo.tx_bytes == 2563827
    assert lo.rx_errs == 0
    wlan = by_name["wlan0"]
    assert wlan.rx_packets == 1394289
    assert wlan.tx_drop == 82


def test_total_excludes_guest_and_guest_nice_double_count():
    """Kernel already counts guest/guest_nice inside user/nice."""
    from sysmon.models import CpuTimes, busy_percent

    times = CpuTimes(
        user=50, nice=0, system=0, idle=50,
        iowait=0, irq=0, softirq=0, steal=0,
        guest=50, guest_nice=0,
    )
    assert times.total == 100
    delta = CpuTimes.diff(times, CpuTimes())
    assert busy_percent(delta) == 50.0
