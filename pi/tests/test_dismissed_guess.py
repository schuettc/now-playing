"""A refused guess stays away for five minutes."""
from __future__ import annotations

from nowplaying.orchestrator.guess import DISMISSED_GUESS_TTL_S, _guess_is_dismissed


def test_helper_returns_false_for_missing_entry():
    assert _guess_is_dismissed({}, 100, "A1", 0.0) is False


def test_helper_returns_true_within_ttl():
    d = {(100, "A1"): 1000.0}
    assert _guess_is_dismissed(d, 100, "A1", 1000.0 + 100.0) is True


def test_helper_evicts_and_returns_false_past_ttl():
    d = {(100, "A1"): 1000.0}
    assert (
        _guess_is_dismissed(d, 100, "A1", 1000.0 + DISMISSED_GUESS_TTL_S + 1)
        is False
    )
    assert (100, "A1") not in d, "stale entries should evict on read"


def test_helper_different_release_or_position_does_not_match():
    d = {(100, "A1"): 1000.0}
    assert _guess_is_dismissed(d, 200, "A1", 1000.0) is False
    assert _guess_is_dismissed(d, 100, "A2", 1000.0) is False
