# Reaper — Automated Music Pipeline

Scans your Navidrome library, downloads missing tracks via Soulseek, imports them with beets, and creates or updates playlists — fully automated and playlist-agnostic. Driven by a Next.js + Flask webapp.

Designed to be run on the same server/machine as your navidrome server, files are downloaded to a temporary "incoming" directory, then moved to your main music media directory.

---

## Directory layout

```
reaper/
├── core/                           ← shared pipeline logic (config, matching, scan, rescan, cleanup, playlist creation)
├── backend/                        ← Flask API, drives core/ + the two shell scripts below
├── frontend/                       ← Next.js wizard UI
├── deploy/                         ← optional systemd deployment scripts (see "Persistent deployment")
├── config/
│   ├── sldl.conf                  ← Soulseek credentials & download settings (gitignored; copy from sldl.conf.example)
│   └── active_search.csv          ← staging file used during downloads (auto-managed)
├── playlists/
│   └── <playlist_slug>/
│       ├── found_tracks.json      ← tracks matched in Navidrome
│       ├── missing_tracks.csv     ← tracks to download
│       ├── meta.json              ← display name, for resuming from the dashboard
│       ├── download_log.txt       ← sockseek output log
│       └── not_found.txt          ← tracks Soulseek couldn't source
├── Dockerfile                     ← builds sockseek image (pinned to release tag)
├── docker-compose.yml
├── config.yml                     ← Navidrome credentials & pipeline settings (gitignored; copy from config.example.yaml)
├── .env                           ← REAPER_MEDIA_ROOT, REAPER_INCOMING_DIR, REAPER_BEETSDIR, PUID, PGID (gitignored)
├── download_missing.sh            ← Soulseek download via sockseek (Docker)
├── move_to_library.sh             ← beets import into the Music library (shared library, duplicate-safe)
├── core/beets_import.py           ← duplicate check + beets run + result report
└── tests/                         ← pytest suite (pip install -r requirements-dev.txt; pytest)
```

---

## Setup

### 1 — config.yml

```bash
cp config.example.yaml config.yml
```

