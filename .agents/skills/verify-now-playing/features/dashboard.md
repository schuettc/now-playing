# The dashboard

Play history at `/dashboard`: top albums of the last 30 days with their play counts, activity by day, and the 50 newest plays. A plain page (`pi/nowplaying/static/dashboard.html`), not part of the kiosk build, usually opened on a phone or computer. It is read-only today.

Route: `replay`. Run with `RUN=/tmp/verify-now-playing/dashboard`:

```bash
node .agents/skills/verify-now-playing/drives/dashboard.mjs; echo "exit $?"
```

| Step | Selector | What a person sees |
|---|---|---|
| Open `/dashboard` | text starting `Updated ` | Harbor Lights 2 plays, Far Stations 1 play, Short Songs 1 play; twelve rows, "Slow Signal · Glass Meridian" first. |
| Match `Kettle`, reload | `#albums .album` with `.title` and `.plays`; `#recent .row:not(.head)` | "Kettle · Tin Orchard" on top, thirteen rows, Short Songs 2 plays. |

The data behind it: `/api/history/recent?limit=50`, `/api/history/top-albums?since_days=30&limit=10`, `/api/history/heatmap?days=90`, or `sqlite3 pi/data/play_history.sqlite 'SELECT * FROM plays ORDER BY started_at DESC'`.

## Gotchas

- The page reloads its data every 30 seconds and rebuilds every row. Reload to see a change at once.
- A "play" of an album is a sitting: rows of one record with no gap over 30 minutes. One track is enough to count here, but the Pi's "Played N times" (`/api/album-stats?release_id=`) needs three tracks and leaves out the sitting in progress, so the two can differ.
- Plays with no record are counted by album and artist, and join an owned record's count when both are spelled the same.
- The same track again within 60 seconds of its row's end extends that row instead of adding one.
- Times on the page are the browser's local time; the activity days are the server's.
