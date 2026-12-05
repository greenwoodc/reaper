"""score_song regression cases. Every pair here is a real Reaper "missing"
result from the server's playlists (Dec 2026) where the track was in the
library under a slightly different title or artist credit."""

import pytest

from core.matching import normalise, score_song

THRESHOLD = 0.80  # the server's match_threshold


def score(csv_artist, csv_title, lib_artist, lib_title):
    artists = [a.strip() for a in csv_artist.split(";") if a.strip()]
    song = {"artist": lib_artist, "title": lib_title}
    return score_song(song, normalise(csv_title), artists, artists[0], raw_title=csv_title)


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


# The Rock 2000 (2026) run, Dec 2026: with the artist an exact match (0.40 of
# the score), a title only ~67% similar used to clear the 0.80 threshold.
# Measured over all 6,227 matches on the server, wrong and right matches
# overlapped there, so the title is scored fairly first and then has to
# clear a floor of its own.

@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    ("Rammstein", "Mein Land", "Rammstein", "Ein Lied"),
    ("Kings of Leon", "The Bandit", "Kings of Leon", "The End"),
    ("ODESZA;Little Dragon", "Light", "ODESZA", "Late Night"),
    ("A Perfect Circle", "The Noose", "A Perfect Circle", "The Outsider"),
    ("The Killers", "Runaways", "The Killers", "Runaway Horses"),
])
def test_same_artist_different_song_does_not_match(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) < THRESHOLD


@pytest.mark.parametrize("csv_artist,csv_title,lib_artist,lib_title", [
    # Punctuation and spacing only.
    ("AC/DC", "T.N.T.", "AC/DC", "TNT"),
    ("Matchbox Twenty", "3AM", "Matchbox Twenty", "3 A.M."),
    ("The Rolling Stones", "It's Only Rock'n'Roll (But I Like It) - Remastered 2009",
     "The Rolling Stones", "It’s Only Rock’n’Roll (But I Like It) (Remastered 2009)"),
    # Version words in brackets on one side only.
    ("Signum", "Come Around Again Vocal Extended", "Signum feat. Anita Kelsey", "Come Around Again (vocal extended)"),
    ("Tillmann Uhrmacher", "On the Run Ocean to Shore Club Extended",
     "Tillmann Uhrmacher", "On the Run (Ocean to Shore club extended)"),
    # A subtitle or source on the Spotify side.
    ("Bullet For My Valentine", "All These Things I Hate (Revolve Around Me)",
     "Bullet for My Valentine", "All These Things I Hate"),
    ("U2", "Hold Me, Thrill Me, Kiss Me, Kill Me - From 'Batman Forever'", "U2", "Hold Me, Thrill Me, Kiss Me, Kill Me"),
    # A subtitle after " - " on the library side.
    ("ATB", "9Pm", "ATB", "9 PM - Till I Come (Radio Edit)"),
    # Medley / segue titles.
    ("Santana", "Black Magic Woman / Gypsy Queen", "Santana", "Black Magic Woman"),
    ("System Of A Down", "Aerials", "System of a Down", "Aerials / Arto"),
    ("Black Sabbath", "Fairies Wear Boots - 2009 Remaster", "Black Sabbath", "Jack the Stripper / Fairies Wear Boots"),
])
def test_same_song_written_differently_still_matches(csv_artist, csv_title, lib_artist, lib_title):
    assert score(csv_artist, csv_title, lib_artist, lib_title) >= THRESHOLD


# Which copy wins matters as much as whether one matches. After the title
# floor change (Dec 2026), stripped/split title forms let different versions
# tie at a perfect score and the last search result won: The Rock 2000
# (2026) switched to live/acoustic takes, compilation copies and medleys.
# A full-title match must outrank one that needed simplifying.

def lib_score(csv_artist, csv_title, lib):
    return score(csv_artist, csv_title, *lib)


@pytest.mark.parametrize("csv_artist,csv_title,right,wrong", [
    ("Deftones", "Change (In the House of Flies)",
     ("Deftones", "Change (In the House of Flies)"), ("Deftones", "Change (In the House of Flies) (acoustic)")),
    ("Deftones", "My Own Summer (Shove It)",
     ("Deftones", "My Own Summer (Shove It)"), ("Deftones", "My Own Summer (Shove It) (live)")),
    ("Deftones", "Back to School (Mini Maggit)",
     ("Deftones", "Back to School (Mini Maggit)"), ("Deftones", "Back to School (Mini Maggit) (live)")),
    ("Guns N' Roses", "Don't Cry (Original)",
     ("Guns N’ Roses", "Don't Cry (Original)"), ("Guns N’ Roses", "Don’t Cry (alt. lyrics)")),
    ("Queens of the Stone Age", "Feel Good Hit Of The Summer",
     ("Queens of the Stone Age", "Feel Good Hit of the Summer"),
     ("Queens of the Stone Age", "A Song for the Deaf / Feel Good Hit of the Summer (reprise)")),
    ("TOOL", "Opiate", ("Tool", "Opiate"), ("Tool", "Opiate / The Gaping Lotus Experience")),
    ("Nirvana", "All Apologies",
     ("Nirvana", "All Apologies"), ("Nirvana", "All Apologies / Gallons of Rubbing Alcohol Flow Through the Strip")),
    ("Radiohead", "Creep", ("Radiohead", "Creep"), ("Various Artists", "Radiohead / Creep")),
    ("Stone Temple Pilots", "Plush", ("Stone Temple Pilots", "Plush"), ("Various Artists", "Stone Temple Pilots / Plush")),
    ("Denis Leary", "Asshole", ("Denis Leary", "Asshole"), ("Various Artists", "Denis Leary / Asshole")),
    # Equal once normalise() drops "original"/"remaster": the closer raw title wins.
    ("Guns N' Roses", "Don't Cry (Original)",
     ("Guns N’ Roses", "Don't Cry (Original)"), ("Guns N’ Roses", "Don’t Cry (alternate Lyrics / 2022 remaster)")),
    ("Guns N' Roses", "Don't Cry - Alternate Lyrics / 2022 Remaster",
     ("Guns N’ Roses", "Don’t Cry (alternate Lyrics / 2022 remaster)"), ("Guns N’ Roses", "Don't Cry (Original)")),
    # ...but a remaster year on the Spotify side mustn't favour a live take.
    ("U2", "Sunday Bloody Sunday - Remastered 2008",
     ("U2", "Sunday Bloody Sunday"), ("U2", "Sunday Bloody Sunday (Live)")),
    ("U2", "With Or Without You - Remastered 2007",
     ("U2", "With Or Without You"), ("U2", "With Or Without You (Live)")),
    ("The Smashing Pumpkins", "Disarm - 2011 Remaster",
     ("The Smashing Pumpkins", "Disarm"), ("The Smashing Pumpkins", "Disarm (acoustic mix)")),
    ("Jane's Addiction", "Mountain Song",
     ("Jane’s Addiction", "Mountain Song"), ("Jane’s Addiction", "Mountain Song (live 1990)")),
])

def test_the_exact_version_outranks_a_simplified_match(csv_artist, csv_title, right, wrong):
    assert lib_score(csv_artist, csv_title, right) > lib_score(csv_artist, csv_title, wrong)



def test_copies_with_no_extra_version_words_still_tie():
    """A remaster isn't a different version: the plain and remastered
    copies tie, so the search keeps the pick it always made (no churn in
    existing playlists)."""
    assert lib_score("Pearl Jam", "Alive", ("Pearl Jam", "Alive")) == \
        lib_score("Pearl Jam", "Alive", ("Pearl Jam", "Alive (2008 remaster)"))
