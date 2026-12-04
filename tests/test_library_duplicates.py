"""The pre-import duplicate check: a download whose artist and title are
already in the shared library (album track or singleton) is a duplicate."""

import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from core.beets_import import find_library_duplicates, read_tags, track_key


def make_library(path: Path, items: list[tuple]) -> Path:
    """A beets library.db with just the columns the check reads. Items are
    (path, artist, title, album_id[, albumartist]); paths are bytes, relative
    to the music directory (as beets 2.x stores them)."""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, path BLOB, artist TEXT, title TEXT, "
               "album_id INTEGER, albumartist TEXT)")
    db.executemany("INSERT INTO items (path, artist, title, album_id, albumartist) VALUES (?, ?, ?, ?, ?)",
                   [tuple(i) + (None,) * (5 - len(i)) for i in items])
    db.commit()
    db.close()
    return path


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


@pytest.mark.parametrize("a,b", [
    ("Take It or Leave It", "Take It Or Leave It"),
    ("R.E.M.", "R E M"),
    ("Don’t You", "Don't You"),
    ("Beyoncé", "Beyonce"),
    ("Simon & Garfunkel", "Simon and Garfunkel"),
    ("  Lonely   Day ", "Lonely Day"),
])
def test_track_key_ignores_case_punctuation_and_accents(a, b):
    assert track_key(a) == track_key(b)


@pytest.mark.parametrize("a,b", [
    ("Song", "Song (Live)"),
    ("Song", "Song - 2011 Remaster"),
    ("Waves", "Waves (Robin Schulz Radio Edit)"),
])
def test_track_key_keeps_versions_distinct(a, b):
    assert track_key(a) != track_key(b)


def test_stale_library_row_without_a_file_is_not_a_duplicate(tmp_path):
    # e.g. the library file was quarantined or moved and the db not updated:
    # deleting the download would leave the track nowhere.
    lib = make_library(tmp_path / "library.db", [(b"Jet/Get Born/gone.mp3", "Jet", "Shine On", 1)])
    touch(tmp_path / "dl/a.mp3")
    assert find_library_duplicates(tmp_path / "dl", lib, tmp_path / "music",
                                   read_tags=lambda p: ("Jet", "Shine On")) == []


def test_finds_download_already_in_an_album(tmp_path):
    lib = make_library(tmp_path / "library.db", [
        (b"Jet/Get Born/01 Take It or Leave It.mp3", "Jet", "Take It or Leave It", 7),
        (b"Jet/Get Born/02 Cold Hard Bitch.mp3", "Jet", "Cold Hard Bitch", 7),
    ])
    music = tmp_path / "music"
    touch(music / "Jet/Get Born/01 Take It or Leave It.mp3")
    touch(music / "Jet/Get Born/02 Cold Hard Bitch.mp3")
    download = touch(tmp_path / "dl/Jet/Get Born/Jet - Take It Or Leave It.flac")
    other = touch(tmp_path / "dl/Jet/Shine On/Jet - Shine On.flac")
    tags = {download: ("Jet", "Take It Or Leave It"), other: ("Jet", "Shine On")}

    dups = find_library_duplicates(tmp_path / "dl", lib, music, read_tags=tags.get)

    assert dups == [(download, music / "Jet/Get Born/01 Take It or Leave It.mp3")]


def test_finds_download_already_a_singleton_and_keeps_absolute_paths(tmp_path):
    existing = touch(tmp_path / "old/Non-Album/Seether/Gasoline.flac")
    lib = make_library(tmp_path / "library.db", [(bytes(existing), "Seether", "Gasoline", None)])
    download = touch(tmp_path / "dl/Seether - Gasoline.mp3")

    dups = find_library_duplicates(tmp_path / "dl", lib, Path("/music"),
                                   read_tags=lambda p: ("seether", "GASOLINE"))

    assert dups == [(download, existing)]


