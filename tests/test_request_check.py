"""The pre-import request check: a download is only imported if its tags
match the track Reaper asked sockseek for, as recorded in sockseek's
_index.csv. Cases come from a real run (The Rock 2000, Dec 2026), where
sockseek's loose matching fetched unrelated songs and beets filed them in
the shared library."""

import csv
from pathlib import Path

import pytest

from core.beets_import import read_download_requests, request_mismatch, run_import
from tests.test_run_import import FakeBeets, env, tags_from_name, touch  # noqa: F401


def write_index(download_dir: Path, rows, sub="active_search"):
    """rows: (container filepath, artist, title). sockseek writes paths as
    seen inside its container, where the download dir is /data/incoming."""
    index = download_dir / sub / "_index.csv"
    index.parent.mkdir(parents=True, exist_ok=True)
    with open(index, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["filepath", "artist", "album", "title", "length", "tracktype", "state", "failurereason"])
        for filepath, artist, title in rows:
            w.writerow([filepath, artist, "", title, -1, 0, 1 if filepath else 2, 0])
    return index


# ── request_mismatch: (requested artist, title) vs the file's tags ─────────

@pytest.mark.parametrize("requested, tags", [
    (("AC DC", "Demon Fire"), ("AC/DC", "Demon Fire")),
    (("Mi Sex", "Blue Day"), ("Mi-Sex", "Blue Day")),
    (("Probot", "Shake Your Blood"), ("Probot w/ Lemmy", "Shake Your Blood")),
    (("Deep Purple", "Black Night"), ("Deep Purple", "Black Night - Original Single Version")),
    (("Genesis", "That s All"), ("Genesis", "That’s All")),
    (("Aerosmith", "I Don t Want to Miss a Thing From Armageddon Soundtrack"),
     ("Aerosmith", 'I Don\'t Want to Miss a Thing - From "Armageddon" Soundtrack')),
    (("The Funky Groove Connection", "Love Rollercoaster"),
     ("The Funky Groove Connection", 'Love Rollercoaster (From "Beavis and Butthead Do America")')),
    (("The Rolling Stones", "Angie"),
     ("The Rolling Stones; Mick Jagger; Keith Richards; Mick Taylor", "Angie")),
    (("Motley Crue", "Looks That Kill"), ("Mötley Crüe", "Looks That Kill")),
    (("Daughtry;Slash", "What I Want"), ("Daughtry", "What I Want")),
])
def test_matching_downloads_pass(requested, tags):
    assert request_mismatch([requested], tags) is None


@pytest.mark.parametrize("requested, tags", [
    (("Kora", "L Over"), ("Dawda Jobarteh", "Bright Sky Over Monrovia (Ben Gomori's Kora dub edit)")),
    (("Black Comet", "R C"), ("The Comet Is Coming", "Slam Dunk in a Black Hole")),
    (("L A B", "Shoot on You"), ("The Stone Roses", "Shoot You Down")),
    (("Eskimo Joe", "Black Fingernails Red Wine"), ("Eskimo Joe", "Breaking Up")),
    (("Prophets Of Rage", "Prophets Of Rage"), ("SMP", "Prophets of Rage")),
    (("AC DC", "Shot In The Dark"), ("AC/DC", "Damned")),
    (("Racing", "Out of the Night"), ("Gordy Haab", 'Ultimate Racing Vehicle (From "Star Wars: Galactic Racer"/Score)')),
])
def test_wrong_downloads_are_caught(requested, tags):
    assert request_mismatch([requested], tags)


def test_untagged_download_is_caught():
    assert "no artist/title tags" in request_mismatch([("Weezer", "Dope Nose")], None)


def test_any_of_several_requests_for_one_path_is_enough():
    assert request_mismatch([("Kora", "L Over"), ("Eskimo Joe", "Breaking Up")],
                            ("Eskimo Joe", "Breaking Up")) is None


# ── read_download_requests: sockseek's index, mapped to host paths ─────────

