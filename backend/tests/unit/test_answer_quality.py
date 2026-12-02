from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.domain.constants import Topic
from app.domain.models import Bundle, EventGroup, TimeWindow, TopProcesses
from app.services.direct_answers import report_answer
from app.services.live_diagnostics import parse_live_result
from app.services.system_probes import PROBES, ProbeResult


def cpu_result(nested: bool = False) -> dict[str, Any]:
    rows: list[dict[str, Any]] = [
        {"field": "CPU(s):", "data": "128"},
        {"field": "Thread(s) per core:", "data": "2"},
        {"field": "Core(s) per socket:", "data": "32"},
        {"field": "Socket(s):", "data": "2"},
    ]
    if nested:
        rows = [{"field": "Topology:", "data": "", "children": rows}]
    return parse_live_result("cpu", ProbeResult(True, json.dumps({"lscpu": rows}), "lscpu --json"))


@pytest.mark.parametrize("nested", [False, True])
def test_logical_cpus_are_not_physical_cores(nested: bool) -> None:
    payload = cpu_result(nested)
    assert payload["cpu_topology"]["physical_cores"] == 64
    assert payload["cpu_topology"]["logical_cpus"] == 128
    assert payload["cpu_topology"]["threads_per_core"] == 2
    generated = parse_live_result(
        "generated_command", ProbeResult(True, json.dumps(payload["data"]), "lscpu --json")
    )
    assert generated["cpu_topology"]["physical_cores"] == 64


def test_missing_physical_topology_does_not_invent_core_count() -> None:
    for raw in ("unknown", "0", "128"):
        payload = parse_live_result(
            "cpu",
            ProbeResult(
                True, json.dumps({"lscpu": [{"field": "CPU(s):", "data": raw}]}), "lscpu --json"
            ),
        )
        assert payload["cpu_topology"]["physical_cores"] is None
    assert "error" in parse_live_result(
        "generated_command", ProbeResult(True, "[]", "lscpu --json")
    )


PCI_SAMPLE = (
    '0000:03:00.0 "VGA compatible controller" "Matrox" "Basic display" -r04\n'
    '0000:0d:00.0 "3D controller" "NVIDIA Corporation" "AD102GL [L40S]" -ra1\n'
    '0000:b5:00.0 "3D controller" "NVIDIA Corporation" "AD102GL [L40S]" -ra1\n'
    '0000:c9:00.0 "Host bridge" "Intel" "Bridge"\n'
)


def test_pci_gpu_presence_is_independent_of_telemetry() -> None:
    result = parse_live_result("gpu_inventory", ProbeResult(True, PCI_SAMPLE, "lspci -D -mm"))
    assert result["returned_records"] == 3
    assert [row["vendor"] for row in result["data"]].count("NVIDIA Corporation") == 2
    assert result["data"][1]["pci_address"] == "0000:0d:00.0"
    assert "not NVIDIA GPU indices" in result["inventory_scope"]
    generated = parse_live_result(
        "generated_command", ProbeResult(True, PCI_SAMPLE, "lspci -D -mm")
    )
    assert generated["data"] == result["data"]
    assert PROBES["gpu_inventory"] == ("lspci", "-D", "-mm")


def test_empty_inventory_and_malformed_inventory_are_distinct() -> None:
    assert (
        parse_live_result("gpu_inventory", ProbeResult(True, "", "lspci -D -mm"))[
            "returned_records"
        ]
        == 0
    )
    assert "error" in parse_live_result(
        "gpu_inventory", ProbeResult(True, "unrecognized output", "lspci -D -mm")
    )


def test_health_report_separates_symptoms_from_collection_limits() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(days=1))
    bundle = Bundle(window, [Topic.CPU, Topic.MEMORY, Topic.SERVICES])
    bundle.minutes_recorded = bundle.minutes_expected = 1440
    bundle.events_total = 59
    bundle.event_groups = [
        EventGroup(
            "pressure_high",
            "cpu",
            "warning",
            "collector",
            21,
            21,
            window.start_ms,
            window.end_ms - 1,
            281,
            "CPU pressure: PSI some avg10 43.8%",
        ),
        EventGroup(
            "collector_error",
            "services",
            "warning",
            "collector",
            38,
            38,
            window.start_ms,
            window.end_ms - 1,
            320,
            "cgroup bounded rotating sample",
        ),
    ]
    bundle.top_processes = TopProcesses(
        minute_ts=window.start_ms // 1000,
        top_cpu=[],
        top_mem=[{"name": "qemu-system-x86", "rss_mb": 32834}],
    )
    text = report_answer(bundle, ZoneInfo("Asia/Kolkata"))
    assert text.index("pressure high") < text.index("Monitoring limitations")
    assert "- pressure high: 21 occurrences." in text
    assert text.index("collector_error") > text.index("Monitoring limitations")
    assert "not each process's full-window peak" in text
    assert "large RSS alone is not memory pressure" in text


