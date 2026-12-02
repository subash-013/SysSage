"""Keyword-based topic extraction (SPEC 10.6 table)."""

from __future__ import annotations

import re

from app.domain.constants import REAL_TOPICS, Topic

_RULES: tuple[tuple[re.Pattern[str], tuple[Topic, ...]], ...] = (
    (
        re.compile(r"\b(slow\w*|lag\w*|hang\w*|hung|freez\w*|sluggish\w*)", re.I),
        (Topic.CPU, Topic.MEMORY, Topic.DISK),
    ),
    (re.compile(r"\b(cpus?|processors?|load[- ]?avg|load average)\b", re.I), (Topic.CPU,)),
    (re.compile(r"\b(ram|memory|oom|swap\w*)\b|out[- ]of[- ]memory", re.I), (Topic.MEMORY,)),
    (
        re.compile(r"\b(disks?|storage|space|i/o|io|inodes?|filesystems?|latency|iops)\b", re.I),
        (Topic.DISK,),
    ),
    (
        re.compile(
            r"\b(network\w*|internet|bandwidth|connection\w*|wi-?fi|tcp|retransmissions?"
            r"|interfaces?|packets?)\b",
            re.I,
        ),
        (Topic.NETWORK,),
    ),
    (
        re.compile(r"\b(service\w*|crash\w*|fail\w*|restart\w*|daemon\w*)", re.I),
        (Topic.SERVICES, Topic.PROCESS),
    ),
    (
        re.compile(r"\b(login\w*|ssh\w*|sudo\w*|auth\w*|security|hack\w*|intruder\w*)", re.I),
        (Topic.SECURITY,),
    ),
    (
        re.compile(
            r"\b(kernel|dmesg|drivers?|cgroups?|containers?|temperature|thermal\w*"
            r"|gpus?|nvidia|ecc|edac|file[- ]?(?:handles?|descriptors?))\b",
            re.I,
        ),
        (Topic.KERNEL,),
    ),
    (re.compile(r"\b(process(?:es)?|pids?|threads?)\b", re.I), (Topic.PROCESS,)),
    (
        re.compile(r"\b(samba|smb\w*|file[- ]?shar\w*|network shares?|(?:dis|re)connect\w*)", re.I),
        (Topic.SERVICES, Topic.PROCESS, Topic.NETWORK, Topic.DISK, Topic.MEMORY),
    ),
)
# A root-cause question must not be narrowed by an incidental word such as "ssh".
_ALL_RE = re.compile(r"\b(overall|everything|health\w*|summary|root[- ]?cause|what caused)\b", re.I)
# "status" / "how is ..." only mean "everything" when no specific topic is named.
_WEAK_ALL_RE = re.compile(r"\b(status|how is)\b", re.I)


def keyword_topics(question: str) -> list[Topic] | None:
    """Topics matched by keywords, or ``None`` when no keyword matched.

    ``all`` (or an explicit "overall"-style keyword) expands to every real topic.
    """
    if _ALL_RE.search(question):
        return list(REAL_TOPICS)
    found: set[Topic] = set()
    for pattern, topics in _RULES:
        if pattern.search(question):
            found.update(topics)
    if not found:
        return list(REAL_TOPICS) if _WEAK_ALL_RE.search(question) else None
    return [topic for topic in REAL_TOPICS if topic in found]


def extract_topics(question: str) -> list[Topic]:
    """Keyword topics; no match means ``all``."""
    return keyword_topics(question) or list(REAL_TOPICS)


def expand_topics(names: list[str]) -> list[Topic]:
    """Normalise topic names (e.g. from the LLM): validate, expand ``all``, canonical order."""
    wanted: set[Topic] = set()
    for name in names:
        try:
            topic = Topic(name.strip().lower())
        except ValueError:
            continue
        if topic is Topic.ALL:
            return list(REAL_TOPICS)
        wanted.add(topic)
    return [topic for topic in REAL_TOPICS if topic in wanted]
