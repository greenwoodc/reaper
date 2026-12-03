"""score_song regression cases. Every pair here is a real Reaper "missing"
result from the server's playlists (Dec 2026) where the track was in the
library under a slightly different title or artist credit."""

import pytest

from core.matching import normalise, score_song

THRESHOLD = 0.80  # the server's match_threshold


def score(csv_artist, csv_title, lib_artist, lib_title):
    artists = [a.strip() for a in csv_artist.split(";") if a.strip()]
    song = {"artist": lib_artist, "title": lib_title}
    return score_song(song, normalise(csv_title), artists, artists[0])


@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    ("Mr Probz", "Waves", "Mr. Probz", "Waves (Robin Schulz radio edit)"),
    ("Dizzee Rascal", "Dance Wiv Me", "Dizzee Rascal feat. Calvin Harris & Chromeo", "Dance Wiv Me (radio edit)"),
    ("ZAYN", "Dusk Till Dawn", "ZAYN feat. Sia", "Dusk Till Dawn (radio edit)"),
    ("Planet Perfecto", "Not over yet 99", "Planet Perfecto feat. Grace", "Not Over Yet '99 (radio edit)"),
    ("David Guetta", "Let s Love", "David Guetta & Sia", "Let’s Love (DJs From Mars remix) (extended)"),
])
def test_edit_and_extended_tags_in_library_title_still_match(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) >= THRESHOLD


@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    ("Muse", "Ghosts", "Muse", "Ghosts (How Can I Move On)"),
    ("Tove Lo", "Habits", "Tove Lo", "Habits (Stay High)"),
    ("Fred again", "Faisal", "Fred again..", "Faisal (Envelops Me)"),
    ("Simple Minds", "Don t You", "Simple Minds", "Don’t You (Forget About Me)"),
    ("Australian Crawl", "Reckless", "Australian Crawl", "Reckless (Don't Be So)"),
    ("The Four Seasons", "December 1963", "The Four Seasons", "December, 1963 (Oh, What a Night)"),
])
def test_library_subtitle_in_parentheses_still_matches(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) >= THRESHOLD


@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    ("mgk", "FIX UR FACE", "mgk & Fred Durst", "FIX UR FACE"),
    ("Sia", "Floating Through Space", "Sia & David Guetta", "Floating Through Space"),
])
def test_short_primary_artist_in_joint_credit_matches(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) >= THRESHOLD


@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    # Different recordings or different songs that happen to share a title:
    # these were correct "missing" results and must stay that way.
    ("The Buoys", "Kill You Back", "The Tutts", "K"),
    ("Crowded House", "Mean To Me", "Sarah Vaughan", "Mean to Me"),
    ("Dragon", "Still In Love With You", "No Angels", "Still in Love With You"),
    ("Afterburn", "Summersun", "4 Strings", "Summersun"),
    ("Tim Easton", "Next to You", "New West", "Next to You"),
    # A short artist name must match as a whole word, not inside another word.
    ("Sia", "Floating Through Space", "Asian Dub Foundation", "Floating Through Space"),
    # A subtitle only helps when the base title is the same song.
    ("Muse", "Ghosts", "Muse", "Ghost Town (Remastered)"),
])
def test_different_tracks_still_do_not_match(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) < THRESHOLD
