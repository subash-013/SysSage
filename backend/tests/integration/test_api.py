from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

from app.config import Settings
from app.db.chat_repo import ChatRepo
from app.errors import LlmTimeoutError, LlmUnavailableError
from app.llm.dspy_routing import Route
from app.llm.prompts import SYSTEM_PROMPT, USER_TURN_REMINDER
from app.services.chat_service import NO_DB_ANSWER
from app.services.diagnostic_feedback import UNSUPPORTED_REQUEST
from app.services.live_diagnostics import READ_ONLY_REFUSAL
from app.services.system_probes import PROBES
from tests.conftest import FakeLlm, text_chunks, tool_chunk
from tests.integration.conftest import Api

MakeApi = Callable[..., Api]
WINDOW_START = "2026-10-31T02:30:00+05:30"
WINDOW_END = "2026-10-31T03:30:00+05:30"


class FixedRouter:
    def __init__(self, route: Route) -> None:
        self.route = route
        self.questions: list[str] = []

    async def classify(self, question: str, conversation: str) -> Route:
        self.questions.append(question)
        return self.route


async def test_cors_allows_session_rename_and_delete(make_api: MakeApi, settings: Settings) -> None:
    api = make_api(
        app_settings=settings.model_copy(update={"cors_origins": ["http://localhost:9702"]})
    )
    for method in ("PATCH", "DELETE"):
        response = await api.client.options(
            "/api/v1/sessions/example",
            headers={
                "Origin": "http://localhost:9702",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://localhost:9702"


async def test_ssh_remote_login_question_runs_readonly_w_and_passes_evidence(
    make_api: MakeApi,
) -> None:
    question = "ok give me what all ips are connected to the system using ssh"
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="login_sessions"),
            text_chunks(
                "One remote address, 192.0.2.12, appears in two login records. "
                "This does not cover every SSH connection."
            ),
        ]
    )
    api = make_api(llm)
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        header = "USER     TTY      FROM             LOGIN@   IDLE   JCPU   PCPU  WHAT"
        line = f"{'alice':<9}{'':<9}{'192.0.2.12':<17}{'21:58':<9}{'2.00s':<7}"
        line += f"{'0.00s':<7}{'0.00s':<6}sshd: alice [priv]"
        return 0, f"uptime\n{header}\n{line}\n{line}"

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, question)
    assert events[-1][0] == "done"
    assert seen == [("w", "--ip-addr")]
    sent = llm.stream_calls[1]["messages"]
    assert sent[1]["content"] == question
    assert "192.0.2.12" in sent[-1]["content"]
    assert "not all SSH connections" in sent[-1]["content"]
    assert "sshd: alice" not in sent[-1]["content"]
    answer = "".join(
        str(payload["text"]) for event_name, payload in events if event_name == "token"
    )
    assert "192.0.2.12" in answer and "two login records" in answer


async def test_graph_and_video_requests_are_rejected_without_model_or_commands(
    make_api: MakeApi,
) -> None:
    api = make_api()
    router = FixedRouter("current")
    api.container.chat._router = router
    for question in [
        "Generate a CPU usage graph",
        "Create a video about this system",
        "give me in short and generate a chart",
    ]:
        sid = await api.new_session()
        _, events = await api.chat(sid, question)
        assert (
            "".join(payload["text"] for event_name, payload in events if event_name == "token")
            == UNSUPPORTED_REQUEST
        )
        assert events[-1][0] == "done"
        messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
        assert messages[-1]["content"] == UNSUPPORTED_REQUEST
    assert not api.llm.stream_calls and not api.llm.chat_calls
    assert not router.questions


async def test_dspy_unsupported_route_refuses_other_unrelated_tasks(make_api: MakeApi) -> None:
    api = make_api()
    api.container.chat._router = FixedRouter("unsupported")
    sid = await api.new_session()
    _, events = await api.chat(sid, "Plan a travel itinerary")
    assert (
        "".join(payload["text"] for event_name, payload in events if event_name == "token")
        == UNSUPPORTED_REQUEST
    )
    assert not api.llm.stream_calls


async def test_router_and_generated_command_loop_receive_original_question(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("run_readonly_command", argv=["ss", "-t", "-n", "state", "established"]),
            text_chunks("Two TCP connections are shown; the output does not identify SSH."),
        ]
    )
    api = make_api(llm)
    router = FixedRouter("current")
    api.container.chat._router = router
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        return 0, "ESTAB 0 0 10.0.0.1:22 10.0.0.2:40001\nESTAB 0 0 10.0.0.1:22 10.0.0.3:40002"

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "Count SSH connections now")
    assert events[-1][0] == "done" and len(seen) == 1
    assert router.questions == ["Count SSH connections now"]
    sent = llm.stream_calls[1]["messages"]
    assert sent[1]["content"] == "Count SSH connections now"
    assert "ss -t -n state established" in sent[-1]["content"]
    stored = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert stored[-1]["content"].startswith("Two TCP connections")
    assert stored[-1]["meta"]["scope"] == "current"


