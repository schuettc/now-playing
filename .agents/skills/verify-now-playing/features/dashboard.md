# The dashboard

Play history at `/dashboard`: top albums of the last 30 days with their play counts, activity by day, and past plays as songs, newest first. A song played from a record can be changed, removed and put back there. A plain page (`pi/nowplaying/static/dashboard.html`), not part of the kiosk build, usually opened on a computer.

Route: `replay`. Run with `RUN=/tmp/verify-now-playing/dashboard`:

```bash
node .agents/skills/verify-now-playing/drives/dashboard.mjs; echo "exit $?"
```

It drives the page at 1280 by 800, then at a phone's 390 by 844, and moves the page's own clock on for the 30-second reload.

| Step | Selector | What a person sees |
|---|---|---|
| Open `/dashboard` | text starting `Updated ` | Harbor Lights 3 plays, Far Stations 1 play, Short Songs 1 play. **Records** is on; 50 lines, "Harbor Lights · The Paper Lanterns" first; the four plays of "Paper Boats" are one line. |
| **Everything**, then **Records** | `button` by name | "Slow Signal · Glass Meridian" is fifth, with no buttons; then it is gone. |
| **Change** on "Last Train Inland", by keyboard | `#recent .row:not(.head)`; `#recent .edit` | The record's tracks A1 to B3 under the line, "B3 Last Train Inland" marked "as saved". Escape closes it and Change has the focus again. |
| Pick B2 `Harbor Lights` there, then A2 for the line that makes | `.tracks button` | Three lines become one, "Part of it was Last Train Inland"; then "Salt and Rope", "Was Harbor Lights and Last Train Inland". **Undo** twice makes them three again. |
| **Change** on "Paper Boats", **Different record** | text box `Search your records` | "Played recently": Short Songs, Twelve Rooms. Type `zebra`: "None of your records match". Type `tin orch`: "Your records", Short Songs. |
| Match `Kettle` and let 30 seconds pass | `#albums .album` with `.title` and `.plays` | "Kettle · Tin Orchard" on top, Short Songs 2 plays. Change is still open where it was, with what was typed. |
| Pick Short Songs, then `Attic` | `.recs button`, `.tracks button` | "Attic · Tin Orchard", "Was Paper Boats". Short Songs 3 plays, one more in Activity. **Undo** brings both back. |
| Press Cancel and Escape before that is saved and shown | `.edit` | Nothing: the panel can't be used once a track is chosen. |
| **Remove** "Last Train Inland" | `.row.gone` | Crossed out, "Removed", with only **Undo**, which brings it back. |
| The second click of a double click on **Remove**, **Change** or a record | | Nothing. |
| **Change** on "Window · Tin Orchard", 20 days ago | `.tracks button` | A3 is "Stairs" and not marked "as saved", though the position is right. Pick it: "Was Window". |
| A fix that can't be saved | `.note.bad` | "Couldn't save that. Try again.", or for a play that is gone "That play is no longer there. Reload the page." The song stays as it was, and Change stays open for another try. |
| Match `Doorbell`, and open **Change** on the last line while the 30-second reload is on its way | | The new song shows and Change stays open, with what was typed. |
| **Show earlier plays**, then match `Stairs` and let 30 seconds pass | `button` by name | All 76 lines and no button; then 77, and the page has not moved. |
| The same page on a phone | | Nothing scrolls sideways, also with Change open. |

The data behind it: `/api/plays?source=records&limit=50`, `/api/history/top-albums?since_days=30&limit=10`, `/api/history/heatmap?days=90`, or `sqlite3 pi/data/play_history.sqlite 'SELECT * FROM plays_fixed ORDER BY started_at DESC'`. `plays` has what was saved, `play_fixes` and `corrections` what was fixed.

## Gotchas

- The page reloads its data every 30 seconds and leaves a line that hasn't changed in place. Reload to see a change at once.
- A line joins plays that start less than 15 minutes after the one before ended. Changing a song to the one before or after it makes the list shorter.
- A "play" of an album is a sitting: rows of one record with no gap over 30 minutes. One track is enough to count here, but the Pi's "Played N times" (`/api/album-stats?release_id=`) needs three tracks and leaves out the sitting in progress, so the two can differ.
- Plays with no record are counted by album and artist, and join an owned record's count when both are spelled the same.
- The same track again within 60 seconds of its row's end extends that row instead of adding one.
- Times on the page are the browser's local time; the activity days are the server's.
- The drive answers for the server in "A fix that can't be saved", in the page itself: a real refusal would be logged as an error in the browser.
- Covers are always "no art" here. To see covers, put `<release id>.jpg` files in `pi/data/art/musicbrainz/` after the start.
