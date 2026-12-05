"""validate_shared_config: Reaper must import into the shared beets library
and refuse to run when it isn't set up the way the import relies on."""

import sqlite3
from pathlib import Path

import pytest

from core.beets_import import BeetsConfigError, validate_shared_config

GOOD_CONFIG = """\
directory: {music}
library: {library}
plugins: musicbrainz fetchart duplicates
import:
    write: yes
    move: yes
    quiet: yes
    duplicate_action: skip
    log: {log}
"""


@pytest.fixture
def beetsdir(tmp_path):
    d = tmp_path / "beets"
    d.mkdir()
    sqlite3.connect(d / "library.db").close()
    return d


def write_config(beetsdir: Path, text: str) -> None:
    (beetsdir / "config.yaml").write_text(text)


def good(beetsdir, **overrides):
    values = {"music": "/srv/Music", "library": str(beetsdir / "library.db"),
              "log": str(beetsdir / "import.log")}
    values.update(overrides)
    return GOOD_CONFIG.format(**values)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_refuses_when_beetsdir_unset(value):
    with pytest.raises(BeetsConfigError, match="REAPER_BEETSDIR"):
        validate_shared_config(value)


def test_refuses_when_beetsdir_has_no_config(beetsdir):
    with pytest.raises(BeetsConfigError, match="config.yaml"):
        validate_shared_config(str(beetsdir))


@pytest.mark.parametrize("action", ["keep", "ask", "merge", "remove"])
def test_refuses_unless_duplicates_are_skipped(beetsdir, action):
    write_config(beetsdir, good(beetsdir).replace("duplicate_action: skip", f"duplicate_action: {action}"))
    with pytest.raises(BeetsConfigError, match="duplicate_action"):
        validate_shared_config(str(beetsdir))


def test_refuses_when_duplicate_action_missing(beetsdir):
    # beets' own default is "ask", which quiet mode can't answer.
    write_config(beetsdir, good(beetsdir).replace("    duplicate_action: skip\n", ""))
    with pytest.raises(BeetsConfigError, match="duplicate_action"):
        validate_shared_config(str(beetsdir))


@pytest.mark.parametrize("key", ["move", "write"])
def test_refuses_unless_import_moves_and_writes(beetsdir, key):
    write_config(beetsdir, good(beetsdir).replace(f"    {key}: yes", f"    {key}: no"))
    with pytest.raises(BeetsConfigError, match=key):
        validate_shared_config(str(beetsdir))


def test_refuses_when_library_db_missing(beetsdir):
    # beets would silently create an empty library and see no duplicates at all.
    write_config(beetsdir, good(beetsdir, library=str(beetsdir / "nope.db")))
    with pytest.raises(BeetsConfigError, match="nope.db"):
        validate_shared_config(str(beetsdir))


def test_returns_resolved_paths(beetsdir):
    write_config(beetsdir, good(beetsdir))
    cfg = validate_shared_config(str(beetsdir))
    assert cfg.beetsdir == beetsdir
    assert cfg.library == beetsdir / "library.db"
    assert cfg.directory == Path("/srv/Music")
    assert cfg.import_log == beetsdir / "import.log"


def test_relative_library_and_default_library_resolve_inside_beetsdir(beetsdir):
    write_config(beetsdir, good(beetsdir).replace(f"library: {beetsdir / 'library.db'}\n", ""))
    assert validate_shared_config(str(beetsdir)).library == beetsdir / "library.db"

    write_config(beetsdir, good(beetsdir, library="library.db"))
    assert validate_shared_config(str(beetsdir)).library == beetsdir / "library.db"


def test_import_log_is_optional_and_expands_home(beetsdir, monkeypatch, tmp_path):
    write_config(beetsdir, good(beetsdir).replace(f"    log: {beetsdir / 'import.log'}\n", ""))
    assert validate_shared_config(str(beetsdir)).import_log is None

    monkeypatch.setenv("HOME", str(tmp_path))
    write_config(beetsdir, good(beetsdir, log="~/beets-import.log"))
    assert validate_shared_config(str(beetsdir)).import_log == tmp_path / "beets-import.log"


# Downloads that fail the request check are parked in a hidden folder inside
# the download dir while beets runs; beets must ignore hidden paths.

def test_beets_default_ignore_is_fine(beetsdir):
    write_config(beetsdir, good(beetsdir))
    validate_shared_config(str(beetsdir))


def test_ignore_list_with_hidden_paths_is_fine(beetsdir):
    write_config(beetsdir, good(beetsdir) + "ignore: [incomplete, '.*', '*~']\n")
    validate_shared_config(str(beetsdir))


def test_refuses_when_ignore_no_longer_covers_hidden_paths(beetsdir):
    write_config(beetsdir, good(beetsdir) + "ignore: [incomplete, '*~']\n")
    with pytest.raises(BeetsConfigError, match=r"ignore"):
        validate_shared_config(str(beetsdir))
