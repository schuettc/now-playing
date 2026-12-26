# Now Playing — Architecture Reference

A cheat-sheet of every mechanism in the pipeline. A **reference card**,
not prose. Each entry is named, located by module and symbol name for
grep, and described in one sentence. When in doubt, follow the citation.

## System map

```mermaid
flowchart TD
    Sonos["Sonos zone (UPnP listener)<br/>determines current source<br/>vinyl · airplay · streaming · radio · tv"]
    Capture["capture_proto.py<br/>15s heartbeats"]
    Recognize["recognize_proto.py"]
    Orchestrator["nowplaying/orchestrator/<br/>state machine + lock +<br/>predicted advance +<br/>idle timer + history"]
    API["nowplaying/api/<br/>broadcaster + WS"]
    Kiosk["kiosk/ (React + Vite)"]
    UFO["UFO202 line-in"]
    MB["MusicBrainz lookup<br/>(ISRC → artist/album)"]
    FP["fingerprint cascade<br/>vinyl/fingerprint.py<br/>discovery/fingerprint.py"]
    Discogs[("discogs.sqlite +<br/>fingerprint.db<br/>release_id-keyed")]
    Discovered[("discovered.sqlite<br/>MBID-keyed catalog +<br/>fp_refs / fp_hashes")]

    Sonos -- "classifies + pauses capture" --> Capture
    UFO --> Capture
    Capture -- "12s WAV clips" --> Recognize
    Recognize -- "Shazam → Discogs" --> Orchestrator
    Recognize -. "Discogs miss" .-> MB
    MB -. "persist" .-> Discovered
    Discovered -. "tracklist + MBID" .-> Recognize
    Recognize -. "Shazam miss" .-> FP
    FP -. "scan release_id-keyed" .-> Discogs
    FP -. "scan MBID-keyed" .-> Discovered
    Discogs -. "hit → release_id" .-> Orchestrator
    Discovered -. "hit → MBID" .-> Orchestrator
    Orchestrator -. "promote refs<br/>(Discogs-locked)" .-> Discogs
    Orchestrator -. "promote refs<br/>(MBID-locked)" .-> Discovered
    Orchestrator -- "NowPlaying payload" --> API
    API -- "ws://" --> Kiosk
```

## Capture layer — `pi/scripts/capture_proto.py`

Block-level loop reading the UFO202 USB audio device. Every 50 ms
block goes into a rolling buffer + RMS window. Heartbeats emit clips;
silent/audible IPC events drive orchestrator state transitions.

| Mechanism | Location | One-liner |
|---|---|---|
| Silence floor | `capture_proto.py` — `--silence-db` | RMS below this is silence; heartbeats suppressed. Default `-34 dB` (`SILENCE_DB` in `nowplaying/vinyl/levels.py`, which the orchestrator passes explicitly). On the reference chain the idle noise floor sits around -41 dBFS and music around -20 dBFS. |
| Heartbeat cadence | `capture_proto.py` — `--heartbeat-s` | Seconds between heartbeat clip writes. Default `15s`. Must match `HEARTBEAT_INTERVAL_S` in `nowplaying/orchestrator/streaming_idle.py`. |
| Silent timer | `capture_proto.py` — `--silent-s` | Sustained silence before emitting `silent` IPC. Default `5s`. |
| Audible debounce | `capture_proto.py` — `--audible-debounce-s` | Suppress repeat `audible` events within this window unless a sustained `silent` fired in between. Default `30s`. Prevents Honey-Pie-style threshold flap from resetting per-side state. |
| Rolling buffer | `capture_proto.py` — `--buffer-s` | Duration of WAV clip written each heartbeat. Default `12s`. **Hard ceiling at 14s** — Shazam's backend silently returns empty matches at ≥15s ([shazamio Issue #150](https://github.com/dotX12/ShazamIO/issues/150)). 12s = 2s of safety pad. |
| Resume-music threshold | `capture_proto.py` — `--resume-music-db` | After a silent period, force-emit first heartbeat as soon as level rises above this. Default `-30 dB` (`MUSIC_DB` in `nowplaying/vinyl/levels.py`); with the silence floor it forms a hysteresis band, so a level between the two keeps the gate's previous state. Lands the post-silence clip at song-start instead of waiting for the cadence tick. |
| Instant-clip delay | `capture_proto.py` — `INSTANT_RECOGNIZE_DELAY_S` | Seconds after silent→audible to flush a one-shot clip. Default `3s`. 12s buffer at that moment covers ~t=-9..+3 of the new song — enough for Shazam within 2–5s of needle drop. |
| Fast-heartbeat window | `capture_proto.py` — `INSTANT_FAST_HEARTBEAT_DURATION_S` | Drop cadence to `--fast-heartbeat-s` for this duration after audible. Default `30s` with `--fast-heartbeat-s 5s`. Extra song-start shots for Shazam. |
| Was-below-floor flag | `capture_proto.py` — `was_below_floor` | Single-block-granularity dip detector. Any block below floor flips this true; the next above-floor block fires `audible` IPC. Catches fast side-flips that never accumulate to `--silent-s` of sustained silence. |
| SIGHUP / SIGCONT | `capture_proto.py` — `handle_pause`, `handle_resume` | Orchestrator pauses/resumes clip writes when Sonos source isn't vinyl/AirPlay-without-metadata. Audio stream + silent events keep running for instant resumption. |
| SIGUSR1 / SIGUSR2 | `capture_proto.py` — `handle_speedup`, `handle_revert` | Runtime-mutable heartbeat cadence override. Used by the "anticipated track end" mechanism (currently visually suppressed). |

## Recognition cascade — `pi/scripts/recognize_proto.py`

Per-clip recognizer. Single Shazam tier, calls out to the local Discogs
catalog for enrichment, with a parallel discovered-catalog (MusicBrainz)
fallback for releases not in the user's Discogs collection.

