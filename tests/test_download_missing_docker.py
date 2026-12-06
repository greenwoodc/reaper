"""download_missing.sh runs inside the reaper-backend container and drives
sockseek through the host's Docker daemon, in the same compose project as
the backend itself. Its docker calls must only ever touch the sldl service:
a bare `docker compose down` would stop the backend mid-job.

Runs a copy of the script with stand-ins for docker (records its args),
stat, sleep and python3 on PATH.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not shutil.which("stdbuf"), reason="needs coreutils stdbuf")


def write_exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def site(tmp_path):
    reaper = tmp_path / "reaper"
    (reaper / "config").mkdir(parents=True)
    shutil.copy(REPO / "download_missing.sh", reaper / "download_missing.sh")
    (reaper / "config" / "sldl.conf").write_text("username = someone\n")
    playlist = reaper / "playlists" / "mix"
    playlist.mkdir(parents=True)
    (playlist / "missing_tracks.csv").write_text("artist,title,album\nJet,Shine On,Shine On\n")
    media = tmp_path / "media"
    (media / "Music").mkdir(parents=True)
    (reaper / ".env").write_text(f"REAPER_MEDIA_ROOT={media}\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker_calls"
    write_exe(bin_dir / "docker", f"""\
echo "$*" >> {calls}
if [ "$1" = "container" ]; then exit 1; fi
if [ "$1" = "ps" ]; then exit 0; fi
exit 0
""")
    write_exe(bin_dir / "stat", 'echo 1000\n')
    write_exe(bin_dir / "sleep", 'exit 0\n')
    (bin_dir / "python3").symlink_to(sys.executable)

    env = {
        "HOME": str(tmp_path),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO),
    }
    return {"reaper": reaper, "media": media, "calls": calls, "env": env}


def run_script(site):
    r = subprocess.run(["bash", str(site["reaper"] / "download_missing.sh"), "--playlist", "Mix", "--slug", "mix"],
                       cwd=site["reaper"], env=site["env"], capture_output=True, text=True, timeout=60)
    calls = site["calls"].read_text().splitlines() if site["calls"].exists() else []
    return r, calls


def test_docker_calls_only_touch_the_sldl_service(site):
    r, calls = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    compose = [c for c in calls if c.startswith("compose")]
    assert compose, calls
    for c in compose:
        assert " sldl" in c, f"compose call not scoped to sldl: {c}"
    assert not any("down" in c.split() for c in compose), calls


def test_sldl_is_built_and_run_through_its_profile(site):
    _, calls = run_script(site)
    builds = [c for c in calls if " build" in c]
    runs = [c for c in calls if " run " in c]
    assert builds and all("--profile download" in c for c in builds), calls
    assert runs and all("--rm" in c for c in runs), calls


def test_download_dir_is_created_under_incoming(site):
    r, _ = run_script(site)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (site["media"] / "incoming" / "reaper").is_dir()


def test_sockseeks_download_record_is_cleared_before_each_run(site):
    """sockseek's skip-existing trusts its _index.csv: a track it ever
    "downloaded" is skipped as "already exists" on every later run, even
    when that file was the wrong song and got held back or removed (Dec
    2026: 16 of The Rock 2000's missing tracks were never retried). Reaper's
    own scan decides what's missing, so each run starts with a fresh record;
    that also leaves the request check only this run's requests."""
    index = site["media"] / "incoming" / "reaper" / "active_search" / "_index.csv"
    index.parent.mkdir(parents=True)
    index.write_text("filepath,artist,album,title,length,tracktype,state,failurereason\n"
                     "/data/incoming/Wrong/Wrong - Song.flac,Jet,Shine On,Shine On,-1,0,1,0\n")
    seen = site["reaper"].parent / "index_seen_by_sldl"
    # The docker stand-in records whether the old record still exists when sockseek starts.
    docker = site["env"]["PATH"].split(os.pathsep)[0] + "/docker"
    Path(docker).write_text(Path(docker).read_text().replace(
        'exit 0\n', f'if [ "$2" = "run" ]; then [ -e "{index}" ] && echo yes > {seen} || echo no > {seen}; fi\nexit 0\n', 1))

    r, _ = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert seen.read_text().strip() == "no"


def test_other_files_in_the_download_dir_are_left_alone(site):
    held = site["media"] / "incoming" / "reaper" / "Bad Company" / "Bad Company - Don't Let Me Down.flac"
    held.parent.mkdir(parents=True)
    held.write_text("audio")
    r, _ = run_script(site)
    assert r.returncode == 0, r.stdout + r.stderr
    assert held.exists()


KICK_LINE = ("[error] [soulseek] Soulseek server kicked this client, probably because "
             "the same account logged in elsewhere. Stopping this run.")


def fake_sldl_run(site, output, exit_code):
    """Make the docker stand-in's `compose run` print sockseek output and exit."""
    docker = Path(site["env"]["PATH"].split(os.pathsep)[0]) / "docker"
    docker.write_text(docker.read_text().replace(
        'exit 0\n', f'if [ "$2" = "run" ]; then printf "%s\\n" "{output}"; exit {exit_code}; fi\nexit 0\n', 1))


def test_a_kicked_session_is_reported_as_such_not_as_normal(site):
    """Dec 2026: Nicotine logged in with the same Soulseek account seconds
    after sockseek did; sockseek stopped with 0 of 27 tracks tried, and the
    script called that "some tracks unresolved ... normal for Soulseek"."""
    fake_sldl_run(site, KICK_LINE, 1)

    r, calls = run_script(site)

    assert r.returncode == 3, r.stdout + r.stderr
    out = r.stdout + r.stderr
    assert "❌ Soulseek kicked this session" in out
    assert "someone" in out  # names the account from sldl.conf
    assert "normal for Soulseek" not in out
    # Cleanup and the cooldown still run before it exits.
    assert "Waiting 30 seconds" in out


def test_ordinary_failed_tracks_still_exit_zero(site):
    fake_sldl_run(site, "[003] SongJob: failed: Jet - Shine On", 1)

    r, _ = run_script(site)

    assert r.returncode == 0, r.stdout + r.stderr
    assert "kicked" not in r.stdout