async def test_router_mutation_classification_refuses_without_execution(make_api: MakeApi) -> None:
    api = make_api()
    api.container.chat._router = FixedRouter("change")
    sid = await api.new_session()
    _, events = await api.chat(sid, "Apply a new hostname")
    assert (
        "".join(payload["text"] for event_name, payload in events if event_name == "token")
        == READ_ONLY_REFUSAL
    )
    assert not api.llm.stream_calls


async def test_gpu_question_is_composed_from_original_question_and_live_evidence(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="gpu"),
            text_chunks("GPU 1 is currently 67°C."),
        ]
    )
    api = make_api(llm)

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        assert argv == PROBES["gpu"]
        return 0, "0, Example GPU, 20, 2000, 40000, 44\n1, Example GPU, 75, 12000, 40000, 67"

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "Give me the temperature of GPU 1")
    assert (
        "".join(payload["text"] for event_name, payload in events if event_name == "token")
        == "GPU 1 is currently 67°C."
    )
    sent = llm.stream_calls[1]["messages"]
    assert sent[1]["content"] == "Give me the temperature of GPU 1"
    assert "temperature.gpu" in sent[-1]["content"] and "67" in sent[-1]["content"]


async def test_current_system_temperature_uses_read_only_sensor_evidence(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="temperature"),
            text_chunks("CPU package 0 is 52°C; network sensor is 65°C."),
        ]
    )
    api = make_api(llm)
    api.container.chat._router = FixedRouter("current")

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        assert argv == ("sensors", "-j")
        return 0, (
            '{"coretemp-isa-0000":{"Package id 0":{"temp1_input":52,"temp1_crit":98}},'
            '"network-pci-2200":{"temp1":{"temp1_input":65}}}'
        )

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "what is the current temperature of the system")
    assert events[-1][0] == "done"
    assert "52°C" in "".join(p["text"] for name, p in events if name == "token")
    evidence = llm.stream_calls[1]["messages"][-1]["content"]
    assert "coretemp-isa-0000" in evidence and "network-pci-2200" in evidence


async def test_live_diagnostics_select_execute_parse_and_persist(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="process", pid=123),
            text_chunks("PID 123 is worker, with 2048 KiB RSS."),
            tool_chunk("get_live_system", probe="interfaces"),
            text_chunks("The current network interface is eth0."),
        ]
    )
    api = make_api(llm)
    seen: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        seen.append(argv)
        if argv[0] == "ps":
            return 0, (
                "PID PPID COMMAND %CPU %MEM RSS NLWP STAT ELAPSED\n"
                "123 1 worker 1.0 0.1 2048 1 S 01:23"
            )
        return 0, '[{"ifname":"eth0"}]'

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "Show details for PID 123")
    assert events[-1][0] == "done"
    assert "meta" not in names(events)
    assert seen[0][:3] == ("ps", "-p", "123")
    assert not llm.chat_calls  # no time extraction or DB requirement for live diagnostics
    _, followup = await api.chat(sid, "and the network?")
    assert followup[-1][0] == "done"
    assert seen[1] == PROBES["interfaces"]
    stored = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert stored[-1]["meta"]["scope"] == "current"
    assert stored[-1]["content"] == "The current network interface is eth0."


async def test_change_request_is_refused_without_model_or_command(make_api: MakeApi) -> None:
    api = make_api()
    sid = await api.new_session()
    _, events = await api.chat(sid, "Show nginx status and then restart it")
    assert (
        "".join(payload["text"] for event_name, payload in events if event_name == "token")
        == READ_ONLY_REFUSAL
    )
    assert events[-1][0] == "done"
    assert not api.llm.chat_calls and not api.llm.stream_calls
    stored = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert stored[-1]["content"] == READ_ONLY_REFUSAL


async def test_historical_gpu_question_never_substitutes_a_live_reading(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("Extended diagnostic history is unavailable.")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "GPU usage yesterday")
    answer = "".join(payload["text"] for event_name, payload in events if event_name == "token")
    assert "Extended diagnostic history is unavailable" in answer
    assert not api.llm.chat_calls
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "Extended diagnostic history is unavailable" in evidence
    assert all(
        tool["function"]["name"] != "get_live_system" for tool in llm.stream_calls[0]["tools"]
    )


