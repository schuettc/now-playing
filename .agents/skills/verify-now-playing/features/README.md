# Mapped areas

| Area | File | Proved on |
|---|---|---|
| The Pi's screen (`/`): what is playing, picking a track, "Something wrong?" | [pi-screen.md](pi-screen.md) | `9e128b7` |
| Finding a record (`/identify`): search and pick | [find-a-record.md](find-a-record.md) | `9e128b7` |
| The dashboard (`/dashboard`): recent plays and the counts | [dashboard.md](dashboard.md) | `9e128b7` |

Not mapped: `/wrapped`, the art picker, AirPlay's screen, the idle clock.

## Baseline

Every area starts from empty as [SKILL.md](../SKILL.md) says, with its own `RUN`. `scenarios/needle-down.jsonl` has then selected the turntable and let sound in, so the screen says "Listening". `seed.json` holds the data:

- 101 `Harbor Lights` by The Paper Lanterns, two sides. A3 `Low Tide` has no length.
- 102 `Short Songs` by Tin Orchard, two sides of 40 to 50 second tracks.
- 103 `Collected Singles` by The Paper Lanterns. `Night Ferry` is on it and on 101; B3 has a title of three lines.
- Twelve past plays: 102 side A 20 days ago, 101 side B 10 days ago, 101 side A 3 days ago, and two AirPlay tracks on no owned record 2 days ago.

## Conventions

Each file says what the area is, how a person reaches it, the route, the drive with what shows after each step, and its gotchas. The commands are those of `SKILL.md`; the drive script holds the exact selectors. "Match" means a `hear` step.
