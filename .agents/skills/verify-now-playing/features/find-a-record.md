# Finding a record

Searching the collection and saying what is playing. A person reaches it from "Help identify this song" when nothing matched, from "Something wrong?", or at `/identify`, which moves to `/lookup` and keeps the query.

Route: `replay`. Run with `RUN=/tmp/verify-now-playing/find-a-record`:

```bash
node .agents/skills/verify-now-playing/drives/find-a-record.mjs; echo "exit $?"
```

| Step | Selector | What a person sees |
|---|---|---|
| Two misses on `/` | `getByRole('link', { name: 'Help identify this song' })` | "Identifying record" or "Listening" with the button; the API says `NEEDS_ID`. |
| Tap it | URL `/lookup?from=needs-id` | Recent plays as covers, a search field and the on-screen keyboard. |
| Type `lanterns harbor` | `getByRole('textbox', { name: 'Search' })` | One record, `Harbor Lights`. |
| Tap Done | `getByRole('button', { name: 'Done', exact: true })` | The keyboard goes away. |
| Tap the record | `getByRole('button', { name: /Harbor Lights.*The Paper Lanterns/ }).last()` | It opens with every track of both sides. |
| Tap B2 | `getByRole('button', { name: 'B2 Harbor Lights' })` | "Set as playing · B2", then `/` after 1.5 seconds with "Harbor Lights" on side B, and the card "You picked this" with Undo. |

## Gotchas

- The recent plays above the search have the same names as the results; `.last()` picks the result.
- The keyboard covers the lower half while the field has focus. Tap Done before tapping a result.
- The page says "Connecting…" until something has been published. The needle-down steps do that.
- Every word must match the artist, title, catalogue number or a track title. Fewer than two characters finds nothing.
- Tapping a recent play opens `/lookup?release=<id>`, a different list with `tappable-row-<position>` rows. A play on no owned record fills the search instead.
- Only what a record plays can be set. With another source playing, a pick is refused with "only while a record is playing": in a toast under the results, or at the top right of the list a recent play opens.
