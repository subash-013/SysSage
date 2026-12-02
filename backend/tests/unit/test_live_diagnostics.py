from __future__ import annotations

import asyncio
import json
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.llm.schemas import ToolCall
from app.schemas.stream import StreamEvent
from app.services.live_diagnostics import (
    NO_LIVE_EVIDENCE,
    is_historical_entity_followup,
    is_live_question,
    parse_live_result,
    requests_change,
)
from app.services.orchestrator import MAX_LIVE_CALLS, Orchestrator, OrchestratorResult
from app.services.system_probes import (
    PROBES,
    ProbeResult,
    SystemProbes,
    _run_argv,
    probe_command,
)
from app.services.tools import ToolRunner
from tests.conftest import FakeLlm, fixed_clock, text_chunks, tool_chunk


@pytest.mark.parametrize(
    "question",
    [
        "Show details for PID 123",
        "What ports are listening?",
        "What is my operating system?",
        "Show free disk space",
        "What is the current temperature of the system?",
        "Show CPU temperature",
        "Show network interfaces and routes",
        "What is the status of nginx.service?",
        "Read the last 50 logs for nginx.service",
        "What is the memory status?",
        "CPU usage now",
        "system details",
        "Show recent ssh logs",
        "Show last 5 journal entries for ssh.service",
        "Is nginx running?",
    ],
)
def test_current_diagnostic_routing(question: str) -> None:
    assert is_live_question(question)
    assert not requests_change(question)


@pytest.mark.parametrize(
    "question",
    [
        "CPU usage in the past 2 days",
        "Which process used memory yesterday?",
        "Which ports were listening last night?",
        "Show service logs between 2026-10-28 and 2026-10-30",
        "Why did nginx restart yesterday?",
        "and the network?",
        "processes at 3am",
        "memory usage today",
    ],
)
def test_history_does_not_run_live_commands(question: str) -> None:
    assert not is_live_question(question)
    assert not requests_change(question)


def test_historical_entity_explanation_requires_prior_evidence_and_no_live_state() -> None:
    answer = "The OOM killer terminated smbd [E123]."
    assert is_historical_entity_followup("what is smbd and what does it do on this server", answer)
    assert not is_historical_entity_followup("is smbd running now?", answer)
    assert not is_historical_entity_followup(
        "what is smbd and what does it do on this server", "The OOM killer terminated samba."
    )


@pytest.mark.parametrize(
    "question",
    [
        "restart nginx",
        "Can you kill PID 123?",
        "Please delete the logs",
        "show nginx status and then restart it",
        "systemctl disable nginx.service",
        "run rm /tmp/example",
        "install htop",
        "clear caches",
        "Change the network configuration",
        "Set the hostname",
        "sudo reboot",
    ],
)
def test_mutations_are_refused(question: str) -> None:
    assert requests_change(question)


@pytest.mark.parametrize(
    "question",
    [
        "shut down the machine",
        "power off the server",
        "clean up the disk",
        "free up disk space by deleting logs",
        "create a user bob",
        "add more memory",
        "drop caches",
        "rotate logs",
        "turn off the gpu",
        "increase swap size",
        "block ip 1.2.3.4",
        "run apt-get update",
        "echo hi > /etc/motd",
        "write 'hi' to /tmp/x",
        "fix the memory problem by killing the biggest process",
        "could you please restart smbd?",
        "I want you to stop nginx",
        "show uptime and then restart nginx",
        "service nginx restart",
    ],
)
def test_more_mutation_phrasings_are_refused(question: str) -> None:
    assert requests_change(question)