def names(events: list[tuple[str, dict[str, object]]]) -> list[str]:
    return [event_name for event_name, _ in events]


async def test_full_chat_stream_order_and_persistence(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            text_chunks(
                "Between 02:30 and 03:30 IST (assumed) ",
                "java was OOM-killed [E4412], ",
                "which affected the process.",
            )
        ]
    )
    api = make_api(llm)
    sid = await api.new_session()
    resp, events = await api.chat(sid, "Was there an out-of-memory kill around 3am?")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-accel-buffering"] == "no"

    order = names(events)
    assert order[:2] == ["status", "status"]
    assert order[2] == "meta"
    first_token = order.index("token")
    assert set(order[3:first_token]) == {"status"}
    assert order[first_token:-1] == ["token"] * 3
    assert order[-1] == "done"
    assert sum(event_name in {"done", "error"} for event_name in order) == 1

    assert events[0][1]["stage"] == "time_extraction"
    assert events[1][1]["stage"] == "gathering"
    meta = events[2][1]
    assert meta["window"] == {"start": WINDOW_START, "end": WINDOW_END, "assumed": True}
    assert meta["topics"] == ["memory"]
    done = events[-1][1]
    assert done["event_ids"] == [4412]

    # persisted messages and session title
    messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "Was there an out-of-memory kill around 3am?"
    assert messages[1]["id"] == done["message_id"]
    assert messages[1]["content"].startswith("Between 02:30 and 03:30 IST")
    assert messages[1]["meta"]["window"] == meta["window"]
    assert messages[1]["meta"]["event_ids"] == done["event_ids"]
    sessions = (await api.client.get("/api/v1/sessions")).json()
    assert sessions[0]["title"] == "Was there an out-of-memory kill around 3am?"[:40]

    # the LLM saw the system prompt and the rendered evidence
    sent = llm.stream_calls[0]["messages"]
    assert sent[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert sent[-1]["role"] == "user"
    assert "TIME WINDOW: 2026-10-31 02:30 – 03:30 IST" in sent[-1]["content"]
    assert "[E4412]" in sent[-1]["content"]
    assert "\n\nQUESTION: Was there an out-of-memory kill around 3am?\n\n" in sent[-1]["content"]
    assert sent[-1]["content"].endswith(USER_TURN_REMINDER)

    # session state was updated for follow-ups
    repo = ChatRepo(api.container.chat_db)
    state = (await repo.get_session(sid)).state  # type: ignore[union-attr]
    assert state.last_window == (1793394000000, 1793397600000)
    assert state.last_topics == ["memory"]
    assert 4412 in state.last_event_ids


async def test_followup_reuses_window_and_history(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            text_chunks("Memory: OOM kill [E4412]."),
            text_chunks("Network: link down [E4417]."),
        ]
    )
    api = make_api(llm)
    sid = await api.new_session()
    _, first = await api.chat(sid, "Was there an out-of-memory kill around 3am?")
    _, second = await api.chat(sid, "and the network?")

    assert dict(first)["meta"]["window"] == dict(second)["meta"]["window"]
    assert dict(second)["meta"]["topics"] == ["network"]
    assert dict(second)["done"]["event_ids"] == [4417]

    sent = llm.stream_calls[1]["messages"]
    assert [message["role"] for message in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "Was there an out-of-memory kill around 3am?"
    assert sent[2]["content"] == "Memory: OOM kill [E4412]."
    assert "[E4417]" in sent[3]["content"]
    # earlier bundles/tool results are not replayed in history
    assert "EVENTS" not in sent[1]["content"]

    titled = (await api.client.get("/api/v1/sessions")).json()[0]
    assert titled["title"].startswith("Was there an out-of-memory kill")


async def test_disk_network_peak_and_format_followup_preserve_same_week(make_api: MakeApi) -> None:
    api = make_api()
    sid = await api.new_session()
    _, first = await api.chat(sid, "what is the highest disk and network usage in the past week")
    api.container.chat._router = FixedRouter("current")
    _, second = await api.chat(sid, "give me the data in tabular format")
    first_meta, second_meta = dict(first)["meta"], dict(second)["meta"]
    assert first_meta["topics"] == second_meta["topics"] == ["disk", "network"]
    assert first_meta["window"] == second_meta["window"]
    first_text = "".join(str(payload["text"]) for name, payload in first if name == "token")
    second_text = "".join(str(payload["text"]) for name, payload in second if name == "token")
    assert first_text == second_text
    assert "| Disk read | 200.00 KiB/s |" in first_text
    assert "| Disk write | 90,500.00 KiB/s |" in first_text
    assert "| Network received | 50.00 KiB/s |" in first_text
    assert "| Network sent | 30.00 KiB/s |" in first_text
    assert "host-wide sums" in first_text and "minutes" in first_text
    assert "cpu max" not in first_text and "[E" not in first_text
    assert not api.llm.stream_calls


async def test_explicit_table_uses_computed_rows_without_model_reformatting(
    make_api: MakeApi,
) -> None:
    api = make_api()
    sid = await api.new_session()
    _, events = await api.chat(sid, "highest cpu per day for the last 3 days in a table")
    answer = "".join(str(payload["text"]) for name, payload in events if name == "token")
    assert "| Day | Minutes recorded | cpu max |" in answer
    assert "\n\n- Highest cpu:" in answer
    assert "missing periods are not shown" in answer
    assert not api.llm.stream_calls


async def test_followup_after_historical_answer_ignores_a_current_route(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(
        stream=[
            text_chunks("Memory: OOM kill [E4412]."),
            text_chunks("Network: link down [E4417]."),
        ]
    )
    api = make_api(llm)
    api.container.chat._router = FixedRouter("current")
    ran: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        ran.append(argv)
        return 0, ""

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    await api.chat(sid, "Was there an out-of-memory kill around 3am?")
    _, second = await api.chat(sid, "and the network?")
    assert not ran  # no live command: the follow-up keeps the historical scope
    assert dict(second)["meta"]["window"] and "scope" not in dict(second)["meta"]


async def test_entity_explanation_followup_uses_prior_historical_evidence_after_live_turn(
    make_api: MakeApi, settings: Settings
) -> None:
    with sqlite3.connect(settings.events_db_path) as connection:
        connection.execute(
            "INSERT INTO events "
            "(id, ts, topic, severity, source, type, pid, process_name, message) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                4420,
                1793395691000,
                "memory",
                "critical",
                "journald",
                "oom_kill",
                912,
                "smbd",
                "Process smbd (pid 912) was OOM-killed",
            ),
        )

    llm = FakeLlm(
        stream=[
            text_chunks("The OOM killer killed smbd [E4420]."),
            tool_chunk("get_live_system", probe="system"),
            text_chunks("The current host reports Linux."),
            text_chunks("smbd is the Samba SMB file-sharing daemon [E4420]."),
        ]
    )
    api = make_api(llm)
    api.container.chat._router = FixedRouter("current")
    ran: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        ran.append(argv)
        return 0, "Linux x86_64"

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    await api.chat(sid, "Was there an out-of-memory kill around 3am?")
    await api.chat(sid, "Is smbd running now?")
    _, events = await api.chat(sid, "what is smbd and what does it do on this server")

    assert ran == [PROBES["system"]]
    assert events[-1][0] == "done"
    assert dict(events)["meta"]["window"]
    assert "scope" not in dict(events)["meta"]
    assert "[E4420]" in llm.stream_calls[-1]["messages"][-1]["content"]


async def test_history_is_limited_to_last_n_messages(make_api: MakeApi, settings: Settings) -> None:
    app_settings = settings.model_copy(update={"history_turns_messages": 2})
    llm = FakeLlm(stream=[text_chunks(f"a{i}") for i in range(3)])
    api = make_api(llm, app_settings)
    sid = await api.new_session()
    for i in range(3):
        await api.chat(sid, f"question {i} about disk")
    sent = llm.stream_calls[2]["messages"]
    assert [message["content"] for message in sent[1:3]] == ["question 1 about disk", "a1"]


async def test_tool_call_status_is_streamed(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_context_snapshot", event_id=4412),
            text_chunks("The snapshot shows java [E4412]."),
        ]
    )
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "why was it slow around 3am?")
    stages = [payload["stage"] for event_name, payload in events if event_name == "status"]
    assert "tool" in stages and stages.index("tool") > stages.index("analyzing")
    assert events[-1][0] == "done"
    messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert len(messages) == 2  # tool traffic is not persisted


