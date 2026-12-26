"""Run the real now-playing app on made-up data, fed from a file of steps.

    pi/.venv/bin/python .agents/skills/verify-now-playing/replay.py STEPS --port N

STEPS is a file with one JSON step per line. The script runs the lines in it,
then keeps reading, so a line appended later is the next step. SKILL.md in
this folder lists the steps. One result line per step goes to stdout; the
app's own log goes to stderr.

Real: the app, its routes, the Orchestrator, State, the capture event reader,
the recognizer cascade and the databases. Replaced: Shazam's answer,
MusicBrainz's answers and the signal to the capture process. No Sonos, no
capture process, no .env; an audit hook refuses every other way out.
"""
from __future__ import annotations

import argparse
import asyncio
import functools
import json
import logging
import os
import signal
import sys
import time
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DATA = REPO / "pi" / "data"
MARKER = DATA / ".replay"
sys.path[:0] = [str(REPO / "pi"), str(REPO / "pi" / "scripts")]

LOOPBACK = {"127.0.0.1", "::1", "localhost", None}


def stay_on_this_device(event: str, args: tuple) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        host = args[1][0] if isinstance(args[1], tuple) else None
    elif event == "socket.getaddrinfo":
        host = args[0]
    elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
        raise PermissionError(f"replay: {event} refused")
    else:
        return
    if host not in LOOPBACK:
        raise OSError(f"replay: network refused ({host})")


for name in list(os.environ):
    if name.startswith(("LASTFM_", "SONOS_")) or name in (
        "ANTHROPIC_API_KEY", "DISCOGS_TOKEN", "FINGERPRINT_ENABLED",
    ):
        del os.environ[name]
sys.modules["sounddevice"] = None  # importing it now raises ImportError
sys.addaudithook(stay_on_this_device)

import shazamio
from discogs._db import open_db
from nowplaying import history
from nowplaying.discovery import musicbrainz_lookup
from nowplaying.orchestrator import (
    Orchestrator,
    State,
    _build_app,
    _init_optional_features,
    _should_pause_capture,
    _sonos_handlers,
    bootstrap,
)
from nowplaying.vinyl import runtime

log = logging.getLogger("replay")
heard: dict | None = None
musicbrainz: dict = {"isrc": {}, "releases": []}


class ScriptedShazam:
    """Answers in Shazam's own shape, with what the last `hear` step said."""

    async def recognize(self, _path: str) -> dict:
        if not heard:
            return {"matches": []}
        track = {"title": heard["title"], "subtitle": heard["artist"]}
        if heard.get("isrc"):
            track["isrc"] = heard["isrc"]
        if heard.get("album"):
            track["sections"] = [
                {"metadata": [{"title": "Album", "text": heard["album"]}]},
            ]
        match = {"offset": heard["offset"]} if "offset" in heard else {}
        return {"matches": [match], "track": track}


async def isrc_length(isrc: str, **_kw) -> int | None:
    return musicbrainz["isrc"].get(isrc)


async def no_release(*_args, **_kw) -> None:
    return None


async def release_by_name(artist: str, album: str, **_kw) -> dict | None:
    return next(
        (r for r in musicbrainz["releases"]
         if (r["artist"], r["album"]) == (artist, album)), None,
    )


def seed() -> None:
    """The made-up collection and past plays in seed.json, written through
    the app's own schemas."""
    data = json.loads((Path(__file__).parent / "seed.json").read_text())
    con = open_db()
    for rel in data["releases"]:
        con.execute(
            "INSERT INTO releases (id, artist, title, year, label, catno)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [rel[k] for k in ("id", "artist", "title", "year", "label", "catno")],
        )
        con.executemany(
            "INSERT INTO tracks (release_id, position, side, title, duration_seconds)"
            " VALUES (?, ?, ?, ?, ?)",
            [(rel["id"], pos, pos[0], title, secs) for pos, title, secs in rel["tracks"]],
        )
    con.close()
    history.init_db()
    with history._conn() as con:
        for s in data["sessions"]:
            at = int(time.time() - s["days_ago"] * 86400)
            for pos, title in s["tracks"]:
                con.execute(
                    "INSERT INTO plays (release_id, track_position, artist, title,"
                    " album, match_method, source, started_at, ended_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (s["release_id"], pos, s["artist"], title, s["album"],
                     s["match_method"], s["source"], at, at + 170),
                )
                at += 180


