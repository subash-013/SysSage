"""Shared constants: topics, severities and the metrics_1m column catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Topic(StrEnum):
    CPU = "cpu"
    MEMORY = "memory"
    DISK = "disk"
    NETWORK = "network"
    SERVICES = "services"
    KERNEL = "kernel"
    PROCESS = "process"
    SECURITY = "security"
    ALL = "all"


REAL_TOPICS: tuple[Topic, ...] = tuple(topic for topic in Topic if topic is not Topic.ALL)

SEVERITIES: tuple[str, ...] = ("info", "warning", "error", "critical")
SEVERITY_RANK: dict[str, int] = {name: rank for rank, name in enumerate(SEVERITIES)}
NOTABLE_SEVERITIES: tuple[str, ...] = ("warning", "error", "critical")


@dataclass(frozen=True)
class MetricDef:
    """One logical metric: where to read its average and its worst-case value."""

    key: str
    label: str
    topic: Topic
    unit: str
    peak_col: str
    avg_col: str | None = None
    lower_is_worse: bool = False


METRIC_DEFS: tuple[MetricDef, ...] = (
    MetricDef("cpu_pct", "cpu", Topic.CPU, "%", "cpu_pct_max", "cpu_pct_avg"),
    MetricDef("load1", "load1", Topic.CPU, "", "load1_max", "load1_avg"),
    MetricDef("psi_cpu_some", "cpu pressure", Topic.CPU, "", "psi_cpu_some_max"),
    MetricDef(
        "mem_used_pct", "mem used", Topic.MEMORY, "%", "mem_used_pct_max", "mem_used_pct_avg"
    ),
    MetricDef(
        "mem_avail_mb",
        "mem available",
        Topic.MEMORY,
        " MB",
        "mem_avail_mb_min",
        lower_is_worse=True,
    ),
    MetricDef("swap_used_mb", "swap used", Topic.MEMORY, " MB", "swap_used_mb_max"),
    MetricDef("psi_mem_some", "mem pressure(some)", Topic.MEMORY, "", "psi_mem_some_max"),
    MetricDef("psi_mem_full", "mem pressure(full)", Topic.MEMORY, "", "psi_mem_full_max"),
    MetricDef(
        "disk_read", "disk read", Topic.DISK, " KB/s", "disk_read_kbps_max", "disk_read_kbps_avg"
    ),
    MetricDef(
        "disk_write",
        "disk write",
        Topic.DISK,
        " KB/s",
        "disk_write_kbps_max",
        "disk_write_kbps_avg",
    ),
    MetricDef("disk_util", "disk util", Topic.DISK, "%", "disk_util_pct_max"),
    MetricDef("disk_used", "disk used", Topic.DISK, "%", "disk_used_pct_max"),
    MetricDef("psi_io_some", "io pressure(some)", Topic.DISK, "", "psi_io_some_max"),
    MetricDef("psi_io_full", "io pressure(full)", Topic.DISK, "", "psi_io_full_max"),
    MetricDef("net_rx", "net rx", Topic.NETWORK, " KB/s", "net_rx_kbps_max", "net_rx_kbps_avg"),
    MetricDef("net_tx", "net tx", Topic.NETWORK, " KB/s", "net_tx_kbps_max", "net_tx_kbps_avg"),
    MetricDef("net_errdrop", "net errors+drops", Topic.NETWORK, "", "net_errdrop_total"),
)

# Every numeric metrics_1m column that the repository / tools may select (whitelist).
METRIC_COLUMNS: frozenset[str] = frozenset(
    col for metric in METRIC_DEFS for col in (metric.peak_col, metric.avg_col) if col is not None
)

PROCESS_TOPICS: frozenset[Topic] = frozenset({Topic.PROCESS, Topic.CPU, Topic.MEMORY})
