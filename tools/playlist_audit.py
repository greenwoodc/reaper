#!/usr/bin/env python3
"""Before/after audit for one playlist run: snapshot, then diff two snapshots.

    python3 tools/playlist_audit.py snapshot the_rock_2000 [--label before]
    python3 tools/playlist_audit.py diff snapshots/<before> snapshots/<after>

Run it from the checkout root (on the server: inside the backend container,
`docker compose exec reaper-backend python3 tools/playlist_audit.py ...`).

A snapshot is read-only everywhere: it copies playlists/<slug>/, reads the
Navidrome playlist with getPlaylists/getPlaylist, reads the beets library
db in read-only mode, and lists <incoming>/reaper. It writes only under
snapshots/.
"""

import argparse
import csv
import json
import re
import os
import shutil
import sqlite3
import sys
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import load_config  # noqa: E402
from core.settings import (  # noqa: E402
    DOWNLOAD_SUBDIR, read_beetsdir, read_incoming_dir, read_media_root,
)
from core.subsonic import make_api_get  # noqa: E402

SNAPSHOT_ROOT = Path("snapshots")
STATE_FILES = ["found_tracks.json", "missing_tracks.csv", "meta.json",
               "download_log.txt", "not_found.txt"]
AUDIO_EXTENSIONS = {".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wav",
                    ".wma", ".aiff", ".alac", ".ape"}
COMPILATION = {"variousartists", "various", "va"}


def key(s: str) -> str:
    """Same strictness as core.beets_import.track_key (kept local so this
    tool doesn't break if that changes): case/punctuation/accents only."""
    s = unicodedata.normalize("NFKD", s or "").casefold().replace("&", " and ")
    return "".join(c for c in s if c.isalnum())


# ── snapshot ────────────────────────────────────────────────────────────────

def snapshot_navidrome(name: str) -> dict:
    api_get = make_api_get(load_config(), timeout=60)
    resp = api_get("getPlaylists.view", {})
    lists = resp.get("subsonic-response", {}).get("playlists", {}).get("playlist", [])
    matches = [p for p in lists if p.get("name") == name]
    if not matches:
        return {"name": name, "found": False, "entries": []}
    if len(matches) > 1:
        print(f"  ! {len(matches)} Navidrome playlists are named {name!r}; using the first")
    pl = api_get("getPlaylist.view", {"id": matches[0]["id"]})
    entries = pl.get("subsonic-response", {}).get("playlist", {}).get("entry", [])
    return {
        "name": name, "found": True, "id": matches[0]["id"],
        "duplicates_named": len(matches),
        "entries": [{"id": e.get("id"), "artist": e.get("artist", ""),
                     "title": e.get("title", ""), "path": e.get("path", "")}
                    for e in entries],
    }


def snapshot_beets() -> dict:
    beetsdir = os.environ.get("BEETSDIR") or read_beetsdir()
    if not beetsdir:
        return {"error": "no BEETSDIR / REAPER_BEETSDIR configured"}
    library = Path(beetsdir) / "library.db"
    if not library.exists():
        return {"error": f"{library} not found"}
    db = sqlite3.connect(f"{library.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT id, artist, albumartist, title, album_id, path FROM items").fetchall()
    finally:
        db.close()
    items = []
    for id_, artist, albumartist, title, album_id, path in rows:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        items.append({"id": id_, "artist": artist or "", "albumartist": albumartist or "",
                      "title": title or "", "album_id": album_id, "path": path or ""})
    return {"library": str(library), "items": items}


def incoming_dir() -> Path:
    base = read_incoming_dir() or f"{read_media_root()}/incoming"
    return Path(base) / DOWNLOAD_SUBDIR


def snapshot_incoming() -> dict:
    folder = incoming_dir()
    if not folder.exists():
        return {"dir": str(folder), "exists": False, "files": []}
    files = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    return {"dir": str(folder), "exists": True, "files": files}