def test_artist_must_match_too(tmp_path):
    lib = make_library(tmp_path / "library.db", [(b"x.mp3", "Sarah Vaughan", "Mean to Me", 1)])
    touch(tmp_path / "dl/a.mp3")
    assert find_library_duplicates(tmp_path / "dl", lib, Path("/m"),
                                   read_tags=lambda p: ("Crowded House", "Mean To Me")) == []


def test_untagged_and_non_audio_files_are_left_for_beets(tmp_path):
    lib = make_library(tmp_path / "library.db", [(b"x.mp3", "Jet", "Shine On", 1)])
    touch(tmp_path / "dl/untagged.mp3")
    touch(tmp_path / "dl/cover.jpg")
    seen = []

    def tags(path):
        seen.append(path.name)
        return None

    assert find_library_duplicates(tmp_path / "dl", lib, Path("/m"), read_tags=tags) == []
    assert seen == ["untagged.mp3"]


def test_library_is_opened_read_only(tmp_path):
    lib = make_library(tmp_path / "library.db", [])
    before = lib.read_bytes()
    touch(tmp_path / "dl/a.mp3")
    find_library_duplicates(tmp_path / "dl", lib, Path("/m"), read_tags=lambda p: ("A", "B"))
    assert lib.read_bytes() == before
    assert not (tmp_path / "library.db-journal").exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make a real audio file")
def test_read_tags_reads_artist_and_title(tmp_path):
    out = tmp_path / "t.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1",
                    "-metadata", "artist=Jet", "-metadata", "title=Shine On", str(out)], check=True)
    assert read_tags(out) == ("Jet", "Shine On")
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"not audio")
    assert read_tags(junk) is None


def test_matches_on_the_album_artist_when_the_track_artist_differs(tmp_path):
    # Seen on ubuntwo: The Police/Greatest Hits has this track tagged artist
    # "Sting", album artist "The Police"; the download was filed again.
    music = tmp_path / "music"
    existing = touch(music / "The Police/Greatest Hits/09 Every Little Thing She Does Is Magic.mp3")
    lib = make_library(tmp_path / "library.db", [
        (b"The Police/Greatest Hits/09 Every Little Thing She Does Is Magic.mp3",
         "Sting", "Every Little Thing She Does Is Magic", 2048, "The Police"),
    ])
    download = touch(tmp_path / "dl/The Police - Every Little Thing She Does Is Magic.flac")

    dups = find_library_duplicates(tmp_path / "dl", lib, music,
                                   read_tags=lambda p: ("The Police", "Every Little Thing She Does Is Magic"))

    assert dups == [(download, existing)]


@pytest.mark.parametrize("albumartist", ["Various Artists", "various artists", "Various", "VA"])
def test_compilation_album_artist_never_matches(tmp_path, albumartist):
    # A badly tagged download ("Various Artists" as its artist) must not be
    # matched, and deleted, against an unrelated track on a compilation.
    music = tmp_path / "music"
    touch(music / "Compilations/Annual 2004/02-08 Shout.mp3")
    lib = make_library(tmp_path / "library.db", [
        (b"Compilations/Annual 2004/02-08 Shout.mp3", "Ant & Dec", "Shout", 2651, albumartist),
    ])
    touch(tmp_path / "dl/Various Artists - Shout.mp3")

    assert find_library_duplicates(tmp_path / "dl", lib, music,
                                   read_tags=lambda p: (albumartist, "Shout")) == []


def test_album_artist_alone_does_not_match_a_different_title(tmp_path):
    music = tmp_path / "music"
    touch(music / "The Police/Greatest Hits/01 Roxanne.mp3")
    lib = make_library(tmp_path / "library.db", [
        (b"The Police/Greatest Hits/01 Roxanne.mp3", "Sting", "Roxanne", 2048, "The Police"),
    ])
    touch(tmp_path / "dl/a.mp3")
    assert find_library_duplicates(tmp_path / "dl", lib, music,
                                   read_tags=lambda p: ("The Police", "Message in a Bottle")) == []
