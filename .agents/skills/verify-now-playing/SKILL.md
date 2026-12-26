---
name: verify-now-playing
description: The feature map of the now-playing repo. Says how to run the real app on made-up data with no Sonos, no audio device and no network, feed it matches while it runs, drive the Pi's screen, the record search and the dashboard in a headless browser, keep the evidence and clean up. Use before planning, building or checking a change to what is playing, picking a track or record, "Something wrong?", or the dashboard and play history.
---

# Verify now-playing

Areas and what they were proved on: [features/README.md](features/README.md).

**Never start `python -m nowplaying.main` on a development machine.** It searches the network for the user's real Sonos, subscribes to it and opens an audio capture. `replay.py` in this folder runs the same app without those.

## Routes

| Route | What runs | What it proves |
|---|---|---|
| `replay` | `replay.py`: the real app, routes, `Orchestrator`, `State`, capture event reader, recognizer cascade and databases, fed scripted steps. | What a match, a miss, a gap, a Sonos event or a pick does to the screen, the API and the history. |
| `real` | The deployed Pi, read-only: see below. | That a change works with a real record, real Shazam answers and real timing. |

Not covered by `replay`: the fingerprint cascade and the LLM decisions (both forced off, and a deployed Pi may have both on: look for `features: fingerprint=... llm=...` in its log), Shazam's own accuracy, the capture process and its levels, Sonos discovery, polling and queues, cover art, Wikipedia and Last.fm. A change to how a pick is held also needs the `real` route, because a fingerprint match asks the pick too.

## Set up once per checkout

From the repo root:

```bash
(cd pi && UV_PYTHON=3.13 uv sync --locked --all-extras)
(cd kiosk && pnpm install --frozen-lockfile && pnpm build)
```

Python 3.13 is what CI uses. Run the kiosk build again after any change under `kiosk/src`: the app serves `kiosk/dist`.

Playwright is not a dependency of this repo. Install it outside the checkout; `pnpm dlx playwright` only gives its command line, and the drives import it:

```bash
export PLAYWRIGHT_DIR=/tmp/verify-now-playing/playwright
npm install --prefix "$PLAYWRIGHT_DIR" playwright@1.66.1
"$PLAYWRIGHT_DIR/node_modules/.bin/playwright" install chromium
```

## Start from empty

Every block below needs these three set, again in each new shell. `RUN` is this run's evidence directory; give each run a new one.

```bash
export RUN=/tmp/verify-now-playing/pi-screen PORT=18431 PLAYWRIGHT_DIR=/tmp/verify-now-playing/playwright
```

```bash
mkdir "$RUN"
cp .agents/skills/verify-now-playing/scenarios/needle-down.jsonl "$RUN/steps.jsonl"
nohup pi/.venv/bin/python .agents/skills/verify-now-playing/replay.py "$RUN/steps.jsonl" --port "$PORT" > "$RUN/replay.out" 2> "$RUN/replay.log" < /dev/null &
echo $! > "$RUN/pid"
```

It creates `pi/data` in this checkout, writes the collection and past plays from `seed.json` through the app's own schemas, and listens on `127.0.0.1` only. It refuses to start when `pi/data` exists. The Python tests leave empty databases there; if that is all it holds, delete it. Otherwise it is somebody's data: use a fresh worktree.

It reads no `.env` and drops the Last.fm, Discogs, Anthropic, Sonos and fingerprint variables. An audit hook refuses every connection off this device and every subprocess, so nothing can reach Sonos, a Pi or a service. `replay: network refused (musicbrainz.org)` in `replay.log` is that hook working on the cover art lookup.

## Health check

```bash
until grep -q '"step": 2' "$RUN/replay.out"; do sleep 0.2; done
curl -s "http://127.0.0.1:$PORT/health"
[ "$(lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t)" = "$(cat "$RUN/pid")" ] && echo "this run's copy"
```

Expect `{"ok": true}` and `this run's copy` (the first prints no newline). `/health` is the same on every copy; the process id is what tells them apart. If the first line never ends, read `replay.log`.

## Feed it steps

`steps.jsonl` holds one JSON step per line. The replay runs the lines there at the start, then each line appended later:

