"""run_import: pre-check, beets, then sort what's left into skipped
duplicates (removed) and real failures (kept and reported)."""

import fcntl
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from core.beets_import import (
    ImportLockTimeout,
    ImportSummary,
    SharedBeetsConfig,
    parse_import_log,
    parse_summary_line,
    run_import,
)


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


@pytest.fixture
def env(tmp_path):
    beetsdir = tmp_path / "beets"
    beetsdir.mkdir()
    library = beetsdir / "library.db"
    db = sqlite3.connect(library)
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, path BLOB, artist TEXT, title TEXT, "
               "album_id INTEGER, albumartist TEXT)")
    db.execute("INSERT INTO items (path, artist, title, album_id) VALUES (?, ?, ?, ?)",
               (b"Jet/Get Born/01 Take It or Leave It.mp3", "Jet", "Take It or Leave It", 1))
    db.commit()
    db.close()
    touch(tmp_path / "Music/Jet/Get Born/01 Take It or Leave It.mp3")
    cfg = SharedBeetsConfig(beetsdir=beetsdir, library=library, directory=tmp_path / "Music",
                            import_log=beetsdir / "import.log")
    (beetsdir / "import.log").write_text("import started Mon Dec  1 10:00:00 2026\n")
    return cfg, tmp_path / "incoming" / "reaper"


def tags_from_name(path: Path):
    """Test downloads are named 'Artist - Title.ext'."""
    artist, _, title = path.stem.partition(" - ")
    return (artist, title) if title else None


class FakeBeets:
    """Stands in for `beet import`: imports files in `imports`, appends
    `log_lines` (a {status: [paths]} dict) to the log, returns `rc`."""

    def __init__(self, cfg, imports=(), log_lines=None, rc=0):
        self.cfg, self.imports, self.log_lines, self.rc = cfg, imports, log_lines or {}, rc
        self.calls = []

    def __call__(self, args, env):
        self.calls.append((args, env))
        for src in self.imports:
            dest = self.cfg.directory / "Non-Album" / src.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dest)
        log = Path(args[args.index("-l") + 1]) if "-l" in args else self.cfg.import_log
        with open(log, "a") as f:
            f.write("import started Wed Dec  3 20:00:00 2026\n")
            for status, paths in self.log_lines.items():
                for p in paths:
                    f.write(f"{status} {p}\n")
        return self.rc


def test_parse_import_log_only_reads_lines_for_the_download_folder(tmp_path):
    dl = tmp_path / "incoming" / "reaper"
    text = (
        "import started Wed Dec  3 20:00:00 2026\n"
        f"skip {dl}/A/a.flac\n"
        f"duplicate-keep {dl}/B/b.flac\n"
        f"duplicate-skip {dl}/C/c.flac\n"
        f"asis {dl}/D/d.flac\n"
        f"skip {tmp_path}/incoming/nicotine/x.flac\n"
        f"duplicate-skip {tmp_path}/incoming/reaper-old/y.flac\n"
    )
    parsed = parse_import_log(text, dl)
    assert parsed["skip"] == [dl / "A/a.flac"]
    assert parsed["duplicate"] == [dl / "B/b.flac", dl / "C/c.flac"]


def test_download_already_in_an_album_is_removed_before_beets_runs(env):
    cfg, dl = env
    dup = touch(dl / "Jet/Get Born/Jet - Take It Or Leave It.flac")
    beets = FakeBeets(cfg)
    out = []

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=out.append)

    assert summary == ImportSummary(imported=0, duplicates=1, not_imported=0)
    assert not dup.exists()
    assert beets.calls == []  # nothing left to import
    assert any("already in library" in line and "01 Take It or Leave It.mp3" in line for line in out)
    assert dl.is_dir() and list(dl.iterdir()) == []  # emptied folders pruned, root kept


def test_beets_is_run_on_the_download_folder_in_the_shared_library(env):
    cfg, dl = env
    new = touch(dl / "Jet/Shine On/Jet - Shine On.flac")
    beets = FakeBeets(cfg, imports=[new])

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None)

    assert summary == ImportSummary(imported=1, duplicates=0, not_imported=0)
    (args, env_vars), = beets.calls
    assert args[:2] == ["beet", "import"]
    assert {"-q", "--singletons", "--noresume", "--noincremental"} <= set(args)
    assert args[-1] == str(dl)
    assert "-l" not in args  # the shared config's own log is used
    assert env_vars["BEETSDIR"] == str(cfg.beetsdir)


