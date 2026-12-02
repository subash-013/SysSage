from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pytest

from app.db.events_repo import EventsRepo
from app.llm.schemas import ToolCall
from app.services.live_diagnostics import is_live_question, parse_live_result
from app.services.system_probes import PROBES, ProbeResult, SystemProbes, validate_readonly_command
from app.services.tools import ToolRunner

HEADER = "USER     TTY      FROM             LOGIN@   IDLE   JCPU   PCPU  WHAT"


def row(user: str, tty: str, source: str, activity: str) -> str:
    return (
        f"{user:<9}{tty:<9}{source:<17}{'21:58':<9}{'2.00s':<7}{'0.00s':<7}{'0.00s':<6}{activity}"
    )


def output(*rows: str) -> str:
    return "\n".join(("22:20:27 up 56 days, 9 users", HEADER, *rows))


def parse(text: str, *, command: str = "w --ip-addr") -> dict[str, object]:
    return parse_live_result("login_sessions", ProbeResult(ok=True, output=text, command=command))


def test_screenshot_remote_login_records_are_structured_and_private() -> None:
    text = output(
        row("alice", "", "192.0.2.12", "sshd: alice [priv]"),
        row("alice", "", "192.0.2.12", "sshd: alice [priv]"),
        row("bob", "pts/1", "2001:db8::1", "bash --password=secret"),
        row("gdm", "tty1", "-", "/usr/bin/gnome-shell --secret"),
        row("carol", "pts/2", "remote.example", "zsh"),
    )
    payload = parse(text)
    assert payload["returned_records"] == 5
    records = payload["data"]
    assert isinstance(records, list)
    assert records[0] == {
        "user": "alice",
        "terminal": None,
        "source": "192.0.2.12",
        "activity_looks_like_sshd": True,
    }
    assert records[1]["source"] == "192.0.2.12"
    assert records[2]["source"] == "2001:db8::1"
    assert records[2]["activity_looks_like_sshd"] is False
    assert records[3]["source"] is None
    assert records[4]["source"] == "remote.example"
    assert "secret" not in json.dumps(payload)
    assert "not all SSH connections" in str(payload["session_scope"])


def test_empty_malformed_and_failure_are_distinct() -> None:
    assert parse(output())["data"] == []
    assert "error" in parse("garbled")
    assert "error" in parse(output("incomplete row"))
    assert "error" in parse("uptime\nUSER TTY FROM LOGIN@ WHAT\nalice pts/1 192.0.2.1")
    assert "error" in parse_live_result(
        "login_sessions", ProbeResult(False, "permission denied", "w --ip-addr")
    )


def test_only_safe_w_forms_are_allowed() -> None:
    assert validate_readonly_command(["w"]) == ("w",)
    assert validate_readonly_command(["w", "--ip-addr"]) == PROBES["login_sessions"]
    for argv in (
        ["w", "--help"],
        ["w", "-p"],
        ["w", "alice"],
        ["w", ";rm"],
        ["w", "--ip-addr", "alice"],
    ):
        with pytest.raises(ValueError):
            validate_readonly_command(argv)


@pytest.mark.parametrize(
    "question",
    [
        "ok give me what all ips are connected to the system using ssh",
        "Which users are logged in?",
        "Who is connected to ssh?",
        "List ssh sessions",
    ],
)
def test_ssh_login_questions_route_to_current_tools(question: str) -> None:
    assert is_live_question(question)
    assert not is_live_question(question + " yesterday")


async def test_session_probe_and_generated_w_return_same_structured_data(
    events_repo: EventsRepo,
) -> None:
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, output(row("alice", "", "192.0.2.12", "sshd: alice [priv]"))

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    for call in (
        ToolCall("get_live_system", {"probe": "login_sessions"}),
        ToolCall("run_readonly_command", {"argv": ["w"]}),
    ):
        result = await tools.run(call, live=True)
        assert not result.is_error
        payload = json.loads(result.content)
        assert payload["data"][0]["source"] == "192.0.2.12"
        assert payload["data"][0]["activity_looks_like_sshd"]
        assert "sshd: alice" not in result.content
    assert seen == [("w", "--ip-addr"), ("w",)]


async def test_truncation_never_sends_raw_session_commands(events_repo: EventsRepo) -> None:
    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        rows = [row(f"user{i}", "", "192.0.2.12", "sshd: TOP_SECRET") for i in range(150)]
        return 0, output(*rows)

    tools = ToolRunner(events_repo, ZoneInfo("UTC"), 14, probes=SystemProbes(runner))
    for call in (
        ToolCall("get_live_system", {"probe": "login_sessions"}),
        ToolCall("run_readonly_command", {"argv": ["w"]}),
    ):
        result = await tools.run(call, live=True)
        payload = json.loads(result.content)
        assert payload["truncated"] is True and payload["returned_records"] == 150
        assert "TOP_SECRET" not in result.content
        assert result.notices and len(result.content) <= 6000
