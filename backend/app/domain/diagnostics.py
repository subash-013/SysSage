"""Whitelisted historical diagnostic categories and numeric JSON paths."""

from __future__ import annotations

import re

DIAGNOSTIC_TOPICS = {
    "cpu_modes": "cpu",
    "vm": "memory",
    "disk_device": "disk",
    "filesystem": "disk",
    "interface": "network",
    "tcp_snmp": "network",
    "tcp_netstat": "network",
    "process_detail": "process",
    "file_handles": "kernel",
    "cgroup": "kernel",
    "temperature": "kernel",
    "hardware_errors": "kernel",
    "gpu": "kernel",
    "service": "services",
}

# (category, JSON path, human-readable label, unit); paths never come from the model.
DIAGNOSTIC_METRICS = {
    "cpu_iowait": ("cpu_modes", "$.percentages.iowait_pct", "CPU I/O wait", "%"),
    "cpu_steal": ("cpu_modes", "$.percentages.steal_pct", "CPU steal", "%"),
    "cpu_user": ("cpu_modes", "$.percentages.user_pct", "CPU user", "%"),
    "cpu_system": ("cpu_modes", "$.percentages.system_pct", "CPU system", "%"),
    "major_faults": ("vm", "$.rates.pgmajfault_per_s", "Major page faults", "/s"),
    "swap_in": ("vm", "$.rates.pswpin_per_s", "Swap-in pages", "/s"),
    "swap_out": ("vm", "$.rates.pswpout_per_s", "Swap-out pages", "/s"),
    "disk_latency": ("disk_device", "$.await_ms", "Disk mean request latency", " ms"),
    "disk_queue": ("disk_device", "$.queue_depth_avg", "Disk mean queue depth", ""),
    "disk_iops": ("disk_device", "$.iops", "Disk IOPS", "/s"),
    "inode_usage": ("filesystem", "$.inodes_used_pct", "Inode usage", "%"),
    "free_bytes": ("filesystem", "$.available_bytes", "Available filesystem capacity", " bytes"),
    "rx_errors": ("interface", "$.rates.rx_errors_per_s", "Receive errors", "/s"),
    "tx_drops": ("interface", "$.rates.tx_drops_per_s", "Transmit drops", "/s"),
    "retransmissions": ("tcp_snmp", "$.rates.RetransSegs_per_s", "TCP retransmissions", "/s"),
    "listen_drops": ("tcp_netstat", "$.rates.ListenDrops_per_s", "TCP listen drops", "/s"),
    "process_read": (
        "process_detail",
        "$.rates.read_bytes_per_s",
        "Process disk reads",
        " bytes/s",
    ),
    "process_write": (
        "process_detail",
        "$.rates.write_bytes_per_s",
        "Process disk writes",
        " bytes/s",
    ),
    "process_fds": ("process_detail", "$.fd_count_observed", "Observed process descriptors", ""),
    "handles": ("file_handles", "$.allocated", "Allocated file handles", ""),
    "cgroup_throttle": (
        "cgroup",
        '$.rates."cpu.stat:throttled_usec_per_s"',
        "Cgroup throttled time",
        " us/s",
    ),
    "cgroup_oom": (
        "cgroup",
        '$.rates."memory.events:oom_kill_per_s"',
        "Cgroup OOM kills",
        "/s",
    ),
    "temperature": ("temperature", "$.temperature_c", "Temperature", " C"),
    "ecc_corrected": (
        "hardware_errors",
        "$.rates.ce_count_per_s",
        "Corrected EDAC memory errors",
        "/s",
    ),
    "ecc_uncorrected": (
        "hardware_errors",
        "$.rates.ue_count_per_s",
        "Uncorrected EDAC memory errors",
        "/s",
    ),
    "gpu_usage": ("gpu", "$.utilization_pct", "GPU utilization", "%"),
    "gpu_memory": ("gpu", "$.memory_used_bytes", "GPU memory used", " bytes"),
    "service_restarts": ("service", "$.NRestarts", "Automatic service restart counter", ""),
}

DEFAULT_DIAGNOSTIC_METRICS = (
    "cpu_iowait",
    "cpu_steal",
    "major_faults",
    "swap_out",
    "disk_latency",
    "disk_queue",
    "inode_usage",
    "rx_errors",
    "retransmissions",
    "listen_drops",
    "process_write",
    "handles",
    "cgroup_throttle",
    "cgroup_oom",
    "temperature",
    "ecc_uncorrected",
    "gpu_usage",
    "service_restarts",
)

_METRIC_PATTERNS = (
    ("cpu_iowait", r"\biowait\b|i/o\s+wait"),
    ("cpu_steal", r"\bsteal\b"),
    ("cpu_user", r"\buser[- ](?:mode|cpu)\b"),
    ("cpu_system", r"\bsystem[- ](?:mode|cpu)\b"),
    ("major_faults", r"\bmajor\s+(?:page\s+)?faults?\b"),
    ("swap_in", r"\bswap[- ]?in\b"),
    ("swap_out", r"\bswap[- ]?out\b"),
    ("disk_latency", r"\b(?:disk|device|i/o)\s+latency\b|\bawait\b"),
    ("disk_queue", r"\bqueue\s+depth\b"),
    ("disk_iops", r"\biops\b"),
    ("inode_usage", r"\binodes?\b"),
    ("free_bytes", r"\b(?:free|available)\s+(?:disk|filesystem)\s+(?:space|capacity)\b"),
    ("retransmissions", r"\bretransmi\w*\b"),
    ("listen_drops", r"\blisten(?:ing)?\s+drops?\b"),
    ("process_fds", r"\bprocess\b.*\b(?:descriptors?|fds?)\b"),
    ("cgroup_throttle", r"\b(?:cgroup|container)\w*\b.*\bthrottl\w*\b"),
    ("cgroup_oom", r"\b(?:cgroup|container)\w*\b.*\boom\b"),
    ("temperature", r"\btemperature\b"),
    ("ecc_uncorrected", r"\b(?:uncorrected|uncorrectable)\s+(?:ecc|memory)\b"),
    ("ecc_corrected", r"\bcorrected\s+(?:ecc|memory)\b"),
    ("gpu_memory", r"\b(?:gpu|vram|nvidia)\b.*\bmemory\b"),
    ("gpu_usage", r"\b(?:gpu|nvidia)\b.*\b(?:usage|utilization|utilisation)\b"),
    ("service_restarts", r"\b(?:service|automatic)\b.*\brestart(?:s| count| counter)\b"),
)


def diagnostic_metric(question: str) -> str | None:
    return next(
        (key for key, pattern in _METRIC_PATTERNS if re.search(pattern, question, re.I)),
        None,
    )
