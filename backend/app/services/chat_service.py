"""End-to-end handling of one chat message (SPEC 10.6 ``chat_service``)."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.db.chat_repo import ChatRepo
from app.domain.constants import Topic
from app.domain.diagnostics import diagnostic_metric
from app.domain.models import Bundle, ChatMessage, ChatSession, SessionState, TimeWindow
from app.errors import AppError, AppValidationError
from app.llm.dspy_routing import RoutingModel
from app.llm.prompts import EVIDENCE_ANSWER_PROMPT, SHORTEN_SYSTEM, SYSTEM_PROMPT, build_user_turn
from app.llm.schemas import LlmMessage
from app.logging_setup import log_stage, session_id_var
from app.schemas.stream import (
    StreamEvent,
    done_event,
    error_event,
    meta_event,
    status_event,
    token_event,
)
from app.services.bundle_renderer import render_bundle
from app.services.coverage import coverage_answer
from app.services.diagnostic_feedback import UNSUPPORTED_REQUEST, requests_unsupported_output
from app.services.direct_answers import (
    SOURCE_EVENTS,
    SOURCE_METRICS,
    capabilities_answer,
    disk_network_peak_answer,
    journal_answer,
    report_answer,
    strip_source_footer,
    table_answer,
    with_source,
)
from app.services.gatherer import Gatherer
from app.services.granularity import (
    choose_granularity,
    is_disk_network_peak_question,
    is_format_followup,
    wants_table,
)
from app.services.intents import Intent, detect_intent
from app.services.live_diagnostics import (
    LIVE_SYSTEM_PROMPT,
    READ_ONLY_REFUSAL,
    has_current_cue,
    inherits_previous_scope,
    is_historical_entity_followup,
    is_historical_question,
    is_live_question,
    requests_change,
)
from app.services.orchestrator import Orchestrator, OrchestratorResult
from app.services.session_service import SessionService
from app.services.system_probes import SystemProbes, can_read_journal
from app.services.time_extractor import TimeExtractor

logger = logging.getLogger(__name__)
_EVENT_REF_RE = re.compile(r"(?<![\w.])\[?E(\d{1,12})\]?(?![\w.])", re.I)
_EXPLICIT_TIME_RE = re.compile(
    r"\b(?:last|past|ago|yesterday|today|tonight|between|since|am|pm)\b|\d{1,2}:\d{2}", re.I
)

TITLE_CHARS = 40
NO_DB_ANSWER = (
    "I can't read any recorded system data yet: the SysSage events database is missing or "
    "empty, so the collector daemon may not be running. Start the daemon, give it a few "
    "minutes to record, and ask again."
)
_TOPIC_WORDS = {
    Topic.CPU: "CPU",
    Topic.MEMORY: "memory",
    Topic.DISK: "disk",
    Topic.NETWORK: "network",
    Topic.SERVICES: "service",
    Topic.KERNEL: "kernel",
    Topic.PROCESS: "process",
    Topic.SECURITY: "security",
}


def _topics_phrase(topics: list[Topic]) -> str:
    if len(topics) >= 8:
        return "system"
    words = [_TOPIC_WORDS[topic] for topic in topics[:3]]
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


class ChatService:
    def __init__(
        self,
        settings: Settings,
        sessions: SessionService,
        repo: ChatRepo,
        time_extractor: TimeExtractor,
        gatherer: Gatherer,
        orchestrator: Orchestrator,
        probes: SystemProbes | None = None,
        clock: Callable[[], datetime] | None = None,
        router: RoutingModel | None = None,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._repo = repo
        self._time = time_extractor
        self._gatherer = gatherer
        self._orchestrator = orchestrator
        self._probes = probes or SystemProbes()
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._tz: ZoneInfo = settings.tzinfo
        self._router = router

    def validate_message(self, message: str) -> str:
        text = message.strip()
        if not text:
            raise AppValidationError("The message must not be empty.")
        if len(text) > self._settings.max_message_chars:
            raise AppValidationError(
                f"The message is too long (maximum {self._settings.max_message_chars} characters)."
            )
        return text

    async def stream(self, session_id: str, message: str) -> AsyncIterator[StreamEvent]:
        """Yield SSE events for one message; always ends with exactly one done/error event."""
        session_id_var.set(session_id)
        try:
            async for event in self._run(session_id, message):
                yield event
        except AppError as exc:
            logger.warning("chat failed", extra={"code": exc.code, "error": exc.message})
            yield error_event(exc.code, exc.message)
        except Exception:
            logger.exception("unexpected chat failure")
            yield error_event("internal_error", "Something went wrong on the server.")

    async def _run(self, session_id: str, message: str) -> AsyncIterator[StreamEvent]:
        text = self.validate_message(message)
        session = await self._sessions.require(session_id)
        history = await self._repo.recent_messages(
            session_id, self._settings.history_turns_messages
        )
        first_message = await self._repo.count_messages(session_id) == 0
        await self._repo.add_message(session_id, "user", text)
        if first_message:
            await self._repo.touch(session_id, title=" ".join(text.split())[:TITLE_CHARS])
        else:
            await self._repo.touch(session_id)

        intent = detect_intent(text)
        route = None
        change_requested = requests_change(text)
        unsupported = requests_unsupported_output(text)
        if (
            not change_requested
            and not unsupported
            and self._router is not None
            and intent
            not in (
                Intent.CAPABILITIES,
                Intent.SHORTEN,
                Intent.COVERAGE,
            )
        ):
            yield status_event("analyzing", "Classifying the diagnostic question…")
            conversation = "\n".join(
                f"{chat_message.role}: {strip_source_footer(chat_message.content)[:2000]}"
                for chat_message in history
            )
            route = await self._router.classify(text, conversation)
        previous_message = next(
            (
                chat_message
                for chat_message in reversed(history)
                if chat_message.role == "assistant"
            ),
            None,
        )
        previous_question = next(
            (
                chat_message.content
                for chat_message in reversed(history)
                if chat_message.role == "user"
            ),
            "",
        )
        previous_live = bool(
            previous_message
            and previous_message.meta
            and previous_message.meta.get("scope") == "current"
        )
        if route == "current" and any(
            chat_message.role == "assistant"
            and chat_message.meta
            and chat_message.meta.get("window")
            and chat_message.meta.get("scope") != "current"
            and is_historical_entity_followup(text, chat_message.content)
            for chat_message in reversed(history)
        ):
            route = "historical"
        if (
            route == "current"
            and not previous_live
            and previous_message is not None
            and previous_message.meta
            and previous_message.meta.get("window")
            and (inherits_previous_scope(text) or is_format_followup(text))
        ):
            route = "historical"
        if (
            route == "historical"
            and is_live_question(text, previous_live=previous_live)
            and not is_historical_question(text)
        ):
            # An unambiguous "now" question (a named service, a PID, "listening"...) is never
            # answered from history, whatever the model classified.
            route = "current"
        if (
            route == "current"
            and intent is Intent.REPORT
            and not has_current_cue(text)
            and not is_live_question(text)
        ):
            # "how is the system" / "status" wants a health report, not one live reading.
            route = "historical"
        if change_requested or route == "change" or unsupported or route == "unsupported":
            refusal = (
                READ_ONLY_REFUSAL if change_requested or route == "change" else UNSUPPORTED_REQUEST
            )
            yield token_event(refusal)
            saved = await self._repo.finish_turn(
                session_id,
                refusal,
                {"window": None, "topics": [], "event_ids": []},
                session.state,
                None,
            )
            yield done_event(saved.id, [])
            return
        if (route == "historical" or is_historical_question(text)) and intent in (
            Intent.SERVICES_RUNNING,
            Intent.JOURNAL,
            Intent.GPU,
        ):
            intent = Intent.REPORT if intent is Intent.GPU else None
        live = (
            route == "current"
            if route is not None
            else (
                is_live_question(text, previous_live=previous_live)
                or intent in (Intent.GPU, Intent.SERVICES_RUNNING)
            )
        )
        if (
            live
            and not is_historical_question(text)
            and intent
            not in (
                Intent.CAPABILITIES,
                Intent.SHORTEN,
                Intent.COVERAGE,
            )
        ):
            yield status_event("analyzing", "Selecting approved read-only diagnostics…")
            messages: list[LlmMessage] = [
                {"role": "system", "content": LIVE_SYSTEM_PROMPT},
                *[
                    {
                        "role": chat_message.role,
                        "content": strip_source_footer(chat_message.content),
                    }
                    for chat_message in history
                ],
                {"role": "user", "content": text},
            ]
            answer = ""
            async for output in self._orchestrator.run(messages, set(), live=True):
                if isinstance(output, OrchestratorResult):
                    answer = output.answer
                else:
                    yield output
            saved = await self._repo.finish_turn(
                session_id,
                answer,
                {"window": None, "topics": [], "event_ids": [], "scope": "current"},
                session.state,
                None,
            )
            yield done_event(saved.id, [])
            return
        previous_answer = next(
            (
                strip_source_footer(chat_message.content)
                for chat_message in reversed(history)
                if chat_message.role == "assistant"
            ),
            None,
        )
        if intent is Intent.SHORTEN and previous_answer:
            yield status_event("analyzing", "Shortening the previous answer…")
            messages = [
                {"role": "system", "content": SHORTEN_SYSTEM},
                {"role": "user", "content": f"ANSWER TO SHORTEN:\n{previous_answer}"},
            ]
            short = ""
            async for part in self._orchestrator.stream_plain(messages):
                if isinstance(part, str):
                    short = part or previous_answer
                else:
                    yield part
            shorten_meta: dict[str, Any] = {"window": None, "topics": [], "event_ids": []}
            if previous_live:
                shorten_meta["scope"] = "current"
            saved = await self._repo.finish_turn(
                session_id, short, shorten_meta, session.state, None
            )
            yield done_event(saved.id, [])
            return
        if intent is Intent.SHORTEN:
            intent = None
        if intent is not None and intent is not Intent.REPORT:
            yield status_event("analyzing", "Reading the data…")
            answer_text = await self._direct_answer(intent)
            if intent is Intent.CAPABILITIES or answer_text == NO_DB_ANSWER:
                yield token_event(answer_text)
            else:
                evidence = strip_source_footer(answer_text)
                answer_text = ""
                messages = [
                    {"role": "system", "content": EVIDENCE_ANSWER_PROMPT},
                    {"role": "user", "content": f"QUESTION:\n{text}\n\nEVIDENCE:\n{evidence}"},
                ]
                async for part in self._orchestrator.stream_plain(messages):
                    if isinstance(part, str):
                        answer_text = part
                    else:
                        yield part
            direct_meta: dict[str, Any] = {"window": None, "topics": [], "event_ids": []}
            if intent in (Intent.SERVICES_RUNNING, Intent.GPU):
                direct_meta["scope"] = "current"
            saved = await self._repo.finish_turn(
                session_id, answer_text, direct_meta, session.state, None
            )
            yield done_event(saved.id, [])
            return

        yield status_event("time_extraction", "Resolving time window…")
        with log_stage(logger, "time_extraction"):
            extraction = await self._time.extract(text, session.state)

        if extraction.window is None:
            notice = extraction.notice or "There is no data for that period."
            yield token_event(notice)
            meta: dict[str, Any] = {
                "window": None,
                "topics": [topic.value for topic in extraction.topics],
                "event_ids": [],
            }
            saved = await self._repo.finish_turn(session_id, notice, meta, session.state, None)
            yield done_event(saved.id, [])
            return

        window, topics = extraction.window, extraction.topics
        peak_overview = is_disk_network_peak_question(text) or bool(
            is_format_followup(text)
            and previous_message
            and previous_message.meta
            and previous_message.meta.get("window")
            and is_disk_network_peak_question(previous_question)
        )
        event_match = _EVENT_REF_RE.search(text)
        if event_match and window.assumed and not _EXPLICIT_TIME_RE.search(text):
            # "tell me about E11": look where the event is, not at an assumed recent window.
            around = await self._gatherer.event_window(
                int(event_match.group(1)), timedelta(minutes=30)
            )
            if around is not None:
                window = around
        yield status_event("gathering", f"Collecting {_topics_phrase(topics)} events…")
        with log_stage(logger, "gather"):
            granularity = None if peak_overview else choose_granularity(text, window)
            metric = diagnostic_metric(text)
            bundle = await self._gatherer.gather(window, topics, granularity, metric)
        topic_names = [topic.value for topic in topics]
        yield meta_event(
            window.start.astimezone(self._tz),
            window.end.astimezone(self._tz),
            window.assumed,
            topic_names,
        )

        answer = ""
        cited: list[int] = []
        if not bundle.db_available:
            yield token_event(NO_DB_ANSWER)
            answer = NO_DB_ANSWER
        elif peak_overview:
            answer = strip_source_footer(disk_network_peak_answer(bundle, self._tz))
            yield token_event(answer)
        elif (
            wants_table(text)
            and granularity is not None
            and (bundle.buckets or bundle.diagnostic_metric)
        ):
            answer = strip_source_footer(table_answer(bundle, self._tz))
            yield token_event(answer)
        else:
            prepared = ""
            if granularity is not None and (bundle.buckets or bundle.diagnostic_metric):
                prepared = strip_source_footer(table_answer(bundle, self._tz))
            elif intent is Intent.REPORT:
                prepared = strip_source_footer(report_answer(bundle, self._tz))
            yield status_event("analyzing", "Analyzing the evidence…")
            messages = self._build_messages(history, bundle, text)
            if prepared:
                messages[-1]["content"] = build_user_turn(
                    prepared + "\n\nUse the precomputed values and requested buckets exactly; "
                    "do not replace missing data with zero or discard coverage limitations.",
                    text,
                )
                if intent is Intent.REPORT and granularity is None:
                    messages[-1]["content"] += (
                        f"\n\nWINDOW_ASSUMED={str(bundle.window.assumed).lower()}. "
                        "When WINDOW_ASSUMED=false, do not add 'assumed' to the answer. "
                        "RESPONSE FORMAT: Begin with a concise Overall status and the resolved "
                        "time window (do not say 'provided by the user' for a relative request; "
                        "mark assumed ONLY if the evidence explicitly marks it assumed). "
                        "Use short, readable bullets for the important findings, explaining "
                        "which service or component was affected, what happened, when and why "
                        "it matters, without guessing impact or cause. Describe each issue in "
                        "plain language and cite a representative supporting event ID immediately "
                        "after it; do not list event IDs without explaining the issue or equate "
                        "them with failures. For pressure events, report the event's measured "
                        "value, threshold and duration when available, with its event ID. "
                        "For failed services, name the affected unit and its observed failed "
                        "state. Do not claim a whole-host crash or impact without evidence. "
                        "If warning/error evidence "
                        "shows repeated restarts or failures, start with 'Overall status: "
                        "Attention needed'; do not "
                        "call the entire system healthy or claim no non-collector issue was "
                        "established. If no issue was recorded, say so "
                        "qualified by available evidence, not that every component is healthy. "
                        "For service state/restart groups, identify the latest named service "
                        "and report the measured restart counter change between samples when "
                        "provided; group counts may include multiple services and restart "
                        "counters can reset, so do not equate group counts or counter changes "
                        "with a total number of restarts over the whole window. "
                        "CPU PSI is the percentage of time tasks waited for CPU over the "
                        "10-second average shown, not CPU usage; "
                        "do not call a peak abnormal without a supported threshold or event. "
                        "Put collector/coverage errors in a separate 'Monitoring limitations' "
                        "section, not among system faults. A top-process RSS snapshot "
                        "alone is NOT high system memory usage, a full-window peak or a problem. "
                        "Do not call it an issue without corroborating memory pressure/OOM data. "
                        " Include relevant measured values, threshold/duration when given, "
                        "count and latest time, not just the event ID. "
                        "Do not repeat the findings or list unrelated top-process memory."
                        " Describe collector limitations in plain language (for example: "
                        "'cgroup monitoring sampled only part of the visible groups'), rather "
                        "than copying internal collector_error messages."
                    )
            with log_stage(logger, "llm"):
                async for output in self._orchestrator.run(messages, set(bundle.event_ids)):
                    if isinstance(output, OrchestratorResult):
                        answer, cited = output.answer, output.cited_ids
                    else:
                        yield output

        message_id = await self._save(
            session_id, session, window, topic_names, bundle, answer, cited
        )
        yield done_event(message_id, cited)

    async def _direct_answer(self, intent: Intent) -> str:
        """Gather deterministic description/recording/journal evidence before composition."""
        if intent is Intent.CAPABILITIES:
            return capabilities_answer(
                self._settings.retention_events_days, self._settings.ollama_model
            )
        history = await self._gatherer.history()
        if history is None:
            return NO_DB_ANSWER
        days = self._settings.retention_events_days
        if intent is Intent.JOURNAL:
            end = self._clock()
            start = end - timedelta(days=days)
            groups = await self._gatherer.notable_groups(start, end)
            return journal_answer(
                groups, history.daemon_started_ts, can_read_journal(), days, self._tz
            )
        return with_source(
            coverage_answer(history, self._tz, days),
            f"{SOURCE_METRICS} (first/last minute, row count) and {SOURCE_EVENTS}, "
            "event type `daemon_started`",
        )

    def _build_messages(
        self, history: list[ChatMessage], bundle: Bundle, question: str
    ) -> list[LlmMessage]:
        messages: list[LlmMessage] = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages += [
            {"role": chat_message.role, "content": strip_source_footer(chat_message.content)}
            for chat_message in history
        ]
        rendered = render_bundle(bundle, self._tz)
        messages.append({"role": "user", "content": build_user_turn(rendered, question)})
        return messages

    async def _save(
        self,
        session_id: str,
        session: ChatSession,
        window: TimeWindow,
        topic_names: list[str],
        bundle: Bundle,
        answer: str,
        cited: list[int],
    ) -> int:
        meta = {
            "window": {
                "start": window.start.astimezone(self._tz).isoformat(),
                "end": window.end.astimezone(self._tz).isoformat(),
                "assumed": window.assumed,
            },
            "topics": topic_names,
            "event_ids": cited,
        }
        state = SessionState(
            last_window=(window.start_ms, window.end_ms),
            last_topics=topic_names,
            last_event_ids=cited or bundle.event_ids,
            timezone=session.state.timezone or self._settings.timezone,
            last_window_assumed=window.assumed,
        )
        saved = await self._repo.finish_turn(session_id, answer, meta, state, None)
        return saved.id
