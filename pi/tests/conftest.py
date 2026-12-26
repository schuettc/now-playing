"""Suite-wide fixtures."""
from __future__ import annotations

import pytest

from nowplaying import art_cache


@pytest.fixture(autouse=True)
def _no_musicbrainz_spacing(monkeypatch):
    """Mocked MusicBrainz calls need no 1 req/s spacing between tests."""
    monkeypatch.setattr(art_cache, "MUSICBRAINZ_MIN_INTERVAL_S", 0.0)


@pytest.fixture
def play_db(tmp_path, monkeypatch):
    """An empty play history of the test's own. A pick saves a correction, so
    any test that makes one needs this."""
    from nowplaying.history import db

    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "play_history.sqlite")
    monkeypatch.setattr(db, "_paused_track", None)
    db.init_db()
    return db