def cmd_snapshot(args) -> int:
    src = Path("playlists") / args.slug
    if not src.is_dir():
        if not args.nd_name:
            print(f"{src} does not exist: pass --nd-name to snapshot just the "
                  "Navidrome playlist, library and incoming folder")
            return 1
        print(f"  ! {src} does not exist yet; snapshotting without playlist state")
    meta = json.loads((src / "meta.json").read_text()) if (src / "meta.json").exists() else {}
    nd_name = args.nd_name or meta.get("playlist_name") or args.slug
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = SNAPSHOT_ROOT / f"{args.slug}-{stamp}{'-' + args.label if args.label else ''}"
    out.mkdir(parents=True)

    copied = [n for n in STATE_FILES if (src / n).exists()]
    for name in copied:
        shutil.copy2(src / name, out / name)
    if copied:
        print(f"  playlist state copied from {src}")

    try:
        nd = snapshot_navidrome(nd_name)
        print(f"  Navidrome playlist {nd_name!r}: "
              + (f"{len(nd['entries'])} entries" if nd["found"] else "not found"))
    except Exception as e:  # keep going: the other parts are still useful
        nd = {"name": nd_name, "error": str(e), "entries": []}
        print(f"  ! Navidrome read failed: {e}")
    (out / "navidrome_playlist.json").write_text(json.dumps(nd, indent=1))

    beets = snapshot_beets()
    print(f"  beets: {beets.get('error') or str(len(beets['items'])) + ' items'}")
    (out / "beets_items.json").write_text(json.dumps(beets))

    inc = snapshot_incoming()
    print(f"  {inc['dir']}: {len(inc['files'])} files")
    (out / "incoming.json").write_text(json.dumps(inc, indent=1))

    print(f"\nSnapshot written to {out}")
    return 0


# ── diff ────────────────────────────────────────────────────────────────────

def load_found(d: Path) -> list:
    f = d / "found_tracks.json"
    return json.loads(f.read_text()) if f.exists() else []