| Mechanism | Location | One-liner |
|---|---|---|
| Shazam tier | `recognize_proto.py` — `recognize` | ShazamIO call (~1–2s round-trip). Clip must be <14s. On hit: artist + title → `catalog.find_by_artist_title(preferred_release_id=...)`. |
| `preferred_release_id` plumbing | `recognize_proto.py` — `recognize(preferred_release_id=...)` | Sticky lock. Orchestrator passes `state.last_vinyl["release_id"]`; catalog uses it for the +25 disambiguation bonus. |
| Shazam-only payload enrichment | `recognize_proto.py` — `recognize` | When Discogs misses, propagate Shazam-derived `album`, `art_url`, and `albumadamid` onto the payload so the kiosk renders more than artist+title. |
| `_attach_discovered_or_schedule` | `recognize_proto.py` | If `discovered.sqlite` already has a release for (artist, album), attach `release_mbid` + `tracklist` + resolved `track_position`/`side`; otherwise fire `_schedule_discovery` background task. |
| `_resolve_track_position` | `recognize_proto.py` | Match Shazam track title against discovered tracklist (exact preferred, single-substring fallback). Fail-open on ambiguity. |
| `_find_matching_track` | `recognize_proto.py` | Returns `(exact, fuzzy)` lists. Substring matches both directions (handles `"Tighten Up (Live)"` vs `"Tighten Up"`). |
| `_schedule_discovery` | `recognize_proto.py` | Fire-and-forget MB lookup (ISRC first, then artist/album). Per-(artist, album) lock prevents duplicate in-flight requests across heartbeats. |

## Orchestrator state — `pi/nowplaying/orchestrator/`

The brain. State machine owning `last_vinyl` (the confirmed lock),
`predicted_position` (tracklist-aware fallback), streak counters,
idle timer, and shazam-only cross-heartbeat agreement. The `Orchestrator`
class (`orchestrator/_class.py`) is assembled from the mixins named below;
`pi/nowplaying/main.py` is the entry point and re-exports the package.

### State fields — `orchestrator/state.py` — `State`

| Field | Purpose |
|---|---|
| `sonos_source` | Current Sonos source ("vinyl" / "airplay" / "streaming" / "radio" / "tv" / "unknown"). Gates capture state handlers. |
| `sonos_state` | "PLAYING" / "PAUSED" / "STOPPED". |
| `last_vinyl` | Last confirmed recognition payload. The "album lock." Survives Sonos volume events that publish empty metadata. |
| `idle_task` | `asyncio.Task` for the 120s post-silence idle timer (`VINYL_IDLE_DELAY_S`). Cancelled on any music-level heartbeat or audible. |
| `pending_shazam_only` | Recent Shazam hits without a Discogs match. Cross-heartbeat agreement gate (MIN_AGREEMENTS=2, PENDING_WINDOW_S=120s) before publishing. |
| `sonos_has_metadata` | True if Sonos zone returned DIDL metadata. Distinguishes vinyl-with-metadata-from-AirPlay-renaming vs vinyl-direct. |
| `capture_emit_paused` | True after SIGHUP. Capture stream runs but clips aren't written. |
| `unmatched_streak` | Consecutive unmatched heartbeats. Drives NEEDS_ID transition (≥2) and idle-timer escalation (≥4). |
| `track_started_at` | ISO-8601 timestamp anchored at most recent identity change. Back-dated via `RECOGNITION_LEAD_S` for client elapsed-clock alignment. |
| `last_published_identity` | `(artist, title, track_position)` tuple of the last publish. Used to detect "actually changed" vs "same track re-confirmed." |
| `predicted_position` | Tracklist-aware advancement state `{release_id, side, track_position, index_in_side}`. **Separate from `last_vinyl`** so a Shazam miss never pollutes the confirmed lock. |
| `side_timeline` | The side being followed (`orchestrator/side_timeline.py`): current track, its start, and the expected boundaries from listed lengths. Set by any match on a release with a track list; cleared on idle or source change. While set, it alone decides gap, run-out and flip track changes. |
| `quiet_began_at` | When the quiet in progress began (the `silent` edge minus 5s), or `None`. |
| `song_began_at` | When the song playing now began, if a gap or the first sound of a side said so, else `None`. Cleared when the timeline moves on by run-out or a match names another track. A pick counts from it, and so do the fingerprints learned from the pick. |
| `pick` | What the user said is playing (`orchestrator/pick.py` — `Pick`): the correction's id, release, track position (`None` when only the record was named), when it was made, when the song started and its length. |
| `undo_stack` | One `Before` per correction made during the current song: the screen, prediction, timeline and earlier pick that undoing it goes back to. Emptied when the song ends. |
| `aside` | A pick and its screen while another source plays; put back if the turntable returns within `AWAY_LIMIT_S`. |
| `last_recognized` | The record a match was last accepted for, and when. A match a pick held against is not accepted. |

### Key constants — `orchestrator/streaming_idle.py`, `orchestrator/pick.py`, `vinyl/levels.py`

| Constant | Value | Purpose |
|---|---|---|
| `NEEDS_ID_STREAK` | `2` | Music-level unmatched heartbeats before kiosk drops to NEEDS_ID. |
| `MAX_UNMATCHED_STREAK` | `4` | Music-level unmatched heartbeats before treating as silence + arming idle. |
| `MUSIC_DB` | `-30 dB` | "Music level" gate (`_is_music_level`). A heartbeat at or above it counts as music; music on the reference chain sits around -20 dBFS and the idle noise floor around -41 dBFS. |
| `HEARTBEAT_INTERVAL_S` | `15` | Capture cadence (must match `--heartbeat-s` in capture). Used by streak-seeded prediction back-date math. |
| `RUN_TO_END` | `2` | Matches in a row on one other track before they can end a pick. |
| `AWAY_LIMIT_S` | `120` | How long another source may play before a pick is dropped. |
| `CLIP_LENGTH_S` | `12` | Sound in one clip. A clip is named when it ends, so it began this much earlier. |

### Recognition lead-time map — `orchestrator/streaming_idle.py` — `RECOGNITION_LEAD_S`