async def test_llm_down_emits_single_error_event(make_api: MakeApi) -> None:
    api = make_api(FakeLlm(stream=[LlmUnavailableError()]))
    sid = await api.new_session()
    resp, events = await api.chat(sid, "why was it slow in the last hour?")
    assert resp.status_code == 200
    assert names(events)[-1] == "error"
    assert events[-1][1] == {
        "code": "llm_unavailable",
        "message": "Could not reach the local model.",
    }
    assert sum(event_name in {"done", "error"} for event_name in names(events)) == 1
    assert "meta" in names(events) and "token" not in names(events)
    messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert [message["role"] for message in messages] == ["user"]


async def test_llm_timeout_error_code(make_api: MakeApi) -> None:
    api = make_api(FakeLlm(stream=[LlmTimeoutError()]))
    sid = await api.new_session()
    _, events = await api.chat(sid, "why was it slow in the last hour?")
    assert events[-1][0] == "error" and events[-1][1]["code"] == "llm_timeout"


async def test_unexpected_failure_is_internal_error(make_api: MakeApi) -> None:
    api = make_api(FakeLlm(stream=[RuntimeError("kaboom")]))
    sid = await api.new_session()
    _, events = await api.chat(sid, "why was it slow in the last hour?")
    assert events[-1][0] == "error" and events[-1][1]["code"] == "internal_error"
    assert "kaboom" not in str(events[-1][1])