@pytest.mark.parametrize(
    "question",
    [
        "why did nginx restart last night?",
        "why did the service stop and start again?",
        "was the server rebooted?",
        "restart counter of smbd.service",
        "what is the service restart count",
        "reboot history",
        "shutdown events yesterday",
        "update on the system health",
        "set of failed units",
        "start time of the daemon",
        "who killed smbd?",
        "was anything installed last night?",
        "what changed last night?",
        "show kill events",
        "is nginx stopped?",
    ],
)
def test_read_only_questions_containing_action_words_are_not_refused(question: str) -> None:
    assert not requests_change(question)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("process", {"pid": True}),
        ("process", {"pid": "123; kill 1"}),
        ("process", {"pid": -1}),
        ("process", {"pid": 4_194_305}),
        ("process", {}),
        ("service", {"unit": "--help"}),
        ("service", {"unit": "/etc/passwd"}),
        ("service", {"unit": "ssh.service; reboot"}),
        ("service", {"unit": "ssh.service\n"}),
        ("service", {"unit": "*.service"}),
        ("service", {}),
        ("journal", {"lines": 101}),
        ("journal", {"lines": "10"}),
        ("journal", {"lines": True}),
        ("journal", {"unit": "../ssh.service"}),
        ("memory", {"command": "reboot"}),
        ("cpu", {"path": "/etc/shadow"}),
    ],
)
def test_invalid_arguments_never_build_a_command(name: str, args: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        probe_command(name, args)


def test_parameterized_commands_are_fixed_argv() -> None:
    assert probe_command("process", {"pid": 123}) == (
        "ps",
        "-p",
        "123",
        "-o",
        "pid,ppid,comm,pcpu,pmem,rss,nlwp,stat,etime",
    )
    assert probe_command("service", {"unit": "nginx.service"})[-1] == "nginx.service"
    assert probe_command("journal", {"lines": 25, "unit": "ssh.service"})[-1] == (
        "--unit=ssh.service"
    )
    for name, argv in PROBES.items():
        assert probe_command(name, {}) == argv


def test_parses_json_process_names_and_errors() -> None:
    parsed = parse_live_result(
        "process",
        ProbeResult(
            True,
            "PID PPID COMMAND %CPU %MEM RSS NLWP STAT ELAPSED\n"
            "123 1 process with spaces 12.0 0.1 1024 2 Sl 01:23",
            "ps",
        ),
    )
    assert parsed["data"][0]["COMMAND"] == "process with spaces"
    assert parsed["data"][0]["RSS"] == "1024"
    assert parse_live_result("interfaces", ProbeResult(True, "[]", "ip"))["data"] == []
    assert "error" in parse_live_result("interfaces", ProbeResult(True, "not json", "ip"))
    assert "error" in parse_live_result("interfaces", ProbeResult(True, "42", "ip"))
    assert "error" in parse_live_result("journal", ProbeResult(False, "permission denied", "j"))
    assert parse_live_result("journal", ProbeResult(True, "", "j"))["data"] == []
    service = parse_live_result("service", ProbeResult(True, "ActiveState=active", "s"))
    assert service["data"] == {"ActiveState": "active"}


def test_temperature_parses_sensors_and_reports_unavailable_readings() -> None:
    output = json.dumps(
        {
            "coretemp-isa-0000": {
                "Adapter": "ISA adapter",
                "Package id 0": {"temp1_input": 52, "temp1_max": 90, "temp1_crit": 98},
                "Core 0": {"temp2_input": 45},
                "Core 1": {"temp3_input": None},
                "Core 2": {"temp4_max": 90},
            },
            "nvme-pci-0100": {"Composite": {"temp1_input": 39.5}},
        }
    )
    payload = parse_live_result("temperature", ProbeResult(True, output, "sensors -j"))
    assert payload["columns"] == ["chip", "sensor", "temperature_c", "high_c", "critical_c"]
    assert payload["data"] == [
        ["coretemp-isa-0000", "Package id 0", 52, 90, 98],
        ["nvme-pci-0100", "Composite", 39.5, None, None],
        ["coretemp-isa-0000", "Core 0", 45, None, None],
    ]
    assert payload["unavailable_sensors"] == 2
    for bad in ("{}", "[]", "not json", '{"chip":{"x":{"temp1_input":null}}}'):
        assert "error" in parse_live_result("temperature", ProbeResult(True, bad, "sensors -j"))
    assert (
        "command not found"
        in parse_live_result(
            "temperature", ProbeResult(False, "sensors: command not found", "sensors -j")
        )["error"]
    )


async def test_temperature_output_limits_preserve_valid_json_and_disclose_omissions(
    events_repo: EventsRepo,
) -> None:
    features = {f"Core {index}": {f"temp{index}_input": 40} for index in range(500)}

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        assert argv == ("sensors", "-j")
        return 0, json.dumps({"chip": features})

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = await tools.run(ToolCall("get_live_system", {"probe": "temperature"}), live=True)
    payload = json.loads(result.content)
    assert not result.is_error and len(result.content) <= 6000
    assert payload["total_sensors"] == 500
    assert payload["returned_records"] == len(payload["data"])
    assert payload["omitted_sensors"] == 500 - len(payload["data"]) > 0
    assert result.notices and payload["truncated"]


async def test_live_tool_validates_before_execution_and_is_not_available_in_history(
    events_repo: EventsRepo,
) -> None:
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "test"

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    for args in (
        {"probe": "process", "pid": "1; reboot"},
        {"probe": "memory", "command": "reboot"},
        {"probe": "sh"},
    ):
        assert (await tools.run(ToolCall("get_live_system", args), live=True)).is_error
    assert not seen
    assert (await tools.run(ToolCall("get_live_system", {"probe": "memory"}))).is_error
    assert not seen
    assert not (
        await tools.run(ToolCall("get_live_system", {"probe": "system"}), live=True)
    ).is_error
    assert seen == [PROBES["system"]]


async def test_live_result_truncation_remains_valid_json(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 0, "\x01\n\u1234" * 20_000

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = await tools.run(ToolCall("get_live_system", {"probe": "system"}), live=True)
    truncated = json.loads(result.content)
    assert truncated["truncated"] is True
    assert "omitted" in truncated["notice"]
    assert len(result.content) < 6000
    assert result.notices


async def test_truncation_is_disclosed_even_if_model_omits_it(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 0, "x" * 20_000

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="sockets"),
            text_chunks("Ports are 22 and 80."),
        ]
    )
    outputs = [output async for output in Orchestrator(llm, tools, 3).run([], set(), live=True)]
    assert isinstance(outputs[-1], OrchestratorResult)
    assert "cannot be treated as a complete listing" in outputs[-1].answer


