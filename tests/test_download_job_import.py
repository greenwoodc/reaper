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


def test_import_lock_wait_and_timeout_reach_the_ui(playlist, monkeypatch, tmp_path):
    """move_to_library.sh's real output on a lock timeout, through the real
    output streaming: the wait becomes job.message while it lasts (which
    DownloadStep shows under the "Importing..." headline: the phase label
    alone always wins), and the timeout becomes the job's error."""
    script = tmp_path / "fake_import.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'Waiting for the shared import lock /opt/beets/import.lock (another beets import is running)...'\n"
        "echo '❌ another import holds /opt/beets/import.lock; gave up after 30 min. Nothing was imported; "
        "the downloads are still in /mnt/media/incoming/reaper.' >&2\n"
        "exit 1\n")
    script.chmod(0o755)
    real_stream = routes._stream_subprocess
    messages = []

    def stream(job, args, cwd, extra_env=None, total_tracks=None):
        if args[0] == "./move_to_library.sh":
            orig_append = job.append_log

            def append_log(line):
                orig_append(line)
                messages.append(job.message)
            job.append_log = append_log
            return real_stream(job, [str(script)], cwd=str(tmp_path), extra_env=extra_env)
        return 0, ""

    monkeypatch.setattr(routes, "_stream_subprocess", stream)
    job = Job(id="j", kind="download", playlist_slug="mix")

    with pytest.raises(RuntimeError) as e:
        routes._download_job(job, "mix", "Mix", assume_yes=False)

    assert str(e.value).startswith("Import failed: another import holds /opt/beets/import.lock")
    assert "downloads are still in" in str(e.value)
    assert any(m and m.startswith("Waiting for the shared import lock") for m in messages + [job.message])


def test_job_flags_the_import_lock_wait_until_the_import_moves_on(tmp_path):
    """job.waiting_for_import_lock drives the download step's headline: set
    by move_to_library.sh's wait line, cleared by the next line it prints."""
    script = tmp_path / "fake_import.sh"
    flag_file = tmp_path / "flags"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "echo '► Importing /m/incoming/reaper into the shared beets library (/opt/beets)'\n"
        "echo 'Waiting for the shared import lock /opt/beets/import.lock (another beets import is running)...'\n"
        "echo 'Running beets on 3 file(s) into the shared library (/opt/beets)...'\n"
        "echo 'IMPORT SUMMARY: imported=3 duplicates=0 not_imported=0'\n")
    script.chmod(0o755)
    job = Job(id="j", kind="download", playlist_slug="mix")
    seen = []
    orig_append = job.append_log

    def append_log(line):
        orig_append(line)
        seen.append((line[:20], job.to_public_dict()["waiting_for_import_lock"]))
    job.append_log = append_log

    rc, _ = routes._stream_subprocess(job, [str(script)], cwd=str(tmp_path))

    assert rc == 0
    # The flag is read after each line is appended, before that line is
    # parsed, so each entry shows the state set by the line before it.
    assert [flag for _, flag in seen] == [False, False, True, False]
    assert job.to_public_dict()["waiting_for_import_lock"] is False


def test_backend_recognises_the_lock_wait_line_core_prints(tmp_path):
    # Guards the coupling: rewording the message in core.beets_import must
    # not silently stop the UI noticing the wait.
    import fcntl
    import os
    from core.beets_import import ImportLockTimeout, shared_import_lock
    lock = tmp_path / "import.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o664)
    fcntl.flock(fd, fcntl.LOCK_EX)
    printed = []
    try:
        with pytest.raises(ImportLockTimeout):
            with shared_import_lock(lock, timeout=0.1, poll=0.02, out=printed.append):
                pass
    finally:
        os.close(fd)
    assert printed and routes._LOCK_WAIT_RE.match(printed[0])


def test_colour_codes_are_stripped_from_the_log_and_message(tmp_path):
    """beets colours its import output; the escape codes showed up as
    garbage in the raw log panel ("Match (\x1b[1;32m100.0%\x1b[39;49;00m)")."""
    script = tmp_path / "coloured.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        r"printf 'Match (\033[1;32m100.0%%\033[39;49;00m):\n'" "\n"
        r"printf '  \033[33m≠\033[39;49;00m Track: I Don\033[1;31m'\''\033[39;49;00mt Wanna\n'" "\n")
    script.chmod(0o755)
    job = Job(id="j", kind="download", playlist_slug="mix")

    rc, _ = routes._stream_subprocess(job, [str(script)], cwd=str(tmp_path))

    assert rc == 0
    assert job.log == ["Match (100.0%):", "  ≠ Track: I Don't Wanna"]
    assert job.message == "  ≠ Track: I Don't Wanna"


def test_kicked_download_still_imports_then_fails_the_job(playlist, monkeypatch):
    """A kick can come mid-run: whatever downloaded before it is imported
    (the next run clears sockseek's index, which would leave those files
    held back), then the job fails with the kick as its error."""
    calls = []
    imported = fake_scripts(["IMPORT SUMMARY: imported=2 duplicates=0 not_imported=0"], calls)
    kick = ("Soulseek kicked this session: account 'someone' logged in somewhere else "
            "(Nicotine? another device?).")

    def stream(job, args, cwd, extra_env=None, total_tracks=None):
        if args[0] == "./download_missing.sh":
            calls.append((args, extra_env or {}))
            return routes.SOULSEEK_KICKED_EXIT, kick
        return imported(job, args, cwd, extra_env, total_tracks)

    monkeypatch.setattr(routes, "_stream_subprocess", stream)
    job = Job(id="j", kind="download", playlist_slug="mix")

    with pytest.raises(RuntimeError) as e:
        routes._download_job(job, "mix", "Mix", assume_yes=False)

    assert [args[0] for args, _ in calls] == ["./download_missing.sh", "./move_to_library.sh"]
    assert str(e.value).startswith(kick)
    assert "2 imported" in str(e.value)


def test_other_download_failures_skip_the_import(playlist, monkeypatch):
    calls = []

    def stream(job, args, cwd, extra_env=None, total_tracks=None):
        calls.append(args[0])
        return 1, "docker: command not found"

    monkeypatch.setattr(routes, "_stream_subprocess", stream)
    with pytest.raises(RuntimeError, match="Download failed: docker: command not found"):
        routes._download_job(Job(id="j", kind="download", playlist_slug="mix"), "mix", "Mix", assume_yes=False)
    assert calls == ["./download_missing.sh"]