def load_missing(d: Path) -> list:
    f = d / "missing_tracks.csv"
    if not f.exists():
        return []
    with open(f, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def track_id(t: dict, use_rank: bool) -> str:
    # Rank when every track has one: the download step's search-term cleanup
    # rewrites artist/title in missing_tracks.csv, so names drift between runs.
    if use_rank:
        return f"#{int(t['rank'])}"
    artist = (t.get("artist") or "").split(";")[0].split(",")[0]
    return f"{key(artist)}|{key(t.get('title', ''))}"


def label(t: dict) -> str:
    r = f"#{t['rank']} " if t.get("rank") not in (None, "") else ""
    return f"{r}{t.get('artist', '')} — {t.get('title', '')}"


def nd_label(t: dict) -> str:
    return f"{t.get('nd_artist', '')} — {t.get('nd_title', '')} [{t.get('nd_id', '')}]"


def section(title: str, rows: list, limit: int) -> None:
    print(f"\n── {title}: {len(rows)}")
    for r in rows[:limit]:
        print(f"   {r}")
    if len(rows) > limit:
        print(f"   ... and {len(rows) - limit} more (--limit to show more)")


def diff_tracks(before: Path, after: Path, limit: int) -> list[str]:
    problems = []
    bf, af = load_found(before), load_found(after)
    bm, am = load_missing(before), load_missing(after)
    everything = bf + af + bm + am
    use_rank = bool(everything) and all(str(t.get("rank", "")).strip().isdigit() for t in everything)

    def index(rows):
        idx = {}
        for t in rows:
            idx.setdefault(track_id(t, use_rank), t)
        return idx

    bF, aF, bM, aM = index(bf), index(af), index(bm), index(am)
    print(f"Tracks keyed by {'rank' if use_rank else 'artist|title'}")
    print(f"  found:   {len(bf)} → {len(af)}   ({len(af) - len(bf):+d})")
    print(f"  missing: {len(bm)} → {len(am)}   ({len(am) - len(bm):+d})")
    print(f"  total:   {len(bf) + len(bm)} → {len(af) + len(am)}")
    if len(bf) + len(bm) != len(af) + len(am):
        problems.append("total tracks (found + missing) changed")

    lost = [f"{label(bF[k])}   (was {nd_label(bF[k])})" for k in bF if k not in aF]
    gained = [f"{label(aF[k])}   → {nd_label(aF[k])}" for k in aF if k not in bF]
    changed = [f"{label(aF[k])}\n      before: {nd_label(bF[k])}\n      after:  {nd_label(aF[k])}"
               for k in aF if k in bF and bF[k].get("nd_id") != aF[k].get("nd_id")]
    vanished = [label(t) for k, t in {**bF, **bM}.items() if k not in aF and k not in aM]
    appeared = [label(t) for k, t in {**aF, **aM}.items() if k not in bF and k not in bM]

    section("LOST — matched before, not now (regressions)", lost, limit)
    section("CHANGED — same track, different Navidrome song (check each)", changed, limit)
    section("GAINED — newly matched (spot-check for false positives)", gained, limit)
    if vanished:
        section("VANISHED — in neither found nor missing after", vanished, limit)
        problems.append(f"{len(vanished)} tracks vanished from found+missing")
    if appeared:
        section("APPEARED — not in the before snapshot at all", appeared, limit)
    if lost:
        problems.append(f"{len(lost)} previously matched tracks lost")

    # Several playlist tracks pointing at one Navidrome song is usually a bad
    # match (or a genuine repeat in the CSV — check which).
    by_id = Counter(t.get("nd_id") for t in af)
    shared = [f"{nd_id}: " + " | ".join(label(t) for t in af if t.get("nd_id") == nd_id)
              for nd_id, n in by_id.items() if n > 1]
    section("SHARED Navidrome song ids in found_tracks.json (after)", shared, limit)
    return problems


def diff_navidrome(before: Path, after: Path, limit: int) -> list[str]:
    problems = []
    b = json.loads((before / "navidrome_playlist.json").read_text())
    a = json.loads((after / "navidrome_playlist.json").read_text())
    print(f"\n══ Navidrome playlist {a.get('name')!r}")
    if b.get("error"):
        print(f"  could not read before snapshot: {b['error']}")
        return ["Navidrome playlist unreadable in before snapshot"]
    if a.get("error"):
        print(f"  could not read after snapshot: {a['error']}")
        return ["Navidrome playlist unreadable in after snapshot"]
    print(f"  entries: {len(b['entries'])} → {len(a['entries'])}")
    if a.get("duplicates_named", 1) > 1:
        problems.append("more than one Navidrome playlist with this name")

    # Old playlist vs the new matches: what the next finalize will drop/add.
    after_found = load_found(after)
    if after_found and b.get("entries"):
        new_ids = {t.get("nd_id") for t in after_found}
        old_ids = {e["id"] for e in b["entries"]}
        names = {t.get("nd_id"): label(t) for t in after_found}
        dropped = [f"{e['artist']} — {e['title']}  [{e['id']}]"
                   for e in b["entries"] if e["id"] not in new_ids]
        added = [f"{names[i]}   → [{i}]" for i in new_ids - old_ids]
        print(f"  before-playlist songs kept in found_tracks.json: "
              f"{len(old_ids & new_ids)} of {len(old_ids)}")
        section("DROPPED — in the playlist before, not in found_tracks.json after", dropped, limit)
        section("NEW — in found_tracks.json, not in the playlist before", sorted(added), limit)

    # Still-missing tracks the before playlist already had a Navidrome song
    # for: almost always a missed match rather than a gap in the library.
    if b.get("entries"):
        def bare(title):
            return key(re.split(r"\s+[-–(\[]", title or "", maxsplit=1)[0])

        by_title = {}
        for e in b["entries"]:
            for t in {key(e["title"]), bare(e["title"])}:
                by_title.setdefault(t, []).append(e)
        suspects = []
        for m in load_missing(after):
            artist = key((m.get("artist") or "").split(";")[0].split(",")[0])
            cands = by_title.get(key(m.get("title")), []) + by_title.get(bare(m.get("title")), [])
            hit = next((e for e in cands if artist and (artist in key(e["artist"]) or key(e["artist"]) in artist)), None)
            if hit:
                suspects.append(f"{label(m)}\n      before playlist had: {hit['artist']} — {hit['title']}  "
                                f"[{hit['id']}]  {hit.get('path', '')}")
        section("LIKELY MISSED MATCHES — missing now, but the before playlist had this song", suspects, limit)
        if suspects:
            problems.append(f"{len(suspects)} missing tracks look like missed matches")

    found_ids = Counter(t.get("nd_id") for t in after_found)
    pl_ids = Counter(e["id"] for e in a["entries"])
    if sum(found_ids.values()) != sum(pl_ids.values()):
        problems.append(f"playlist has {sum(pl_ids.values())} entries but found_tracks.json has "
                        f"{sum(found_ids.values())} (fine if finalize hasn't run yet)")
    not_in_pl = list((found_ids - pl_ids).elements())
    not_in_found = list((pl_ids - found_ids).elements())
    lookup = {e["id"]: f"{e['artist']} — {e['title']}" for e in a["entries"]}
    section("In found_tracks.json but not in the playlist", not_in_pl, limit)
    section("In the playlist but not in found_tracks.json",
            [f"{i}  {lookup.get(i, '')}" for i in not_in_found], limit)
    return problems


def diff_beets(before: Path, after: Path, limit: int) -> list[str]:
    problems = []
    b = json.loads((before / "beets_items.json").read_text())
    a = json.loads((after / "beets_items.json").read_text())
    print("\n══ beets library")
    if b.get("error") or a.get("error"):
        print(f"  skipped: {b.get('error') or a.get('error')}")
        return []
    bi = {i["id"]: i for i in b["items"]}
    ai = {i["id"]: i for i in a["items"]}
    added = [ai[k] for k in ai if k not in bi]
    removed = [bi[k] for k in bi if k not in ai]
    print(f"  items: {len(bi)} → {len(ai)}   ({len(ai) - len(bi):+d}; "
          f"{len(added)} added, {len(removed)} removed)")
    print("  (the Nicotine watcher imports into the same library — "
          "not every added item is Reaper's)")

    # Same rule as Reaper's pre-check: artist or (non-compilation) album
    # artist plus title, against everything that was already there.
    existing = {}
    for i in b["items"]:
        names = {key(i["artist"])}
        if i["albumartist"] and key(i["albumartist"]) not in COMPILATION:
            names.add(key(i["albumartist"]))
        for n in names:
            existing.setdefault((n, key(i["title"])), i)
    dups = []
    for i in added:
        hit = existing.get((key(i["artist"]), key(i["title"])))
        if hit:
            dups.append(f"{i['artist']} — {i['title']}\n      new:      {i['path']}"
                        f"\n      existing: {hit['path']}")
    # Duplicates among the new items themselves.
    new_keys = Counter((key(i["artist"]), key(i["title"])) for i in added)
    for (art, tit), n in new_keys.items():
        if n > 1:
            paths = [i["path"] for i in added if (key(i["artist"]), key(i["title"])) == (art, tit)]
            dups.append(f"{n}x new copies: " + " | ".join(paths))

    section("Added items", [f"{i['artist']} — {i['title']}   {i['path']}" for i in added], limit)
    section("POSSIBLE DUPLICATES — added items already in the library", dups, limit)
    section("Removed items", [f"{i['artist']} — {i['title']}   {i['path']}" for i in removed], limit)
    if dups:
        problems.append(f"{len(dups)} possible duplicate imports")
    if removed:
        problems.append(f"{len(removed)} library items removed")
    return problems


def diff_incoming(before: Path, after: Path, limit: int) -> list[str]:
    b = json.loads((before / "incoming.json").read_text())
    a = json.loads((after / "incoming.json").read_text())
    print(f"\n══ {a['dir']}")
    print(f"  files: {len(b['files'])} → {len(a['files'])}")
    left = [f for f in a["files"] if Path(f).suffix.lower() in AUDIO_EXTENSIONS]
    section("Audio files left behind after the run", left, limit)
    return [f"{len(left)} audio files left in {a['dir']}"] if left else []


def cmd_diff(args) -> int:
    before, after = Path(args.before), Path(args.after)
    print(f"BEFORE {before}\nAFTER  {after}\n")
    print("══ Playlist tracks")
    problems = diff_tracks(before, after, args.limit)
    problems += diff_navidrome(before, after, args.limit)
    problems += diff_beets(before, after, args.limit)
    problems += diff_incoming(before, after, args.limit)
    print("\n══ Summary")
    if problems:
        for p in problems:
            print(f"  ! {p}")
    else:
        print("  no problems flagged — still read CHANGED and GAINED above")
    return 1 if problems else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="snapshot one playlist's state")
    s.add_argument("slug", help="folder name under playlists/, e.g. the_rock_2000")
    s.add_argument("--label", help="suffix for the snapshot folder, e.g. before")
    s.add_argument("--nd-name", help="Navidrome playlist name, if it differs from meta.json's")
    d = sub.add_parser("diff", help="compare two snapshots")
    d.add_argument("before")
    d.add_argument("after")
    d.add_argument("--limit", type=int, default=50, help="max rows per section (default 50)")
    args = p.parse_args(argv)
    return cmd_snapshot(args) if args.cmd == "snapshot" else cmd_diff(args)


if __name__ == "__main__":
    sys.exit(main())