def test_duplicates_beets_skipped_are_removed_and_other_skips_are_kept(env):
    cfg, dl = env
    imported = touch(dl / "A/A - One.flac")
    beets_dup = touch(dl / "B/B - Two.flac")
    no_match = touch(dl / "C/C - Three.flac")
    # beets 2.14.1 logs a skipped duplicate as "duplicate-keep".
    beets = FakeBeets(cfg, imports=[imported],
                      log_lines={"duplicate-keep": [beets_dup], "skip": [no_match]})
    out = []

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=out.append)

    assert summary == ImportSummary(imported=1, duplicates=1, not_imported=1)
    assert not beets_dup.exists()
    assert no_match.exists()
    assert any("C - Three.flac" in line and "no confident" in line for line in out)


def test_log_lines_written_before_the_run_are_ignored(env):
    cfg, dl = env
    stale = touch(dl / "B/B - Two.flac")
    with open(cfg.import_log, "a") as f:
        f.write(f"duplicate-keep {stale}\n")  # from an earlier run
    beets = FakeBeets(cfg)

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None)

    assert stale.exists()
    assert summary == ImportSummary(imported=0, duplicates=0, not_imported=1)


def test_without_a_shared_log_reaper_passes_its_own(env, tmp_path):
    cfg, dl = env
    cfg = SharedBeetsConfig(cfg.beetsdir, cfg.library, cfg.directory, import_log=None)
    dup = touch(dl / "B/B - Two.flac")
    beets = FakeBeets(cfg, log_lines={"duplicate-skip": [dup]})

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None)

    (args, _), = beets.calls
    assert "-l" in args
    assert summary.duplicates == 1 and not dup.exists()


def test_beets_failure_raises_and_keeps_files(env):
    cfg, dl = env
    f = touch(dl / "A/A - One.flac")
    with pytest.raises(RuntimeError, match="beet import exited with code 2"):
        run_import(cfg, dl, run_beet=FakeBeets(cfg, rc=2), read_tags=tags_from_name, out=lambda s: None)
    assert f.exists()


def test_empty_or_missing_download_folder_is_a_no_op(env):
    cfg, dl = env
    beets = FakeBeets(cfg)
    assert run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None) == ImportSummary(0, 0, 0)
    assert beets.calls == []


def test_summary_line_round_trips():
    s = ImportSummary(imported=3, duplicates=2, not_imported=1)
    assert parse_summary_line(s.line()) == s
    assert parse_summary_line("✓ Done.") is None


def test_cli_refuses_without_beetsdir(monkeypatch, tmp_path, capsys):
    from core.beets_import import main
    monkeypatch.delenv("REAPER_BEETSDIR", raising=False)
    assert main(["--download-dir", str(tmp_path)]) == 1
    assert "REAPER_BEETSDIR" in capsys.readouterr().err


def test_cli_prints_summary_line(monkeypatch, env, capsys):
    from core import beets_import
    cfg, dl = env
    (cfg.beetsdir / "config.yaml").write_text(
        f"directory: {cfg.directory}\nimport:\n  move: yes\n  write: yes\n  duplicate_action: skip\n")
    monkeypatch.setenv("REAPER_BEETSDIR", str(cfg.beetsdir))
    assert beets_import.main(["--download-dir", str(dl)]) == 0
    assert parse_summary_line(capsys.readouterr().out.splitlines()[-1]) == ImportSummary(0, 0, 0)


# ── Shared import lock (/opt/beets/import.lock, shared with the Nicotine watcher) ──

