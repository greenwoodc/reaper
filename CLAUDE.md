# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Reaper takes an Exportify CSV (a Spotify playlist export), matches each track against a Navidrome library over the Subsonic API, downloads anything missing via Soulseek (through a Dockerized `sockseek`/`sldl` binary), imports downloads with `beets`, then creates/updates the playlist in Navidrome. It's a personal automation tool for a single user on a trusted (Tailscale/LAN) network — no auth, no CI.

It used to be a set of standalone numbered CLI scripts (`01_scan_navidrome.py`, `02_download_missing.sh`, etc.). That CLI layer has been retired — the webapp (`frontend/` + `backend/`) is now the only way this pipeline is run. The shared matching/scan/rescan/playlist logic that used to live in those scripts now lives in `core/`, imported directly (in-process) by the Flask backend.

## Running it

On the server it runs in Docker (deploy: `git pull && docker compose up -d --build && docker compose restart reaper-backend`, see README "Deploying a new version"): `reaper-backend` and `reaper-frontend` containers, plus the one-shot `sldl` service (behind the `download` profile) that `download_missing.sh` starts per download. Locally, for development:

```bash
# Backend (Flask API)
python3 backend/app.py          # binds 0.0.0.0:5001 — see backend/app.py for the AirPlay/port-5000 gotcha on macOS

# Frontend (Next.js)
cd frontend && npm run dev      # needs NEXT_PUBLIC_API_URL if the backend isn't on localhost:5001
cd frontend && npm run build
cd frontend && npm run lint
```

```bash
# Python tests (core/ + backend), in a venv with requirements.txt + requirements-dev.txt
pytest
# + end-to-end import tests against a real beets 2.x and ffmpeg (skipped otherwise)
REAPER_TEST_BEET=/path/to/venv/bin/beet pytest tests/test_e2e_move_to_library.py
```

Write tests first for `core/` and backend changes (`tests/`). The e2e tests run copies of the scripts with `HOME` and `BEETSDIR` pointed at temp folders — never run `beet` locally without `BEETSDIR` set, or it creates/migrates `~/.config/beets`. Verify frontend changes with `npm run lint && npm run build` plus a manual click-through.

## Architecture

