"""End to end: move_to_library.sh against a real beets install, a throwaway
shared library (BEETSDIR) and a temporary music folder.

Needs `beet` (2.x, with the musicbrainz plugin available) and `ffmpeg`.
Point REAPER_TEST_BEET at a beet binary to run it, e.g.
    REAPER_TEST_BEET=/path/to/venv/bin/beet pytest tests/test_e2e_move_to_library.py
Everything runs with HOME set to a temp folder, so a misbehaving script can't
reach the real ~/.config/beets or ~/Music.
"""

import fcntl
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BEET = os.environ.get("REAPER_TEST_BEET") or shutil.which("beet")

pytestmark = pytest.mark.skipif(
    not (BEET and shutil.which("ffmpeg")), reason="needs beet (REAPER_TEST_BEET) and ffmpeg")


def make_track(path: Path, artist: str, album: str, title: str, track: int, freq: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2",
                    "-metadata", f"artist={artist}", "-metadata", f"album_artist={artist}",
                    "-metadata", f"album={album}", "-metadata", f"title={title}",
                    "-metadata", f"track={track}", str(path)], check=True)
    return path


def music_files(music: Path) -> set[str]:
    return {str(p.relative_to(music)) for p in music.rglob("*") if p.is_file()}


@pytest.fixture
def site(tmp_path):
    """A Reaper checkout (just the script + .env), a media root, a shared
    beets library already holding the album Jet - Get Born."""
    home = tmp_path / "home"
    home.mkdir()
    media = tmp_path / "media"
    music = media / "Music"
    music.mkdir(parents=True)
    beetsdir = tmp_path / "beets"
    beetsdir.mkdir()
    (beetsdir / "config.yaml").write_text(f"""\
directory: {music}
library: {beetsdir}/library.db
paths:
    default: $albumartist/$album%aunique{{}}/%if{{$multidisc,$disc-}}$track $title
    comp: Compilations/$album%aunique{{}}/%if{{$multidisc,$disc-}}$track $title
    singleton: Non-Album/$artist/$title
plugins: musicbrainz
import:
    write: yes
    move: yes
    quiet: yes
    quiet_fallback: asis   # as the live /opt/beets config, since 4 Dec
    duplicate_action: skip
    log: {beetsdir}/import.log
""")
    reaper = tmp_path / "reaper"
    reaper.mkdir()
    shutil.copy(REPO / "move_to_library.sh", reaper / "move_to_library.sh")
    (reaper / ".env").write_text(f"REAPER_MEDIA_ROOT={media}\nREAPER_BEETSDIR={beetsdir}\n")

    env = {
        "HOME": str(home),
        "PATH": f"{Path(BEET).parent}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO),
        "REAPER_PYTHON": sys.executable,
    }
    album_src = tmp_path / "album_src"
    make_track(album_src / "01.mp3", "Jet", "Get Born", "Take It or Leave It", 1, 440)
    make_track(album_src / "02.mp3", "Jet", "Get Born", "Cold Hard Bitch", 2, 550)
    subprocess.run([BEET, "import", "-q", "-A", str(album_src)], env={**os.environ, **env, "BEETSDIR": str(beetsdir)},
                   check=True, capture_output=True)
    return {"reaper": reaper, "media": media, "music": music, "beetsdir": beetsdir, "env": env, "home": home}


def run_script(site, **extra_env):
    return subprocess.run(["bash", str(site["reaper"] / "move_to_library.sh")], cwd=site["reaper"],
                          env={**site["env"], **extra_env}, capture_output=True, text=True, timeout=300)


def test_track_already_in_an_album_produces_no_new_file(site):
    music = site["music"]
    before = music_files(music)
    assert len(before) == 2 and all(f.startswith("Jet/Get Born/") for f in before)
    download = make_track(site["media"] / "incoming/reaper/Jet/Get Born/Jet - Take It Or Leave It.mp3",
                          "Jet", "Get Born", "Take It Or Leave It", 1, 445)

    r = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert music_files(music) == before  # no new file, no ".1" copy, no Non-Album/ copy
    assert not download.exists()  # cleared from incoming
    assert "Duplicate (already in library" in r.stdout
    assert "IMPORT SUMMARY: imported=0 duplicates=1 not_imported=0" in r.stdout
    assert not (site["home"] / ".config" / "beets").exists()  # never touched beets' default library


def test_only_reapers_own_download_folder_is_imported(site):
    nicotine = make_track(site["media"] / "incoming/nicotine/Jet/Jet - Take It or Leave It.mp3",
                          "Jet", "Get Born", "Take It or Leave It", 1, 446)
    partial = site["media"] / "incoming/incomplete/Jet - Rollover DJ.flac.incomplete"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"partial")
    loose = make_track(site["media"] / "incoming/Jet - Cold Hard Bitch.mp3",
                       "Jet", "Get Born", "Cold Hard Bitch", 2, 551)

    r = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert nicotine.exists() and partial.exists() and loose.exists()
    assert "Nothing to import" in r.stdout


