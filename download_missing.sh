#!/usr/bin/env bash
# Reaper — download missing tracks via sockseek (Docker). Invoked by the
# webapp backend (backend/routes.py); also runnable directly.
#
# Usage:
#   ./download_missing.sh --playlist "Hauraki Top 25" [--slug hauraki_top_25]
#
# --slug names the playlists/<slug>/ folder directly. The webapp always
# passes it; without it the slug is derived from --playlist below, which
# only matches Python's core.config.slugify for plain ASCII names.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Media root (host path Docker mounts as /data — set via the webapp's
# Settings page, or REAPER_MEDIA_ROOT in .env) ───────────────────────────────
# .env values come from the webapp's Settings API (no auth) — parsed as
# plain KEY=VALUE data here, deliberately NOT `source`d as bash, since that
# would let a value like /tmp/$(malicious command) execute on every run.
if [ -f "$SCRIPT_DIR/.env" ]; then
    while IFS='=' read -r _env_key _env_value; do
        [[ -z "$_env_key" || "$_env_key" == \#* ]] && continue
        _env_value="${_env_value%\"}"; _env_value="${_env_value#\"}"
        _env_value="${_env_value%\'}"; _env_value="${_env_value#\'}"
        export "$_env_key=$_env_value"
    done < "$SCRIPT_DIR/.env"
fi
MEDIA_ROOT="${REAPER_MEDIA_ROOT:-/mnt/media}"
MUSIC_DIR="$MEDIA_ROOT/Music"
# Staging area for fresh downloads awaiting beets import. Usually a subfolder
# of the media root, but overridable (e.g. to a different disk) via
# REAPER_INCOMING_DIR in .env or the webapp's Settings page. May be shared
# with other tools.
INCOMING_DIR="${REAPER_INCOMING_DIR:-$MEDIA_ROOT/incoming}"
# Reaper's own subfolder of incoming: sockseek downloads only here and
# move_to_library.sh imports only from here, so Reaper never touches other
# tools' staging folders (e.g. Nicotine's incoming/nicotine and its partial
# downloads in incoming/incomplete). Must match move_to_library.sh and
# core/settings.py's DOWNLOAD_SUBDIR. Exported so docker-compose.yml mounts
# it as the container's /data/incoming (sldl.conf's `path`). Created here, as
# this user, so Docker doesn't create the bind-mount source as root.
REAPER_DOWNLOAD_DIR="${INCOMING_DIR%/}/reaper"
export REAPER_DOWNLOAD_DIR
mkdir -p "$REAPER_DOWNLOAD_DIR"

# ── STEP 0: Parse Arguments ──────────────────────────────────────────────────
PLAYLIST=""
SLUG=""
while [[ $# -gt 0 ]]; do
    case $1 in
        --playlist)
            PLAYLIST="$2"
            shift 2
            ;;
        --slug)
            SLUG="$2"
            shift 2
            ;;
        *)
            echo "❌ Unknown argument: $1"
            echo "Usage: $0 --playlist \"Playlist Name\" [--slug folder_name]"
            exit 1
            ;;
    esac
done

if [ -z "$PLAYLIST" ]; then
    echo "❌ Error: Missing required argument --playlist"
    echo "Usage: $0 --playlist \"Playlist Name\""
    exit 1
fi

# Helper function to generate filesystem-safe slug names matching Python's logic
slugify() {
    echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/_/g' | sed -E 's/^_+|_+$//g'
}

if [ -z "$SLUG" ]; then
    SLUG=$(slugify "$PLAYLIST")
fi
if [[ "$SLUG" == *"/"* || "$SLUG" == "." || "$SLUG" == ".." ]]; then
    echo "❌ Invalid --slug: $SLUG"
    exit 1
fi
PLAYLIST_DIR="$SCRIPT_DIR/playlists/$SLUG"
CSV_PATH="$PLAYLIST_DIR/missing_tracks.csv"

# ── STEP 1: Build image via docker compose (idempotent, cache-aware) ─────────
echo "► Ensuring slsk-batchdl image is current..."
cd "$SCRIPT_DIR"
# Only ever touch the sldl service: this script usually runs inside the
# reaper-backend container, in the same compose project as the backend and
# frontend, so an unscoped build/down would rebuild or stop them mid-job.
# sldl sits behind the `download` profile so `docker compose up -d` doesn't
# start it; `run` activates it on its own.
docker compose --profile download build --quiet sldl
echo "✓ Image ready."

# ── STEP 2: Check prerequisites ──────────────────────────────────────────────
if ! command -v python3 &>/dev/null; then
    echo "❌  python3 not found in PATH. Required for search-term cleanup."
    exit 1
fi

if [ ! -f "$SCRIPT_DIR/config/sldl.conf" ]; then
    echo "❌  config/sldl.conf not found."
    exit 1
fi

if grep -q "your_soulseek_username" "$SCRIPT_DIR/config/sldl.conf"; then
    echo "❌  Edit config/sldl.conf and set your Soulseek username/password first."
    exit 1
fi

# ── STEP 3: Clean up search terms for Soulseek ───────────────────────────────
# The webapp already runs this in-process (core.cleanup) before invoking this
# script; re-running it here is a harmless no-op for that path and is what
# makes this script self-sufficient when run directly from a terminal.
if [ ! -f "$CSV_PATH" ]; then
    echo "❌  Target CSV not found at: $CSV_PATH"
    exit 1
fi

echo ""
echo "► Cleaning up search terms for Soulseek..."
python3 -c "
from core.cleanup import clean_missing_csv
clean_missing_csv('$CSV_PATH', apply=True)
"

TRACK_COUNT=$(tail -n +2 "$CSV_PATH" | wc -l)
if [ "$TRACK_COUNT" -eq 0 ]; then
    echo "🎉 Zero missing tracks found! Your library is fully up to date for this playlist."
    exit 0
fi

# COPY FILE INTO THE CONTAINER'S ACCESSIBLE SCOPE
# Stage it inside the config folder so the volume map picks it up perfectly
CONTAINER_CSV_STAGING="$SCRIPT_DIR/config/active_search.csv"
cp "$CSV_PATH" "$CONTAINER_CSV_STAGING"

# Start sockseek with a fresh download record. It writes one per CSV name
# (always active_search here, so every playlist shares it), and skip-existing
# trusts it: a track it ever "downloaded" is skipped as "already exists" on
# every later run, even when that file was the wrong song and the request
# check held it back or it was removed. Reaper's scan already decides what's
# missing. The fresh record also gives the request check
# (core/beets_import.read_download_requests) only this run's requests.
rm -f "$REAPER_DOWNLOAD_DIR/active_search/_index.csv"

echo ""
echo "► Starting download session for playlist: $PLAYLIST"
echo "  Target Slug   : $SLUG"
echo "  Missing Tracks: $TRACK_COUNT"
echo "  Music library : $MUSIC_DIR"
echo "  Download dir  : $REAPER_DOWNLOAD_DIR"
echo ""

# ── STEP 4: Get PUID/PGID from the music folder owner ────────────────────────
MUSIC_UID=$(stat -c '%u' "$MUSIC_DIR")
MUSIC_GID=$(stat -c '%g' "$MUSIC_DIR")

EXPECTED_UID="${PUID:-1000}"
EXPECTED_GID="${PGID:-1000}"
if [ "$MUSIC_UID" != "$EXPECTED_UID" ] || [ "$MUSIC_GID" != "$EXPECTED_GID" ]; then
    echo ""
    echo "⚠️  WARNING: Music folder owned by UID=$MUSIC_UID GID=$MUSIC_GID (expected $EXPECTED_UID:$EXPECTED_GID)."
    echo "   Downloaded files may be unreadable by beets in Phase 2b."
    echo "   Set PUID/PGID in Settings (or .env) to match, or fix with:"
    echo "     sudo chown -R \$(id -u):\$(id -g) $REAPER_DOWNLOAD_DIR/"
    echo ""
    if [ "${REAPER_ASSUME_YES:-0}" = "1" ]; then
        echo "   REAPER_ASSUME_YES=1 set — continuing without prompting (webapp confirmed already)."
    else
        read -r -p "   Continue anyway? [y/N] " _confirm
        if [[ ! "$_confirm" =~ ^[Yy]$ ]]; then
            echo "Aborted."
            exit 1
        fi
    fi
fi

# ── STEP 5: Run sockseek inside the container ─────────────────────────────────
echo ""
echo "► Running sockseek (output will stream below)..."
echo "  Press Ctrl+C to pause — re-running this script will resume safely."
echo "──────────────────────────────────────────────────────────────"

cd "$SCRIPT_DIR"

# sockseek exits non-zero whenever *any* track fails (rejected transfer,
# offline peer, no results, etc.) — completely normal for Soulseek P2P, not a
# reason to abort the whole script before cleanup/cooldown run. Capture the
# real exit code via PIPESTATUS instead of letting `set -e` kill us here.
set +e
# --max-retries is how many download attempts a track gets (across different
# peers) before it's marked failed. At 1, a single peer rejecting the transfer
# (e.g. "Verification required") failed even popular tracks with many other
# sources. Endless loops on locked/rejecting users are already bounded by
# sockseek's --fails-to-ignore (default 2), which ignores a user's shares
# after repeated failures, so a modest retry count is safe.
docker compose run --rm --no-deps sldl \
    -c /config/sldl.conf \
    "/config/active_search.csv" \
    --artist-col "artist" \
    --title-col  "title" \
    --max-retries 5 \
    2>&1 | stdbuf -oL tee "$PLAYLIST_DIR/download_log.txt"
SLDL_EXIT_CODE=${PIPESTATUS[0]}
set -e

# Soulseek allows one session per account: when anything else (Nicotine,
# another device) logs in with the same account, the server drops sockseek
# and it stops the whole run, exiting 1 like an ordinary failed track. Not
# normal, so say so, and exit with SOULSEEK_KICKED_EXIT (backend/routes.py)
# after cleanup and the cooldown.
KICKED=0
if grep -q "Soulseek server kicked this client" "$PLAYLIST_DIR/download_log.txt"; then
    KICKED=1
fi

echo ""
echo "──────────────────────────────────────────────────────────────"
if [ "$KICKED" -eq 1 ]; then
    SLSK_USER="$(sed -n 's/^[[:space:]]*username[[:space:]]*=[[:space:]]*//p' "$SCRIPT_DIR/config/sldl.conf" | head -n 1)"
    echo "❌ Soulseek kicked this session: account '$SLSK_USER' logged in somewhere else (Nicotine? another device?). Give Reaper its own account in Settings. Anything downloaded before the kick is still imported; re-run to fetch the rest."
elif [ "$SLDL_EXIT_CODE" -ne 0 ]; then
    echo "ℹ️  sockseek finished with some tracks unresolved (exit code $SLDL_EXIT_CODE)."
    echo "   That's normal for Soulseek — see playlists/$SLUG/download_log.txt for"
    echo "   details. Re-running this playlist later will retry what's still missing."
else
    echo "✓ Download session complete."
fi
echo "  Playlist Folder Log: playlists/$SLUG/download_log.txt"

# Clean up our temporary container-facing CSV staging file
if [ -f "$CONTAINER_CSV_STAGING" ]; then
    rm "$CONTAINER_CSV_STAGING"
fi

# If sockseek drops a not_found list into config/, move it to the playlist directory
if [ -f "$SCRIPT_DIR/config/not_found.txt" ]; then
    mv "$SCRIPT_DIR/config/not_found.txt" "$PLAYLIST_DIR/not_found.txt"
fi

if [ -f "$PLAYLIST_DIR/not_found.txt" ] && [ -s "$PLAYLIST_DIR/not_found.txt" ]; then
    NOT_FOUND=$(wc -l < "$PLAYLIST_DIR/not_found.txt")
    echo "  ⚠  $NOT_FOUND track(s) not found on Soulseek — see playlists/$SLUG/not_found.txt"
fi

# ── STEP 6: Container Safety Exit Cleanup ────────────────────────────────────
echo ""
echo "► Cleaning up Docker container..."
# `run --rm` removes the container when sockseek exits; this catches one left
# behind by an interrupted run. Scoped to this project's sldl containers —
# never `docker compose down`, which would stop the backend running us.
_project="$(basename "$SCRIPT_DIR")"
_leftover="$(docker ps -aq --filter "label=com.docker.compose.project=$_project" \
    --filter "label=com.docker.compose.service=sldl")"
if [ -n "$_leftover" ]; then
    echo "⚠️  WARNING: sldl container still present! Forcing cleanup..."
    # shellcheck disable=SC2086
    docker rm -f $_leftover >/dev/null
fi

echo "✓ Soulseek session closed cleanly."
echo "⏱️  Waiting 30 seconds to ensure disconnection..."
sleep 30

echo ""
echo "Safe to log into Soulseek now."
echo "Next: ./move_to_library.sh"

if [ "$KICKED" -eq 1 ]; then
    exit 3
fi