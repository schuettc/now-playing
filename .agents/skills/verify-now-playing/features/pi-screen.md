# The Pi's screen

What is playing, full screen on the Pi's display at `/`. A person corrects it by tapping a track in the list on the right, or the pill at the top right, "Something wrong?".

Route: `replay`. Run with `RUN=/tmp/verify-now-playing/pi-screen`:

```bash
node .agents/skills/verify-now-playing/drives/pi-screen.mjs; echo "exit $?"
```

| Step | Selector | What a person sees |
|---|---|---|
| Open `/` | text `Matching against your collection…` | "Listening" and a turning record. |
| Match `Night Ferry` | `h1`; pill `getByRole('button', { name: 'Something wrong?' })` | Title, artist and album; side A with A1 lit; pill "VINYL, Shazam · matched" (`data-state="confirmed-shazam"`). |
| Tap A2 | `getByTestId('tappable-row-A2')`; lit row has `data-row-state="current"` | "Salt and Rope" with A2 lit; pill "JUST CONFIRMED, learning…" (`user-pinned`). The API says `match_method: user-identified`. |
| Match `Night Ferry` again | | Still A2. |
| Match `Salt and Rope` | | Still A2. |
| Tap the pill | `getByTestId('something-wrong-picker')`, rows `something-wrong-row-<kind>` | A sheet: Wrong track, Wrong album, Wrong song entirely, Change album art. |
| Tap "Wrong track" | `something-wrong-row-wrong-track` | The search page at `/lookup?from=admin&scope=track` with this record open, both sides listed. |
| Tap A3 | `getByRole('button', { name: 'A3 Low Tide' })` | "Set as playing · A3", then `/` after 1.5 seconds with "Low Tide" as the title and no length in the list. The lit row is still A2: see the known fault below. |

## Gotchas

- A tap in the list posts `/api/pin-track`; a pick on the search page posts `/api/identify`.
- During a pick's hold, matches of another track of the same record are ignored until the third in a row, counting any other track, moves the screen. The count needed drops to two and then one as the hold runs out. A match on another record moves it at once.
- A track with no length has no end to hold to: its pick lasts until other matches or a gap end it.
- "JUST CONFIRMED" is the browser's own, for 50 seconds after a tap in the list in that browser. After a reload, on a second screen, or after a pick on the search page, the same pick shows "Fingerprint · remembered". Check `/api/now-playing` for what the app holds.
- Known fault on `b3b597f`: for those 50 seconds the list keeps the tapped row lit even when a later pick on the search page changed the track. The last screenshot shows it: the title is "Low Tide", the lit row is A2.
- A pick keeps the other records listed for the match before it, so "Wrong album" can offer a record that does not have the picked track. That is why the row shows above for A2.
- A pick by itself writes no history row; the next match, or predicted track, does.
- The art is always "NO ART" here.