def lock_is_held(path: Path) -> bool:
    """Whether someone else holds the flock, tested from a separate open file."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


class HeldLock:
    """The test (standing in for the watcher) holding the shared lock."""

    def __init__(self, path: Path):
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o664)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def release(self):
        os.close(self.fd)


def test_lock_is_held_from_the_pre_check_until_beets_returns(env):
    cfg, dl = env
    lock = cfg.beetsdir / "import.lock"
    new = touch(dl / "Jet/Shine On/Jet - Shine On.flac")
    seen = {}

    def read_tags(path):
        seen["pre_check"] = lock_is_held(lock)
        return tags_from_name(path)

    fake = FakeBeets(cfg, imports=[new])

    def run_beet(args, env_vars):
        seen["beet"] = lock_is_held(lock)
        return fake(args, env_vars)

    run_import(cfg, dl, run_beet=run_beet, read_tags=read_tags, out=lambda s: None)

    assert seen == {"pre_check": True, "beet": True}
    assert not lock_is_held(lock)  # released afterwards


def test_missing_lock_file_is_created(env):
    cfg, dl = env
    lock = cfg.beetsdir / "import.lock"
    assert not lock.exists()
    touch(dl / "Jet/Shine On/Jet - Shine On.flac")
    run_import(cfg, dl, run_beet=FakeBeets(cfg), read_tags=tags_from_name, out=lambda s: None)
    assert lock.is_file()


def test_lock_is_released_when_beets_raises(env):
    cfg, dl = env
    touch(dl / "A/A - One.flac")

    def boom(args, env_vars):
        raise OSError("beet not found")

    with pytest.raises(OSError):
        run_import(cfg, dl, run_beet=boom, read_tags=tags_from_name, out=lambda s: None)
    assert not lock_is_held(cfg.beetsdir / "import.lock")


def test_lock_timeout_imports_nothing_and_keeps_every_download(env):
    cfg, dl = env
    lock = cfg.beetsdir / "import.lock"
    dup = touch(dl / "Jet/Get Born/Jet - Take It Or Leave It.flac")  # would be removed by the pre-check
    new = touch(dl / "A/A - One.flac")
    beets = FakeBeets(cfg, imports=[new])
    held = HeldLock(lock)
    out = []
    try:
        with pytest.raises(ImportLockTimeout) as e:
            run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=out.append,
                       lock_timeout=0.3, lock_poll=0.05)
    finally:
        held.release()

    assert beets.calls == []
    assert dup.exists() and new.exists()
    assert isinstance(e.value, RuntimeError)  # the CLI reports it like any import failure
    assert "another import holds" in str(e.value) and str(lock) in str(e.value)
    assert str(dl) in str(e.value)  # says where the downloads were left
    assert any("Waiting" in line and str(lock) in line for line in out)


def test_import_goes_ahead_once_the_lock_is_released(env):
    cfg, dl = env
    lock = cfg.beetsdir / "import.lock"
    new = touch(dl / "A/A - One.flac")
    beets = FakeBeets(cfg, imports=[new])
    held = HeldLock(lock)
    threading.Timer(0.3, held.release).start()

    started = time.monotonic()
    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=lambda s: None,
                         lock_timeout=10, lock_poll=0.05)

    assert time.monotonic() - started >= 0.25
    assert summary == ImportSummary(imported=1, duplicates=0, not_imported=0)


def test_nothing_to_import_does_not_wait_for_the_lock(env):
    cfg, dl = env
    held = HeldLock(cfg.beetsdir / "import.lock")
    try:
        assert run_import(cfg, dl, run_beet=FakeBeets(cfg), read_tags=tags_from_name, out=lambda s: None,
                          lock_timeout=0.1, lock_poll=0.05) == ImportSummary(0, 0, 0)
    finally:
        held.release()


def test_cli_reports_a_lock_timeout(monkeypatch, env, capsys):
    from core import beets_import
    cfg, dl = env
    (cfg.beetsdir / "config.yaml").write_text(
        f"directory: {cfg.directory}\nimport:\n  move: yes\n  write: yes\n  duplicate_action: skip\n")
    touch(dl / "A/A - One.flac")
    monkeypatch.setenv("REAPER_BEETSDIR", str(cfg.beetsdir))
    monkeypatch.setenv("REAPER_IMPORT_LOCK_TIMEOUT", "0.2")
    held = HeldLock(cfg.beetsdir / "import.lock")
    try:
        assert beets_import.main(["--download-dir", str(dl)]) == 1
    finally:
        held.release()
    err = capsys.readouterr().err
    assert err.startswith("❌") and "another import holds" in err


# ── quiet_fallback: asis (the shared config since 4 Dec) ──

def test_quiet_fallback_asis_counts_unmatched_files_as_imported(env):
    # Under asis, beets imports a file with no confident match as-is (logged
    # "asis") instead of skipping it, so nothing is left behind.
    cfg, dl = env
    unmatched = touch(dl / "C/C - Three.flac")
    beets = FakeBeets(cfg, imports=[unmatched], log_lines={"asis": [unmatched]})
    out = []

    summary = run_import(cfg, dl, run_beet=beets, read_tags=tags_from_name, out=out.append)

    assert summary == ImportSummary(imported=1, duplicates=0, not_imported=0)
    assert not any("Not imported" in line for line in out)
