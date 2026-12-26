"""How long an estimate is good for: the fingerprint anchor's lifetime, and
the confidence a guess has left as its track runs out."""
from __future__ import annotations

# Anchors are refreshed on every strong fingerprint hit, so the grace only
# matters when matches stop right at the track boundary: it prevents flapping
# when the next track's first hit lands just after the nominal end.
ANCHOR_TTL_BUFFER_S = 15
# Confidence ramps down over the last stretch of a track, never more than
# half of it, so a short track has a confident phase too.
CONFIDENCE_DECAY_WINDOW_S = 45


def _confidence_for_remaining(remaining: float, total: float) -> str:
    """Confidence for ``remaining`` seconds left out of ``total``: 'high'
    until the final decay window, then 'medium' and 'low' as it runs out."""
    decay = min(float(CONFIDENCE_DECAY_WINDOW_S), total / 2.0)
    if remaining > decay:
        return "high"
    if decay <= 0:
        return "low"
    frac = 1.0 - max(0.0, remaining) / decay  # 0 at window start → 1 at end
    return "medium" if frac < 0.5 else "low"


def _remaining_and_confidence(
    monotonic_ts: float, duration_seconds: float | None, now_mono: float,
) -> tuple[float | None, str]:
    """``(seconds_remaining, confidence)`` for something that began at
    ``monotonic_ts`` and lasts ``duration_seconds``. No duration gives
    ``(None, 'high')``. The seconds go negative past the end."""
    if duration_seconds is None:
        return (None, "high")
    remaining = float(duration_seconds) - (now_mono - monotonic_ts)
    return (remaining, _confidence_for_remaining(remaining, float(duration_seconds)))


def _fingerprint_anchor_ttl_expired(anchor: dict, now_mono: float) -> bool:
    """True when the anchor has a duration and is past it plus the grace.
    Without one (a track with no listed length) it never expires here; it is
    cleared on an album-lock change or idle."""
    duration = anchor.get("duration_seconds")
    if duration is None:
        return False
    elapsed = now_mono - anchor["monotonic_ts"]
    return elapsed > duration + ANCHOR_TTL_BUFFER_S
