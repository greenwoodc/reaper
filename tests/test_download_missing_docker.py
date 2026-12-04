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