def test_index_paths_are_mapped_from_the_container_to_the_download_dir(tmp_path):
    dl = tmp_path / "incoming" / "reaper"
    write_index(dl, [
        ("/data/incoming/AC DC/POWER UP/AC DC - Demon Fire.flac", "AC DC", "Demon Fire"),
        ("", "Weezer", "Dope Nose"),  # failed download: no file
    ])
    assert read_download_requests(dl) == {
        dl / "AC DC/POWER UP/AC DC - Demon Fire.flac": [("AC DC", "Demon Fire")],
    }


def test_no_index_means_no_requests(tmp_path):
    assert read_download_requests(tmp_path) is None


# ── run_import with the check ───────────────────────────────────────────────

def test_download_not_matching_its_request_is_kept_and_not_imported(env, capsys):
    cfg, dl = env
    good = touch(dl / "Weezer - Dope Nose.flac")
    bad = touch(dl / "The Stone Roses - Shoot You Down.flac")
    write_index(dl, [
        ("/data/incoming/Weezer - Dope Nose.flac", "Weezer", "Dope Nose"),
        ("/data/incoming/The Stone Roses - Shoot You Down.flac", "L A B", "Shoot on You"),
    ])
    beets = FakeBeets(cfg, imports=[good])

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=print)

    assert summary.imported == 1 and summary.not_imported == 1
    assert bad.exists()  # held back, not deleted
    out = capsys.readouterr().out
    assert "Not imported (doesn't match the request" in out
    assert "L A B — Shoot on You" in out


def test_held_back_files_are_moved_aside_so_beets_never_sees_them(env):
    cfg, dl = env
    touch(dl / "Weezer - Dope Nose.flac")
    bad = touch(dl / "The Stone Roses - Shoot You Down.flac")
    write_index(dl, [("/data/incoming/Weezer - Dope Nose.flac", "Weezer", "Dope Nose"),
                     ("/data/incoming/The Stone Roses - Shoot You Down.flac", "L A B", "Shoot on You")])
    seen = []

    def beets(args, env_):
        # As beets does with the shared config's `ignore: ['.*', ...]`.
        root = Path(args[-1])
        seen.extend(p.name for p in root.rglob("*.flac")
                    if not any(part.startswith(".") for part in p.relative_to(root).parts))
        return FakeBeets(cfg)(args, env_)

    run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None)
    assert seen == ["Weezer - Dope Nose.flac"]
    assert bad.exists()


def test_download_missing_from_the_index_is_held_back(env, capsys):
    cfg, dl = env
    touch(dl / "Weezer - Dope Nose.flac")
    stray = touch(dl / "Someone - Something.flac")
    write_index(dl, [("/data/incoming/Weezer - Dope Nose.flac", "Weezer", "Dope Nose")])

    summary = run_import(cfg, dl, run_beet=FakeBeets(cfg, imports=[dl / "Weezer - Dope Nose.flac"]),
                         read_tags=tags_from_name, out=print)

    assert summary.not_imported == 1 and stray.exists()
    assert "no download request recorded" in capsys.readouterr().out


def test_untagged_download_is_held_back_even_without_an_index(env, capsys):
    cfg, dl = env
    untagged = touch(dl / "-.flac")
    beets = FakeBeets(cfg)

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=print)

    assert summary == summary.__class__(0, 0, 1)
    assert untagged.exists() and beets.calls == []
    assert "no artist/title tags" in capsys.readouterr().out


def test_without_an_index_tagged_downloads_import_as_before_with_a_warning(env, capsys):
    cfg, dl = env
    f = touch(dl / "Weezer - Dope Nose.flac")
    summary = run_import(cfg, dl, run_beet=FakeBeets(cfg, imports=[f]), read_tags=tags_from_name, out=print)
    assert summary.imported == 1
    assert "No sockseek index" in capsys.readouterr().out


def test_held_back_files_are_rechecked_on_the_next_run(env):
    """Held-back files go back where they were, so the next import (with
    the next run's index) sees them again rather than losing them."""
    cfg, dl = env
    bad = touch(dl / "The Stone Roses - Shoot You Down.flac")
    write_index(dl, [("/data/incoming/The Stone Roses - Shoot You Down.flac", "L A B", "Shoot on You")])
    run_import(cfg, dl, run_beet=FakeBeets(cfg), read_tags=tags_from_name, out=lambda s: None)
    assert bad.exists()
    assert [p.name for p in dl.rglob("*.flac")] == [bad.name]