def write_clip(instant: bool) -> Path:
    """One second of silence, named as the capture process names a clip."""
    clips = DATA / "clips"
    clips.mkdir(exist_ok=True)
    kind = "instant" if instant else "heartbeat"
    path = clips / f"{int(time.time())}_{kind}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(32000))
    return path


async def run_step(step: dict, orch: Orchestrator, speed: float) -> None:
    global heard
    if "wait" in step:
        await asyncio.sleep(step["wait"] / speed)
    elif "musicbrainz" in step:
        musicbrainz.update(step["musicbrainz"])
    elif "sonos" in step:
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        await orch.on_sonos_event({"ts": ts, **step["sonos"]})
    elif "capture" in step or "hear" in step:
        if "hear" in step:
            heard = step["hear"]
            instant = bool(step.get("instant"))
            event = {
                "event": "heartbeat", "instant": instant,
                "clip": str(write_clip(instant).relative_to(REPO)),
                "level_db": step.get("level_db", -20.0),
            }
        else:
            event = {"event": step["capture"], "level_db": None}
        await runtime._dispatch_event(event, orch.on_heartbeat, orch.on_capture_state)
    else:
        raise ValueError(f"unknown step: {sorted(step)}")


async def feed(path: Path, orch: Orchestrator, speed: float) -> None:
    n = 0
    with path.open() as f:
        while True:
            where = f.tell()
            line = f.readline()
            if not line.endswith("\n"):
                f.seek(where)
                await asyncio.sleep(0.1)
                continue
            if not line.strip():
                continue
            n += 1
            out: dict = {"step": n}
            try:
                await run_step(json.loads(line), orch, speed)
            except Exception as e:
                log.exception("replay: step %d failed", n)
                out["error"] = repr(e)
            shown = orch.bcast._last or {}
            for k in ("state", "source", "track_position", "title", "match_method"):
                out[k] = shown.get(k)
            print(json.dumps(out), flush=True)


async def main() -> None:
    p = argparse.ArgumentParser(description="Feed the real app from a file of steps.")
    p.add_argument("steps", type=Path)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--speed", type=float, default=1.0, help="divides `wait` steps only")
    args = p.parse_args()
    if DATA.exists():
        sys.exit(f"replay: {DATA} already exists; not touching it (see Cleanup in SKILL.md)")
    DATA.mkdir()
    MARKER.write_text(str(os.getpid()))
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    seed()

    shazamio.Shazam = ScriptedShazam
    musicbrainz_lookup.recording_length_by_isrc = isrc_length
    musicbrainz_lookup.lookup_by_isrc = no_release
    musicbrainz_lookup.lookup_by_artist_album = release_by_name
    _sonos_handlers.signal_capture = lambda _sig: True
    # _build_app calls serve() with its defaults, 0.0.0.0:8080.
    bootstrap.serve = functools.partial(bootstrap.serve, host="127.0.0.1", port=args.port)

    llm, fingerprints = await _init_optional_features()
    state = State()
    state.capture_emit_paused = _should_pause_capture(state)
    _app, runner, bcast = await _build_app(state, llm)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    orch = Orchestrator(
        state=state, bcast=bcast, sonos_coord=None, stop=stop, llm=llm,
        fingerprint_enabled=fingerprints,
    )
    refreshing = asyncio.create_task(orch.feed_loop())
    feeding = asyncio.create_task(feed(args.steps, orch, args.speed))
    print(json.dumps({"ready": f"http://127.0.0.1:{args.port}", "pid": os.getpid()}), flush=True)
    await stop.wait()
    feeding.cancel()
    await refreshing
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
