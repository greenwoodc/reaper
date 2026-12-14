"""Import Reaper's downloads into the shared beets library without creating
duplicates.

Reaper used to import into its own private beets library, which only knew
about Reaper's own imports, so beets' duplicate check almost never fired and
tracks already in the music folder were filed a second time under
Non-Album/ (or as "Title.1.flac" on a filename collision). Now Reaper imports
into the one shared library (REAPER_BEETSDIR) and adds its own check, because
beets alone can't catch the most common case:

- A singleton import's duplicate check only compares against other
  *singletons* (beets 2.x's Item.duplicates_query adds `album_id IS NULL`).
  A downloaded track that already sits inside an album in the library is
  never flagged. So before running beets, Reaper compares each download's
  artist/title tags against every item in the library (album tracks
  included) and drops matches itself.
- In beets 2.14.1, a duplicate that was skipped under
  `duplicate_action: skip` is logged as "duplicate-keep", not
  "duplicate-skip": ImportSession.log_choice tests `choice_flag in (ASIS,
  APPLY)` before `task.skip`, and skip mode leaves choice_flag at APPLY. So
  the log label is unreliable. With skip enforced by validate_shared_config,
  any "duplicate-*" line whose file is still in the download folder is a
  skipped duplicate.

The shared library has other writers (on ubuntwo, the Nicotine import
watcher), so the pre-check and the import run under the shared import lock:
an exclusive flock(2) on <BEETSDIR>/import.lock, the contract agreed with
the ubuntwo side. The pre-check deletes downloads based on what the library
holds, so the library mustn't change between the check and the import.
"""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml


class BeetsConfigError(RuntimeError):
    """The shared beets library isn't set up the way Reaper's import needs."""


class ImportLockTimeout(RuntimeError):
    """Another import held the shared import lock for too long."""


@dataclass(frozen=True)
class SharedBeetsConfig:
    beetsdir: Path
    library: Path
    directory: Path
    import_log: Path | None


def _resolve(beetsdir: Path, value: str) -> Path:
    path = Path(os.path.expanduser(str(value)))
    return path if path.is_absolute() else beetsdir / path


def validate_shared_config(beetsdir_value: str | None) -> SharedBeetsConfig:
    """Check REAPER_BEETSDIR points at a usable shared beets library and
    return its resolved paths. Refuses (BeetsConfigError) rather than letting
    beets fall back to ~/.config/beets or create an empty library, either of
    which would silently disable duplicate detection."""
    if not beetsdir_value or not beetsdir_value.strip():
        raise BeetsConfigError(
            "REAPER_BEETSDIR is not set. Point it at the shared beets library "
            "directory (the one holding config.yaml and library.db) in Settings or .env."
        )
    beetsdir = Path(os.path.expanduser(beetsdir_value.strip()))
    config_path = beetsdir / "config.yaml"
    if not config_path.is_file():
        raise BeetsConfigError(f"No beets config.yaml in REAPER_BEETSDIR ({config_path}).")

    try:
        config = yaml.safe_load(config_path.read_text()) or {}
    except yaml.YAMLError as e:
        raise BeetsConfigError(f"Can't parse {config_path}: {e}") from e
    imp = config.get("import") or {}

    problems = []
    if imp.get("duplicate_action") != "skip":
        problems.append(f"import.duplicate_action must be 'skip' (is {imp.get('duplicate_action', 'unset')!r})")
    for key in ("move", "write"):
        if imp.get(key) is not True:
            problems.append(f"import.{key} must be 'yes' (is {imp.get(key, 'unset')!r})")
    # Downloads held back by the request check wait in a hidden folder
    # inside the download dir while beets runs (beets' default ignore list
    # has '.*'). A config that stops ignoring hidden paths would import them.
    ignore = config.get("ignore")
    if ignore is not None and ".*" not in (ignore if isinstance(ignore, list) else [ignore]):
        problems.append(f"ignore must include '.*' (is {ignore!r})")
    if problems:
        raise BeetsConfigError(
            f"Shared beets config {config_path} isn't set up for Reaper imports: " + "; ".join(problems) + "."
        )

    library = _resolve(beetsdir, config.get("library") or "library.db")
    if not library.is_file():
        raise BeetsConfigError(
            f"Shared beets library {library} doesn't exist. beets would create an "
            "empty one and see no duplicates; check REAPER_BEETSDIR."
        )

    log = imp.get("log")
    return SharedBeetsConfig(
        beetsdir=beetsdir,
        library=library,
        directory=Path(os.path.expanduser(str(config.get("directory") or "~/Music"))),
        import_log=_resolve(beetsdir, log) if log else None,
    )


