"""The shared track-remaining and confidence primitive."""
from __future__ import annotations

from nowplaying.orchestrator.hold import _remaining_and_confidence


def test_remaining_and_confidence_none_duration_is_open_ended():
    assert _remaining_and_confidence(1000.0, None, 1000.0) == (None, "high")


def test_remaining_and_confidence_high_during_confident_hold():
    # 200s hold, just started → ~200s left, well before the decay window → high.
    remaining, conf = _remaining_and_confidence(1000.0, 200, 1000.0)
    assert remaining == 200.0
    assert conf == "high"


def test_remaining_and_confidence_ramps_medium_then_low_in_decay():
    # decay window = min(CONFIDENCE_DECAY_WINDOW_S, 200/2) = 45s → starts at 45s left.
    # 30s left → first half of the window → medium.
    _, mid = _remaining_and_confidence(1000.0, 200, 1000.0 + 170)
    assert mid == "medium"
    # 10s left → second half → low.
    _, low = _remaining_and_confidence(1000.0, 200, 1000.0 + 190)
    assert low == "low"


def test_remaining_and_confidence_negative_past_end():
    remaining, conf = _remaining_and_confidence(1000.0, 200, 1000.0 + 210)
    assert remaining == -10.0       # past the hold's end
    assert conf == "low"


def test_remaining_and_confidence_decay_window_bounded_for_short_hold():
    # 20s hold → decay window bounded to 10s (half), so a confident phase exists.
    _, early = _remaining_and_confidence(1000.0, 20, 1000.0 + 5)   # 15s left
    assert early == "high"
    _, late = _remaining_and_confidence(1000.0, 20, 1000.0 + 16)   # 4s left
    assert late in ("medium", "low")