async def test_unknown_session_returns_404_with_unified_schema(make_api: MakeApi) -> None:
    api = make_api()
    resp, _ = await api.chat("00000000-0000-0000-0000-000000000000", "hello")
    assert resp.status_code == 404
    assert resp.json() == {
        "error": {"code": "session_not_found", "message": "That conversation does not exist."}
    }
    resp = await api.client.get("/api/v1/sessions/nope/messages")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "session_not_found"
    assert api.llm.stream_calls == []


async def test_request_validation_errors(make_api: MakeApi, settings: Settings) -> None:
    api = make_api(app_settings=settings.model_copy(update={"max_message_chars": 20}))
    sid = await api.new_session()
    url = f"/api/v1/sessions/{sid}/chat"
    for payload in ({"message": ""}, {"message": "   "}, {"message": "x" * 21}, {}, {"message": 5}):
        resp = await api.client.post(url, json=payload)
        assert resp.status_code == 422, payload
        assert resp.json()["error"]["code"] == "validation_error"
    resp = await api.client.post(
        url, content=b"not json", headers={"content-type": "application/json"}
    )
    assert resp.status_code == 422
    assert (await api.client.get("/api/v1/sessions?limit=0")).status_code == 422
    assert (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json() == []


async def test_session_endpoints(make_api: MakeApi) -> None:
    api = make_api(FakeLlm(stream=[text_chunks("ok")]))
    first_session = await api.new_session()
    second_session = await api.new_session()
    created = (await api.client.post("/api/v1/sessions")).json()
    assert set(created) == {"id", "title", "created_at", "last_active"}
    assert created["title"] == "New chat"
    await api.chat(first_session, "disk usage in the last hour")
    listed = (await api.client.get("/api/v1/sessions")).json()
    assert listed[0]["id"] == first_session  # most recently active first
    assert {first_session, second_session} <= {session["id"] for session in listed}
    assert len((await api.client.get("/api/v1/sessions?limit=2")).json()) == 2


async def test_too_old_window_returns_notice_without_llm(make_api: MakeApi) -> None:
    api = make_api()
    sid = await api.new_session()
    _, events = await api.chat(sid, "what happened 30 days ago?")
    assert names(events) == ["status", "token", "done"]
    assert "14 days" in str(events[1][1]["text"])
    assert api.llm.stream_calls == []
    messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert messages[1]["meta"]["window"] is None


async def test_missing_events_db_says_no_data(
    make_api: MakeApi, settings: Settings, tmp_path: Path
) -> None:
    app_settings = settings.model_copy(update={"events_db_path": str(tmp_path / "missing.db")})
    api = make_api(app_settings=app_settings)
    sid = await api.new_session()
    _, events = await api.chat(sid, "why was it slow in the last hour?")
    assert names(events) == ["status", "status", "meta", "token", "done"]
    assert events[3][1]["text"] == NO_DB_ANSWER
    assert api.llm.stream_calls == []
    assert not (tmp_path / "missing.db").exists()


async def test_health_ok_and_degraded(
    make_api: MakeApi, settings: Settings, tmp_path: Path
) -> None:
    api = make_api()
    body = (await api.client.get("/api/v1/health")).json()
    assert isinstance(body.pop("server_time"), int)
    assert body == {
        "status": "ok",
        "events_db": "ok",
        "last_metric_ts": 1793394000 + 59 * 60,
        "ollama": "ok",
    }
    api.llm.health_value = "unreachable"
    body = (await api.client.get("/api/v1/health")).json()
    assert body["status"] == "degraded" and body["ollama"] == "unreachable"

    app_settings = settings.model_copy(update={"events_db_path": str(tmp_path / "nope.db")})
    body = (await make_api(app_settings=app_settings).client.get("/api/v1/health")).json()
    assert body["events_db"] == "missing" and body["last_metric_ts"] is None
    assert body["status"] == "degraded"


async def test_events_db_is_never_modified_by_the_backend(
    make_api: MakeApi, events_db_path: Path
) -> None:
    before = events_db_path.read_bytes()
    api = make_api(FakeLlm(stream=[text_chunks("ok")]))
    sid = await api.new_session()
    await api.chat(sid, "why was it slow around 3am?")
    conn = sqlite3.connect(events_db_path)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 10
    conn.close()
    assert events_db_path.read_bytes()[:16] == before[:16]


async def test_unknown_api_route_without_spa(make_api: MakeApi) -> None:
    api = make_api()
    resp = await api.client.get("/api/v1/nope")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"
    resp = await api.client.get("/")
    assert resp.status_code == 404
    resp = await api.client.delete("/api/v1/sessions")
    assert resp.status_code == 405 and resp.json()["error"]["code"] == "method_not_allowed"


async def test_request_id_header(make_api: MakeApi) -> None:
    api = make_api()
    resp = await api.client.get("/api/v1/health", headers={"x-request-id": "abc123"})
    assert resp.headers["x-request-id"] == "abc123"
    assert len((await api.client.get("/api/v1/health")).headers["x-request-id"]) == 8


# ----------------------------------------------------------------------- SPA


async def test_spa_fallback_and_static_files(
    make_api: MakeApi, settings: Settings, spa_dir: Path
) -> None:
    api = make_api(app_settings=settings.model_copy(update={"serve_frontend_dir": str(spa_dir)}))
    sid = await api.new_session()
    for path in (
        "/",
        f"/c/{sid}",
        "/some/deep/link",
        "/..%2f..%2fsecret.txt",
        "/%2e%2e/secret.txt",
    ):
        resp = await api.client.get(path)
        assert resp.status_code == 200 and "SYSSAGE SPA" in resp.text, path
    asset = await api.client.get("/assets/app.js")
    assert asset.status_code == 200 and "console.log" in asset.text
    assert (await api.client.get("/assets/missing.js")).status_code == 200  # SPA fallback


async def test_spa_never_shadows_api(make_api: MakeApi, settings: Settings, spa_dir: Path) -> None:
    api = make_api(
        FakeLlm(stream=[text_chunks("ok")]),
        settings.model_copy(update={"serve_frontend_dir": str(spa_dir)}),
    )
    health = await api.client.get("/api/v1/health")
    assert health.headers["content-type"] == "application/json"
    assert health.json()["events_db"] == "ok"
    unknown = await api.client.get("/api/v1/unknown")
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "not_found"
    assert (await api.client.get("/api")).status_code == 404
    sid = await api.new_session()
    resp, events = await api.chat(sid, "disk in the last hour")
    assert resp.status_code == 200 and events[-1][0] == "done"
    assert (await api.client.get("/api/v1/sessions")).json()[0]["id"] == sid


async def test_spa_dir_without_index_is_ignored(
    make_api: MakeApi, settings: Settings, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    api = make_api(app_settings=settings.model_copy(update={"serve_frontend_dir": str(empty)}))
    assert (await api.client.get("/c/x")).status_code == 404


async def test_coverage_question_is_answered_from_the_database(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("Recording coverage is available for the stored period.")])
    api = make_api(llm)
    sid = await api.new_session()
    resp, events = await api.chat(sid, "for how many days you are running")

    assert resp.status_code == 200
    assert len(llm.stream_calls) == 1 and not llm.chat_calls
    assert names(events) == ["status", "token", "done"]
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "for how many days you are running" in evidence
    assert "has been recording since" in evidence and "Minutes of data recorded" in evidence
    assert "_Data source:" not in evidence
    assert llm.stream_calls[0]["tools"] is None


async def test_per_day_question_gives_precomputed_buckets_to_the_model(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("Time window analyzed: past 3 days. CPU peak was 97%.")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "highest cpu per day for the last 3 days")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert len(llm.stream_calls) == 1 and not llm.chat_calls
    assert text.startswith("Time window analyzed:")
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "| Day | Minutes recorded | cpu max |" in evidence
    assert "- Highest cpu: **97%**" in evidence
    assert "_Data source:" not in evidence
    assert "QUESTION: highest cpu per day for the last 3 days" in evidence
    messages = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert messages[1]["content"] == text


async def test_abnormal_behaviour_question_gets_an_event_report_without_a_table(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(stream=[text_chunks("Recorded notable events include an OOM kill [E4412].")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "did you see any abnormal behaviour around 3am?")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert len(llm.stream_calls) == 1 and not llm.chat_calls
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "notable events" in evidence and "**Events**" in evidence
    assert "| Day |" not in text and "| Hour |" not in text
    assert dict(events)["done"]["event_ids"]


async def test_health_report_prompt_requests_qualified_status_and_readable_findings(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(stream=[text_chunks("Overall status: attention needed.")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "Give me an overall health summary for the last one hour")
    assert events[-1][0] == "done"
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "Begin with a concise Overall status" in evidence
    assert "call the entire system healthy" in evidence
    assert "Use short, readable bullets" in evidence
    assert "group counts may include multiple services" in evidence
    assert "10-second average" in evidence


async def test_major_issues_question_names_the_failed_service_in_evidence(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(stream=[text_chunks("The app.service entered a failed state [E4415].")])
    api = make_api(llm)
    api.container.chat._router = FixedRouter("current")
    sid = await api.new_session()
    _, events = await api.chat(sid, "do we have any major issues occured in the past 2 week")
    assert events[-1][0] == "done"
    evidence = llm.stream_calls[0]["messages"][-1]["content"]
    assert "service failures" in evidence and "app.service" in evidence and "[E4415]" in evidence
    assert "cite a representative supporting event ID immediately" in evidence
    assert "Monitoring limitations" in evidence


async def test_running_services_question_runs_only_the_whitelisted_probe(
    make_api: MakeApi,
) -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_runner(argv: tuple[str, ...]) -> tuple[int, str]:
        calls.append(argv)
        return 0, "cron.service loaded active running Regular background program processing"

    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="services_running"),
            text_chunks("One service is running: cron.service."),
        ]
    )
    api = make_api(llm)
    api.container.chat._probes._runner = fake_runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "what all services are running in the system as daemon")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert len(llm.stream_calls) == 2
    assert calls == [PROBES["services_running"]]
    assert text == "One service is running: cron.service."
    assert "systemctl list-units" in llm.stream_calls[1]["messages"][-1]["content"]
    assert "what all services are running" in llm.stream_calls[1]["messages"][1]["content"]


async def test_capabilities_question_describes_data_sources_without_the_model(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm()
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "what are your capabilities")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert not llm.stream_calls and not llm.chat_calls
    assert "I'm **SysSage**" in text
    assert "`metrics_1m`" in text and "`nvidia-smi`" in text and "14 days of history" in text
    assert "_Data source:" not in text  # nothing was queried, so no source line


async def test_gpu_failure_is_reported_honestly(make_api: MakeApi) -> None:
    async def fake_runner(argv: tuple[str, ...]) -> tuple[int, str]:
        return 18, "Failed to initialize NVML: Driver/library version mismatch"

    api = make_api(
        FakeLlm(
            stream=[
                tool_chunk("get_live_system", probe="gpu"),
                text_chunks("GPU temperature cannot be determined because the driver failed."),
                text_chunks(
                    "GPU temperature is unavailable because the NVIDIA driver interface failed."
                ),
            ]
        )
    )
    api.container.chat._probes._runner = fake_runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "what about the GPU status")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert "NVIDIA driver interface failed" in text
    assert "version mismatch" not in text and "NVML" not in text


async def test_give_me_in_short_rewrites_the_previous_answer_only(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            text_chunks("Highest cpu: 97%, with limited coverage."),
            text_chunks("- CPU peak 97%; coverage was limited."),
        ]
    )
    api = make_api(llm)
    sid = await api.new_session()
    await api.chat(sid, "highest cpu per day for the last 3 days")
    _, events = await api.chat(sid, "give me in short")

    text = "".join(str(payload["text"]) for event_name, payload in events if event_name == "token")
    assert text == "- CPU peak 97%; coverage was limited."
    sent = llm.stream_calls[1]["messages"]
    assert len(sent) == 2 and sent[0]["role"] == "system"
    assert "Highest cpu" in sent[1]["content"]
    assert "_Data source" not in sent[1]["content"]
    assert llm.stream_calls[1]["tools"] is None


