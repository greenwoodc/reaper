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
├── Dockerfile.backend             ← backend image: Python, beets, Docker CLI (code is bind-mounted)
├── frontend/Dockerfile            ← frontend image (Next.js)
├── docker-compose.yml             ← reaper-backend, reaper-frontend, and sldl (one-shot, per download)
├── requirements-beets.txt         ← beets pinned to the version the shared library's other users run
├── config.yml                     ← Navidrome credentials & pipeline settings (gitignored; copy from config.example.yaml)
├── .env                           ← REAPER_MEDIA_ROOT, REAPER_INCOMING_DIR, REAPER_BEETSDIR, PUID, PGID, REAPER_API_URL, DOCKER_GID (gitignored)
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
docker compose --profile download build sldl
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
- Before beets runs, Reaper compares each download's artist and title tags against **every** item in the library, album tracks included, and removes matches from the download folder. This is needed because beets' duplicate check for a singleton import only looks at other singletons, so a track already on an album would otherwise be filed again. The comparison ignores case, punctuation, spacing and accents, but `Song (Live)` or `Song - 2011 Remaster` still counts as a different track from `Song`. The artist can match either the library track's artist or its album artist (so a download by The Police matches a Greatest Hits track tagged "Sting"), but never a compilation's "Various Artists".
- beets then imports the rest as singletons. Anything it skips as a duplicate is removed too. (beets 2.14 logs those as `duplicate-keep` even though it skipped them.)
- What happens to a file beets can't confidently match depends on the shared config's `quiet_fallback`. With `asis` (ubuntwo's setting since 4 Dec 2026), it's imported with its own tags under `Non-Album/$artist/$title`. With `skip`, it stays in `<incoming>/reaper`. Anything left behind, for that reason or because beets failed, is listed in the job log. The download step shows imported / duplicate / not-imported counts.

The library is read with a read-only SQLite connection, and beets runs with `--noresume --noincremental`, so Reaper doesn't touch the shared library's resume state.

#### The shared import lock

The library has other writers: on ubuntwo, the Nicotine import watcher. So Reaper holds the **shared import lock** from just before its duplicate check until `beet import` finishes. The lock is an exclusive `flock` on `<BEETSDIR>/import.lock` (`/opt/beets/import.lock`). The duplicate check deletes downloads based on what the library holds, so the library mustn't change in between.

- If another import holds the lock, Reaper waits for up to **30 minutes**, and the download step says it's waiting. If the lock still isn't free, it gives up without importing or deleting anything, and the downloads stay in `<incoming>/reaper`. The job fails with "another import holds /opt/beets/import.lock". Re-run the download step later to import them.
- The lock file is created if it's missing.
- Downloading doesn't take the lock; only the import does.
- The file name, the use of `flock` and the 30-minute wait are agreed with the watcher's side (the ubuntwo repo). Change them only together with it.

#### Running beets by hand

Inside the backend container, `beet` already uses the shared library (`BEETSDIR` is set). Two things to know:

- **Take the lock for imports:** `docker compose exec reaper-backend flock /opt/beets/import.lock beet import ...`. On the host, the same: `BEETSDIR=/opt/beets flock /opt/beets/import.lock beet import ...`.
- **`move: yes` applies to every command, not just imports.** `beet modify`, `beet update` and `beet mbsync` move files to match their new tags. Pass `-M` (`--nomove`) if you only want the tags or the database changed.

The backend image ships beets itself, pinned in `requirements-beets.txt` to the same version as the shared library's other users (on ubuntwo, the Nicotine import watcher): two beets versions writing one `library.db` would fight over schema migrations. Bump both together.

#### Migrating an existing install

1. Run Reaper in Docker (section 8); the image has everything the import needs.
2. Set `REAPER_BEETSDIR` to the shared library and check its config has the three `import:` settings above.
3. Retire Reaper's old `~/.config/beets` library: don't import it into the shared one. Reaper stops using it as soon as `REAPER_BEETSDIR` is set.
4. Files left directly in `<incoming>/` by earlier runs are no longer imported (only `<incoming>/reaper` is). Move any you still want into `<incoming>/reaper`, or import them by hand.
5. `config/sldl.conf`'s `path = /data/incoming` stays as it is: `docker-compose.yml` now mounts `<incoming>/reaper` there.

### 7 — Script permissions

```bash
chmod +x download_missing.sh move_to_library.sh
```

### 8 — Run it (Docker)

The backend and frontend run as containers, next to sockseek's one-shot `sldl` container:

```bash
docker compose up -d --build      # backend on :5001, frontend on :3002
```

Add these to `.env` first (alongside the settings above):

| Key | What | Example |
|---|---|---|
| `REAPER_API_URL` | The address browsers on your network use to reach the backend (Tailscale or LAN IP, **not** `localhost`). Baked into the frontend at build time: after changing it, run `docker compose up -d --build`. | `http://100.90.7.0:5001` |
| `DOCKER_GID` | The host's `docker` group id (`getent group docker`), default `107`. | `107` |
| `REAPER_HOST_DIR` | Where this checkout lives on the host, default `/opt/reaper`. | `/opt/reaper` |

How it fits together:
- **Backend code is bind-mounted, not baked in.** The backend image only holds Python, beets and the Docker CLI; the checkout is mounted, along with the state the app writes (`.env`, `config.yml`, `config/sldl.conf`, `playlists/`). So a code change doesn't change the image, and Docker won't restart the backend for it. See [Deploying a new version](#deploying-a-new-version).
- **The backend starts sockseek through the host's Docker daemon** (the socket is mounted in). That gives the backend container root-equivalent access to the host, which is acceptable only because Reaper is a no-auth tool on a trusted LAN/Tailscale network. Don't expose port 5001 beyond that.
- **Host paths are mounted at the same path inside the backend** (the checkout, `REAPER_MEDIA_ROOT`, `REAPER_BEETSDIR`), because the paths it hands to the Docker daemon, and the music folder named in the shared beets config, are host paths. A `REAPER_INCOMING_DIR` outside the media root needs its own same-path volume, e.g. in a `docker-compose.override.yml`.
- **Mounts are fixed when the container is created.** After changing the media root, beets dir or PUID/PGID in Settings, run `docker compose up -d` to recreate the backend.
- The backend is served by gunicorn (`backend/gunicorn.conf.py`) with **one worker process and 8 threads**. It must stay at one worker: running jobs are tracked in that process's memory, so a second worker would answer the frontend's progress polls with "job not found".
- The frontend listens on **3002**, not 3000: the server already has other containers on 3000 and 3001.

#### Deploying a new version

Run these three commands every time, in this order:

```bash
cd /opt/reaper
git pull
docker compose up -d --build            # rebuilds images whose inputs changed, recreates those containers
docker compose restart reaper-backend   # loads new backend code
```

Wait until no download or import is running (check the Reaper page). Restarting or recreating the backend kills a running job: jobs live in the backend process's memory, and a job killed mid-import can leave files half-moved.

Why both commands are needed:
- `docker compose up -d --build` recreates a container only when its **image or compose settings** changed. The frontend is built into its image, so frontend changes are picked up here. Backend code isn't in the image (it's mounted), so a pull that only changes `backend/` or `core/` leaves the old code running.
- `docker compose restart reaper-backend` makes gunicorn reload the code from the checkout. It's harmless when `up` has just recreated the backend anyway.

What each kind of change needs, if you want to do less:

| Changed | Needs |
|---|---|
| `backend/`, or `core/` (the backend runs scan, rescan and playlist code in-process) | `docker compose restart reaper-backend` |
| `download_missing.sh`, `move_to_library.sh` only | nothing: each download or import runs them fresh |
| `frontend/` | `docker compose up -d --build` |
| `requirements-beets.txt`, `backend/requirements.txt`, `Dockerfile.backend` | `docker compose up -d --build` |
| `Dockerfile` (sockseek) | nothing: the next download rebuilds `sldl` |
| `docker-compose.yml`, or a mount setting in `.env` (`REAPER_MEDIA_ROOT`, `REAPER_BEETSDIR`, `PUID`, `PGID`, `DOCKER_GID`) | `docker compose up -d` |
| `REAPER_API_URL` in `.env` | `docker compose up -d --build` |
| other Settings-page values (`config.yml`, `sldl.conf`, `REAPER_INCOMING_DIR`) | nothing: read on every run |

Check afterwards: `docker compose ps` (both running), and `docker compose logs --tail 5 reaper-backend` should show gunicorn starting just now.

#### Moving from the old systemd services

Before Docker, the backend and frontend ran as two systemd services, `reaper-backend` (port 5001) and `reaper-frontend` (port 3002). They have to go first: while they run, they hold the ports the containers need.

1. Stop both services and stop them starting at boot:

   ```bash
   sudo systemctl disable --now reaper-backend reaper-frontend
   ```

2. Delete their unit files and reload systemd so it forgets them:

   ```bash
   sudo rm /etc/systemd/system/reaper-backend.service /etc/systemd/system/reaper-frontend.service
   sudo systemctl daemon-reload
   ```

3. Check they're gone and the ports are free:

   ```bash
   systemctl list-unit-files 'reaper-*'     # expect "0 unit files listed"
   sudo ss -ltnp | grep -E ':(5001|3002) '  # expect no output
   ```

   If something is still listening on 5001 or 3002, the last column names the process. Kill only that PID: an old manually started `backend/app.py`, or an orphaned `next-server` (which the old install script used to clean up). Don't `pkill -f next-server`: other Next.js apps on the server (Homepage, for one) run a `next-server` process too.

4. Pull the new code, add the new settings to `.env` and start the containers:

   ```bash
   cd /opt/reaper && git pull
   # add REAPER_API_URL (copy it from deploy/.env), DOCKER_GID and REAPER_BEETSDIR to .env
   docker compose config --quiet && docker compose up -d --build
   docker compose ps                        # reaper-backend and reaper-frontend: running
   ```

The old `venv/`, `deploy/.env`, `frontend/.env.production` and the nvm Node install are no longer used and can be deleted once the containers work.

To roll back: run `docker compose down` while still on this version (it frees the ports, and the old compose file doesn't know these containers), check out the commit before this change, then reinstall the units with `bash deploy/install_backend_service.sh` and `bash deploy/install_frontend_service.sh` from that checkout.

#### Local development

```bash
python3 backend/app.py          # Flask API on :5001 (venv with backend/requirements.txt)
cd frontend && npm run dev      # wizard UI on :3000
```

---

## Running scripts directly

`download_missing.sh` and `move_to_library.sh` are also runnable standalone (useful in tmux for a long unattended run), independent of the webapp. Run them inside the backend container, which has beets and the Docker CLI:

```bash
docker compose exec reaper-backend ./download_missing.sh --playlist "Hauraki Top 25"
docker compose exec reaper-backend ./move_to_library.sh
```

`download_missing.sh` runs its own search-term cleanup pass and builds the `sldl` image at the start of every run (fast when nothing's changed, thanks to Docker layer cache). Everything else in the pipeline (scanning, rescanning, playlist creation) lives in `core/` and currently has no standalone entry point outside the webapp — trigger those steps from the UI.

```bash
tmux new-session -d -s reaper 'docker compose exec reaper-backend ./download_missing.sh --playlist "Hauraki Top 25"' && tmux attach -t reaper
```

---

## Upgrading sockseek

The `Dockerfile` pins sockseek to a specific release tag. To upgrade:

1. Check the [sockseek releases page](https://github.com/fiso64/sockseek/releases) for the latest tag.
2. Update the `--branch` value in the `Dockerfile`.
3. Rebuild the image:

```bash
cd /opt/reaper
docker compose --profile download build --no-cache sldl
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
The job log lists each one. "No confident MusicBrainz match" only appears when the shared config has `quiet_fallback: skip`; it means beets (quiet mode) wasn't sure what release the file belongs to. Import it by hand to choose a match, taking the lock: `docker compose exec reaper-backend flock /opt/beets/import.lock beet import <file>`. "Not imported by beets" means beets didn't import the file for another reason; its output in the job log says why. Duplicates are never left behind: they're removed and counted as "already in your library".

**Import failed: "another import holds /opt/beets/import.lock"**
Another import (usually the Nicotine watcher) held the shared import lock for 30 minutes. Nothing was imported or deleted, and the downloads are still in `<incoming>/reaper`. Check what's importing (`sudo fuser -v /opt/beets/import.lock` on the host), then re-run the download step to import them.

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
sockseek has been renamed and restructured twice (formerly `slsk-batchdl` → `sldl` → `sockseek`). If the build breaks after a period of inactivity, check the [sockseek releases page](https://github.com/fiso64/sockseek/releases) and update the `--branch` tag and `.csproj` path in the `Dockerfile` to match the current repo structure, then rebuild with `docker compose --profile download build --no-cache sldl`.