def test_refuses_without_reaper_beetsdir(site):
    (site["reaper"] / ".env").write_text(f"REAPER_MEDIA_ROOT={site['media']}\n")
    download = make_track(site["media"] / "incoming/reaper/Jet - Shine On.mp3", "Jet", "Shine On", "Shine On", 1, 600)

    r = run_script(site)

    assert r.returncode != 0
    assert "REAPER_BEETSDIR" in r.stdout + r.stderr
    assert download.exists()
    assert not (site["home"] / ".config" / "beets").exists()


def test_refuses_when_beetsdir_has_no_config(site):
    (site["beetsdir"] / "config.yaml").unlink()
    download = make_track(site["media"] / "incoming/reaper/Jet - Shine On.mp3", "Jet", "Shine On", "Shine On", 1, 600)

    r = run_script(site)

    assert r.returncode != 0
    assert "config.yaml" in r.stdout + r.stderr
    assert download.exists()


def test_new_track_is_imported_by_beets_into_the_shared_library(site):
    # autotag off: exercises the real `beet import` call and log handling
    # without depending on MusicBrainz/network for a synthetic sine wave.
    cfg = site["beetsdir"] / "config.yaml"
    cfg.write_text(cfg.read_text().replace("    quiet: yes\n", "    quiet: yes\n    autotag: no\n"))
    download = make_track(site["media"] / "incoming/reaper/Jet/Shine On/Jet - Shine On.mp3",
                          "Jet", "Shine On", "Shine On", 1, 600)

    r = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert not download.exists()
    assert "Non-Album/Jet/Shine On.mp3" in music_files(site["music"])
    assert "IMPORT SUMMARY: imported=1 duplicates=0 not_imported=0" in r.stdout
    assert (site["media"] / "incoming/reaper").is_dir()  # Reaper's folder itself is kept
    assert (site["beetsdir"] / "import.lock").is_file()  # shared lock created on demand


def test_download_not_matching_its_request_is_held_back_from_real_beets(site):
    # sockseek fetched The Stone Roses for L.A.B.'s "Shoot on You" in a real
    # run. Real beets must not see the held-back file (it waits in a hidden
    # folder beets ignores), and it must be back in place afterwards.
    cfg = site["beetsdir"] / "config.yaml"
    cfg.write_text(cfg.read_text().replace("    quiet: yes\n", "    quiet: yes\n    autotag: no\n"))
    dl = site["media"] / "incoming/reaper"
    good = make_track(dl / "Jet/Shine On/Jet - Shine On.mp3", "Jet", "Shine On", "Shine On", 1, 600)
    wrong = make_track(dl / "The Stone Roses/The Stone Roses/The Stone Roses - Shoot You Down.mp3",
                       "The Stone Roses", "The Stone Roses", "Shoot You Down", 9, 700)
    index = dl / "active_search/_index.csv"
    index.parent.mkdir(parents=True)
    index.write_text(
        "filepath,artist,album,title,length,tracktype,state,failurereason\n"
        "/data/incoming/Jet/Shine On/Jet - Shine On.mp3,Jet,Shine On,Shine On,-1,0,1,0\n"
        "/data/incoming/The Stone Roses/The Stone Roses/The Stone Roses - Shoot You Down.mp3,"
        "L A B,L.A.B III,Shoot on You,-1,0,1,0\n")

    r = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert not good.exists() and "Non-Album/Jet/Shine On.mp3" in music_files(site["music"])
    assert wrong.exists()
    assert not any("Stone Roses" in f for f in music_files(site["music"]))
    assert not (dl / ".reaper-held").exists()
    assert "doesn't match the request" in r.stdout
    assert "IMPORT SUMMARY: imported=1 duplicates=0 not_imported=1" in r.stdout


def test_waits_for_the_shared_import_lock_and_gives_up_without_importing(site):
    # Standing in for the Nicotine watcher mid-import: it holds the same flock.
    download = make_track(site["media"] / "incoming/reaper/Jet - Take It Or Leave It.mp3",
                          "Jet", "Get Born", "Take It Or Leave It", 1, 445)
    before = music_files(site["music"])
    fd = os.open(site["beetsdir"] / "import.lock", os.O_RDWR | os.O_CREAT, 0o664)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        r = run_script(site, REAPER_IMPORT_LOCK_TIMEOUT="1")
    finally:
        os.close(fd)

    assert r.returncode != 0
    assert "another import holds" in r.stderr and "import.lock" in r.stderr
    assert download.exists()  # not even the duplicate pre-check ran
    assert music_files(site["music"]) == before
