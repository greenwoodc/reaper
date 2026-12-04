"""docker-compose.yml: the backend and frontend run as containers next to
the one-shot sldl (sockseek) service.

The backend starts sldl through the host's Docker daemon (mounted socket),
so every path it hands to Docker must be a host path. That only works if
the checkout, media root and beets dir are mounted at the *same* path inside
the container as on the host.
"""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
COMPOSE = yaml.safe_load((REPO / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]


def volumes(service):
    return [v.rsplit(":ro", 1)[0] if v.endswith(":ro") else v for v in SERVICES[service].get("volumes", [])]


def same_path_mount(service, host):
    return f"{host}:{host}" in volumes(service)


def test_sldl_is_not_started_by_compose_up():
    assert SERVICES["sldl"]["profiles"] == ["download"]


def test_backend_drives_docker_through_the_host_socket():
    backend = SERVICES["reaper-backend"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in volumes("reaper-backend")
    assert backend["group_add"] == ["${DOCKER_GID:-107}"]


def test_backend_sees_host_paths_at_the_same_path():
    backend = SERVICES["reaper-backend"]
    repo = "${REAPER_HOST_DIR:-/opt/reaper}"
    assert f".:{repo}" in volumes("reaper-backend")
    assert backend["working_dir"] == repo
    assert same_path_mount("reaper-backend", "${REAPER_MEDIA_ROOT:-/mnt/media}")
    assert same_path_mount("reaper-backend", "${REAPER_BEETSDIR:-/opt/beets}")


def test_backend_runs_as_the_media_owner():
    assert SERVICES["reaper-backend"]["user"] == "${PUID:-1000}:${PGID:-1000}"


def test_backend_reads_settings_from_dotenv_at_run_time_not_start_time():
    # The Settings page rewrites .env and the scripts re-read it each run;
    # env_file would freeze start-time values into the process env.
    assert "env_file" not in SERVICES["reaper-backend"]


def test_ports_and_restart_policy():
    assert SERVICES["reaper-backend"]["ports"] == ["5001:5001"]
    assert SERVICES["reaper-frontend"]["ports"] == ["3002:3002"]
    for name in ("reaper-backend", "reaper-frontend"):
        assert SERVICES[name]["restart"] == "unless-stopped"


def test_frontend_bakes_in_the_backend_url_at_build_time():
    build = SERVICES["reaper-frontend"]["build"]
    assert build["context"] == "frontend"
    assert build["args"]["NEXT_PUBLIC_API_URL"].startswith("${REAPER_API_URL:?")


def test_backend_image_pins_beets_to_the_watchers_version():
    pins = (REPO / "requirements-beets.txt").read_text().split()
    assert "beets==2.14.1" in pins


def test_any_beet_run_in_the_backend_uses_the_shared_library():
    # Without it, an ad-hoc `beet` in the container creates a throwaway
    # library under $HOME (/tmp/.config/beets).
    env = SERVICES["reaper-backend"]["environment"]
    assert env == {"BEETSDIR": "${REAPER_BEETSDIR:-/opt/beets}"}
