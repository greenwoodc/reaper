"""The backend container serves the Flask app with gunicorn instead of
Werkzeug's development server.

Jobs (downloads, imports) live in backend/jobs.py's in-memory JobManager,
in the process that started them, so gunicorn must run exactly one worker
process (with threads for concurrent requests): with several, the
frontend's once-a-second job poll could land on a process that has never
heard of the job.
"""

import json
import os
import runpy
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CONF = REPO / "backend" / "gunicorn.conf.py"


def conf():
    return runpy.run_path(str(CONF))


def test_one_worker_process_with_threads():
    c = conf()
    assert c["workers"] == 1
    assert c["worker_class"] == "gthread"
    assert c["threads"] >= 4


def test_app_is_loaded_in_the_worker_not_the_master():
    # Job threads started before a fork would be lost in the worker.
    assert conf().get("preload_app", False) is False


def test_worker_is_never_recycled():
    # Recycling the worker would drop every running job's state.
    assert conf().get("max_requests", 0) == 0


def test_listens_on_5001_on_all_interfaces():
    assert conf()["bind"] == ["0.0.0.0:5001"]


def test_container_starts_gunicorn_with_this_config():
    cmd = [l for l in (REPO / "Dockerfile.backend").read_text().splitlines() if l.startswith("CMD")]
    assert cmd == ['CMD ["gunicorn", "-c", "backend/gunicorn.conf.py", "backend.app:app"]']


def test_gunicorn_is_pinned():
    assert any(l.startswith("gunicorn==") for l in (REPO / "backend/requirements.txt").read_text().splitlines())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def get_json(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


def start_gunicorn(cwd: Path):
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "gunicorn", "-c", str(CONF), "-b", f"127.0.0.1:{port}",
                             "backend.app:app"], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}/api"
    deadline = time.time() + 15
    while True:
        try:
            urllib.request.urlopen(f"{base}/jobs/x", timeout=2)
        except urllib.error.HTTPError:
            return proc, base
        except (urllib.error.URLError, ConnectionError):
            if time.time() > deadline or proc.poll() is not None:
                proc.kill()
                pytest.fail("gunicorn didn't start:\n" + proc.stdout.read().decode())
            time.sleep(0.2)


@pytest.mark.skipif(sys.platform == "win32", reason="gunicorn is POSIX-only")
def test_download_job_streams_progress_and_finishes_under_gunicorn(tmp_path):
    """A whole download job through gunicorn, with stand-in scripts: the
    job started by one request is visible to the polls that follow, its log
    grows while the script runs, and the import summary lands in the result."""
    pytest.importorskip("gunicorn")
    site = tmp_path / "reaper"
    shutil.copytree(REPO / "backend", site / "backend", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "core", site / "core", ignore=shutil.ignore_patterns("__pycache__"))
    media = tmp_path / "media"
    (media / "Music").mkdir(parents=True)
    (site / ".env").write_text(f"REAPER_MEDIA_ROOT={media}\nPUID={os.getuid()}\nPGID={os.getgid()}\n")
    (site / "playlists" / "mix").mkdir(parents=True)
    (site / "playlists" / "mix" / "missing_tracks.csv").write_text("artist,title,album\nJet,Shine On,Shine On\n")
    release = tmp_path / "release"
    write_exe(site / "download_missing.sh", f"""\
echo "streamed line 1"
while [ ! -e {release} ]; do sleep 0.1; done
echo "streamed line 2"
""")
    write_exe(site / "move_to_library.sh", 'echo "IMPORT SUMMARY: imported=1 duplicates=0 not_imported=0"\n')

    proc, base = start_gunicorn(site)
    try:
        req = urllib.request.Request(f"{base}/playlists/mix/download", method="POST", data=b"{}",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            job_id = json.load(r)["id"]

        deadline = time.time() + 15
        while "streamed line 1" not in get_json(f"{base}/jobs/{job_id}/log")["log"]:
            assert time.time() < deadline, "first line never streamed while the script ran"
            time.sleep(0.1)
        assert get_json(f"{base}/jobs/{job_id}")["status"] == "running"

        release.touch()
        while (job := get_json(f"{base}/jobs/{job_id}"))["status"] == "running":
            assert time.time() < deadline, job
            time.sleep(0.1)
        assert job["status"] == "done", job
        assert job["result"]["imported"] == 1
        assert "streamed line 2" in get_json(f"{base}/jobs/{job_id}/log")["log"]
    finally:
        proc.terminate()
        proc.wait(timeout=30)


@pytest.mark.skipif(sys.platform == "win32", reason="gunicorn is POSIX-only")
def test_gunicorn_serves_the_api():
    pytest.importorskip("gunicorn")
    proc, base = start_gunicorn(REPO)
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/jobs/no-such-job", timeout=5)
        assert e.value.code == 404
    finally:
        proc.terminate()
        proc.wait(timeout=30)
