"""Shared fuzzy-matching engine used by both scan and rescan. Originally
duplicated verbatim between the two (the two copies had already silently
drifted on tie-breaking/fallback semantics) — this is the single source of
truth now, using the scan step's original behavior.
"""

import re
import unicodedata
from difflib import SequenceMatcher


def fuzzy(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def normalise(s: str) -> str:
    """Ruthlessly strip noise, remastered years, live versions, and metadata bloat."""
    if not s:
        return ""
    s = s.lower()

    # 1. Remove anything in parentheses that looks like metadata
    #    ("edit"/"extended" catch library titles like "Waves (Robin Schulz radio
    #    edit)" that Spotify lists as plain "Waves".)
    s = re.sub(r'\(.*?(remaster|remastered|deluxe|edition|version|mix|mono|stereo|live|feat|bonus|original|studio|edit|extended|20\d{2}|19\d{2}).*?\)', '', s)

    # 2. Right-side split for hyphens to handle "Orange Crush - Remaster" vs "Thirty-Three"
    if " - " in s:
        parts = s.split(" - ")
        if any(word in parts[-1] for word in ["remaster", "live", "acoustic", "version", "edit", "mix", "original", "20", "19"]):
            s = " - ".join(parts[:-1])

    # 3. Final scrub of punctuation and multi-spaces
    s = s.replace("'", "")
    s = re.sub(r'[^\w\s-]', ' ', s)  # Keep inner hyphens
    s = re.sub(r'\s+', ' ', s)

    # 4. Strip unicode accents
    s = ''.join(
        c for c in unicodedata.normalize('NFD', s)
        if unicodedata.category(c) != 'Mn'
    )
    return s.strip()


def _strip_parentheticals(s: str) -> str:
    """'Ghosts (How Can I Move On)' -> 'Ghosts'. Libraries often carry a
    subtitle that Spotify leaves off the title."""
    return re.sub(r'\s*[\(\[][^\)\]]*[\)\]]', '', s).strip()


def _artist_in_credit(primary: str, credit: str) -> bool:
    """Is the primary artist part of a joint credit ("Rihanna" in "Rihanna
    feat. Calvin Harris")? Short names ("mgk", "Sia") must match as a whole
    word, so they don't hit inside unrelated names ("Asian Dub Foundation")."""
    if not primary:
        return False
    if len(primary) > 3:
        return primary in credit
    return re.search(rf'\b{re.escape(primary)}\b', credit) is not None


# A title must be at least this similar on its own, whatever the artist
# score: with an exact artist (0.40 of the total) a title only ~67% similar
# used to clear the 0.80 threshold ("Mein Land" -> "Ein Lied", "The Bandit"
# -> "The End"). Measured over the server's 6,227 matches (Dec 2026), once
# titles are compared fairly (_title_forms) no right match is below it.
MIN_TITLE_SCORE = 0.75


def _alnum(s: str) -> str:
    return re.sub(r'[\W_]+', '', s)


# How much a match through a simplified title is worth: enough to clear the
# threshold, but less than a full-title match, so when the library has both
# ("Change (In the House of Flies)" and "... (acoustic)", a band's album and
# a "Various Artists — Radiohead / Creep" compilation) the exact one wins.
_STRIPPED = 0.97   # a bracketed subtitle removed, or cut at " - "
_SEGMENT = 0.95    # one part of a " / " medley or segue


_TIE_BREAK = 0.005  # per extra version word; far below the gap between form weights (0.03 * 0.60)
_VERSION_WORDS = {"live", "acoustic", "demo", "remix", "mix", "edit", "alternate", "alt", "instrumental",
                  "unplugged", "reprise", "original", "rehearsal", "take", "session", "karaoke", "cover"}


def _version_words(title: str) -> set[str]:
    return set(_plain(title).split()) & _VERSION_WORDS


def _plain(title: str) -> str:
    """Lower case, punctuation as spaces, nothing removed."""
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', title.lower())).strip()


def _title_forms(title: str) -> dict[str, float]:
    """{normalised way of writing a title: how much a match through it is
    worth}. As is (1.0); with no version words stripped, for titles that
    differ only in brackets ("Come Around Again Vocal Extended" vs "(vocal
    extended)", 1.0); without a bracketed subtitle ("All These Things I Hate
    (Revolve Around Me)") or cut at " - " ("9 PM - Till I Come", "... - From
    'Batman Forever'") (_STRIPPED); each part of a medley ("Aerials / Arto")
    (_SEGMENT)."""
    forms: dict[str, float] = {}

    def add(text: str, weight: float, raw: bool = False) -> None:
        f = _plain(text) if raw else normalise(text)
        if f and weight > forms.get(f, 0.0):
            forms[f] = weight

    add(title, 1.0)
    add(title, 1.0, raw=True)
    for variant in (_strip_parentheticals(title), title.split(" - ")[0]):
        add(variant, _STRIPPED)
    for variant in (title, _strip_parentheticals(title), title.split(" - ")[0]):
        parts = variant.split(" / ")
        if len(parts) > 1:
            for part in parts:
                add(part, _SEGMENT)
    return forms


def _title_score(csv_title: str, s_title: str) -> float:
    """Best similarity between any way of writing the two titles, each
    weighted by how much simplifying it took. Titles equal but for
    spaces/punctuation count as identical ("T.N.T." == "TNT", "3AM" ==
    "3 A.M."); only equality, since fuzzy-matching squashed text overrates
    near misses ("runaways" vs "runawayhorses")."""
    best = 0.0
    for a, wa in _title_forms(csv_title).items():
        for b, wb in _title_forms(s_title).items():
            weight = min(wa, wb)
            sim = 1.0 if _alnum(a) and _alnum(a) == _alnum(b) else fuzzy(a, b)
            best = max(best, sim * weight)
    return best


def score_song(song: dict, clean_t: str, cleaned_artists: list, primary_artist: str,
               raw_title: str | None = None) -> float:
    """Unified engine matching Phase 1 calculations precisely. raw_title is
    the playlist's title before normalise() (which loses the brackets a
    subtitle is recognised by); clean_t stands in for it when absent."""
    s_title = song.get("title", "")
    s_artist = song.get("artist", "")

    norm_s_title = normalise(s_title)
    norm_s_artist = normalise(s_artist)

    t_score = max(fuzzy(clean_t, norm_s_title), _title_score(raw_title or clean_t, s_title))
    norm_primary = normalise(primary_artist)

    is_csv_shihad = norm_primary in ["shihad", "pacifier"]
    is_db_shihad = norm_s_artist in ["shihad", "pacifier", "shihad pacifier", "shihadpacifier"]

    if is_csv_shihad and is_db_shihad:
        a_score = 1.0
    else:
        a_score = max(fuzzy(normalise(artist), norm_s_artist) for artist in cleaned_artists)

    # Boost if primary artist is contained within a featured-artist tag
    # e.g. "Rihanna" contained in "Rihanna feat. Calvin Harris"
    if _artist_in_credit(norm_primary, norm_s_artist):
        a_score = max(a_score, 0.90)

    if norm_s_artist == "various artists" and norm_primary in norm_s_title:
        a_score = 1.0
        if " - " in norm_s_title:
            title_part = normalise(s_title.split(" - ")[0])
            t_score = max(t_score, fuzzy(clean_t, title_part))

    if norm_s_title == clean_t and a_score >= 0.70:
        a_score = max(a_score, 0.90)

    if t_score < MIN_TITLE_SCORE:
        return t_score * 0.60  # below any threshold, however good the artist
    # Tie-break only (worth less than any real difference): normalise()
    # drops version words, so "Don't Cry (Original)" and "Don't Cry
    # (alternate Lyrics / 2022 remaster)", or "Sunday Bloody Sunday" and
    # "... (Live)", score the same. A copy naming a version the playlist's
    # title doesn't is marked down; copies with no extra version words
    # still tie, so the search keeps the pick it always made.
    extra = _version_words(s_title) - _version_words(raw_title or clean_t)
    return t_score * 0.60 + a_score * 0.40 - _TIE_BREAK * len(extra)


def search_navidrome(api_get, artists: list, title: str, threshold: float) -> dict | None:
    """Search Navidrome for the best-matching song, with a broad fallback pass."""
    best_score, best_match = 0.0, None

    cleaned_artists = []
    for artist in artists:
        cleaned_artists.extend([a.strip() for a in artist.split(';') if a.strip()])

    # No artist to check against (a Spotify local file, or a row blanked by an
    # older cleanup): a title alone isn't enough to call it a match.
    if not cleaned_artists:
        return None

    primary_artist = cleaned_artists[0]
    primary_artist_no_punct = re.sub(r'[^\w\s]', '', primary_artist)
    clean_t = normalise(title)

    # If parsing Shihad, automatically stack query variations for the API
    if normalise(primary_artist) in ["shihad", "pacifier"]:
        queries = ["Shihad " + clean_t, "Pacifier " + clean_t, clean_t]
    else:
        queries = [
            f"{primary_artist} {clean_t}",
            f"{primary_artist_no_punct} {clean_t}",
            title,
            clean_t,
        ]

    for query in list(dict.fromkeys(queries)):
        if not query or len(query.strip()) < 2:
            continue

        resp = api_get("search3.view", {
            "query": query.strip(),
            "songCount": 120,
            "artistCount": 0,
            "albumCount": 0
        })

        songs = resp.get("subsonic-response", {}).get("searchResult3", {}).get("song", [])
        for song in songs:
            s = score_song(song, clean_t, cleaned_artists, primary_artist, raw_title=title)
            if s >= best_score:
                best_score, best_match = s, song

    if best_score >= threshold:
        return best_match

    # Deep Fallback Pass — continues accumulating onto the same best_score/best_match
    fallback_targets = [primary_artist, primary_artist_no_punct]
    if normalise(primary_artist) in ["shihad", "pacifier"]:
        fallback_targets.extend(["Shihad", "Pacifier"])

    for fallback_query in list(dict.fromkeys(fallback_targets)):
        resp = api_get("search3.view", {
            "query": fallback_query,
            "songCount": 600,
            "artistCount": 0,
            "albumCount": 0
        })
        for song in resp.get("subsonic-response", {}).get("searchResult3", {}).get("song", []):
            s = score_song(song, clean_t, cleaned_artists, primary_artist, raw_title=title)
            if s >= best_score:
                best_score, best_match = s, song

    return best_match if best_score >= threshold else None