```python
RECOGNITION_LEAD_S = {
    "shazam": 12,          # capture buffer (~12s) + Shazam round-trip
    "predicted": 2,        # fires on audible edge, same as Sonos events
    "sonos-didl": 2,       # UPnP event dispatch latency
    "sonos-polled": 2,
}
```

Back-dates `track_started_at` so client elapsed-time clocks line up with
audio. The streak-seeded predicted path (`_seed_prediction_from_last_vinyl`
in `orchestrator/_prediction_unmatched.py`) computes a custom
back-date of `NEEDS_ID_STREAK * 15 + 2 = 32s` because by the time the
streak threshold trips, the song has actually been playing ~30s. That path
runs only when no side timeline is followed; with one, a track made current
by run-out starts at the previous track's listed end.

### `on_heartbeat` branching — `orchestrator/_heartbeat_handlers.py` — `HeartbeatHandlersMixin.on_heartbeat`

1. **Capture-pause guard**. Pause if source isn't vinyl or AirPlay-without-metadata.
2. **Idle retraction**. Music-level heartbeat cancels in-flight idle task.
3. **Recognize call**. Passes `preferred_release_id` from `last_vinyl`.
4. **Unmatched branch**:
   - `streak < NEEDS_ID_STREAK` → wait silently.
   - A side timeline is followed and the current track's listed time is up (no quiet in progress, a next track on the side) → **publish the next track**, started at that listed end. The last track of a side stays.
   - `last_vinyl + predicted_position` set → **re-publish current prediction** (extends history row).
   - A side timeline is followed → stop here: no streak-seeded prediction, no NEEDS_ID.
   - `streak == NEEDS_ID_STREAK` AND lock → **seed prediction** via `_try_advance_prediction` with back-dated `track_started_at`. Falls through to NEEDS_ID if end-of-side.
   - `streak > NEEDS_ID_STREAK` and no prediction → "still in NEEDS_ID, no republish."
   - Original NEEDS_ID publish (no lock or end-of-side): kiosk shows "couldn't identify."
   - Below-music-level + `last_vinyl` set: escalate to idle after `MAX_UNMATCHED_STREAK`.
5. **Ask the pick** — `_pick_keeps_screen` in `orchestrator/_prediction_shazam_gate.py`. The four places that publish a match (Shazam, fingerprint confirmation, fingerprint position change, blind fingerprint) ask it first. While the pick holds, the picked track is published again and nothing else moves. When the match ends the pick, or there is none, the match is published. A fingerprint scan during which a correction or an undo came in (`State.times_corrected`) is dropped before it asks: it answers for a state that is gone. A Shazam match is not, because it says what the clip sounds like.
6. **Confirmed match**. Resets `unmatched_streak` and `predicted_position`. If `release_id is None` (Shazam hit, no Discogs match), gates on cross-heartbeat agreement.

### `on_capture_state` handlers — `orchestrator/_sonos_handlers.py` — `_handle_capture_silent`, `_handle_capture_audible`

| Event | Behaviour |
|---|---|
| `silent` | Stamp `quiet_began_at`. Arm idle timer (120s) unless one's already running. The prediction is kept. |
| `audible` (side timeline followed) | Cancel in-flight idle. The timeline decides: a gap inside a boundary window advances one track, a quiet on the last track of the side flips to the next side's first track, a gap just after a run-out re-times that track, anything else changes nothing. |
| `audible` (album-locked, no timeline) | Cancel in-flight idle. Try to advance prediction (`_try_advance_prediction`). Publish predicted track. |
| `audible` (no lock) | Cancel idle. Publish VinylIdentifying spinner. Reset `unmatched_streak = 0`. |

### Prediction helpers — `orchestrator/prediction.py` (pure) and `orchestrator/_prediction_advance.py` (methods)

