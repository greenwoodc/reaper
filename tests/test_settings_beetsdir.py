"""REAPER_BEETSDIR is surfaced and saved through the Settings page like the
other .env paths, and reported with the download subfolder Reaper uses."""

import pytest

from core import settings


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(settings, "SLDL_CONF_PATH", tmp_path / "config" / "sldl.conf")
    (tmp_path / ".env").write_text("REAPER_MEDIA_ROOT=/srv/media\nPUID=1000\n")


def test_beetsdir_defaults_to_empty():
    assert settings.get_settings()["paths"]["beetsdir"] == ""


def test_beetsdir_is_saved_to_env_and_keeps_other_keys(tmp_path):
    settings.update_settings({"paths": {"beetsdir": "/opt/beets"}})
    env = (tmp_path / ".env").read_text()
    assert "REAPER_BEETSDIR=/opt/beets" in env
    assert "REAPER_MEDIA_ROOT=/srv/media" in env and "PUID=1000" in env
    assert settings.get_settings()["paths"]["beetsdir"] == "/opt/beets"


def test_beetsdir_can_be_cleared(tmp_path):
    settings.update_settings({"paths": {"beetsdir": "/opt/beets"}})
    settings.update_settings({"paths": {"beetsdir": ""}})
    assert settings.get_settings()["paths"]["beetsdir"] == ""


def test_settings_report_the_reaper_download_subfolder():
    paths = settings.get_settings()["paths"]
    assert paths["incoming_dir"] == "/srv/media/incoming"
    assert paths["download_dir"] == "/srv/media/incoming/reaper"

    settings.update_settings({"paths": {"incoming_dir": "/fast/incoming"}})
    assert settings.get_settings()["paths"]["download_dir"] == "/fast/incoming/reaper"