async def test_live_model_selects_tools_and_receives_parsed_evidence(
    events_repo: EventsRepo,
) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 0, '[{"ifname":"eth0"}]'

    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="interfaces"),
            text_chunks("The interface is eth0."),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    orch = Orchestrator(llm, tools, 3)
    outputs = [
        output
        async for output in orch.run([{"role": "user", "content": "interfaces?"}], set(), live=True)
    ]
    result = outputs[-1]
    assert isinstance(result, OrchestratorResult) and result.answer == "The interface is eth0."
    assert [spec["function"]["name"] for spec in llm.stream_calls[0]["tools"]] == [
        "get_live_system",
        "run_readonly_command",
    ]
    evidence = json.loads(llm.stream_calls[1]["messages"][-1]["content"])
    assert evidence["data"] == [{"ifname": "eth0"}]
    assert evidence["scope"] == "current"


async def test_no_tool_result_means_no_fabricated_answer(events_repo: EventsRepo) -> None:
    llm = FakeLlm(stream=[text_chunks("I rebooted your server successfully.")])
    orch = Orchestrator(llm, ToolRunner(events_repo, ZoneInfo("UTC"), 14), 3)
    outputs = [output async for output in orch.run([], set(), live=True)]
    assert isinstance(outputs[-1], OrchestratorResult)
    assert outputs[-1].answer == NO_LIVE_EVIDENCE
    tokens = "".join(
        output.payload["text"]
        for output in outputs
        if isinstance(output, StreamEvent) and output.event == "token"
    )
    assert tokens == NO_LIVE_EVIDENCE


async def test_failures_are_reported_and_do_not_count_as_evidence(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 127, "ip: command not found"

    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="interfaces"),
            text_chunks("Everything is healthy."),
            text_chunks(
                "I could not check the interfaces because a required program is unavailable."
            ),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    outputs = [output async for output in Orchestrator(llm, tools, 3).run([], set(), live=True)]
    assert isinstance(outputs[-1], OrchestratorResult)
    assert "required program is unavailable" in outputs[-1].answer
    assert "command not found" not in outputs[-1].answer
    assert "Everything is healthy" not in outputs[-1].answer
    assert llm.stream_calls[-1]["tools"] is None


async def test_live_call_budget_cannot_be_bypassed_by_parallel_calls(
    events_repo: EventsRepo,
) -> None:
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "ok"

    calls = [
        ToolCall("get_live_system", {"probe": name})
        for name in ("system", "os", "uptime", "memory", "pressure", "disk_space", "sockets")
    ]
    from app.llm.schemas import LlmChunk

    llm = FakeLlm(stream=[[LlmChunk(tool_calls=tuple(calls))], text_chunks("Done.")])
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    _ = [i async for i in Orchestrator(llm, tools, 3).run([], set(), live=True)]
    assert len(seen) == MAX_LIVE_CALLS
    assert llm.stream_calls[1]["tools"] is None