| Function | Purpose |
|---|---|
| `_advance_predicted_position(tracks, current)` | Pure: find current's index within its side; return next index or `None` at end-of-side. |
| `_build_predicted_payload(last_vinyl, predicted, source)` | Pure-ish: look up track via `discogs_catalog.get_release`, merge album fields from `last_vinyl` + track fields from catalog, return payload with `match_method: "predicted"`, `predicted: True`. |
| `_try_advance_prediction` (method) | Orchestrator method: pick source position (existing prediction or seed from `last_vinyl`), advance, publish, record history. Accepts `track_started_at_override` (the timeline's start, or the streak-seed back-date) and `target_track_position`. |
| `_republish_current_prediction` (method) | Re-emit current prediction without advancing. Used when streak persists past NEEDS_ID_STREAK. |

### How long a pick holds — `orchestrator/pick.py`

Pure rules, tested in `pi/tests/test_pick_rules.py`; their use is tested in `pi/tests/test_pick_wiring.py`. A picked track ends at the first of these. The log line is `pick ended: reason=<reason>`.

| Reason | When |
|---|---|
| `length` | The song's listed length is up, counted from `song_began_at`, or without one from the best estimate. The side timeline then goes on to the next track, but only while the record plays: not when Sonos says it is stopped or paused, nor in a quiet. Checked on every heartbeat and every 5s by `feed_loop`, so it also ends while recognition fails. |
| `gap` | The side timeline takes a quiet for the end of the track or of the side. |
| `stopped`, `source` | The idle timer fires, or another source has played for more than `AWAY_LIMIT_S`. |
| `changed`, `undone` | The user says something else, or takes it back. |
| `next-track` | The next track on the side is matched twice in a row. |
| `after-quiet` | After a reported quiet (5s or more), any other track is matched twice in a row. |

Only clips that began after the pick count. A match on another release whose title is on the picked record counts as that track of the picked record. While a picked track holds there is no prediction, guess, NEEDS_ID or state decay.

A pick of only the record holds until the record stops, the user corrects it, or a reported quiet is followed by two matches in a row on another record. Its tracks are followed as usual. It names only the song it was picked on (`Pick.picked_on`): plays of songs heard after that are the Pi's own recognitions, are not saved under the pick, and keep their names when it is undone.

### Idle timer — `orchestrator/_prediction_shazam_gate.py` — `_idle_after_delay`

120-second `asyncio.sleep` (`VINYL_IDLE_DELAY_S` in `orchestrator/streaming_idle.py`), cancellable. On fire: clear `last_vinyl`, `predicted_position`, `pending_shazam_only`, publish `STOPPED`.

After a restart with the needle up, the kiosk shows "identifying" until 120s of silence have passed, because Sonos line-in always reports PLAYING.

## Discogs disambiguation — `pi/nowplaying/discogs/catalog.py`

When Shazam returns a track title, the catalog picks which release in
the user's collection it belongs to.

### `find_by_artist_title(artist, title, preferred_release_id=None)` — `discogs/catalog.py`

Public wrapper. Calls `_find_by_artist_title_primary` first; on `None`,
falls back to **slash-split**: if the raw `title` contains ` / ` (medley
notation from Shazam, e.g. `"Changeling / Transmission"` for *The Private
Press*), split on the first ` / ` and try each half recursively through
the public wrapper. Three-half medleys (`"A / B / C"`) cascade naturally
because the recursive call re-enters the same wrapper. Tie-break: higher
`match_score` wins, first half wins on equal scores. Slash detection
runs on raw title (not normalized — `_normalize` strips `/` to whitespace).

### `_find_by_artist_title_primary` — `discogs/catalog.py`

Two-pass scoring. Pass 1: candidate filtering by similarity threshold.
Pass 2: bias application + winner selection. Returns winner + up to 5
alternates.

| Score component | Magnitude | Notes |
|---|---|---|
| Base | `100 * (0.3 * artist_sim + 0.65 * track_sim)` | 30% artist, 65% track-title weight. Token Jaccard + character-similarity, take max. Filters: `artist_sim < 0.5` OR `track_sim < 0.7` → reject. |
| Sticky preferred-release | `+25` | When candidate's `release_id == preferred_release_id`. Large enough to flip ties; not large enough to override a genuinely better candidate. |
| Side-first | `+15` | First track on its side (rowid-aware via `first_position_per_side` query — see below). |
| Compilation penalty | `-3` | Tiebreaker only. Detected via "Compilation" format tag, compilation keywords, or year-range pattern. |
| Anthology side-deep | `+0` (filter) | Deep sides (E+) get filtered out of alternates list, not score-penalized. |
| Year tie-breaker | — | Sort `(score, year)` descending. Most recent pressing wins ties. |

### Side-first helpers — `discogs/catalog.py`

| Function | Purpose |
|---|---|
| `first_position_per_side(release_id)` | LRU(512). Returns `{side: first-position}` by querying `tracks ORDER BY rowid`. Discogs sync inserts tracks in physical play order; rowid preserves it. Both per-side ("D1") and cumulative ("D15") numbering work. |
| `_is_side_first_track(release_id, position)` | Looks up `first_position_per_side` and compares case-insensitively. Rowid-aware so cumulative numbering doesn't penalize multi-LP releases. |
| `get_release(release_id)` | Returns release dict including `tracks` list. Tracks are `ORDER BY rowid`: playing order, so 2 comes before 10. |
| `rid_to_album(release_id)` | LRU(512). Returns `(artist, title)`. Used by art proxy. |

### Alternates — `discogs/catalog.py` — `_collect_alternates`

Returns up to 5 distinct releases whose base-without-sticky score is
within `ALTERNATE_DELTA = 20` of the winner. Sticky bonus is NOT
applied to alternates — so the alternates list represents "what would
have won without the lock," which is what the user needs to see to
correct a wrong album choice.

## Catalog dispatch — `pi/nowplaying/catalog/__init__.py`

Thin dispatcher in front of `nowplaying.discogs.catalog` and
`nowplaying.discovery`. Callers pass `release_id` (Discogs) **or** `mbid`
(discovered) and the dispatcher routes to the right store, returning a
release dict in a shape both paths share. When both IDs are passed,
Discogs wins (canonical pressing).

| Entrypoint | Location | Routing |
|---|---|---|
| `get_release(release_id=None, mbid=None)` | `catalog/__init__.py` | `release_id` set → `discogs_catalog.get_release`; else `mbid` → `_get_discovered_release` (queries `releases` + `tracks` ORDER BY rowid). |
| `first_position_per_side(release_id=None, mbid=None)` | `catalog/__init__.py` | Either backend returns `{side: first-track-position}`. Discovered path queries `tracks` ORDER BY rowid; first row per side wins. |
| `rid_to_album(release_id=None, mbid=None)` | `catalog/__init__.py` | Returns `(artist, title)` for either ID, or `None`. |

## Discovery layer — `pi/nowplaying/discovery/`

MBID-keyed parallel to the Discogs collection. Populated from MusicBrainz
at recognition time when Shazam confirms a release that isn't in the
user's Discogs catalog.

### Schema — `pi/data/discovered.sqlite`

Defined in `discovery/schema.py` (`DISCOVERED_DB_PATH`, `init_db`,
`open_ro`, `open_rw`). WAL mode + `foreign_keys=ON`.

| Table | Columns | Purpose |
|---|---|---|
| `releases` | `mbid TEXT PK, artist, title, year, art_url, discogs_release_id, discovered_at, normalized_album` | Per-MBID metadata. `normalized_album` migration runs on every `init_db` (backfills with `LOWER(TRIM(title))`). |
| `tracks` | `mbid FK, position, side, title, duration_seconds, PRIMARY KEY (mbid, position)` | Tracklist. Insert order preserved via rowid for side-first queries. |
| `negative_lookups` | `artist_norm, album_norm, stamped_at` | Caches MB misses so a known-unfindable album doesn't refire every heartbeat. |
| `fp_refs` | `id PK, mbid, track_position, track_position_s, created_at, UNIQUE(mbid, track_position, track_position_s)` | MBID-keyed fingerprint references, parallel to `fingerprint.db:fp_refs`. |
| `fp_hashes` | `hash, ref_id FK, offset` | Hash → ref index, parallel to `fingerprint.db:fp_hashes`. |

### `discovery/musicbrainz_lookup.py`

| Function | Location | Purpose |
|---|---|---|
| `lookup_by_isrc` | `musicbrainz_lookup.py` | ISRC → release MBID via MB recording search → release pick. Strongest signal; tried first. |
| `lookup_by_artist_album` | `musicbrainz_lookup.py` | Artist + album fallback. Track-count-aware MBID resolver (reused from `coverart.py`) to disambiguate when multiple releases share the title. Stamps `negative_lookups` on miss. |
| `persist` | `musicbrainz_lookup.py` | Async wrapper around `_persist_sync`. Inserts release row + tracks + sets `normalized_album = normalize_album(title)`. |
| `find_discovered_release_by_artist_album` | `musicbrainz_lookup.py` | Local DB lookup keyed on `LOWER(artist)` + `normalize_album(album)`. Returns MBID or `None`. No network. |

### `discovery/_normalize.py`

| Function | Location | One-liner |
|---|---|---|
| `normalize_album` | `_normalize.py` | Lower-cases + trims, then strips keyword-gated parenthesized edition markers (`"(Deluxe Edition)"`, `"(Remastered)"`, `"(Anniversary Edition)"`, etc.). Non-edition parens (`"Live at Leeds"`) are kept. |
| `normalize_artist` | `_normalize.py` | Case + whitespace only — artist names are too varied for keyword stripping. |

### Fingerprint cascade dispatcher — `pi/nowplaying/orchestrator/_heartbeat_handlers.py`

| Mechanism | Location | One-liner |
|---|---|---|
| `_cascade_match_dispatch` | `_heartbeat_handlers.py` | Routes a fingerprint match by lock shape. `release_id` set → scoped scan of `fingerprint.db`. `release_mbid` set → scoped scan of `discovered.sqlite`. Both `None` (blind) → unioned scan across both stores, results merged + sorted by `Hit.hits` so the strongest cross-store hit wins. |
| `Hit` NamedTuple | `vinyl/fingerprint.py` | Widened: `release_id: int | None`, `mbid: str | None`. Discogs hits set `release_id`; discovered hits set `mbid`. Exactly one is always populated. |

### `discovery/fingerprint.py`

MBID-keyed parallel to `vinyl/fingerprint.py`. Reuses the same hashing +
alignment-scoring helpers (`_fingerprint`, `_score_ref_alignments`) so
the algorithm is identical across both stores.

| Function | Location | Purpose |
|---|---|---|
| `add_ref(mbid, track_position, track_position_s, wav_bytes)` | `discovery/fingerprint.py` | Insert one fp_ref + its hashes for a discovered release. Idempotent via the `UNIQUE(mbid, track_position, track_position_s)` constraint. |
| `match(wav_bytes, mbid_or_none)` | `discovery/fingerprint.py` | Scoped (`mbid` set) or blind (`None`) match. Returns `[Hit(...)]` sorted by `Hit.hits` descending. |
| `delete_refs(ref_ids)` | `discovery/fingerprint.py` | Cascade-deletes hashes via FK. Used by hygiene. |

### Promotion routing — `orchestrator/_heartbeat_handlers.py:_schedule_coverage_promotion`

`_schedule_coverage_promotion` routes
MBID-anchor coverage gaps to `discovery.fingerprint.add_ref`. MBID-keyed promotion bypasses the
Discogs-cohort gates (cross-cohort guard + spacing/cap are `release_id`-keyed
in `vinyl.promotion`); the `UNIQUE` constraint on
`discovery.fingerprint.fp_refs` is the only gate against duplicate writes,
which is sufficient given today's anchor-only discovered-promotion flow
(only a record in the collection can be picked). The `release_id` branch is
unchanged.

## Corrections — `pi/nowplaying/control/`

What the user says from a screen. A refusal is `{"ok": false, "reason": "<word>"}` and changes nothing.

| Request | Body | Answer |
|---|---|---|
| `POST /api/playing` | `{"release_id", "track_position"}`: this track | `{"ok": true, "correction_id"}` |
| | `{"release_id"}`: this record; find the track. The title on screen stays when the record has it. | the same |
| | `{"not": {"release_id", "track_position"}}`: not that guess, for five minutes | the same |
| `POST /api/plays/fix` | `{"play_ids", "release_id", "track_position"}`: those past plays were this track | `{"ok": true, "correction_id"}` |
| | `{"play_ids", "remove": true}`: they should not be there | the same |
| `POST /api/undo` | `{}`: the latest correction of the song that is playing, or `{"correction_id"}`: that one, also of a past play | `{"ok": true, "correction_id"}` |
| `POST /api/forget` | `{"release_id", "track_position"}`: delete every fingerprint learned for the track | `{"ok": true, "forgotten"}` |

| Status | Reasons |
|---|---|
| 400 | `bad-request` |
| 404 | `unknown-record`, `unknown-track`, `unknown-play`, `unknown-correction` |
| 409 | `not-a-record` (the turntable isn't what is playing, or a past play isn't from a record), `already-undone`, `nothing-to-undo` |
| 503 | `not-ready` |

What is said about the song playing, and every undo, is handled one at a time (`State.correcting`). What was there before a correction is taken once, for its row in `corrections` and for `undo_stack`.

Undo marks the correction undone, puts back the earlier pick or none, deletes the fingerprints learned from it, restores the plays saved under it, and shows what was there before if that song still plays. Nothing on its way to being saved under an undone pick gets in afterwards.

A fix of past plays is one correction for all of them, written together or not at all, with the names a pick of that track shows. It also deletes the fingerprints learned from the picks those plays were saved under; undoing the fix doesn't bring them back. A fix stands when the pick under it is undone later.

`GET /api/release/<id>/tracklist` and the search answer with the tracks that can be picked, in the order Discogs lists them. A suite's own title is not one of them, but the search still finds its record by it.

## Missing lengths — `pi/nowplaying/discogs/lengths.py`

When a Discogs record with a missing track length comes on or is picked, MusicBrainz is asked in the background and what it finds is saved to `discogs.sqlite`. An edition is believed only when at least three quarters of the lengths both list agree within 5 seconds; when the record lists none, only when all titles match in order. An answer, also an empty one, is remembered for 30 days in `length_lookups(release_id, at)`; a request with no answer is not. A saved length is never replaced.

## History — `pi/nowplaying/history/db.py`

SQLite-backed play log. Coalesces same-track heartbeats into one row.

| Mechanism | Location | Notes |
|---|---|---|
| `COALESCE_WINDOW_S` | `history/db.py` | `60s`. Heartbeats within this window of the previous row's `ended_at` extend it instead of inserting a new row. |
| Row-match wildcard | `history/db.py` — `_row_matches` | Title is the strong key. release_id / artist / album / track_position match wildcardly (None → value enrichment doesn't split plays). |
| Album session gap | `history/db.py` — `ALBUM_SESSION_GAP_S` | `30 min`. Gap >30m between same-release rows starts a new session. |
| Corrections beside the plays | `history/corrections.py` | `corrections` holds one row per correction: what it said, what was shown before, when it was undone. `plays.correction_id` is the pick a play was saved under; a play never joins a row saved under another. |
| Fixed plays | `history/db.py` — the view `plays_fixed` | A saved play is never edited. `play_fixes` holds what it is to be shown as, or that it is removed; the newest one whose correction isn't undone counts. Every list and count reads `plays_fixed WHERE removed = 0`. |
| Songs | `history/lines.py` — `song_lines`, `JOIN_S` | Plays of one source that follow each other join into one line when they name the same record, position and title, are both removed or both not, and start less than 15 minutes after the one before ended. |
| Learned under a pick | `vinyl/fingerprint.py` — `fp_refs.correction_id` | The pick a fingerprint was learned from; `forget_correction` deletes exactly those. |
| Method upgrade | `history/db.py` — `_apply_coalesce_update` | `_CONFIRMED_METHODS = (shazam, sonos-*, user-*)` always overwrite predicted/unmatched in the UPDATE. Predicted entries become Shazam-confirmed when Shazam catches up. |

`GET /api/plays?source=records|all&before=<next>&limit=<1..200>` lists the songs, newest first: `{"ok": true, "lines": [...], "next"}`. `next` is the `before` of the following page, null at the end; it says where the last line began, so a line is never split between pages and a play added meanwhile moves none.

| Field of a line | What it is |
|---|---|
| `play_ids` | The saved plays it stands for, oldest first: what `POST /api/plays/fix` takes. |
| `release_id`, `track_position`, `artist`, `title`, `album` | As they stand now. A removed song keeps its saved names. |
| `source`, `started_at`, `ended_at` | From its first and last play. |
| `can_fix` | The source is `vinyl`. |
| `removed` | The song was removed. |
| `was`, `partly_was` | The title it was changed from: `was` when every play was, `partly_was` when only some were. Several are all named, in the order they were played: "Kettle and Doorbell". |
| `fix_id` | The newest correction of it that `POST /api/undo` can take back. |

`pi/nowplaying/static/dashboard.html` shows them at `/dashboard`: one plain page, no build step, no library.

## Rate limit — `pi/nowplaying/vinyl/ratelimit.py`

Process-local circuit breaker around Shazam. Single-process so no
cross-worker coordination; resets on restart.

| Threshold | Default | Behaviour |
|---|---|---|
| Soft cap | `20 / min` | Log WARNING but allow. |
| Hard cap | `30 / 120s` rolling window | Trip circuit immediately. |
| Trip duration | `300s` → `2x` → max `1800s` | Initial 5min, doubles per re-trip, capped at 30min. |
| Backoff | `1s` initial, cap `60s` | Exponential `2^(consecutive_failures-1)` for transient failures. |
| 429 handling | Immediate trip | HTTP 429 from endpoint trips regardless of attempt count. |

## Publish + WebSocket — `pi/nowplaying/api/`

| Mechanism | Location | One-liner |
|---|---|---|
| `_anchor_and_publish` | `orchestrator/_publish_enrichment.py` | Sonos-supplied `track_started_at` adopted verbatim on track change; others back-dated via `RECOGNITION_LEAD_S[match_method]`. |
| Broadcaster | `api/broadcaster.py` — `Broadcaster` | New WebSocket clients immediately get what is on screen. A payload with the same `PUBLISH_CONTENT_FIELDS` is the same play; it is sent again only when one of `SENT_AGAIN_FIELDS` has changed. `amend` publishes a change of whatever is last when its turn to send comes; lengths found in the background use it. Clients are sent to at the same time; one that doesn't take a message within `SEND_LIMIT_S` (2s) is closed, and gets what is on screen when it connects again. |
| `/art/<release_id>` | `api/art.py` — `art_handler` | Async art proxy. MusicBrainz CAA lookup if not cached. |
| `/api/album-context` | `api/snapshot.py` — `album_context_handler` | Hint-gated MusicBrainz lookup for canonical artist + album resolution. |

### The live feed — `pi/nowplaying/api/feed.py`

`/ws` sends the published payload as `{"type": "now_playing", "payload"}`, and `GET /api/now-playing` returns the same once. [`feed.schema.json`](../pi/nowplaying/api/feed.schema.json) describes every field; a test checks what the server sends against it, and the kiosk's types are generated from it (`pnpm feed:types`). `feed_view` works these out each time something is sent:

| Field | Value |
|---|---|
| `certainty` | `picked`, `heard` (recognized, or named by Sonos), `guessed`, or null |
| `pick` | `{"id", "track_position"}` while a pick holds, else null |
| `last_recognized_at` | when a match was last accepted for this record |
| `out_of_date` | a record plays with no quiet in progress, and its listed end is 30 seconds past (`AFTER_END_S`) with no match or pick since that end; or, without a length or when it was still heard past it, two minutes have passed since the last match, the pick and the song's start |
| `guess` | the guess, until it is refused or its time is up, counted from the guessed track's start (a minute when it has no length) |

Every 5s `Orchestrator.feed_loop` ends a pick whose length is up (`_end_pick_on_time`) and calls `Broadcaster.refresh()`, which sends again only what has changed.

### NowPlaying payload — `pi/nowplaying/vinyl/runtime.py:to_now_playing_vinyl`

Discogs-hit payloads still carry `release_id` + Discogs-derived `art_url`
(via `_art_url_for_release`). Discovered-hit payloads carry additional
fields so the kiosk can render without a Discogs match:

| Field | Source | Notes |
|---|---|---|
| `art_url` | `to_now_playing_vinyl` | Discogs path: `/art/<release_id>` proxy URL. Shazam-only path: wrapper-extracted Shazam art URL. |
| `release_mbid` | `to_now_playing_vinyl` | Set when discovered.sqlite resolved the (artist, album). Drives the catalog dispatcher + MBID-keyed fingerprint scan. |
| `albumadamid` | `to_now_playing_vinyl` | Shazam Apple Music album ID. Propagated for downstream enrichment / future Apple Music lookups. |

## Kiosk UX — `kiosk/src/`

### Now-playing display

| Mechanism | Location | One-liner |
|---|---|---|
| Release-id-keyed art identity | `lib/art.ts` — `artIdentityOf` | Art identity is `release_id` (shared across tracks on same album), so consecutive tracks don't refetch. |
| Pre-warm image cache | `hooks/useArtPrefetch.ts` | New `Image()` fires on release-id change to pre-fetch `/art/<id>` before AlbumArt mounts. |
| Track identity split | `lib/art.ts` — `trackIdentityOf`; `components/now-playing/TrackLayout.tsx` | TrackInfo animates on every track change; AlbumArt stays mounted until release changes. |
| Source-badge rules | `components/StatusPill.tsx` — `pillContent` | Color dot + method label. Hidden when idle. |
| Corrections | `lib/correct.ts` | `sayPlaying`, `undo` and `forget`: the only callers of the correction requests. |
| Correction card | `components/now-playing/CorrectionCard.tsx`; `correctionCardState.ts` — `cardFor` | One card level with the bottom of the cover: "Undone" for ten seconds, "May be out of date", or "You picked this" with Undo. None while the guess card shows. |
| Tapped row | `hooks/useIdentifyState.ts` — `currentPosition` | A tapped row lights at once, until the feed shows a pick made since. |
| Predicted italic | `components/TrackInfo.tsx` — `buildTitleClass` | `data.predicted === true` → italic title at 85% opacity. No badge. |
| Display-mode hierarchy | `hooks/useScreenState.ts` — `ScreenState` | Priority: idle → NEEDS_ID → AirPlay → VinylIdentifying → Track. |

### Album art

| Mechanism | Location | One-liner |
|---|---|---|
| Double-layer fade | `components/useCrossfadePair.ts` | Old layer demoted to `previous`, new layer hidden until `onLoad`. |
| ONLOAD_TIMEOUT | `components/useCrossfadePair.ts` — `ONLOAD_TIMEOUT_MS` | Force-visible at 2s if `onLoad` doesn't fire (don't hold stale art forever). |
| 404 retry schedule | `components/CrossfadeLayer.tsx` — `RETRY_DELAYS_MS` | `[5s, 15s, 30s]` backoffs with `?v=attempt` cache-bust query. MusicBrainz lookup is async. |

### /identify search

Served at `/lookup` (`routes/lookup/`); `/identify` redirects there. The
search-and-pick logic lives in `features/identify/`.

| Mechanism | Location | One-liner |
|---|---|---|
| Token-match autopilot | `searchMatch.ts` — `applyTokenMatch` | If query matches a track title, auto-expand the album and highlight the track. |
| Autopilot guard | `searchMatch.ts` — `hasArtistOrAlbumMatch` | Skip autopilot if query matches an artist or album name — "Failure" shouldn't jump into ATUM. |
| Hoist-expanded | `gridCellsHelpers.ts` — `hoistExpanded` | When an album expands, move it to the top of its group so its tracklist isn't below alphabetical siblings. |
| Scroll-into-view | `useAlbumCardScroll.ts` — `SCROLL_DELAY_MS` | Delay 260ms past Framer Motion transitions, then scroll the expanded card to top. |
| Album-pick one-tap | `identifyActionHelpers.ts` — `findTrackInRelease` | `?scope=album` mode. Tapping any album auto-resolves the matched track and submits — no second pick. |
| Track highlight (in-place) | `TrackPickButton.tsx` | Matched tracks render with amber border + position color. Stays in natural tracklist order (no reorder). |
| Search clear button | `components/touch/SearchField.tsx` | 44×44 round × button absolutely positioned inside the search input. Visible whenever the input has text. |
| Debounce | `useIdentifyQuery.ts` — `DEBOUNCE_MS` | `200ms` after last keystroke. Clears album-pick mode. |
| ?scope=track\|album prefill | `useIdentifyScope.ts`; `identifyScopeHelpers.ts` — `computeSeed` | URL param prefills search. `scope=album` builds `<artist> <title>` and skips autopilot. |

### NEEDS_ID

| Mechanism | Location | One-liner |
|---|---|---|
| Simplified clip-less state | `components/now-playing/ScreenOverlay.tsx`; `components/VinylIdentifying.tsx` | No clip queue. Shows the "Help identify this song" link to `/identify`. |

### WebSocket + state

| Mechanism | Location | One-liner |
|---|---|---|
| Exponential reconnect | `hooks/useNowPlaying.ts` — `RECONNECT_BASE_MS`, `RECONNECT_MAX_MS` | `1s * 2^attempt`, cap 15s. Resets on successful open. |
| Cancellation token | `hooks/useNowPlaying.ts` — `cancelled` | Avoids setState on unmounted hook. |

### Tracklist panel

| Mechanism | Location | One-liner |
|---|---|---|
| `layoutId` highlight | `components/TracklistPanel.tsx` | Framer Motion shared-layout animation smoothly slides the current-track highlight between tracks on the same side. |

## Glossary

- **NEEDS_ID** — kiosk state shown when the recognizer can't identify any track and no album is locked. User taps "Help identify" to manually search.
- **Predicted track** — a track inferred from the locked album's tracklist when Shazam fails. Published with `match_method: "predicted"`, `predicted: true`. Italic on the kiosk.
- **Album lock** — `state.last_vinyl` holding the last confirmed recognition. Used as `preferred_release_id` for sticky scoring and as the source for prediction.
- **Sticky release** — the disambiguation bonus that prefers the currently-locked album. +25 in `find_by_artist_title`.
- **Sustained silent** — `silent` IPC event fired after `--silent-s` (default 5s) of continuous below-floor audio. Marks the start of a quiet and arms idle timer.
- **Audible flap** — quiet-passage audio that oscillates across the silence floor. Debounced via `--audible-debounce-s` (default 30s) so it doesn't repeatedly reset per-side state.
- **Music level** — audio at `≥ MUSIC_DB` (-30 dB, `nowplaying/vinyl/levels.py`), tested by `_is_music_level` in `orchestrator/streaming_idle.py`.
- **Side-first** — the first physical track on a side of vinyl. Worth +15 in scoring because users start records from the beginning. Rowid-aware — both "D1" (per-side) and "D15" (cumulative) numbering work.

## File index

| Path | What lives there |
|---|---|
| `pi/scripts/capture_proto.py` | Capture loop |
| `pi/scripts/recognize_proto.py` | Per-clip recognizer cascade |
| `pi/nowplaying/main.py` | Entry point; re-exports `nowplaying.orchestrator` |
| `pi/nowplaying/orchestrator/` | Orchestrator state machine (`State`, heartbeat / Sonos / prediction / publish mixins) |
| `pi/nowplaying/vinyl/levels.py` | `SILENCE_DB` / `MUSIC_DB` audio-level thresholds |
| `pi/nowplaying/api/` | aiohttp app + WebSocket broadcaster |
| `pi/nowplaying/control/` | `/api/playing`, `/api/plays/fix`, `/api/undo`, `/api/forget`, `/api/collection/search`, `/api/release/<id>/tracklist` |
| `pi/nowplaying/history/` | SQLite play log, the corrections to it, and the songs and counts read from it |
| `pi/nowplaying/discogs/lengths.py` | Missing track lengths from MusicBrainz |
| `pi/nowplaying/discogs/catalog.py` | Local Discogs collection queries + disambiguation scoring |
| `pi/nowplaying/catalog/__init__.py` | Dispatcher: routes `release_id` vs `mbid` to Discogs or discovered store |
| `pi/nowplaying/discovery/schema.py` | `discovered.sqlite` schema + connection helpers |
| `pi/nowplaying/discovery/musicbrainz_lookup.py` | ISRC + artist/album MB lookup, persist, negative cache |
| `pi/nowplaying/discovery/_normalize.py` | Album-edition-marker normalization for discovered lookups |
| `pi/nowplaying/discovery/fingerprint.py` | MBID-keyed fingerprint refs (parallel to `vinyl/fingerprint.py`) |
| `pi/nowplaying/vinyl/fingerprint.py` | Discogs-keyed fingerprint refs + `Hit` NamedTuple (now `release_id | None`, `mbid | None`) |
| `pi/nowplaying/sonos/listener.py` | UPnP listener |
| `pi/nowplaying/vinyl/ratelimit.py` | Shazam circuit breaker |
| `pi/nowplaying/vinyl/shazam.py` | shazamio wrapper |
| `pi/nowplaying/vinyl/hygiene.py` | Clip retention (orphan cleanup) |
| `pi/nowplaying/vinyl/runtime.py` | Capture subprocess management |
| `kiosk/src/routes/lookup/` | Search-and-pick page (`/lookup`) |
| `kiosk/src/features/identify/` | Search, scope prefill, result grid and track-pick logic behind it |
| `kiosk/src/components/NowPlaying.tsx` | Top-level view; renders `now-playing/NowPlayingView.tsx` |
| `kiosk/src/hooks/useScreenState.ts` | Main display routing |
| `kiosk/src/components/TrackInfo.tsx` | Title/artist/album rendering |
| `kiosk/src/components/AlbumArt.tsx` | Double-layer fade + retry (`useCrossfadePair.ts`, `CrossfadeLayer.tsx`) |
| `kiosk/src/components/now-playing/ScreenOverlay.tsx` | "Couldn't identify" state |
| `kiosk/src/hooks/useNowPlaying.ts` | WebSocket subscription |

## Where to look first when something breaks

| Symptom | Start here |
|---|---|
| "Kiosk shows wrong album" | `discogs/catalog.py` `find_by_artist_title` scoring breakdown + alternates list |
| "Kiosk dropped to clock during a song" | `capture_proto.py` silent/audible events + `_idle_after_delay` idle timer |
| "Quiet song flapping" | `capture_proto.py` silence floor + audible debounce |
| "Shazam silently missing on long clips" | `--buffer-s` value; must be <14s |
| "Predicted tracks not showing" | `orchestrator/_prediction_advance.py` `predicted_position` lifecycle; `last_vinyl.track_position` must be set |
| "Clip not in Shazam catalog (segues etc.)" | Expected. Tracklist advancement handles it if locked. |
| "Wrong-album one-tap not working" | `features/identify/identifyActionHelpers.ts` `albumPickTrackTitle` + `findTrackInRelease` |
| "I picked the right track, kiosk flipped back to wrong one" | The `pick set`, `pick held` and `pick ended: reason=` log lines, then the rule for that reason in `orchestrator/pick.py`. |
| "The screen says it may be out of date but the song is right" | `last_recognized_at` in `/api/now-playing`, and the track's listed length. |
| "Shazam returned medley title (`A / B`), kiosk fell back to shazam-only" | `catalog.find_by_artist_title` slash-split fallback. Confirm both halves were tried (DEBUG log). |
