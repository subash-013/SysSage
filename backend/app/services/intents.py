"""Question intents that are answered directly from data instead of by the language model."""

from __future__ import annotations

import re
from enum import StrEnum

from app.services.coverage import is_coverage_question
from app.services.topic_extractor import keyword_topics


class Intent(StrEnum):
    CAPABILITIES = "capabilities"
    SHORTEN = "shorten"
    COVERAGE = "coverage"
    SERVICES_RUNNING = "services_running"
    GPU = "gpu"
    JOURNAL = "journal"
    REPORT = "report"


_CAPABILITIES_RE = re.compile(
    r"\b(?:capabilit\w*|abilities|features|functionalit\w*)\b"
    r"|\bwhat\s+(?:all\s+)?(?:can|could|do)\s+you\s+(?:do|offer|support|help|analy[sz]e|monitor)\b"
    r"|\bwhat\s+(?:all\s+)?(?:can|could)\s+i\s+ask\b"
    r"|\bhow\s+(?:can|do|could)\s+you\s+help\b"
    r"|\bwho\s+are\s+you\b|\bwhat\s+are\s+you\b|\bwhat\s+is\s+syssage\b|\babout\s+syssage\b"
    r"|^\s*(?:help|hi|hello|hey)\s*[?!.]*\s*$",
    re.I,
)
_SHORTEN_RE = re.compile(
    r"\bin\s+short\b|\bshort(?:er|en)?\b|\bbrief(?:ly)?\b|\bconcise(?:ly)?\b|\btl;?\s?dr\b"
    r"|\bsummari[sz]e\s+(?:it|that|this)\b|\bin\s+(?:one|1|two|2|a\s+few)\s+(?:line|sentence)s?\b",
    re.I,
)
MAX_SHORTEN_WORDS = 8
_SERVICES_RE = re.compile(
    r"\b(?:what|which)\s+(?:all\s+)?(?:the\s+)?(?:services?|daemons?)\b"
    r"|\b(?:list|show|give)\b.*\b(?:services|daemons)\b"
    r"|\b(?:running|active)\s+(?:services?|daemons?)\b"
    r"|\b(?:services?|daemons?)\b.*\brunning\b",
    re.I,
)
_SERVICES_EXCLUDE_RE = re.compile(r"\b(?:fail\w*|crash\w*|error\w*|restart\w*|stopp?\w*)\b", re.I)
_GPU_RE = re.compile(r"\b(?:gpus?|nvidia|cuda|vram|graphics\s+card)\b", re.I)
_JOURNAL_RE = re.compile(r"\b(?:journald|journalctl|systemd[- ]journal|journal)\b", re.I)
_REPORT_RE = re.compile(
    r"\b(?:abnormal\w*|anomal\w*|unusual|suspicious|anything\s+wrong"
    r"|what(?:'s|\s+is|\s+was)?\s+wrong|(?:any|some)\s+"
    r"(?:(?:major|significant|serious|critical)\s+)?(?:issues?|problems?|errors?)"
    r"|what(?:'s|\s+is|\s+was)?\s+happ\w*|going\s+on|overall|health\w*|summary|status"
    r"|how\s+is|how's)\b",
    re.I,
)
_USAGE_RE = re.compile(
    r"\b(?:usage|utili[sz]ation|highest|lowest|peak|maxim\w*|minim\w*|average|avg)\b", re.I
)
_ABOUT_RE = re.compile(r"\b(?:what|how)\s+about\b", re.I)
_WHY_RE = re.compile(r"\b(?:why|root\s+cause|cause|explain|because|reason)\b", re.I)


def detect_intent(question: str) -> Intent | None:
    if _CAPABILITIES_RE.search(question):
        return Intent.CAPABILITIES
    if (
        _SHORTEN_RE.search(question)
        and len(question.split()) <= MAX_SHORTEN_WORDS
        and keyword_topics(question) is None
        and not _WHY_RE.search(question)
    ):
        return Intent.SHORTEN
    if is_coverage_question(question):
        return Intent.COVERAGE
    if _GPU_RE.search(question):
        return Intent.GPU
    if _JOURNAL_RE.search(question):
        return Intent.JOURNAL
    if _SERVICES_RE.search(question) and not _SERVICES_EXCLUDE_RE.search(question):
        return Intent.SERVICES_RUNNING
    if _WHY_RE.search(question):
        return None
    if _REPORT_RE.search(question):
        return Intent.REPORT
    if keyword_topics(question) is not None and (
        _USAGE_RE.search(question) or _ABOUT_RE.search(question)
    ):
        return Intent.REPORT
    return None
