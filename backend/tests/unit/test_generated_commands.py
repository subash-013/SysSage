from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.llm.schemas import ToolCall
from app.services.live_diagnostics import parse_live_result
from app.services.orchestrator import Orchestrator, OrchestratorResult
from app.services.system_probes import PROBES, ProbeResult, SystemProbes, validate_readonly_command
from app.services.tools import ToolRunner
from tests.conftest import FakeLlm, text_chunks, tool_chunk


@pytest.mark.parametrize(
    "argv",
    [
        ["ss", "--tcp", "--numeric", "state", "established"],
        ["ss", "-tnp", "state", "established"],
        ["ss", "-t", "-n", "-H", "state", "established", "sport", "=", ":2222"],
        ["ss", "-t", "-l", "-n", "-p"],
        ["ip", "-j", "-6", "route", "show"],
        ["ip", "-s", "link", "list"],
        ["ps", "-e", "-o", "pid,comm,tty", "--sort", "-rss"],
        ["ps", "-eo", "pid,user,comm"],
        ["ps", "-p", "123,456", "-o", "pid,comm,rss"],
        ["ps", "-eo", "pid,comm,%cpu", "--sort=-%cpu"],
        ["ps", "--pid=1,2", "--format=pid,comm"],
        ["free", "-m"],
        ["free", "-h", "-t"],
        ["df", "-h"],
        ["df", "-hT"],
        ["uname", "-a"],
        ["hostname"],
        ["hostname", "-I"],
        ["uptime", "-p"],
        ["sensors", "-j"],
        [
            "nvidia-smi",
            "--id=1",
            "--query-gpu=index,temperature.gpu",
            "--format=csv,noheader,nounits",
        ],
        list(PROBES["system"]),
        list(PROBES["pressure"]),
        [
            "journalctl",
            "--boot",
            "--no-pager",
            "--output=json",
            "--lines=25",
            "--output-fields=__REALTIME_TIMESTAMP,PRIORITY,_SYSTEMD_UNIT,MESSAGE",
            "--unit=ssh.service",
        ],
        [
            "systemctl",
            "show",
            "--no-pager",
            "--property=Id,Description,LoadState,ActiveState,SubState,MainPID,Result,ExecMainStatus",
            "ssh.service",
        ],
    ],
)
def test_reviewed_readonly_command_forms(argv: list[str]) -> None:
    assert validate_readonly_command(argv) == tuple(argv)


@pytest.mark.parametrize(
    "argv",
    [
        "ss -tn",
        [],
        [True],
        ["ss", None],
        ["ss", ""],
        ["ss"] * 33,
        ["/usr/bin/ss", "-t"],
        ["sh", "-c", "ss"],
        ["python3", "-c", "print(1)"],
        ["sudo", "ss"],
        ["sensors", "-s"],
        ["sensors", "-j", "-s"],
        ["ss", "-t;reboot"],
        ["ss", "$(reboot)"],
        ["ss", "`reboot`"],
        ["ss", "-t", "|", "wc", "-l"],
        ["ss", "-t\n"],
        ["ss", "\x00"],
        ["ss", "-K"],
        ["ss", "-tnK"],
        ["ss", "--kill"],
        ["ss", "-F", "/unapproved/filter"],
        ["ss", "state"],
        ["ss", "state", "invalid"],
        ["ss", "sport", "=", ":65536"],
        ["ss", "sport", "=", ":0"],
        ["ss", "sport", "=", ":22", "or", "dport", "=", ":22"],
        ["ip", "link", "set", "eth0", "down"],
        ["ip", "-batch", "/unapproved/cmd"],
        ["ip", "route", "flush"],
        ["systemctl", "restart", "ssh.service"],
        ["systemctl", "show", "--property=Environment", "ssh.service"],
        ["journalctl", "--vacuum-time=1s"],
        ["journalctl", "--file=/etc/shadow"],
        ["nvidia-smi", "--gpu-reset"],
        ["nvidia-smi", "-pl", "100"],
        ["nvidia-smi", "--query-gpu=index", "--format=csv,noheader,nounits", "--id=1;reboot"],
        ["nvidia-smi", "--query-gpu=index", "--format=csv,noheader,nounits", "--filename=/tmp/x"],
        ["nvidia-smi", "--query-gpu=unknown", "--format=csv,noheader,nounits"],
        ["ps", "-e", "-o", "args"],
        ["ps", "--pid", "0"],
        ["ps", "-o", "pid=", "-p", "1"],
        ["cat", "/etc/shadow"],
        ["find", "/", "-delete"],
        ["ss", "x" * 257],
        ["hostname", "evil-name"],
        ["hostname", "-F", "/etc/hostname"],
        ["hostname", "-b"],
        ["free", "-s", "1"],
        ["free", "-c", "100"],
        ["df", "/"],
        ["df", "-h", "/etc"],
        ["df", "--output=source"],
        ["uname", "-a", "extra"],
        ["uptime", "-x"],
        ["ps", "--sort=args"],
        ["ps", "--format=args"],
        ["ps", "--pid=0"],
        ["ps", "--pid=1;reboot"],
        ["ps", "-e", "-o", "pid,comm", "-p", "912"],
    ],
)
def test_unknown_or_unsafe_command_forms_are_rejected(argv: object) -> None:
    with pytest.raises(ValueError):
        validate_readonly_command(argv)


