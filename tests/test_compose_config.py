"""Regressions for raw Docker credentials and isolated acceptance configuration."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys

from dotenv import dotenv_values
import httpx
from pydantic import ValidationError
import pytest
from sqlalchemy.engine import make_url

from app.config import Settings
from scripts.compose_acceptance import AcceptanceError, configure_ci_environment, wait_backend_ready


@pytest.mark.parametrize("password", ["Example@Password123", "special@:/?#%+$password", "encoded%40literal"])
def test_database_components_preserve_special_passwords(password):
    config = Settings(_env_file=None, jwt_secret="test-secret-" * 4, database_url="",
                      database_host="db", database_port=3306, database_user="monitor",
                      database_password=password, database_name="monitor")
    url = config.sqlalchemy_url
    assert url.drivername == "mysql+asyncmy"
    assert (url.host, url.port, url.username, url.database) == ("db", 3306, "monitor", "monitor")
    assert url.password == password
    assert url.query["charset"] == "utf8mb4"
    assert password not in repr(config)
    assert password not in str(url)


def test_local_encoded_database_url_still_supported():
    config = Settings(_env_file=None, jwt_secret="test-secret-" * 4, database_host=None,
                      database_url="mysql+asyncmy://monitor:Example%40Password123@127.0.0.1:3306/monitor")
    assert config.sqlalchemy_url.host == "127.0.0.1"
    assert config.sqlalchemy_url.password == "Example@Password123"


@pytest.mark.parametrize("connection", [{"database_url": "", "database_host": None},
                                         {"database_url": "", "database_host": "db", "database_user": None,
                                          "database_password": None, "database_name": None}])
def test_incomplete_database_configuration_is_rejected(connection):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret="test-secret-" * 4, **connection)


def test_ci_env_preserves_literal_characters_without_shell_sourcing(tmp_path):
    environment = tmp_path / ".env"
    template = Path(__file__).resolve().parents[1] / ".env.example"
    environment.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    report = configure_ci_environment(environment)
    values = dotenv_values(environment, interpolate=False)
    password = values["MARIADB_PASSWORD"]
    assert all(character in password for character in "@:/?#%+$")
    assert make_url(values["DATABASE_URL"]).password == password
    assert make_url(values["DATABASE_URL"]).host == "127.0.0.1"
    password_line = next(line for line in environment.read_text().splitlines() if line.startswith("MARIADB_PASSWORD="))
    assert password_line.startswith("MARIADB_PASSWORD='") and password_line.endswith("'")
    assert password not in str(report)
    assert report["special_character_database_password"]


def test_compose_resolves_literal_credentials_into_matching_services(tmp_path):
    root = Path(__file__).resolve().parents[1]
    if shutil.which("docker"):
        command = ["docker", "compose"]
    elif (root / ".tools/docker-compose.exe").is_file():
        command = [str(root / ".tools/docker-compose.exe")]
    else:
        pytest.skip("Docker Compose CLI is unavailable; this regression runs in CI")
    environment = tmp_path / ".env"
    environment.write_text((root / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    configure_ci_environment(environment)
    values = dotenv_values(environment, interpolate=False)
    compose_file = tmp_path / "compose.yaml"
    content = (root / "compose.yaml").read_text(encoding="utf-8")
    content = content.replace("env_file: .env", f"env_file: '{environment.as_posix()}'")
    compose_file.write_text(content, encoding="utf-8")
    env = {**os.environ, **{name: value for name, value in values.items() if value is not None}}
    result = subprocess.run([*command, "--project-directory", str(root), "--file", str(compose_file),
                             "--env-file", str(environment), "config", "--format", "json"],
                            cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, "Compose configuration validation failed"
    # Compose's config renderer escapes every literal '$' as '$$' so its output
    # can be reused as a Compose input (cmd/compose/config.go, runConfig).
    services = json.loads(result.stdout.replace("$$", "$"))["services"]
    password = values["MARIADB_PASSWORD"]
    assert services["db"]["environment"]["MARIADB_PASSWORD"] == password
    for service in ("backend", "migrate"):
        connection = services[service]["environment"]
        assert connection["DATABASE_PASSWORD"] == password
        assert connection["DATABASE_HOST"] == "db"
        assert connection["DATABASE_URL"] == ""


@pytest.mark.parametrize("command", ["configure-ci", "smoke", "persistence"])
def test_acceptance_cli_rejects_other_env_before_side_effects(tmp_path, command):
    root = Path(__file__).resolve().parents[1]
    unrelated = tmp_path / ".env"
    unrelated.write_text("UNCHANGED=1\n", encoding="utf-8")
    output = tmp_path / "must-not-exist" / "report.json"
    result = subprocess.run([sys.executable, str(root / "scripts/compose_acceptance.py"), command,
                             "--env-file", str(unrelated), "--output", str(output)],
                            cwd=root, capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 2
    assert "Only this project's root .env is supported" in result.stderr
    assert unrelated.read_text(encoding="utf-8") == "UNCHANGED=1\n"
    assert not output.parent.exists()


def test_backend_readiness_retries_database_unavailability(monkeypatch):
    statuses = iter([503, 200])
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(next(statuses), json={"status": "ready"})

    monkeypatch.setattr("scripts.compose_acceptance.time.sleep", lambda _: None)
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as api:
        wait_backend_ready(api)
    assert calls == ["/health/ready", "/health/ready"]


def test_backend_readiness_does_not_hide_other_failures():
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(lambda _: httpx.Response(401))) as api:
        with pytest.raises(AcceptanceError, match="HTTP 401"):
            wait_backend_ready(api)
