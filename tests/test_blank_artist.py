"""Names that are all punctuation or start with a separator word used to be
cleaned to an empty artist, which then crashed the finalize rescan with "list
index out of range" (!!! - "Off The Grid", Dec 2026)."""

import csv

import pytest

from core import rescan
from core.beets_import import find_library_duplicates, request_mismatch
from core.cleanup import clean_missing_csv
from core.matching import search_navidrome
from tests.test_library_duplicates import make_library, touch


def write_missing(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["artist", "title", "album"])
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("artist,title,want_artist,want_title", [
    ("!!!", "Off The Grid", "!!!", "Off The Grid"),
    ("And One", "Military Fashion Show", "And One", "Military Fashion Show"),
    ("With Confidence", "Voldemort", "With Confidence", "Voldemort"),
    ("Sigur Rós", "( )", "Sigur Ros", "( )"),
    ("AC/DC", "T.N.T. (Live)", "AC DC", "T N T"),  # ordinary cleaning unchanged
])
def test_cleanup_never_blanks_a_name(tmp_path, artist, title, want_artist, want_title):
    path = tmp_path / "missing_tracks.csv"
    write_missing(path, [{"artist": artist, "title": title, "album": ""}])
    for _ in range(2):  # every download cleans the file again
        clean_missing_csv(path)
        with open(path, newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))
        assert (row["artist"], row["title"]) == (want_artist, want_title)


@pytest.mark.parametrize("artists", [[], [""], [" ; "]])
def test_track_without_an_artist_is_not_matched(artists):
    song = {"id": "1", "artist": "Somebody Else", "title": "Off The Grid"}
    api_get = lambda *_a: {"subsonic-response": {"searchResult3": {"song": [song]}}}
    assert search_navidrome(api_get, artists, "Off The Grid", 0.80) is None


def test_punctuation_only_artist_is_matched():
    songs = [{"id": "1", "artist": "Somebody Else", "title": "Off The Grid"},
             {"id": "2", "artist": "!!!", "title": "Off The Grid"}]
    api_get = lambda *_a: {"subsonic-response": {"searchResult3": {"song": songs}}}
    assert search_navidrome(api_get, ["!!!"], "Off The Grid", 0.80)["id"] == "2"


def test_rescan_survives_a_row_already_blanked(tmp_path, monkeypatch):
    """Playlists cleaned before the fix still have blank artists on disk."""
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "playlists" / "gta"
    folder.mkdir(parents=True)
    (folder / "found_tracks.json").write_text("[]")
    write_missing(folder / "missing_tracks.csv", [
        {"artist": "", "title": "Off The Grid", "album": "Wallop"},
        {"artist": "Muse", "title": "Ghosts", "album": ""},
    ])
    song = {"id": "2", "artist": "Muse", "title": "Ghosts"}
    monkeypatch.setattr(rescan, "make_api_get", lambda _c: lambda *_a: {
        "subsonic-response": {"searchResult3": {"song": [song]}}})
    monkeypatch.setattr(rescan, "check_connection", lambda _a: True)
    monkeypatch.setattr(rescan, "wait_for_scan", lambda *_a, **_k: None)

    result = rescan.run_rescan("gta", {"match_threshold": 0.80})

    assert [t["title"] for t in result.newly_found] == ["Ghosts"]
    assert [t["title"] for t in result.still_missing] == ["Off The Grid"]


# ── The import checks: "!!!" has no letters to compare, but is still a name ──

@pytest.mark.parametrize("tag_artist", ["!!!", "!!! (Chk Chk Chk)"])
def test_request_check_accepts_a_punctuation_only_artist(tag_artist):
    assert request_mismatch([("!!!", "Off The Grid")], (tag_artist, "Off the Grid")) is None


@pytest.mark.parametrize("tag_artist", ["Beastie Boys", "???", "Wham!!!", ""])
def test_request_check_still_refuses_other_artists(tag_artist):
    assert request_mismatch([("!!!", "Off The Grid")], (tag_artist, "Off the Grid"))


@pytest.mark.parametrize("library_artist,is_duplicate", [("!!!", True), ("???", False), ("", False)])
def test_duplicate_check_tells_punctuation_only_artists_apart(tmp_path, library_artist, is_duplicate):
    """A false match here deletes the download."""
    music = tmp_path / "Music"
    existing = touch(music / "a" / "Off The Grid.flac")
    library = make_library(tmp_path / "library.db", [(b"a/Off The Grid.flac", library_artist, "Off The Grid", 1)])
    download = touch(tmp_path / "dl" / "Off The Grid.flac")
    dups = find_library_duplicates(tmp_path / "dl", library, music,
                                   read_tags=lambda _p: ("!!!", "Off The Grid"))
    assert dups == ([(download, existing)] if is_duplicate else [])