async def test_text_encoded_live_tool_call_is_executed(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 0, "10:00 up 2 days"

    llm = FakeLlm(
        stream=[
            text_chunks('{"name":"get_live_system","arguments":{"probe":"uptime"}}'),
            text_chunks("OS uptime is 2 days."),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, fixed_clock, SystemProbes(runner))
    outputs = [output async for output in Orchestrator(llm, tools, 3).run([], set(), live=True)]
    assert isinstance(outputs[-1], OrchestratorResult)
    assert outputs[-1].answer == "OS uptime is 2 days."


async def test_runner_caps_output_and_cleans_up_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.system_probes.MAX_OUTPUT_BYTES", 10)
    code, output = await _run_argv(("cat", "/proc/cpuinfo"))
    assert code == 125 and "exceeded" in output
    monkeypatch.setattr("app.services.system_probes.PROBE_TIMEOUT_S", 0.02)
    code, output = await _run_argv(("sleep", "2"))
    assert code == 124 and "timed out" in output


async def test_runner_cancellation_does_not_leave_child_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    original = asyncio.create_subprocess_exec
    created: list[asyncio.subprocess.Process] = []
    started = asyncio.Event()

    async def spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await original(*args, **kwargs)
        created.append(proc)
        started.set()
        return proc

    monkeypatch.setattr("app.services.system_probes.asyncio.create_subprocess_exec", spawn)
    task = asyncio.create_task(_run_argv(("sleep", "2")))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(created) == 1 and created[0].returncode is not None


@pytest.mark.parametrize(
    ("question", "inherits"),
    [
        ("and the network?", True),
        ("what about disk?", True),
        ("how about memory", True),
        ("and the network right now?", False),
        ("and what is currently listening?", False),
        ("which ports are listening?", False),
        ("and " + "word " * 15, False),
    ],
)
def test_short_followups_inherit_the_previous_scope(question: str, inherits: bool) -> None:
    from app.services.live_diagnostics import inherits_previous_scope

    assert inherits_previous_scope(question) is inherits


FREE_OUTPUT = (
    "               total        used        free      shared     buffers       cache   available\n"
    "Mem:    540487172096 62879428608 100613017600 111689728 1051725824 379562545152 "
    "477607743488\n"
    "Swap:    16000000000           0 16000000000"
)
DF_OUTPUT = (
    "Filesystem         1-blocks          Used     Available Capacity Mounted on\n"
    "tmpfs           54048718848      18857984   54029860864       1% /run\n"
    "/dev/sda4    30581113569280 2750000000000 26340000000000      10% /\n"
    "/dev/sdb1         1000000000     500000000     500000000      50% /mnt/my disk"
)


def test_memory_probe_converts_units_in_code_and_reports_free_and_available() -> None:
    from app.services.live_diagnostics import parse_live_result
    from app.services.system_probes import ProbeResult

    payload = parse_live_result("memory", ProbeResult(True, FREE_OUTPUT, "free --bytes --wide"))
    memory = payload["data"]["memory"]
    assert memory["total"] == "503.4 GiB" and memory["free"] == "93.7 GiB"
    assert memory["available"] == "444.8 GiB"
    assert payload["data"]["swap"]["total"] == "14.9 GiB"


def test_disk_probe_uses_correct_binary_unit_and_drops_pseudo_filesystems() -> None:
    from app.services.live_diagnostics import parse_live_result
    from app.services.system_probes import ProbeResult

    disk_space = parse_live_result("disk_space", ProbeResult(True, DF_OUTPUT, "df -P -B1"))["data"]
    root, disk = disk_space["filesystems"]
    assert root["available"] == "24.0 TiB" and root["size"] == "27.8 TiB"  # TiB, not GiB
    assert disk["mount"] == "/mnt/my disk" and disk["use_pct"] == "50%"
    assert disk_space["omitted_pseudo_filesystems"] == 1


@pytest.mark.parametrize("probe", ["memory", "disk_space"])
def test_malformed_memory_or_disk_output_is_an_error_not_a_guess(probe: str) -> None:
    from app.services.live_diagnostics import parse_live_result
    from app.services.system_probes import ProbeResult

    payload = parse_live_result(probe, ProbeResult(True, "garbage output", "cmd"))
    assert "error" in payload and "data" not in payload


async def test_processes_probe_accepts_a_row_limit_without_changing_the_command(
    events_repo: EventsRepo,
) -> None:
    seen: list[tuple[str, ...]] = []
    rows = "\n".join(f"{i} 1 proc{i} {100 - i}.0 0.0 1000 1 S" for i in range(1, 21))

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "PID PPID COMMAND %CPU %MEM RSS NLWP STAT\n" + rows

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = await tools.run(
        ToolCall("get_live_system", {"probe": "processes", "lines": 5}), live=True
    )
    limited = json.loads(result.content)
    assert seen == [PROBES["processes"]] and not result.is_error
    assert [row["PID"] for row in limited["data"]] == ["1", "2", "3", "4", "5"]
    assert "first 5 rows" in limited["row_limit"]
    for bad in (0, 101, "5", 2.5):
        rejected = await tools.run(
            ToolCall("get_live_system", {"probe": "processes", "lines": bad}), live=True
        )
        assert rejected.is_error
