"""sockseek's strict-title (require the track title in the file name) is a
Settings toggle like desperate. In a Dec 2026 run, loose matching fetched
"The Stone Roses - Shoot You Down" for L.A.B.'s "Shoot on You"; strict-title
rejects that result at search time."""

import pytest

from core import settings


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(settings, "SLDL_CONF_PATH", tmp_path / "config" / "sldl.conf")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "sldl.conf").write_text("# my notes\nusername = me\ndesperate = true\n")


def test_strict_title_is_off_when_unset():
    # sockseek's own default, so existing installs keep their behaviour.
    assert settings.get_settings()["download"]["strict_title"] is False


def test_strict_title_is_saved_and_keeps_the_rest_of_sldl_conf(tmp_path):
    settings.update_settings({"download": {"strict_title": True}})
    conf = (tmp_path / "config" / "sldl.conf").read_text()
    assert "strict-title = true" in conf
    assert "# my notes" in conf and "username = me" in conf and "desperate = true" in conf
    assert settings.get_settings()["download"]["strict_title"] is True

    settings.update_settings({"download": {"strict_title": False}})
    assert "strict-title = false" in (tmp_path / "config" / "sldl.conf").read_text()
    assert settings.get_settings()["download"]["strict_title"] is False


def test_saving_other_settings_leaves_strict_title_alone(tmp_path):
    settings.update_settings({"download": {"strict_title": True}})
    settings.update_settings({"download": {"desperate": False}})
    assert settings.get_settings()["download"]["strict_title"] is True
