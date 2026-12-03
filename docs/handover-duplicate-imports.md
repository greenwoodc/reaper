# Handover: Reaper is creating duplicate tracks in the music library

**From:** the homelab session working in `~/Code/ubuntwo` (server: `ubuntwo`), 2026-12-03
**For:** an agent working in this repo (`~/Code/reaper`)
**Goal:** change Reaper so its imports stop creating duplicates in `/mnt/primary/Media/Music`, and so it shares one beets library with the server's other import pipeline.

This is a code task in this repo. **Do not change anything on the server** (ssh `chris@ubuntwo` is fine for read-only checks). The user deploys, together with the ubuntwo session, because it has to line up with a library migration happening there (see "Coordination").

---

## What happened (verified evidence, not guesses)

On 2026-12-03 we found and quarantined **731 duplicate audio files** (7.4 GB) in the library. They came from three sources:

| Duplicate pattern | Example | Created by |
|---|---|---|
| `Album [41]` / `Album [51]` folders | `Beastie Boys/Hello Nasty [41]/…` | A beets import on the **old machine** around 2026-07-26 that used beets' *default* path format (`%aunique{}` falls back to the album id). It was copied to the server on 2026-10-11. No current code does this, so **nothing to fix here.** |
| `Non-Album/…` copy of a track that already exists in its album folder | `Non-Album/Jet/Take It or Leave It.flac` vs `Jet/Get Born/11 Take It Or Leave It.mp3` | **Reaper**: singleton imports |
| `.1` / `.2` suffixed copies | `Non-Album/Crowded House/Crowded House/Now We're Getting Somewhere.1.flac` | **Reaper** (and once, on 2026-12-02, the Nicotine watcher): beets renames on a filename collision instead of detecting the duplicate |

Evidence for the Reaper rows:
- Reaper's beets library (`~/.config/beets/library.db` on the server) has **1,337 items, all singletons, all under `Non-Album/`**, added 2026-06-08 to 2026-11-13. **52 of them were among the duplicates we quarantined.** An older backup of the same library (`~/library.db.bak`, from the old machine at `/mnt/4TBExt`) holds 1,199 singletons, and its very first item is already a `.1.flac` copy.
- Reaper's import log (`~/beets-import.log`) records 71 `duplicate-keep` events, all on 2026-11-13, even though its config says `duplicate_action: skip`.
- The 52 `Non-Album/` folders created on 2026-11-13 line up with Reaper's import bursts that evening.

## Root causes

1. **Two beets libraries write into one music folder.** `move_to_library.sh` runs plain `beet`, so it uses `~/.config/beets/config.yaml` and `~/.config/beets/library.db`. The server's Nicotine watcher uses `BEETSDIR=/opt/beets` (`/opt/beets/library.db`, 132 album items). Each library only checks for duplicates against its own records. Neither contains the ~7,000 tracks copied in during the migration. **So beets' duplicate detection almost never fires.**
2. **Every Reaper import is a singleton** (`beet import -q --singletons`). With `singleton: Non-Album/$albumartist/$album/$title`, a track whose album already exists in the library is filed in a second place, `Non-Album/…`, which guarantees a split.
3. **A filename collision becomes a `.N` copy instead of a skip.** That's the consequence of 1: beets doesn't know the existing file is the same track.
4. **Probably also: Reaper re-downloads tracks the library already has.** `core/matching.py` decides "missing" by fuzzy-matching against Navidrome (`search_navidrome`, `threshold`). The 52 Reaper singletons that duplicated album copies suggest false negatives such as casing, "Pt. 1" vs "(Pt. 1)", or remaster suffixes. **Not yet measured**: check this against `playlists/*/found_tracks.json` and `missing_tracks.csv` before changing the matching logic.
5. **A latent hazard, not yet observed:** `REAPER_INCOMING_DIR` is empty on the server, so Reaper imports **all of** `/mnt/primary/Media/incoming`. That tree includes Nicotine's `incoming/nicotine` and `incoming/incomplete` (partial downloads in progress). The log shows 0 imports from those subfolders so far, but nothing prevents it.

## Coordination: the shared beets library (decided by the user)