async def test_rejection_then_retrieval_then_answer_loop(events_repo: EventsRepo) -> None:
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "ESTAB 0 0 10.0.0.1:2222 10.0.0.2:42100"

    llm = FakeLlm(
        stream=[
            tool_chunk("run_readonly_command", argv=["ss", "--kill"]),
            tool_chunk("run_readonly_command", argv=["ss", "-t", "-n", "state", "established"]),
            text_chunks(
                "One established TCP connection is shown; SSH identity is not established."
            ),
        ]
    )
    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = [
        output
        async for output in Orchestrator(llm, tools, 3).run(
            [{"role": "user", "content": "How many SSH connections do we have now?"}],
            set(),
            live=True,
        )
    ][-1]
    assert isinstance(result, OrchestratorResult)
    assert len(seen) == 1 and seen[0] == ("ss", "-t", "-n", "state", "established")
    assert "not supported by the read-only" in llm.stream_calls[1]["messages"][-1]["content"]
    evidence = json.loads(llm.stream_calls[2]["messages"][-1]["content"])
    assert evidence["command"] == "ss -t -n state established"
    assert "10.0.0.1:2222" in evidence["data"]
    assert "SSH identity is not established" in result.answer
    assert "Check limitations" in result.answer
    assert "How many SSH" in llm.stream_calls[2]["messages"][0]["content"]


async def test_generated_commands_unavailable_in_history_and_validate_before_execution(
    events_repo: EventsRepo,
) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        pytest.fail("invalid commands must not reach runner")

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    for call in [
        ToolCall("run_readonly_command", {"argv": ["reboot"]}),
        ToolCall("run_readonly_command", {"argv": ["ss"], "safe": True}),
        ToolCall("run_readonly_command", {"command": "ss"}),
    ]:
        assert (await tools.run(call, live=True)).is_error
    assert (await tools.run(ToolCall("run_readonly_command", {"argv": ["ss"]}))).is_error


@pytest.mark.parametrize(
    ("output", "count"),
    [
        ("", 0),
        ("Recv-Q Send-Q Local Address:Port Peer Address:Port\n0 0 [::1]:22 [::1]:4000", 1),
        (
            "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
            "ESTAB 0 0 10.0.0.1:22 10.0.0.2:4000",
            1,
        ),
        (
            "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
            "tcp ESTAB 0 0 10.0.0.1:22 10.0.0.2:4000\n"
            "udp UNCONN 0 0 0.0.0.0:53 0.0.0.0:*",
            2,
        ),
    ],
)
def test_generated_socket_counts_are_computed_not_guessed(output: str, count: int) -> None:
    payload = parse_live_result("generated_command", ProbeResult(True, output, "ss -tn"))
    assert payload["returned_records"] == count and "complete successful" in payload["count_scope"]


async def test_socket_summary_survives_model_context_truncation(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 0, "0 0 10.0.0.1:22 10.0.0.2:4000\n" * 500

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    result = await tools.run(ToolCall("run_readonly_command", {"argv": ["ss", "-tn"]}), live=True)
    payload = json.loads(result.content)
    assert payload["returned_records"] == 500
    assert payload["truncated"] and len(result.content) <= 6000


def test_malformed_socket_output_is_not_counted_as_zero() -> None:
    result = parse_live_result(
        "generated_command", ProbeResult(True, "unexpected format", "ss -tn")
    )
    assert "error" in result and "reliable count is unavailable" in result["error"]
    assert (
        parse_live_result(
            "generated_command", ProbeResult(True, '[{"ifname":"eth0"}]', "ip -j address show")
        )["returned_records"]
        == 1
    )


def test_gpu_fields_are_labeled_from_the_actual_executed_query() -> None:
    result = parse_live_result(
        "gpu",
        ProbeResult(
            True,
            "0, Example GPU, 20, 2000, 40000, 44\n1, Example GPU, 75, 12000, 40000, 67",
            " ".join(PROBES["gpu"]),
        ),
    )
    assert result["data"][1]["index"] == "1"
    assert result["data"][1]["utilization.gpu"] == "75"
    assert result["data"][1]["temperature.gpu"] == "67"
    command = "nvidia-smi --query-gpu=index,temperature.gpu --format=csv,noheader,nounits --id=1"
    result = parse_live_result("generated_command", ProbeResult(True, "1, 67", command))
    assert result["data"] == [{"index": "1", "temperature.gpu": "67"}]
    mismatch = parse_live_result("generated_command", ProbeResult(True, "1, 75, 67", command))
    assert "columns do not match" in mismatch["error"]
    assert "error" in parse_live_result("gpu", ProbeResult(True, "", " ".join(PROBES["gpu"])))


def test_probe_with_unsupported_argument_tells_the_model_what_it_accepts() -> None:
    from app.services.system_probes import probe_command

    with pytest.raises(ValueError, match=r"probe 'processes' accepts: none"):
        probe_command("processes", {"lines": 5})
    with pytest.raises(ValueError, match=r"accepts: lines, unit"):
        probe_command("journal", {"bogus": 1})
