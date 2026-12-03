#!/usr/bin/env bash
# Reaper — import downloaded tracks into the Music library via beets.
# Invoked by the webapp backend (backend/routes.py); also runnable directly.
#
# Usage:
#   ./move_to_library.sh
#
# Imports only Reaper's own download folder (<incoming>/reaper) into the
# shared beets library at REAPER_BEETSDIR, never beets' default
# ~/.config/beets library. Tracks already in the library are removed from the
# download folder and reported as duplicates (see core/beets_import.py).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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
INCOMING_DIR="${REAPER_INCOMING_DIR:-$MEDIA_ROOT/incoming}"
# Must match download_missing.sh and core/settings.py's DOWNLOAD_SUBDIR.
DOWNLOAD_DIR="${INCOMING_DIR%/}/reaper"
PYTHON="${REAPER_PYTHON:-python3}"

# Refuse before touching anything: without the shared library, beets would
# use ~/.config/beets, which knows nothing about the rest of the music
# folder, so its duplicate check can't fire.
if [ -z "${REAPER_BEETSDIR:-}" ]; then
    echo "❌ REAPER_BEETSDIR is not set. Point it at the shared beets library directory (config.yaml + library.db) in Settings or .env." >&2
    exit 1
fi
if [ ! -f "$REAPER_BEETSDIR/config.yaml" ]; then
    echo "❌ No beets config.yaml in REAPER_BEETSDIR ($REAPER_BEETSDIR)." >&2
    exit 1
fi
export BEETSDIR="$REAPER_BEETSDIR"

if [ ! -d "$DOWNLOAD_DIR" ]; then
    echo "Nothing to import: $DOWNLOAD_DIR doesn't exist."
    echo "IMPORT SUMMARY: imported=0 duplicates=0 not_imported=0"
    exit 0
fi

echo "► Cleaning up any incomplete downloads in $DOWNLOAD_DIR..."
find "$DOWNLOAD_DIR" -name "*.incomplete" -delete
echo "✓ Incomplete files removed."

# beets 2.x moved MusicBrainz out of core into a plugin that must be listed
# under `plugins:`. Without it every lookup returns 0 candidates and quiet
# mode silently skips every file, leaving them orphaned in incoming — so fail
# loudly instead.
BEET_VERSION_OUT="$(beet version)"
BEET_MAJOR="$(sed -n 's/^beets version \([0-9]*\).*/\1/p' <<<"$BEET_VERSION_OUT")"
if [ "${BEET_MAJOR:-0}" -ge 2 ] && ! grep -qE '^plugins:.*\bmusicbrainz\b' <<<"$BEET_VERSION_OUT"; then
    echo "✗ beets ${BEET_MAJOR}.x has no MusicBrainz metadata source enabled — add 'musicbrainz' to 'plugins:' in $BEETSDIR/config.yaml, or every import will be skipped." >&2
    exit 1
fi

echo ""
echo "► Importing $DOWNLOAD_DIR into the shared beets library ($BEETSDIR)"
echo ""
cd "$SCRIPT_DIR"
"$PYTHON" -m core.beets_import --download-dir "$DOWNLOAD_DIR"

echo ""
echo "Next: finalize the playlist from the webapp (rescan + create/update in Navidrome)."
