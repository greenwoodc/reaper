"""The download job reports what the import did: imported, duplicates
skipped, and files left behind, from move_to_library.sh's summary line."""

import sys

import pytest

from backend import routes
from backend.jobs import Job


@pytest.fixture
def playlist(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "PLAYLISTS_DIR", tmp_path)
    d = tmp_path / "mix"
    d.mkdir()
    (d / "missing_tracks.csv").write_text("artist,title,album\nJet,Shine On,Shine On\n")
    monkeypatch.setattr(routes, "clean_missing_csv", lambda *a, **k: None)
    monkeypatch.setattr(routes, "_check_uid_gid_mismatch", lambda: (False, None, None))
    return d


def fake_scripts(import_lines, calls):
    def stream(job, args, cwd, extra_env=None, total_tracks=None):
        calls.append((args, extra_env or {}))
        if args[0] == "./move_to_library.sh":
            for line in import_lines:
                job.append_log(line)
        return 0, ""
    return stream


def test_import_summary_lands_in_job_result(playlist, monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "_stream_subprocess", fake_scripts(
        ["Duplicate (already in library: /m/x.mp3): Jet/x.flac",
         "IMPORT SUMMARY: imported=3 duplicates=2 not_imported=1"], calls))
    job = Job(id="j", kind="download", playlist_slug="mix")

    routes._download_job(job, "mix", "Mix", assume_yes=False)

    assert job.result == {"total_tracks": 1, "imported": 3, "duplicates": 2, "not_imported": 1}
    assert "3 imported" in job.message and "2 duplicates" in job.message and "1 not imported" in job.message


def test_import_script_runs_with_the_backends_python(playlist, monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "_stream_subprocess", fake_scripts([], calls))
    routes._download_job(Job(id="j", kind="download", playlist_slug="mix"), "mix", "Mix", assume_yes=False)
    import_env = next(env for args, env in calls if args[0] == "./move_to_library.sh")
    assert import_env["REAPER_PYTHON"] == sys.executable


def test_summary_found_after_a_long_download_log(playlist, monkeypatch):
    # job.log keeps only the last 500 lines; a long download fills it.
    calls = []
    stream = fake_scripts(["IMPORT SUMMARY: imported=1 duplicates=0 not_imported=0"], calls)

    def noisy(job, args, cwd, extra_env=None, total_tracks=None):
        if args[0] == "./download_missing.sh":
            for i in range(600):
                job.append_log(f"[core] line {i}")
        return stream(job, args, cwd, extra_env, total_tracks)

    monkeypatch.setattr(routes, "_stream_subprocess", noisy)
    job = Job(id="j", kind="download", playlist_slug="mix")
    routes._download_job(job, "mix", "Mix", assume_yes=False)
    assert job.result["imported"] == 1
