"""Tests for POST /api/pin-track — the locked-album fast-path pin endpoint.

Covers the contract specified in
docs/features/tracklist-click-to-identify/plan.md:
  - happy path with canonical pinned payload
  - in-place state.last_vinyl mutation
  - broadcaster publish
  - 4xx machine-readable `reason` codes
  - case/whitespace tolerance on track_position
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

_PI_ROOT = Path(__file__).resolve().parents[1]
if str(_PI_ROOT) not in sys.path:
    sys.path.insert(0, str(_PI_ROOT))

from nowplaying import control  # noqa: E402
from nowplaying.main import State  # noqa: E402

pytestmark = pytest.mark.usefixtures("play_db")


def _mk_request(state, body):
    app = {"state": state, "broadcaster": MagicMock(publish=AsyncMock())}
    req = MagicMock(spec=web.Request)
    req.app = app
    req.json = AsyncMock(return_value=body)
    return req


def _locked_album(release_id=100):
    tracklist = [
        {"position": "A1", "side": "A", "title": "Endtroducing",
         "duration_seconds": 200},
        {"position": "B3", "side": "B", "title": "Stem / Long Stem",
         "duration_seconds": 540},
        {"position": "C2", "side": "C", "title": "Mutual Slump",
         "duration_seconds": None},
    ]
    return {
        "release_id": release_id,
        "track_position": "A1",
        "title": "Endtroducing",
        "side": "A",
        "artist": "DJ Shadow",
        "album": "Endtroducing",
        "year": 1996,
        "label": "Mo Wax",
        "catno": "MW059",
        "duration_seconds": 200,
        "tracklist": tracklist,
        "track_started_at": "2026-05-16T12:00:00Z",
        "art_url": "/art/100",
    }


def _run(coro):
    return asyncio.run(coro)


# ---- happy path -----------------------------------------------------


def test_pin_track_happy_path_returns_canonical_payload():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "B3"})
    resp = _run(control.pin_track(req))
    assert resp.status == 200
    import json
    payload = json.loads(resp.body.decode())
    assert payload["ok"] is True
    assert payload["release_id"] == 100
    assert payload["track_position"] == "B3"
    assert payload["title"] == "Stem / Long Stem"
    assert payload["duration_seconds"] == 540


def test_pin_track_makes_the_track_the_pick():
    from nowplaying.history import corrections

    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "B3"})
    req.app["broadcaster"]._last = {**_locked_album(), "source": "vinyl"}
    _run(control.pin_track(req))
    pick = state.pick
    assert (pick.release_id, pick.track_position, pick.duration_s) == (100, "B3", 540)
    saved = corrections.get(pick.correction_id)
    assert (saved["kind"], saved["release_id"], saved["track_position"]) == ("pick", 100, "B3")
    assert saved["before"] == {
        "release_id": 100, "track_position": "A1", "artist": "DJ Shadow",
        "title": "Endtroducing", "album": "Endtroducing",
    }
    assert state.last_vinyl["pick"] == {"id": pick.correction_id, "track_position": "B3"}


def test_pin_track_shows_the_track():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "B3"})
    _run(control.pin_track(req))
    lv = state.last_vinyl
    assert lv["track_position"] == "B3"
    assert lv["title"] == "Stem / Long Stem"
    assert lv["duration_seconds"] == 540
    assert lv["side"] == "B"
    assert lv["match_method"] == "user-identified"
    # release_id and other identity fields preserved
    assert lv["release_id"] == 100
    assert lv["artist"] == "DJ Shadow"


def test_pin_track_publishes_to_broadcaster():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "B3"})
    bcast = req.app["broadcaster"]
    _run(control.pin_track(req))
    bcast.publish.assert_awaited_once()
    published = bcast.publish.await_args[0][0]
    assert published["track_position"] == "B3"
    assert published["title"] == "Stem / Long Stem"


def test_pin_track_position_normalizes_case_and_whitespace():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": " b3 "})
    resp = _run(control.pin_track(req))
    assert resp.status == 200
    # Response normalizes to canonical casing from tracklist
    import json
    payload = json.loads(resp.body.decode())
    assert payload["track_position"] == "B3"
    assert state.pick.track_position == "B3"


def test_a_pick_with_no_length_never_runs_out():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "C2"})
    resp = _run(control.pin_track(req))
    import json
    payload = json.loads(resp.body.decode())
    assert payload["duration_seconds"] is None
    assert state.pick.duration_s is None
    # And last_vinyl drops the stale duration when the new track has none
    assert "duration_seconds" not in state.last_vinyl


# ---- 4xx error paths ------------------------------------------------


def test_pin_track_no_album_locked_when_last_vinyl_none():
    state = State()
    state.last_vinyl = None
    req = _mk_request(state, {"release_id": 100, "track_position": "A1"})
    resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["ok"] is False
    assert payload["reason"] == "no-album-locked"
    # No state mutation
    assert state.pick is None


def test_pin_track_no_album_locked_when_release_id_missing():
    state = State()
    state.last_vinyl = {"title": "Stem"}  # no release_id key
    req = _mk_request(state, {"release_id": 100, "track_position": "A1"})
    resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["reason"] == "no-album-locked"


def test_pin_track_release_id_mismatch():
    state = State()
    state.last_vinyl = _locked_album(release_id=100)
    req = _mk_request(state, {"release_id": 200, "track_position": "B3"})
    resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["reason"] == "release-id-mismatch"
    assert state.pick is None
    # last_vinyl untouched
    assert state.last_vinyl["track_position"] == "A1"


def test_pin_track_position_not_in_tracklist():
    # Z9 is not in the inline tracklist and also not in the catalog
    # (catalog returns None) → 400 position-not-in-tracklist.
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100, "track_position": "Z9"})
    with patch("nowplaying.control.pin_track.discogs_catalog.get_release", return_value=None):
        resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["reason"] == "position-not-in-tracklist"
    assert state.pick is None
    # last_vinyl untouched on failure
    assert state.last_vinyl["track_position"] == "A1"


def test_pin_track_bad_request_missing_field():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": 100})  # missing track_position
    resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["reason"] == "bad-request"


def test_pin_track_bad_request_wrong_type():
    state = State()
    state.last_vinyl = _locked_album()
    req = _mk_request(state, {"release_id": "not-an-int", "track_position": "A1"})
    resp = _run(control.pin_track(req))
    assert resp.status == 400
    import json
    payload = json.loads(resp.body.decode())
    assert payload["reason"] == "bad-request"


# ---- fallback / 503 -------------------------------------------------


def test_pin_track_503_when_orchestrator_not_ready():
    req = MagicMock(spec=web.Request)
    req.app = {"state": None, "broadcaster": None}
    resp = _run(control.pin_track(req))
    assert resp.status == 503


def test_pin_track_falls_back_to_catalog_when_payload_tracklist_empty():
    """Sparse Shazam-only payload that locked a release without
    hydrating the tracklist should still allow pinning by falling back
    to the local Discogs catalog (same path next_track uses).
    """
    state = State()
    state.last_vinyl = {
        "release_id": 100,
        "track_position": "A1",
        "artist": "DJ Shadow",
        "album": "Endtroducing",
        # no tracklist
    }
    rel = {
        "title": "Endtroducing", "artist": "DJ Shadow",
        "year": 1996, "label": "Mo Wax", "catno": "MW059",
        "tracks": [
            {"position": "B3", "side": "B", "title": "Stem / Long Stem",
             "duration_seconds": 540},
        ],
    }
    with patch.object(control.discogs_catalog, "get_release", return_value=rel):
        req = _mk_request(state, {"release_id": 100, "track_position": "B3"})
        resp = _run(control.pin_track(req))
    assert resp.status == 200
    assert state.pick.track_position == "B3"
    assert state.pick.duration_s == 540