```bash
echo '{"hear": {"artist": "The Paper Lanterns", "title": "Night Ferry", "offset": 30}}' >> "$RUN/steps.jsonl"
sleep 1; tail -1 "$RUN/replay.out"
```

`replay.out` gets one line per finished step with what is on screen, or an `error`.

| Step | Means |
|---|---|
| `{"sonos": {"source": "vinyl", "state": "PLAYING"}}` | A Sonos event. `source` is `vinyl` or `airplay`; for AirPlay add `title`, `artist`, `album`. |
| `{"capture": "audible"}` / `{"capture": "silent"}` | Sound came back / five seconds of quiet have passed. |
| `{"hear": {"artist": …, "title": …, "offset": 30}}` | A clip Shazam matches, 30 seconds into the track. Optional: `album`, `isrc`. |
| `{"hear": null}` | A clip Shazam does not know. |
| `"level_db": -50` on a `hear` | The clip's level. Default -20 (music); below -30 counts as no music. |
| `"instant": true` on a `hear` | The clip taken three seconds after the needle drops. |
| `{"musicbrainz": {"isrc": {"XX1": 201}, "releases": [{"mbid", "artist", "album", "year", "tracks": [{"position", "side", "title", "duration_seconds"}]}]}}` | What MusicBrainz will answer from now on. Until then it knows nothing. |
| `{"wait": 15}` | Wait 15 seconds, divided by `--speed`. |

Time is real. `--speed` shortens only `wait`. Track ends, how long a pick holds, the 45-second and 120-second timers and the 60-second history window use the clock, and nothing here can hurry them. Two ways to wait less:

- Match near the end: `"offset": 42` on the 45-second `Kettle` (record 102) reaches its listed end in three seconds; the next miss then moves on to `Doorbell`.
- Use record 102, `Short Songs`, whose tracks are 40 to 50 seconds.

A match counts against a pick only when its whole clip was recorded after it, so for twelve seconds after a pick nothing fed can end it.

The Pi takes a clip about every 15 seconds. Steps fed faster are fine for order, not for anything measured in seconds. The Shazam rate limiter is the real one: more than 60 clips in two minutes stops all matches for five minutes.

## Drive

`drives/<area>.mjs` drives one area in headless Chromium at the kiosk's 1920 by 1080, starting from the health check above with nothing fed since:

```bash
node .agents/skills/verify-now-playing/drives/pi-screen.mjs; echo "exit $?"
```

A drive stops at the first thing that is not as its area file says, leaves `<area>-failed.png` in `$RUN` and exits 1. `lib.mjs` has `feed`, `onScreen` and `get` for writing another.

## Evidence

All in `$RUN`, outside the checkout and `pi/data`: the numbered screenshots, `steps.jsonl` (what was fed), `replay.out` (what each step put on screen) and `replay.log` (the app's log). A screenshot plus the matching `replay.out` line proves a screen; for history, save `/api/history/recent` or copy `pi/data/play_history.sqlite` before cleanup.

## Clean up

Stops only the process this run started, and removes `pi/data` only if this run made it:

```bash
kill "$(cat "$RUN/pid")"
while kill -0 "$(cat "$RUN/pid")" 2>/dev/null; do sleep 0.2; done
[ "$(cat pi/data/.replay)" = "$(cat "$RUN/pid")" ] && rm -rf pi/data
ls pi/data; lsof -nP -iTCP:"$PORT" -sTCP:LISTEN; ls "$RUN"
```

Expect `No such file or directory` for `pi/data`, nothing on the port, and the evidence still there.

## Side by side

One replay per checkout: `pi/data` comes from the source file's path and cannot be moved. Two worktrees run at once with a different `PORT` and `RUN` each.

## The real route

The deployed Pi, at the host the install guide uses; replace it with the user's own. Read only: `GET` requests and the log. Never `POST` to it, and never open its screen and tap, because that changes what the user sees and their history.

```bash
curl -s http://nowplaying-pi.local:8080/api/now-playing
ssh pi@nowplaying-pi.local 'journalctl -u nowplaying-orchestrator -n 50 --no-pager'
```

A real check needs the change deployed (see `CLAUDE.md`), a real record on the turntable and the user there to play it, pick and say what the screen shows. Ask them; it cannot be done alone.