**Three layers:**
- **`core/`** — the actual pipeline logic (config loading, Subsonic API client, fuzzy matching, scan/rescan/cleanup/create-playlist). No printing, no CLI concerns — every function takes an optional `on_progress` callback and returns a structured result object. This is the only place matching/scan/rescan logic lives.
- **`backend/`** — Flask API (`app.py`, `routes.py`, `jobs.py`) that drives `core/` directly for scan, cleanup-preview, rescan, and playlist creation (in-process function calls, not subprocess). Background work runs on a `threading.Thread` per job via `backend/jobs.py`'s in-memory `JobManager` — job state is lost if the process restarts, and there's no lock preventing two download jobs from running concurrently (Soulseek only supports one session at a time — don't start two downloads at once).
- **`frontend/`** — Next.js (App Router, TypeScript, Tailwind) wizard UI. Polls `/api/jobs/<id>` every second for progress rather than using websockets/SSE.

**`download_missing.sh` and `move_to_library.sh` are the one place bash still does real work** — Docker/Soulseek orchestration and the `beet import` call. The backend invokes them via `subprocess.Popen`, tailing stdout for progress (see the log-parsing regexes in `backend/routes.py` — they're matched against `sockseek`'s actual log format, not guessed). Two things that bit us building this, both now fixed but worth knowing if they resurface:
  - `docker compose run ... | tee` block-buffers when piped to a non-tty — needs `stdbuf -oL` on `tee` or output silently sits in a buffer for minutes.
  - The backend passes `--slug` to `download_missing.sh` rather than letting it re-derive the folder from the display name — its bash `slugify` doesn't match `core.config.slugify` for names with `'`, `/`, ` - ` or accents ("90's Mix" → `90s_mix` in Python, `90_s_mix` in bash).
  - **Imports go into the shared beets library** (`REAPER_BEETSDIR`, exported as `BEETSDIR`; on the server `/opt/beets`, whose config and plugins are owned by the Soundcheck repo, `~/Code/soundcheck` `tools/beets/`). `move_to_library.sh` refuses without it, and `core/beets_import.py` refuses unless that config has `import: duplicate_action: skip`, `move: yes`, `write: yes` and the library db exists — Reaper validates the shared config, it never overrides it. Reaper's old private `~/.config/beets` library is what caused 700+ duplicate files (Dec 2026): it couldn't see the rest of the music folder.
  - beets 2.x's singleton duplicate check only compares against other *singletons* (`Item.duplicates_query` adds `album_id IS NULL`), so beets alone re-files a download whose track already sits on an album. `core/beets_import.py` therefore pre-checks every download's artist/title tags (strict `track_key`: case/punctuation/accents only — "(Live)", remasters etc. stay distinct, since a false match deletes a wanted download) against every library item, read-only, and removes matches before beets runs. The download's artist may match a library track's artist *or* its album artist (album tracks are often tagged with a member or feature, e.g. "Sting" on The Police's Greatest Hits); compilation album artists ("Various Artists") are excluded.
  - Why singletons at all (decided again Dec 2026: keep them): Reaper downloads one track per album, and beets' album-mode match penalises the missing tracks so heavily that a lone track never matches confidently. Album mode, or `duplicate_action: merge`, would skip lone tracks or file them as one-track album fragments. The original commit ("singletons", Jun 2026) recorded no reason; this is the inferred one.
  - Before that, every download must match **what was requested**: sockseek records each file's requested artist/title in `<download dir>/<csv name>/_index.csv` (paths as seen in its container, `/data/incoming/...`), and `core/beets_import.request_mismatch` compares the file's tags against it (punctuation-blind artist, credited members allowed; title after stripping remaster/version suffixes). Untagged files, mismatches and files with no index entry are held back: parked in `<download dir>/.reaper-held/` while beets runs (beets ignores hidden paths; `validate_shared_config` refuses a config whose `ignore` drops `'.*'`), then put back and reported as not imported. Nothing is deleted. Added after a Dec 2026 run where sockseek's loose matching (`desperate = true`) filed The Stone Roses for L.A.B., a Star Wars score for "Racing", and an untagged file as `Music/Non-Album.flac`. With no index at all, only untagged files are held back. `download_missing.sh` deletes that index before each run (the CSV name is always `active_search`, so it's shared by every playlist): sockseek's skip-existing trusts it, and it used to skip a track as "already exists" forever after one wrong download. A file left in the download dir from an earlier run therefore has no index entry and is held back.
  - The pre-check and `beet import` run under the **shared import lock**, an exclusive `flock` on `<BEETSDIR>/import.lock` (`core/beets_import.shared_import_lock`), which the download watcher (ubuntwo repo) and Soundcheck's apply and undo also take. The file name, `flock` (not `lockf`: they don't interact on Linux) and the 30-minute wait are a contract with those repos; change them only together with them. On timeout nothing is imported or deleted. `REAPER_IMPORT_LOCK_TIMEOUT` exists only for tests.
  - The live config has `quiet_fallback: asis` (since Dec 2026): unmatched singletons are imported as-is, not left behind. Don't assume either value; the "no confident match" leftover only happens under `skip`.
  - beets 2.14.1 logs a duplicate skipped under `duplicate_action: skip` as `duplicate-keep` (`log_choice` checks `choice_flag` before `task.skip`). Don't trust the label: any `duplicate-*` line whose file is still in the download folder was skipped.
  - Reaper downloads into, and imports from, only `<incoming>/reaper` (`REAPER_DOWNLOAD_DIR`, mounted as the container's `/data/incoming`) — the incoming folder is shared with Nicotine, including its partial downloads.
  - beets 2.x moved MusicBrainz into a plugin that must be listed under `plugins:` in the beets config. Without it every lookup finds 0 candidates and `beet import -q` silently skips everything, orphaning files in incoming (this happened after an Oct 2026 beets upgrade). `move_to_library.sh` now refuses to run in that state.
  - `sockseek` exits non-zero whenever *any* individual track fails (completely normal for Soulseek P2P) — under `set -e` that aborts the whole script before cleanup/cooldown run. `download_missing.sh` captures the real exit code via `${PIPESTATUS[0]}` inside a `set +e`/`set -e` bracket instead of letting it propagate.

**Per-playlist state lives in `playlists/<slug>/`** (slug = lowercased, non-alphanumerics → `_`, gitignored):
- `found_tracks.json` — tracks matched in Navidrome, each carrying the Navidrome song id (`nd_id`) plus original CSV metadata and optional `rank`
- `missing_tracks.csv` — tracks still to source, columns `artist,title,album[,rank]`
- `meta.json` — `{"playlist_name": "..."}`, written by the backend on scan so the dashboard can resume a playlist and show its real display name (the CSV filename/slug alone can't recover this)
- `download_log.txt`, `not_found.txt` — produced by `download_missing.sh`

**Matching** (`core/matching.py`): `normalise()`, `fuzzy()`, `score_song()`, `search_navidrome()` — single source of truth, used by both scan and rescan. Scoring formula is `title_score * 0.60 + artist_score * 0.40`, but the title must also clear `MIN_TITLE_SCORE` (0.75) on its own: an exact artist used to carry a ~67%-similar title over the 0.80 threshold ("Mein Land" → "Ein Lied"). `_title_forms` first gives the title a fair chance (punctuation-blind equality, a subtitle stripped on either side, the part before " - ", medley parts around " / "); measured over the server's 6,227 matches (Dec 2026), the floor only removed wrong ones. Which copy wins matters too: a simplified form counts slightly less than the full title (x0.97 stripped, x0.95 a medley part), and a library title naming a version word the playlist's doesn't (live, acoustic, demo, remix, alternate, ...) loses 0.005 per word. Plain copies and remasters still tie, so existing picks don't churn. Hardcoded boosts (a `shihad`/`pacifier` band-alias special case, a "various artists" title-embeds-artist case, a library-side "(subtitle)" strip, and whole-word matching for short primary artists like "mgk"/"Sia"). `tests/test_matching.py` pins real misses measured from the server's playlists, plus pairs that must *not* match (live recordings, covers) — add to it when tuning. This used to be duplicated between two scripts and had already silently drifted (different tie-breaking behavior) before being consolidated — if you touch this file, that's the whole reason it's one file now.

**Config precedence**: `core/config.py`'s `load_config()` reads `config.yml` (gitignored, real credentials) merged over a `DEFAULTS` dict. Auth against Navidrome is Subsonic-style: `md5(password + salt)` with a hardcoded salt (`"reaper"`). The webapp's Settings page (`core/settings.py`) reads/writes `config.yml` and `config/sldl.conf` directly — it only touches the specific keys it manages and preserves everything else (comments in `sldl.conf`, unmanaged keys) untouched on save, except `config.yml` itself loses its comments on save (plain `yaml.safe_dump`, not comment-preserving).

**Docker deployment** (`docker-compose.yml`): the backend container gets the host's Docker socket so `download_missing.sh` can keep calling `docker compose run sldl` (root-equivalent on the host — acceptable only for this no-auth LAN/Tailscale tool). Consequences that are easy to break:
  - Every path the backend hands to Docker is resolved on the *host*, so the checkout, media root and beets dir are mounted at the **same path** inside the backend (`working_dir` = `REAPER_HOST_DIR`, default `/opt/reaper`). Don't remap them to tidy container paths.
  - The backend is in the same compose project as `sldl`, so the scripts must never run an unscoped `docker compose down`/`build` — that would stop or rebuild the backend mid-job. `tests/test_download_missing_docker.py` guards this.
  - The backend container runs **gunicorn with exactly one worker process** (`gthread`, 8 threads; `backend/gunicorn.conf.py`). Jobs live in the in-memory `JobManager` of the process that started them, so more workers means the frontend's job poll randomly gets "job not found" — `tests/test_gunicorn.py` runs a real job through gunicorn and fails with 4 workers. Same reason: no `preload_app`, no `max_requests`. `python3 backend/app.py` (Werkzeug) is still fine for local dev.
  - Code is bind-mounted, not copied into the image; the image only carries dependencies. So `up -d --build` does **not** restart the backend for a code-only change: deploys need `docker compose restart reaper-backend` too (missed once, Dec 2026, leaving old code running). No `env_file`: the scripts and `core/settings.py` re-read `.env` on every run, but volume mounts only change when the container is recreated. The one env var set is `BEETSDIR` (from `REAPER_BEETSDIR`), so an ad-hoc `beet` in the container hits the shared library rather than creating `/tmp/.config/beets` — and a manual `beet import` there writes to the real library.

**Media root and incoming dir**: `download_missing.sh`/`move_to_library.sh` derive `MUSIC_DIR` from `REAPER_MEDIA_ROOT` in a gitignored `.env` file (default `/mnt/media` if unset), which also feeds `docker-compose.yml`'s volume mount (`${REAPER_MEDIA_ROOT:-/mnt/media}:/data`). `INCOMING_DIR` defaults to `<media_root>/incoming` but is independently overridable via `REAPER_INCOMING_DIR` (e.g. to stage downloads on a different disk). Reaper itself only uses its `reaper/` subfolder: `download_missing.sh` computes and `export`s `REAPER_DOWNLOAD_DIR=<incoming>/reaper` so `docker-compose.yml` can mount it at `/data/incoming` (kept as a flat env-var reference there rather than a nested `${...:-...}` default, since Compose's interpolation doesn't reliably resolve nested variable references). `PUID`/`PGID` (also in `.env`, default `1000`/`1000`) must match the host owner of these folders or beets can't move what sockseek downloads — `docker-compose.yml`'s `user:` field and the backend's mismatch check (`backend/routes.py`'s `_check_uid_gid_mismatch`) both read these instead of a hardcoded value. These, plus `REAPER_BEETSDIR`, are settable via the webapp's Settings page or by hand-editing `.env`.

**`sockseek` naming churn**: the upstream project has been renamed twice (`slsk-batchdl` → `sldl` → `sockseek`). The `Dockerfile` clones a pinned release tag rather than `master` specifically to survive this — when upgrading, update the `--branch` tag and the `.csproj` path together.

**Dependency pinning, and where it's deliberately loose**:
- `Dockerfile` pins sockseek to an exact release tag (currently `v3.0.4`) — this is load-bearing, not cosmetic: `backend/routes.py`'s progress-parsing regexes are matched against that specific version's log format, and an unpinned `master` clone would silently pick up upstream changes on every `docker compose build --no-cache`.
- `frontend/Dockerfile` pins Node to an exact image tag (`node:20.20.2-slim`), `Dockerfile.backend` pins Python (`python:3.14.4-slim`) and the Docker CLI (`docker:29.10.1-cli`, matching the host's daemon).
- `frontend/package-lock.json` is committed and the frontend image uses `npm ci` (not `npm install`) — exact dependency versions, not just the `^`-ranges in `package.json`.
- `requirements-beets.txt` pins beets and its whole dependency tree to exactly what the Nicotine import watcher runs on ubuntwo (pipx venv). Both write `/opt/beets/library.db`; different beets versions would fight over schema migrations, so bump them together.
- `requirements.txt`/`backend/requirements.txt`/`requirements-dev.txt` use exact `==` pins already.
- Deliberately *not* pinned: the `.NET` base images in `Dockerfile` (`mcr.microsoft.com/dotnet/sdk:10.0`/`aspnet:10.0`, major.minor only) — official Microsoft images, patch-level updates within a minor version are expected to be safe, and pinning to a digest would mean manually chasing security patches.

**Rank/order handling**: `rank` is optional throughout (absent when no rank column is picked during upload). Playlist ordering (`playlist_order: asc|desc` in `config.yml`, editable via Settings) and the coverage report only make sense when ranks are dense 1..N integers (e.g. a countdown-style playlist) — sparse or absent ranks make the "missing ranks" report meaningless.

**Navidrome playlists are marked public automatically** (`core/create_playlist.py`'s `set_playlist_public`) — Navidrome defaults new playlists to private, which used to require a manual per-playlist toggle.

## Secrets

`config.yml`, `config/sldl.conf`, `.env`, and `github_token.txt` hold live credentials and are gitignored — never commit them. `config.example.yaml` and `config/sldl.conf.example` are the checked-in placeholder templates (`cp` to the real filename and edit).

## Git workflow

This repo hit the classic squash-merge trap repeatedly (squash-merging a PR breaks the branch's ancestry link to `main`, so continuing to commit on that same branch and merging again produces phantom conflicts on files that didn't actually change). Fixed at the repo level: squash merging is disabled and branches auto-delete on merge — always branch fresh off `origin/main` for new work rather than reusing an already-merged branch.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## Neighbours: the watcher and Soundcheck

Reaper is one of three tools writing to the shared beets library (`/opt/beets`) and Navidrome on ubuntwo.
The map of who owns what, and the contracts between them (import lock, beets config, folders,
Navidrome purge-missing, beets version), is `~/Code/ubuntwo/docs/music-stack.md`. Read it before
changing the import, the lock, or anything that scans or edits Navidrome.

- **Download watcher** (`~/Code/ubuntwo`, `tools/pipeline`): imports slskd downloads from `incoming/nicotine`
  under the same lock. slskd uses its own Soulseek account, separate from Reaper's.
- **Soundcheck** (`~/Code/soundcheck`): owns `/opt/beets/config.yaml` and the `albumhome` import plugin
  (it runs inside Reaper's `beet import` too), and moves/retags library files during an apply, holding
  the lock throughout. Navidrome purges missing files on every scan.
- Never copy code between the three repos. A change to a shared contract updates
  `~/Code/ubuntwo/docs/music-stack.md` too.