def test_health_report_shows_latest_service_restart_evidence() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(hours=1))
    bundle = Bundle(window, [Topic.SERVICES], minutes_recorded=60, minutes_expected=60)
    bundle.events_total = 21
    bundle.event_groups = [
        EventGroup(
            "service_state_changed",
            "services",
            "warning",
            "systemd",
            21,
            21,
            window.start_ms,
            window.end_ms - 1,
            123,
            "service changed",
            last_unit="kubelet.service",
            last_fields_json=json.dumps(
                {
                    "previous": {"NRestarts": 306},
                    "current": {"NRestarts": 349, "active": "activating", "Result": "exit-code"},
                }
            ),
        )
    ]
    text = report_answer(bundle, ZoneInfo("UTC"))
    assert "Status guidance: Attention needed" in text
    assert "latest unit: kubelet.service" in text
    assert "rose from 306 to 349 (+43 between these samples; not a whole-window total)" in text
    assert "latest observed state: activating" in text
    assert "latest result: exit-code" in text
    assert "may involve multiple services" in text
    assert 123 in bundle.event_ids


def test_service_restart_counter_reset_is_not_reported_as_an_increase() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(hours=1))
    group = EventGroup(
        "service_state_changed",
        "services",
        "warning",
        "systemd",
        1,
        1,
        window.start_ms,
        window.start_ms,
        2,
        "service changed",
        last_fields_json=json.dumps(
            {"previous": {"NRestarts": 100}, "current": {"NRestarts": 0, "active": "failed"}}
        ),
    )
    bundle = Bundle(window, [Topic.SERVICES], minutes_recorded=1, minutes_expected=60)
    bundle.events_total = 1
    bundle.event_groups = [group]
    text = report_answer(bundle, ZoneInfo("UTC"))
    assert "restart counter rose" not in text
    assert "latest observed state: failed" in text
    assert "Status guidance: Attention needed" in text
    assert "Data exists for 1 of 60 minutes" in text


def test_failed_service_group_contains_the_named_unit_and_citation() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(hours=1))
    bundle = Bundle(window, [Topic.SERVICES], minutes_recorded=60, minutes_expected=60)
    bundle.events_total = 3
    bundle.event_groups = [
        EventGroup(
            "service_failed",
            "services",
            "error",
            "systemd",
            3,
            3,
            window.start_ms,
            window.end_ms - 1,
            123,
            "Unit entered failed state",
            last_unit="user@1000.service",
        )
    ]
    text = report_answer(bundle, ZoneInfo("UTC"))
    assert "Status guidance: Attention needed" in text
    assert "[E123]" in text and "latest failed unit: user@1000.service" in text
    assert "impact and cause are unknown" in text


def test_event_only_window_does_not_discard_recorded_event() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(hours=1))
    bundle = Bundle(window, [Topic.SERVICES], minutes_expected=60, events_total=1)
    bundle.event_groups = [
        EventGroup(
            "service_state_changed",
            "services",
            "warning",
            "systemd",
            1,
            1,
            window.start_ms,
            window.start_ms,
            2,
            "service failed",
        )
    ]
    text = report_answer(bundle, ZoneInfo("UTC"))
    assert "service failed" in text
    assert "Data exists for 0 of 60 minutes" in text


def test_no_data_and_no_recorded_warning_are_distinct() -> None:
    start = datetime(2026, 11, 11, tzinfo=UTC)
    window = TimeWindow(start, start + timedelta(hours=1))
    no_data = Bundle(window, [Topic.CPU], minutes_expected=60)
    recorded = Bundle(window, [Topic.CPU], minutes_recorded=60, minutes_expected=60)
    assert "No data was recorded" in report_answer(no_data, ZoneInfo("UTC"))
    assert "No abnormal behaviour was recorded" in report_answer(recorded, ZoneInfo("UTC"))