async def test_footer_is_not_replayed_to_the_model_as_history(make_api: MakeApi) -> None:
    llm = FakeLlm(
        stream=[
            text_chunks("Highest cpu: 97%."),
            text_chunks("It was the OOM killer [E4412]."),
        ]
    )
    api = make_api(llm)
    sid = await api.new_session()
    await api.chat(sid, "highest cpu per day for the last 3 days")
    await api.chat(sid, "why was memory exhausted around 3am?")

    history = llm.stream_calls[1]["messages"][2]["content"]
    assert "_Data source" not in history and "Highest cpu" in history


async def test_rename_session_changes_title_but_not_order(make_api: MakeApi) -> None:
    api = make_api(FakeLlm())
    first = await api.new_session()
    second = await api.new_session()
    resp = await api.client.patch(f"/api/v1/sessions/{first}", json={"title": "  Disk   alerts  "})
    assert resp.status_code == 200 and resp.json()["title"] == "Disk alerts"
    listed = (await api.client.get("/api/v1/sessions")).json()
    assert {session["id"]: session["title"] for session in listed}[first] == "Disk alerts"
    assert listed[0]["id"] == second  # renaming does not bump last_active


async def test_rename_rejects_blank_and_unknown(make_api: MakeApi) -> None:
    api = make_api(FakeLlm())
    sid = await api.new_session()
    blank = await api.client.patch(f"/api/v1/sessions/{sid}", json={"title": "   "})
    assert blank.status_code == 422 and blank.json()["error"]["code"] == "validation_error"
    empty = await api.client.patch(f"/api/v1/sessions/{sid}", json={"title": ""})
    assert empty.status_code == 422
    missing = await api.client.patch("/api/v1/sessions/nope", json={"title": "x"})
    assert missing.status_code == 404