Then edit it with your Navidrome details (or fill these in from the webapp's Settings page after first run):

```yaml
navidrome_url: "http://localhost:4533/"
navidrome_user: "admin"
navidrome_password: "yourpassword"
navidrome_client: "reaper"
navidrome_version: "1.16.1"
match_threshold: 0.80
playlist_order: "desc"   # "asc" = #1 first, "desc" = countdown (#N → #1)
```

### 2 — config/sldl.conf

```bash
cp config/sldl.conf.example config/sldl.conf
```

Then edit it with your Soulseek credentials — see `config/sldl.conf.example` for the full set of keys (bitrate/format preferences, search timing, etc.), most of which are also editable from the webapp's Settings page, which reads/writes this file directly.

`config/sldl.conf` is gitignored, so it's safe to edit directly (or via Settings) whenever your credentials change — e.g. after rotating your Soulseek password — without any risk of committing them. Each person running Reaper keeps their own local copy; only `config/sldl.conf.example` (placeholder values) is checked into the repo.

> **Note:** `desperate = true` is required for reliable results, especially behind CGNAT. It searches by title only and filters by artist on results, which significantly improves hit rate.

### 3 — Docker image

The pipeline builds its own sockseek image from the `Dockerfile` in the project root. The image is built automatically the first time a download runs, and rebuilt only when the `Dockerfile` changes.

The `Dockerfile` clones sockseek pinned to a specific release tag. When upgrading sockseek, update the tag in the `Dockerfile` and run:

```bash
docker compose build
```

> **Background:** sockseek was formerly known as `sldl` and before that `slsk-batchdl`. The project has been renamed and restructured twice. Pinning to a release tag prevents upstream restructures from silently breaking the build between runs.

### 4 — Docker user permissions

The sockseek container must write files as your user, or beets won't be able to read/move what it downloads. Set `PUID`/`PGID` in `.env` (defaults to `1000`/`1000`, the first regular user on most Linux distros, if unset):

```bash
echo "PUID=$(id -u)" >> .env
echo "PGID=$(id -g)" >> .env
```

Also settable from the webapp's Settings page. If it's wrong, the webapp warns and asks for confirmation before downloading rather than silently producing files beets can't move.

### 5 — Media root and incoming folder

Set `REAPER_MEDIA_ROOT` in `.env` (defaults to `/mnt/media` if unset) — the host directory Docker mounts as `/data`, expecting a `Music/` subfolder (your library). Also settable from the webapp's Settings page.

Downloads land in an `incoming/` staging folder before beets imports them — by default a subfolder of the media root, but you can point it elsewhere (e.g. a different/faster disk) with `REAPER_INCOMING_DIR`, in `.env` or the Settings page. Reaper only ever uses its own **`reaper/` subfolder** of it (`<incoming>/reaper`): sockseek downloads there and the import reads only from there, so other tools (e.g. Nicotine's `incoming/nicotine`, or partial downloads in `incoming/incomplete`) can share the incoming folder safely.

### 6 — Shared beets library

Reaper imports into **the same beets library that holds your whole music folder**, not a private one. beets only checks for duplicates against tracks in its own library, so a separate Reaper library can't see what's already in the folder; that's how Reaper used to file second copies under `Non-Album/` or as `Title.1.flac`.

Set `REAPER_BEETSDIR` (in `.env` or the Settings page) to that library's directory: the one holding its `config.yaml` and `library.db`. Reaper exports it as `BEETSDIR` for the import. **Imports refuse to run** if it's unset, has no `config.yaml`, or the library file doesn't exist. Reaper never falls back to `~/.config/beets`.

The shared `config.yaml` is yours to manage (Reaper doesn't ship or override it), but Reaper checks it contains:

```yaml
plugins: musicbrainz ...        # beets 2.x: without it every lookup finds nothing
import:
    move: yes                   # move files out of the download folder
    write: yes                  # write the matched tags into the files
    duplicate_action: skip      # never import a second copy
```

Recommended (what Reaper's own files are filed as): `paths: singleton: Non-Album/$artist/$title`.

How an import treats duplicates:
- Before beets runs, Reaper compares each download's artist and title tags against **every** item in the library, album tracks included, and removes matches from the download folder. This is needed because beets' duplicate check for a singleton import only looks at other singletons, so a track already on an album would otherwise be filed again. The comparison ignores case, punctuation, spacing and accents, but `Song (Live)` or `Song - 2011 Remaster` still counts as a different track from `Song`.
- beets then imports the rest as singletons. Anything it skips as a duplicate is removed too. (beets 2.14 logs those as `duplicate-keep` even though it skipped them.)
- Anything beets couldn't confidently match stays in `<incoming>/reaper` and is listed in the job log. The download step shows imported / duplicate / not-imported counts.

The library is read with a read-only SQLite connection, and beets runs with `--noresume --noincremental`, so Reaper doesn't touch the shared library's resume state.

Install the Python requirements (`pip install -r requirements.txt` in the backend's venv): the duplicate check reads tags with `mutagen`.

#### Migrating an existing install

1. `pip install -r requirements.txt` in the backend venv (adds `mutagen`).
2. Set `REAPER_BEETSDIR` to the shared library and check its config has the three `import:` settings above.
3. Retire Reaper's old `~/.config/beets` library: don't import it into the shared one. Reaper stops using it as soon as `REAPER_BEETSDIR` is set.
4. Files left directly in `<incoming>/` by earlier runs are no longer imported (only `<incoming>/reaper` is). Move any you still want into `<incoming>/reaper`, or import them by hand.
5. `config/sldl.conf`'s `path = /data/incoming` stays as it is: `docker-compose.yml` now mounts `<incoming>/reaper` there.

### 7 — Script permissions

```bash
chmod +x download_missing.sh move_to_library.sh
```

### 8 — Run it

```bash
python3 backend/app.py          # Flask API on :5001
cd frontend && npm run dev      # wizard UI on :3000
```

### 9 — Persistent deployment on the server (optional)

To run the frontend as a systemd service on the homelab box instead of a
manual `npm run dev` in a terminal, use the scripts in `deploy/`:

```bash
bash deploy/setup_frontend.sh              # installs Node 20 via nvm (Next.js 16 needs >=20.9.0), builds
./deploy/install_frontend_service.sh       # installs + starts the reaper-frontend systemd service (needs sudo)
```

The service listens on port **3002**, not 3000 — the server already has other
Docker containers bound to 3000 and 3001. `NEXT_PUBLIC_API_URL` is baked into
the build at compile time (`frontend/.env.production`, gitignored), so
`setup_frontend.sh` must be re-run (not just the systemd service restarted)
whenever the backend's address changes.

---

## The wizard

The frontend walks through three steps per playlist:

```
1. Upload & Scan
        │  Upload an Exportify CSV, optionally pick a rank column
        │  Searches Navidrome for every track (core/scan.py)
        │  → found_tracks.json, playlists/<slug>/missing_tracks.csv
        ▼
2. Download & Import
        │  Cleans up artist/title strings for Soulseek search hits (core/cleanup.py)
        │  Downloads missing tracks via Soulseek (download_missing.sh → sockseek/Docker)
        │  Imports into the Music library via beets (move_to_library.sh)
        ▼
3. Finalize
        │  Triggers a Navidrome rescan, waits for completion
        │  Re-searches for newly imported tracks (core/rescan.py)
        │  Creates or updates the playlist in Navidrome (core/create_playlist.py)
```

Each step streams live progress (per-track status, download log tail, rate-limit countdowns) to the UI. The dashboard also lists existing `playlists/<slug>/` directories so you can resume a playlist partway through, or delete one that hasn't been imported to Navidrome yet.

**Do not** log into Soulseek locally while a download is running. The Docker container holds the session exclusively; it releases it with a 30-second cooldown after the download step finishes.

---

## Running scripts directly

`download_missing.sh` and `move_to_library.sh` are also runnable standalone (useful in tmux for a long unattended run), independent of the webapp:

```bash
./download_missing.sh --playlist "Hauraki Top 25"
./move_to_library.sh
```

`download_missing.sh` runs its own search-term cleanup pass and `docker compose build` at the start of every run (fast when nothing's changed, thanks to Docker layer cache). Everything else in the pipeline (scanning, rescanning, playlist creation) lives in `core/` and currently has no standalone entry point outside the webapp — trigger those steps from the UI.

```bash
tmux new-session -d -s reaper './download_missing.sh --playlist "Hauraki Top 25"' && tmux attach -t reaper
```

---

## Upgrading sockseek

The `Dockerfile` pins sockseek to a specific release tag. To upgrade:

1. Check the [sockseek releases page](https://github.com/fiso64/sockseek/releases) for the latest tag.
2. Update the `--branch` value in the `Dockerfile`.
3. Rebuild the image:

```bash
cd /opt/reaper
docker compose build --no-cache
```

> **Note:** sockseek was previously named `sldl` and `slsk-batchdl`. GitHub redirects the old URLs to the current repo, but the project structure changed with each rename. Always pin to a release tag rather than `master` to avoid silent breakage between runs.

---

## Troubleshooting

**Soulseek finds nothing**
Make sure `desperate = true` is set in `sldl.conf`. Without it, sockseek searches by combined artist+title string which often returns zero results, especially behind CGNAT.

**Search rate limit hit mid-run**
Reduce `searches-per-time` and `concurrent-searches` in `sldl.conf`. The pipeline will pause and resume automatically — the webapp shows a live countdown — this is normal behaviour.

**Files not moving from incoming after beets import**
Check file ownership — sockseek must run as your user (`PUID`/`PGID` in `.env`, see Setup step 4). Files written as the wrong user cannot be moved by beets. Fix existing files with:
```bash
sudo chown -R $(id -u):$(id -g) <your incoming dir>/reaper/
```

**Import refuses to run ("REAPER_BEETSDIR is not set" / "isn't set up for Reaper imports")**
Set `REAPER_BEETSDIR` in Settings or `.env`, and make sure the shared `config.yaml` has `import: move: yes`, `write: yes` and `duplicate_action: skip` (see Setup step 6). The error names the setting that's wrong.

**Files left in `<incoming>/reaper` after an import**
The job log lists each one. "No confident MusicBrainz match" means beets (quiet mode) wasn't sure what release the file belongs to; import it by hand with `BEETSDIR=<shared dir> beet import <file>` to choose a match. Duplicates are never left behind: they're removed and counted as "already in your library".

**Tracks downloaded but not appearing in Navidrome after Finalize**
Check that Navidrome's music folder path covers your media root's `Music/` subfolder. The Finalize step triggers a rescan automatically — if tracks still don't appear, trigger a manual scan in Navidrome → Settings → Library → Scan now.

**Bad artist tags in source CSV**
The cleanup pass automatically handles most common issues: featured artist suffixes, `& The ...` backing band noise, collab separators (`;`, `,`, `feat.`, `with`), and unicode/punctuation hazards. For values that survive cleaning unchanged — typically where the source CSV itself has a genuinely wrong artist name — manual correction is still needed before downloading. Edit `missing_tracks.csv` directly, or fix the source CSV and re-scan.

**Tracks not found on Soulseek**
Check `playlists/<slug>/not_found.txt` after a run. Options for manual sourcing:
- **yt-dlp**: `yt-dlp -x --audio-format flac "ytsearch1:Artist - Title"`
- **Bandcamp**: good for NZ/indie artists
- **CD ripping**: if you own the album

**Docker build fails with `Project file does not exist`**
sockseek has been renamed and restructured twice (formerly `slsk-batchdl` → `sldl` → `sockseek`). If the build breaks after a period of inactivity, check the [sockseek releases page](https://github.com/fiso64/sockseek/releases) and update the `--branch` tag and `.csproj` path in the `Dockerfile` to match the current repo structure, then rebuild with `docker compose build --no-cache`.