# ── Pre-import duplicate check ──────────────────────────────────────────────

AUDIO_EXTENSIONS = {".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wav", ".wma", ".aiff", ".alac", ".ape"}


def track_key(s: str) -> str:
    """Strict comparison key: case, punctuation, spacing and accents don't
    count ("Take It or Leave It" == "Take It Or Leave It", "R.E.M." ==
    "R E M"), but anything that names a different version does ("Song" !=
    "Song (Live)"): a false match here deletes a download the user asked for.
    A name with no letters or digits at all ("!!!") keeps its symbols, so it
    isn't the same as every other such name, or as a blank tag."""
    s = unicodedata.normalize("NFKD", s or "").casefold().replace("&", " and ")
    return "".join(c for c in s if c.isalnum()) or "".join(s.split())


def read_tags(path: Path) -> tuple[str, str] | None:
    """(artist, title) from the file's tags, or None if unreadable/untagged."""
    try:
        import mutagen
    except ImportError as e:  # pragma: no cover - deployment problem
        raise RuntimeError("mutagen is not installed — pip install -r requirements.txt") from e
    try:
        audio = mutagen.File(path, easy=True)
    except Exception:
        return None
    if not audio or not audio.tags:
        return None
    artist = (audio.tags.get("artist") or [""])[0]
    title = (audio.tags.get("title") or [""])[0]
    return (artist, title) if artist and title else None


def audio_files(folder: Path) -> list[Path]:
    """Audio under `folder`, skipping hidden paths (as beets does), which
    is where held-back downloads wait during an import."""
    return sorted(p for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
                  and not any(part.startswith(".") for part in p.relative_to(folder).parts))


# ── Pre-import request check ────────────────────────────────────────────────
#
# sockseek's matching is loose (and `desperate` mode looser still): in a
# real run it fetched "The Stone Roses - Shoot You Down" for L.A.B.'s
# "Shoot on You" and a Star Wars game score for a band called Racing, and
# beets filed them in the shared library. So a download is only imported if
# its tags match the track that was asked for, which sockseek records per
# file in <download dir>/<input csv name>/_index.csv.

# sockseek's download path inside its container (docker-compose.yml mounts
# the host's <incoming>/reaper there); _index.csv paths start with it.
SOCKSEEK_DOWNLOAD_DIR = "/data/incoming"