The ubuntwo session is about to run `docs/superpowers/plans/2026-12-03-beets-library-import.md` (in `~/Code/ubuntwo`). It creates **one beets library at `/opt/beets`** (config `/opt/beets/config.yaml`, managed in the ubuntwo repo at `tools/beets/config.yaml`) that holds the whole library, MusicBrainz-tagged, using these paths:
```
default:   $albumartist/$album%aunique{}/%if{$multidisc,$disc-}$track $title
comp:      Compilations/$album%aunique{}/%if{$multidisc,$disc-}$track $title
singleton: Non-Album/$artist/$title
```
plus `duplicate_action: skip` for new imports. **Reaper must import into that library, not its own.** Reaper's `~/.config/beets` library will be retired; don't migrate it.

## What to change in Reaper

1. **Use the shared beets library.** Make the beets directory configurable, for example `REAPER_BEETSDIR` in `.env` and Settings, exported as `BEETSDIR` before calling `beet`. If it's unset, fail with a clear message instead of silently using `~/.config/beets`. Stop shipping a separate library config: `beets_config.yaml.example` becomes documentation of what the shared config must contain (or is removed).
2. **Don't file tracks of existing albums under `Non-Album/`.** Options to weigh, then pick and justify:
   - (a) keep `--singletons` but rely on duplicate detection in the shared library (`duplicate_keys` for items: artist and title, or `mb_trackid` once tagged) so tracks already present are skipped;
   - (b) import a downloaded track into its album when beets can match the release;
   - (c) a pre-import check against beets (`beet ls -f '$path' artist:… title:…`) that removes downloads already in the library.

   Whatever you pick, **a track already in the library must never produce a second file.**
3. **Handle "skipped as duplicate".** With skip on, beets leaves skipped files in incoming. `move_to_library.sh` currently warns about leftovers. Make duplicates distinguishable from real failures: parse the import log for `skip`/`duplicate-skip`, remove true duplicates from incoming, and report the rest.
4. **Scope the import to Reaper's own download folder.** Give Reaper (sldl/sockseek `path`) a dedicated subfolder such as `incoming/reaper`, and import only that, never `incoming/` as a whole.
5. **Investigate the `duplicate-keep` events.** The config said `duplicate_action: skip` but the log shows `duplicate-keep` (beets 2.14.1). Find out why in beets' source or docs for singleton and quiet mode, so the chosen setting really skips.
6. **Optional, after measuring (root cause 4):** reduce false "missing" results in `core/matching.py`, for example by stripping "(… remaster …)", normalising "Pt." forms, and comparing case-insensitively, with tests built from real misses.

## Acceptance

- [ ] Unit tests for each new behaviour (the repo has a Python backend: add tests next to `core/`).
- [ ] A local end-to-end test with a throwaway beets dir (`BEETSDIR=$(mktemp -d)`) and a temporary music folder: import an album, then run Reaper's import on one of its tracks. The result is **no new file, no `.1` copy, no `Non-Album/` copy**, and the download is cleared from incoming and reported as a duplicate.
- [ ] Reaper refuses to import if `REAPER_BEETSDIR` is unset or doesn't contain a config.
- [ ] Reaper imports only from its own download subfolder.
- [ ] README updated: shared library, new env vars, migration note for existing installs.
- [ ] Work on a branch with a PR. Don't deploy: the user deploys after the ubuntwo session finishes the library migration (Stage A of that plan is enough for duplicate detection to work).

## Useful facts

- Server: `ubuntwo`, user `chris`, read-only ssh works with key auth. Reaper is deployed at `/opt/reaper` (git checkout at merge commit `5ea09f1`, same content as local `1484955`), run by systemd units `reaper-backend` (Flask, `/opt/reaper/backend/app.py`) and `reaper-frontend` (Next.js on :3002) as `chris`, with `PATH=/home/chris/.local/bin:…`.
- beets 2.14.1 in a pipx venv (`/home/chris/.local/bin/beet`), plugins `musicbrainz fetchart duplicates`. beets 2.x stores item paths **relative** to `directory:`.
- Server `.env`: `REAPER_MEDIA_ROOT=/mnt/primary/Media`, `REAPER_INCOMING_DIR=` (empty).
- Nicotine downloads to `incoming/incomplete`, moves finished files to `incoming/nicotine`, and its own watcher imports them with `BEETSDIR=/opt/beets`.
- Navidrome (0.64.2) is the only consumer of the library. It keeps track IDs through a move *or* a retag, but not both before one scan.
