# The Pi's screen

What is playing, full screen on the Pi's display at `/`. A person corrects it by tapping a track in the list on the right, or the pill at the top right, "Something wrong?", and takes that back with Undo in the card at the bottom left.

Route: `replay`. Run with `RUN=/tmp/verify-now-playing/pi-screen`:

```bash
node .agents/skills/verify-now-playing/drives/pi-screen.mjs; echo "exit $?"
```

It takes about two minutes. At each card it checks that the card ends level with the cover and that every button is 44px high and can be hit, and at the end that the browser logged no error.

| Step | Selector | What a person sees |
|---|---|---|
| Open `/` | text `Matching against your collection…` | "Listening" and a turning record. |
| Match `Night Ferry` | `h1`; pill `getByRole('button', { name: 'Something wrong?' })` | Title, artist and album; side A with A1 lit; pill "Shazam · matched" (`data-state="confirmed-shazam"`). No card. |
| Tap A3 | `getByTestId('tappable-row-A3')`; the lit row has `data-row-state="current"`; `getByTestId('correction-card')` with `data-card="picked"` | "Low Tide", A3 lit with a purple dot, pill "Picked by you", card "You picked this" with Undo. |
| Match `Night Ferry` twice | | Still A3. |
| Tap Undo | `data-card="undone"` | "Night Ferry" is back; "Undone" for ten seconds, then no card. |
| Tap A2, then the pill, then "Wrong track" | `getByTestId('something-wrong-picker')`, rows `something-wrong-row-<kind>` | A sheet: Wrong track, Wrong song entirely, Change album art. Then the search page at `/lookup?from=admin&scope=track` with this record open. |
| Tap A3 there | `getByRole('button', { name: 'A3 Low Tide' })` | "Set as playing · A3", then `/` after 1.5 seconds with "Low Tide". Only A3 is lit. |
| Tap Undo twice | | "Salt and Rope", then "Night Ferry". |
| Match `Night Ferry`, then "Wrong album", then `Collected Singles` | `something-wrong-row-wrong-album`; `getByTestId('alternates-modal')` | The same song on the other record; card "You picked this record". |
| Match its B3 | | A title of three lines; the card has not moved. |
| Tap Undo, match `Kettle` three seconds from its end, then a miss | `getByTestId('guess-confirm-card')` | "Doorbell" in italics with "Best guess". No other card. |
| Tap "Yes, that's Doorbell" | | Card "You picked this". |
| Match `Attic` near its end | `data-card="out-of-date"` | About 35 seconds after: "May be out of date", pill "Last matched 1 min ago", an amber dot in the list. The minutes go up by themselves. |
| Tap "What's playing?" | | The search page with this record open. |

## Gotchas

- What ends a pick is in `docs/ARCHITECTURE.md`. Nothing fed in the first twelve seconds after a pick counts against it.
- "May be out of date" comes 30 seconds after a song's listed end, and up to five more until the feed is looked at again. A match or a guess before that keeps it away.
- A match on a record keeps the other records it is on for "Wrong album"; a pick has none, so the row is missing while a pick holds.
- A pick by itself writes no history row; the next match, or predicted track, does.
- The art is always "NO ART" here. To see covers, put `<release id>.jpg` files in `pi/data/art/musicbrainz/` after the start.
- Known fault: `/cursor-light.svg` answers 404, so the light mouse pointer never shows. The drive leaves it out of the browser's errors.