def read_download_requests(download_dir: Path) -> dict[Path, list[tuple[str, str]]] | None:
    """{host path of a downloaded file: [(requested artist, title), ...]}
    from every sockseek _index.csv under download_dir, or None if there is
    no index at all. Failed downloads (no file path) are left out."""
    import csv

    indexes = sorted(download_dir.glob("*/_index.csv")) if download_dir.is_dir() else []
    if not indexes:
        return None
    requests: dict[Path, list[tuple[str, str]]] = {}
    for index in indexes:
        with open(index, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                filepath = (row.get("filepath") or "").strip()
                if not filepath:
                    continue
                rel = os.path.relpath(filepath, SOCKSEEK_DOWNLOAD_DIR) \
                    if filepath.startswith(SOCKSEEK_DOWNLOAD_DIR + "/") else None
                path = download_dir / rel if rel else Path(filepath)
                req = ((row.get("artist") or "").strip(), (row.get("title") or "").strip())
                if req not in requests.setdefault(path, []):
                    requests[path].append(req)
    return requests


def _title_forms(title: str) -> set[str]:
    """Comparison keys for a title: as is, with version/remaster noise
    stripped (core.matching.normalise), and cut at the first " - ", "(" or
    "[" ("Love Rollercoaster (From ...)", "Black Night - Original Single
    Version")."""
    from core.matching import normalise

    bare = re.split(r"\s+[-–(\[]|[(\[]", title, maxsplit=1)[0]
    return {k for k in (track_key(title), track_key(normalise(title)), track_key(bare)) if k}


def _similar(a: str, b: str, threshold: float = 0.85) -> bool:
    from difflib import SequenceMatcher

    return a == b or SequenceMatcher(None, a, b).ratio() >= threshold


def _artist_ok(requested: str, artist: str) -> bool:
    """Any requested artist ("Daughtry;Slash") is the file's artist, or part
    of its credit ("Probot w/ Lemmy", "The Rolling Stones; Mick Jagger; ...").
    Punctuation doesn't count ("AC DC" == "AC/DC")."""
    tag = track_key(artist)
    for name in filter(None, (track_key(a) for a in re.split(r"[;,]", requested))):
        if _similar(name, tag) or (len(name) >= 4 and name in tag):
            return True
        # "!!!" in "!!! (Chk Chk Chk)", whose key is just "chkchkchk".
        if not any(c.isalnum() for c in name) and name in artist.split():
            return True
    return False


def request_mismatch(requests: list[tuple[str, str]], tags: tuple[str, str] | None) -> str | None:
    """Why a download with these tags doesn't match any of the tracks it was
    downloaded for, or None if it matches one."""
    if not tags:
        return "no artist/title tags"
    artist, title = tags
    forms = _title_forms(title)
    for req_artist, req_title in requests:
        if _artist_ok(req_artist, artist) and any(
                _similar(a, b) for a in _title_forms(req_title) for b in forms):
            return None
    wanted = " / ".join(f"{a} — {t}" for a, t in requests)
    return f"doesn't match the request: wanted {wanted}, got {artist} — {title}"


HELD_DIRNAME = ".reaper-held"


def _hold_back(download_dir: Path, requests, read_tags, out) -> dict[Path, Path]:
    """Move every download that fails the request check into a hidden folder
    beets ignores. Returns {held path: original path} for _restore."""
    if requests is None:
        out(f"No sockseek index in {download_dir}: downloads can't be checked against "
            "what was requested (only untagged files are held back).")
    held = {}
    for path in audio_files(download_dir):
        tags = read_tags(path)
        if not tags:
            reason = "no artist/title tags"
        elif requests is None:
            continue
        elif path not in requests:
            reason = "no download request recorded for it"
        else:
            reason = request_mismatch(requests[path], tags)
        if reason:
            out(f"Not imported ({reason}), left in {download_dir}: {path.relative_to(download_dir)}")
            dest = download_dir / HELD_DIRNAME / path.relative_to(download_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            path.rename(dest)
            held[dest] = path
    return held


def _restore(held: dict[Path, Path], download_dir: Path) -> None:
    """Put held-back downloads back where they were, so the next import
    checks them again (and the user can find them)."""
    for dest, original in held.items():
        original.parent.mkdir(parents=True, exist_ok=True)
        dest.rename(original)
    _prune_empty_dirs(download_dir)


def _library_index(library: Path, music_dir: Path) -> dict[tuple[str, str], list[Path]]:
    # Read-only URI: never takes a write lock on the shared library, which
    # the Nicotine watcher may be importing into at the same time.
    db = sqlite3.connect(f"{library.as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT artist, albumartist, title, path FROM items").fetchall()
    finally:
        db.close()
    index = {}
    for artist, albumartist, title, raw_path in rows:
        if isinstance(raw_path, bytes):
            raw_path = os.fsdecode(raw_path)
        path = Path(raw_path or "")
        path = path if path.is_absolute() else music_dir / path
        # Indexed under the album artist too: an album track's own artist tag
        # is often a member, a feature or a variant ("Sting" on The Police's
        # Greatest Hits), while the download carries the album artist's name.
        # Compilation album artists are left out, so a download badly tagged
        # "Various Artists" can't match an unrelated compilation track.
        artists = {track_key(artist)}
        if albumartist and track_key(albumartist) not in _COMPILATION_ARTISTS:
            artists.add(track_key(albumartist))
        for a in artists:
            index.setdefault((a, track_key(title)), []).append(path)
    return index


_COMPILATION_ARTISTS = {track_key(s) for s in ("Various Artists", "Various", "VA", "Verschiedene Interpreten")}


def find_library_duplicates(download_dir: Path, library: Path, music_dir: Path,
                            read_tags=read_tags) -> list[tuple[Path, Path]]:
    """(download, existing library file) for every download whose artist and
    title are already in the library: album tracks included, which beets'
    own singleton duplicate check never looks at. The artist may match the
    library track's artist or its album artist."""
    index = _library_index(library, music_dir)
    dups = []
    for path in audio_files(download_dir):
        tags = read_tags(path)
        if not tags:
            continue
        # Only a library file that's really on disk counts: a stale row (file
        # moved or quarantined, db not updated) would otherwise get the
        # download deleted and leave the track nowhere.
        candidates = index.get((track_key(tags[0]), track_key(tags[1])), [])
        existing = next((c for c in candidates if c.is_file()), None)
        if existing is not None:
            dups.append((path, existing))
    return dups


# ── Import run ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ImportSummary:
    imported: int
    duplicates: int
    not_imported: int

    def line(self) -> str:
        return (f"IMPORT SUMMARY: imported={self.imported} "
                f"duplicates={self.duplicates} not_imported={self.not_imported}")


_SUMMARY_RE = re.compile(r"IMPORT SUMMARY: imported=(\d+) duplicates=(\d+) not_imported=(\d+)")


def parse_summary_line(line: str) -> ImportSummary | None:
    m = _SUMMARY_RE.search(line)
    return ImportSummary(*map(int, m.groups())) if m else None


def _is_within(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
        return True
    except ValueError:
        return False


def parse_import_log(text: str, download_dir: Path) -> dict[str, list[Path]]:
    """Paths under `download_dir` that beets logged as skipped: "skip" (no
    confident match in quiet mode) and "duplicate" (any duplicate-* line;
    see the module docstring for why the label itself can't be trusted).
    Lines for other folders (the Nicotine watcher shares the log) are ignored."""
    result = {"skip": [], "duplicate": []}
    for line in text.splitlines():
        status, _, rest = line.partition(" ")
        bucket = "duplicate" if status.startswith("duplicate-") else "skip" if status == "skip" else None
        if bucket and rest and _is_within(Path(rest), download_dir):
            result[bucket].append(Path(rest))
    return result


def _remove(path: Path, root: Path) -> None:
    path.unlink(missing_ok=True)
    _prune_empty_dirs(root)


def _prune_empty_dirs(root: Path) -> None:
    for dirpath, _dirnames, _files in sorted(os.walk(root), key=lambda w: -len(w[0])):
        if Path(dirpath) != root and not os.listdir(dirpath):
            os.rmdir(dirpath)


# ── Shared import lock ──────────────────────────────────────────────────────

# The contract with the ubuntwo side (the Nicotine watcher takes the same
# lock before every `beet import`): an exclusive flock(2) on
# <BEETSDIR>/import.lock, waited for for up to 30 minutes. flock, not
# fcntl.lockf: POSIX record locks don't interact with flock on Linux. It
# works across the container's bind mount because both sides share the
# host kernel.
LOCK_FILENAME = "import.lock"
LOCK_TIMEOUT = 30 * 60
LOCK_POLL = 5


@contextmanager
def shared_import_lock(path: Path, timeout: float = LOCK_TIMEOUT, poll: float = LOCK_POLL, out=print):
    """Hold the shared beets import lock for the duration of the block.
    Creates the lock file if it's missing; raises ImportLockTimeout if it
    can't be had within `timeout` seconds. Released when the block exits,
    however it exits."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
    try:
        deadline = time.monotonic() + timeout
        waiting = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ImportLockTimeout(
                        f"another import holds {path}; gave up after {timeout / 60:g} min"
                    ) from None
                if not waiting:
                    out(f"Waiting for the shared import lock {path} (another beets import is running)...")
                    waiting = True
                time.sleep(poll)
        yield
    finally:
        os.close(fd)  # closing the file releases the flock


def _run_beet(args: list[str], env: dict) -> int:
    return subprocess.run(args, env=env).returncode


def run_import(cfg: SharedBeetsConfig, download_dir: Path, run_beet=_run_beet,
               read_tags=read_tags, out=None, lock_timeout: float = LOCK_TIMEOUT,
               lock_poll: float = LOCK_POLL) -> ImportSummary:
    """Import Reaper's download folder into the shared library. A track
    already in the library never produces a second file: it's removed from
    the download folder and reported as a duplicate. Anything beets didn't
    import (an error, or a file with no confident match under
    `quiet_fallback: skip`) is left in place and reported.

    The pre-check and `beet import` run under the shared import lock. If
    another import holds it for longer than `lock_timeout`, nothing is
    imported or removed, and ImportLockTimeout is raised."""
    out = out or (lambda s: print(s, flush=True))
    if not download_dir.is_dir() or not audio_files(download_dir):
        out(f"Nothing to import in {download_dir}.")
        return ImportSummary(0, 0, 0)

    lock_path = cfg.beetsdir / LOCK_FILENAME
    try:
        with shared_import_lock(lock_path, lock_timeout, lock_poll, out):
            return _import_locked(cfg, download_dir, run_beet, read_tags, out)
    except ImportLockTimeout as e:
        raise ImportLockTimeout(f"{e}. Nothing was imported; the downloads are still in {download_dir}.") from None


def _import_locked(cfg, download_dir, run_beet, read_tags, out) -> ImportSummary:
    held = _hold_back(download_dir, read_download_requests(download_dir), read_tags, out)
    try:
        summary = _import_checked(cfg, download_dir, run_beet, read_tags, out)
    finally:
        _restore(held, download_dir)
    return ImportSummary(summary.imported, summary.duplicates, summary.not_imported + len(held))


def _import_checked(cfg, download_dir, run_beet, read_tags, out) -> ImportSummary:
    duplicates = 0
    for path, existing in find_library_duplicates(download_dir, cfg.library, cfg.directory, read_tags):
        out(f"Duplicate (already in library: {existing}): {path.relative_to(download_dir)}")
        _remove(path, download_dir)
        duplicates += 1

    to_import = audio_files(download_dir)
    if not to_import:
        _prune_empty_dirs(download_dir)
        return ImportSummary(0, duplicates, 0)

    own_log = None
    if cfg.import_log is None:
        fd, name = tempfile.mkstemp(prefix="reaper-beets-", suffix=".log")
        os.close(fd)
        own_log = log_path = Path(name)
    else:
        log_path = cfg.import_log
    offset = log_path.stat().st_size if log_path.exists() else 0

    args = ["beet", "import", "-q", "--singletons", "--noresume", "--noincremental"]
    if own_log:
        args += ["-l", str(own_log)]
    args.append(str(download_dir))
    out(f"Running beets on {len(to_import)} file(s) into the shared library ({cfg.beetsdir})...")
    try:
        rc = run_beet(args, {**os.environ, "BEETSDIR": str(cfg.beetsdir)})
        if rc != 0:
            raise RuntimeError(f"beet import exited with code {rc}")
        with open(log_path, "rb") as f:
            if offset <= log_path.stat().st_size:
                f.seek(offset)
            logged = parse_import_log(f.read().decode("utf-8", "replace"), download_dir)
    finally:
        if own_log:
            own_log.unlink(missing_ok=True)

    beets_dups = 0
    for path in logged["duplicate"]:
        if path.exists():
            out(f"Duplicate (beets found it in the library): {path.relative_to(download_dir)}")
            _remove(path, download_dir)
            beets_dups += 1

    no_match = set(logged["skip"])
    remaining = audio_files(download_dir)
    for path in remaining:
        reason = "no confident MusicBrainz match" if path in no_match else "not imported by beets"
        out(f"Not imported ({reason}), left in {download_dir}: {path.relative_to(download_dir)}")
    _prune_empty_dirs(download_dir)

    return ImportSummary(
        imported=len(to_import) - beets_dups - len(remaining),
        duplicates=duplicates + beets_dups,
        not_imported=len(remaining),
    )


def main(argv: list[str] | None = None) -> int:
    """Entry point for move_to_library.sh: python -m core.beets_import --download-dir DIR
    (reads REAPER_BEETSDIR from the environment)."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--download-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        cfg = validate_shared_config(os.environ.get("REAPER_BEETSDIR"))
        # REAPER_IMPORT_LOCK_TIMEOUT (seconds) is for tests; the contract with
        # the watcher is 30 minutes.
        timeout = float(os.environ.get("REAPER_IMPORT_LOCK_TIMEOUT") or LOCK_TIMEOUT)
        summary = run_import(cfg, args.download_dir, lock_timeout=timeout,
                             lock_poll=min(LOCK_POLL, max(timeout / 10, 0.01)))
    except (BeetsConfigError, RuntimeError) as e:
        print(f"❌ {e}", file=sys.stderr, flush=True)
        return 1
    print(summary.line(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
