from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from app.domain.models import EventGroup
from app.services.direct_answers import gpu_answer, journal_answer, services_answer
from app.services.intents import Intent, detect_intent
from app.services.system_probes import (
    PROBES,
    ProbeResult,
    SystemProbes,
    parse_gpus,
    parse_running_services,
)

IST = ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("for how many days you are running", Intent.COVERAGE),
        ("what are your capabilities", Intent.CAPABILITIES),
        ("what can you do?", Intent.CAPABILITIES),
        ("what all can I ask you", Intent.CAPABILITIES),
        ("who are you", Intent.CAPABILITIES),
        ("help", Intent.CAPABILITIES),
        ("what about the GPU status", Intent.GPU),
        ("what about journald", Intent.JOURNAL),
        ("what all services are running in the system as daemon", Intent.SERVICES_RUNNING),
        ("list the running services", Intent.SERVICES_RUNNING),
        ("did you analyzed any abnormal behaviour in the system in past 3 days", Intent.REPORT),
        ("what is the status of the system now", Intent.REPORT),
        ("Give me an overall health summary for the last 10 minutes.", Intent.REPORT),
        ("what is happend in the system", Intent.REPORT),
        ("what is the cpu status from the last one month", Intent.REPORT),
        ("ok from the past 10 days whats the cpu usage", Intent.REPORT),
        ("what is the highest cpu usage that we have in the past 14 days", Intent.REPORT),
        ("and what about the network?", Intent.REPORT),
        ("which services failed yesterday", None),
        ("why was the system slow at 3am", None),
        ("why is cpu usage so high", None),
        ("was there an out-of-memory kill around 3am", None),
    ],
)
def test_detect_intent(question: str, expected: Intent | None) -> None:
    assert detect_intent(question) is expected


async def test_probes_only_run_whitelisted_commands() -> None:
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "ok"

    probes = SystemProbes(runner)
    assert (await probes.run("gpu")).ok
    assert seen == [PROBES["gpu"]]
    with pytest.raises(KeyError):
        await probes.run("rm -rf /")


async def test_real_runner_reports_a_missing_command() -> None:
    from app.services.system_probes import _run_argv

    code, output = await _run_argv(("definitely-not-a-real-command",))
    assert code == 127 and "not found" in output


def test_parse_running_services() -> None:
    out = (
        "cron.service loaded active running Regular background program processing daemon\n"
        "ssh.service loaded active running OpenBSD Secure Shell server\n"
        "garbage line\n"
    )
    services = parse_running_services(out)
    assert [service.unit for service in services] == ["cron.service", "ssh.service"]
    assert services[1].description == "OpenBSD Secure Shell server"


def test_parse_gpus_and_answers() -> None:
    gpus = parse_gpus("0, NVIDIA A100, 12, 1024, 40960, 41")
    assert gpus[0].name == "NVIDIA A100" and gpus[0].mem_total_mb == "40960"
    ok = ProbeResult(True, "0, NVIDIA A100, 12, 1024, 40960, 41", "nvidia-smi")
    assert "utilization 12%" in gpu_answer(ok)
    failed = ProbeResult(False, "Failed to initialize NVML", "nvidia-smi")
    assert "could not read the GPU status" in gpu_answer(failed)
    assert "could not list the running services" in services_answer(
        ProbeResult(False, "boom", "systemctl")
    )


def _journal_group(last_ts: int) -> EventGroup:
    return EventGroup(
        type="collector_error",
        topic="services",
        severity="warning",
        source="collector",
        rows=3,
        occurrences=3,
        first_ts=last_ts - 1000,
        last_ts=last_ts,
        last_id=227,
        last_message="Collector 'journal' error: no readable journal files",
    )


def test_journal_answer_when_the_collector_is_failing() -> None:
    text = journal_answer([_journal_group(1_000_000)], 1_000_000, False, 14, IST)
    assert "not being collected right now" in text
    assert "[E227]" in text and "systemd-journal" in text and "_Data source:" in text


def test_journal_answer_when_the_error_predates_the_current_daemon() -> None:
    text = journal_answer([_journal_group(1_000_000)], 9_000_000, True, 14, IST)
    assert "is being collected" in text and "no warning-or-higher journal events" in text


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("give me in short", Intent.SHORTEN),
        ("shorter please", Intent.SHORTEN),
        ("briefly", Intent.SHORTEN),
        ("tldr", Intent.SHORTEN),
        ("why was the cpu high, briefly", None),
        ("short summary of cpu status in the last hour please", Intent.REPORT),
    ],
)
def test_shorten_only_for_short_reformat_requests(question: str, expected: Intent | None) -> None:
    assert detect_intent(question) is expected


def test_strip_source_footer() -> None:
    from app.services.direct_answers import strip_source_footer, with_source

    text = with_source("Answer line.", "`events.db` table `metrics_1m`")
    assert strip_source_footer(text) == "Answer line."
    assert strip_source_footer("No footer here.") == "No footer here."
