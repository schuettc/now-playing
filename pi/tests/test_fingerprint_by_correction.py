"""Fingerprints learned from a pick carry that pick's id, so undoing the
pick takes back exactly those and lets none in afterwards."""
from __future__ import annotations

import io
import sqlite3

import numpy as np
import pytest
import soundfile as sf

from nowplaying.vinyl import fingerprint, hygiene, promotion

OLD_SCHEMA = """
    CREATE TABLE fp_refs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        release_id INTEGER NOT NULL,
        track_position TEXT NOT NULL,
        track_position_s REAL NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(release_id, track_position, track_position_s)
    );
    CREATE TABLE fp_hashes (
        hash TEXT NOT NULL, ref_id INTEGER NOT NULL, offset INTEGER NOT NULL,
        FOREIGN KEY(ref_id) REFERENCES fp_refs(id) ON DELETE CASCADE
    );
    INSERT INTO fp_refs VALUES (1, 100, 'A1', 12.5, '2026-01-01T00:00:00+00:00');
    INSERT INTO fp_hashes VALUES ('abc', 1, 3);
"""


def _wav(freq: float = 440.0) -> bytes:
    t = np.arange(44100 * 3) / 44100
    audio = 0.4 * np.sin(2 * np.pi * freq * t * (1 + 0.1 * t))
    out = io.BytesIO()
    sf.write(out, audio.astype("float32"), 44100, format="WAV")
    return out.getvalue()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(fingerprint, "_undone_corrections", set())
    path = tmp_path / "fingerprint.db"
    fingerprint.init_db(path)
    return path


def _refs(path) -> list[tuple]:
    with sqlite3.connect(path) as c:
        return c.execute(
            "SELECT track_position_s, correction_id FROM fp_refs ORDER BY id"
        ).fetchall()


def test_an_older_database_keeps_its_fingerprints(tmp_path):
    path = tmp_path / "fingerprint.db"
    with sqlite3.connect(path) as c:
        c.executescript(OLD_SCHEMA)
    fingerprint.init_db(path)
    fingerprint.init_db(path)
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT * FROM fp_refs").fetchall() == [
            (1, 100, "A1", 12.5, "2026-01-01T00:00:00+00:00", None),
        ]
        assert c.execute("SELECT * FROM fp_hashes").fetchall() == [("abc", 1, 3)]


def test_forgetting_a_correction_deletes_only_its_refs_and_lets_no_more_in(db):
    fingerprint.add_ref(100, "A1", 0.0, _wav(), db)
    fingerprint.add_ref(100, "A1", 15.0, _wav(), db, correction_id=7)
    fingerprint.add_ref(100, "A1", 30.0, _wav(), db, correction_id=8)
    assert _refs(db) == [(0.0, None), (15.0, 7), (30.0, 8)]

    assert fingerprint.forget_correction(7, db) == 1
    assert _refs(db) == [(0.0, None), (30.0, 8)]

    assert fingerprint.add_ref(100, "A1", 45.0, _wav(), db, correction_id=7) is None
    assert _refs(db) == [(0.0, None), (30.0, 8)]


def test_forgetting_works_before_anything_was_ever_learned(tmp_path, monkeypatch):
    monkeypatch.setattr(fingerprint, "_undone_corrections", set())
    assert fingerprint.forget_correction(7, tmp_path / "none.db") == 0
    assert not (tmp_path / "none.db").exists()
    old = tmp_path / "old.db"
    with sqlite3.connect(old) as c:
        c.executescript(OLD_SCHEMA)
    assert fingerprint.forget_correction(7, old) == 0


@pytest.mark.asyncio
async def test_promotion_saves_the_pick_id_and_reports_an_undone_one(db):
    async def promote(at: float) -> bool:
        return await promotion.maybe_promote(
            100, "A1", at, _wav(), db_path=db, correction_id=7,
        )

    assert await promote(0.0) is True
    assert _refs(db) == [(0.0, 7)]
    fingerprint.forget_correction(7, db)
    assert await promote(15.0) is False
    assert _refs(db) == []


@pytest.mark.asyncio
async def test_the_clips_before_a_pick_are_saved_under_it(db, tmp_path, monkeypatch):
    import asyncio

    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "1010_heartbeat.wav").write_bytes(_wav())
    monkeypatch.setattr(hygiene, "CLIPS_DIR", clips)
    others = asyncio.all_tasks()
    assert await promotion.schedule_backfill_promotions(
        100, "A1", 1000, 1020, db_path=db, correction_id=7,
    ) == 1
    await asyncio.gather(*(asyncio.all_tasks() - others))
    assert _refs(db) == [(10.0, 7)]
