from __future__ import annotations

import pytest

from app.domain.constants import REAL_TOPICS, Topic
from app.services.topic_extractor import expand_topics, extract_topics, keyword_topics


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Why was the system slow?", {Topic.CPU, Topic.MEMORY, Topic.DISK}),
        ("it keeps freezing", {Topic.CPU, Topic.MEMORY, Topic.DISK}),
        ("Was there an out-of-memory kill last night?", {Topic.MEMORY}),
        ("how much swap was used", {Topic.MEMORY}),
        ("is the disk full? storage space", {Topic.DISK}),
        ("any I/O trouble", {Topic.DISK}),
        ("and what about the network?", {Topic.NETWORK}),
        ("wifi dropped my connection", {Topic.NETWORK}),
        ("Did any service fail yesterday?", {Topic.SERVICES, Topic.PROCESS}),
        ("the daemon restarted", {Topic.SERVICES, Topic.PROCESS}),
        ("Any suspicious logins this week?", {Topic.SECURITY}),
        ("sudo and ssh activity", {Topic.SECURITY}),
        ("kernel driver messages in dmesg", {Topic.KERNEL}),
        ("slow network", {Topic.CPU, Topic.MEMORY, Topic.DISK, Topic.NETWORK}),
        (
            "samba share disconnected",
            {Topic.SERVICES, Topic.PROCESS, Topic.NETWORK, Topic.DISK, Topic.MEMORY},
        ),
    ],
)
def test_keyword_topics(question: str, expected: set[Topic]) -> None:
    assert set(extract_topics(question)) == expected


@pytest.mark.parametrize(
    "question",
    [
        "Give me an overall health summary",
        "how is the box",
        "everything ok?",
        "status please",
        "What was the root cause? SSH still worked",
        "what caused the outage last night",
    ],
)
def test_all_keywords_expand_to_every_topic(question: str) -> None:
    assert extract_topics(question) == list(REAL_TOPICS)


def test_no_match_means_all_but_keyword_topics_reports_none() -> None:
    assert keyword_topics("hello there") is None
    assert extract_topics("hello there") == list(REAL_TOPICS)


def test_topics_are_in_canonical_order() -> None:
    topics = extract_topics("network and disk and memory")
    assert topics == [Topic.MEMORY, Topic.DISK, Topic.NETWORK]


def test_expand_topics_validates_names() -> None:
    assert expand_topics(["Network", "bogus", "cpu"]) == [Topic.CPU, Topic.NETWORK]
    assert expand_topics(["disk", "all"]) == list(REAL_TOPICS)
    assert expand_topics(["bogus"]) == []


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("highest cpu usage per day for the past 5 days", [Topic.CPU]),
        ("what is the processor load average", [Topic.CPU]),
        ("how is the network", [Topic.NETWORK]),
        ("what is the status of the disk", [Topic.DISK]),
        ("how is the system", list(REAL_TOPICS)),
        ("what is the status of the system now", list(REAL_TOPICS)),
    ],
)
def test_specific_topics_win_over_weak_all_words(question: str, expected: list[Topic]) -> None:
    assert extract_topics(question) == expected
