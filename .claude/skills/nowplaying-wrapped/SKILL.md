---
name: nowplaying-wrapped
description: Use when the user asks for a recap of their vinyl listening — "my Wrapped", "how many minutes of vinyl did I play this year", "what were my top records/artists", "my year in records" — or wants to open, share or install the Wrapped page. Reads the play log over HTTP; changes nothing.
---

# Now Playing — Wrapped (year in records)

The orchestrator serves a Spotify Wrapped-style recap of a year's vinyl plays: slides at `/wrapped`, the numbers as JSON at `/api/history/wrapped?year=<year>`. Vinyl only; the current year in the Pi's time zone unless `?year=` says otherwise. Read-only.

## Answer from the numbers

```bash
curl -s "http://<pi-hostname>.local:8080/api/history/wrapped?year=$(date +%Y)"
```

The JSON has `minutes`, `days`, `sessions`, `sides`, `albums_count`, `artists_count`, `tracks_count`, `top_albums` (album, artist, minutes, sessions), `top_artists` (artist, minutes), `top_track` (artist, title, plays), `hours` (24 minute totals), `weekdays` (7, Monday first), `longest_session` (minutes, started_at, artist, albums) and `streak_days`. Present it as a short recap:

> **{minutes} minutes of vinyl** ({minutes/60} hours) over {days} days
> **Top record:** {top_albums[0].album} — {top_albums[0].artist}
> **Top artist:** {top_artists[0].artist} · **Most played:** "{top_track.title}" ({top_track.plays} plays)

Then point them at the page for the full slides and the share card.

`minutes: 0` means no vinyl was recognised that year: say so and suggest another year.

## Open or share it

Tell the user to open `http://<pi-hostname>.local:8080/wrapped` on a phone or laptop on the same network (also linked from `/dashboard`). Tap right or press **Next** to go on; the last slide's **Download PNG** saves `now-playing-wrapped-<year>.png` to post anywhere. `?year=2025` shows another year.

## If /wrapped returns 404

The Pi runs code from before Wrapped existed. Updating needs no keys or setup; confirm with the user, then:

```bash
ssh <pi-host> 'cd ~/now-playing && git pull && sudo systemctl restart nowplaying-orchestrator'
```

If the API answers but the numbers look wrong (a whole day missing, an album split in two), use `nowplaying-diagnose` to look at recent recognitions; Wrapped only counts what the recognition cascade logged.