async def test_delete_session_removes_it_and_its_messages(make_api: MakeApi) -> None:
    api = make_api(FakeLlm())
    sid = await api.new_session()
    await api.chat(sid, "what are your capabilities")
    assert (await api.client.delete(f"/api/v1/sessions/{sid}")).status_code == 204
    assert (await api.client.get("/api/v1/sessions")).json() == []
    assert (await api.client.get(f"/api/v1/sessions/{sid}/messages")).status_code == 404
    assert (await api.client.delete(f"/api/v1/sessions/{sid}")).status_code == 404
    rows = api.container.chat_db._conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()
    assert rows[0] == 0


async def test_general_health_question_gets_a_report_even_if_the_router_says_current(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(stream=[text_chunks("No notable events in the window.")])
    api = make_api(llm)
    api.container.chat._router = FixedRouter("current")
    ran: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        ran.append(argv)
        return 0, ""

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    _, events = await api.chat(sid, "how is the system")
    assert events[-1][0] == "done"
    assert not ran
    stored = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert stored[-1]["meta"]["window"] and "scope" not in stored[-1]["meta"]


async def test_named_service_status_is_live_even_if_the_router_says_historical(
    make_api: MakeApi,
) -> None:
    llm = FakeLlm(
        stream=[
            tool_chunk("get_live_system", probe="service", unit="ssh.service"),
            text_chunks("ssh.service is active (running)."),
        ]
    )
    api = make_api(llm)
    api.container.chat._router = FixedRouter("historical")
    ran: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        ran.append(argv)
        return 0, "Id=ssh.service\nActiveState=active\nSubState=running\nMainPID=7\nResult=success"

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    await api.chat(sid, "what is the status of ssh.service?")
    assert ran and ran[0][0] == "systemctl"
    stored = (await api.client.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert stored[-1]["meta"]["scope"] == "current"


async def test_historical_wording_keeps_the_historical_route(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("No service failures were recorded.")])
    api = make_api(llm)
    api.container.chat._router = FixedRouter("historical")
    ran: list[tuple[str, ...]] = []

    async def runner(argv: tuple[str, ...]) -> tuple[int, str]:
        ran.append(argv)
        return 0, ""

    api.container.chat._probes._runner = runner
    sid = await api.new_session()
    await api.chat(sid, "what was the status of ssh.service yesterday?")
    assert not ran


async def test_question_naming_an_event_id_looks_around_that_event(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("E4412 was an OOM kill of java [E4412].")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "tell me about event E4412")
    meta = dict(events)["meta"]
    assert meta["window"]["assumed"] is False
    assert meta["window"]["start"].startswith("2026-10-31T02:28")  # E4412 is 02:58 IST
    assert 4412 in dict(events)["done"]["event_ids"]


async def test_event_id_with_an_explicit_time_keeps_the_stated_window(make_api: MakeApi) -> None:
    llm = FakeLlm(stream=[text_chunks("Nothing else.")])
    api = make_api(llm)
    sid = await api.new_session()
    _, events = await api.chat(sid, "what else happened in the last hour besides E4412?")
    assert dict(events)["meta"]["window"]["assumed"] is False
