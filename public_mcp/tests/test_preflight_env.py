import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "preflight_env.py"
SALT_PARAMETER = "/caskeycoding/public-mcp/rate-limit-ip-salt"


@pytest.fixture
def release_zip(tmp_path):
    package_root = Path(__file__).resolve().parents[1]
    zip_path = tmp_path / "public-mcp.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(package_root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(package_root)
            if relative.parts[0] in {"tests", "tools", "__pycache__"}:
                continue
            if "__pycache__" in relative.parts:
                continue
            archive.write(path, f"public_mcp/{relative.as_posix()}")
    return zip_path


@pytest.fixture
def live_environment():
    return {
        "RATE_LIMIT_TABLE": "preflight-PLANTED-ENV-VALUE",
        "RATE_LIMIT_PER_IP_MINUTE": "20",
        "RATE_LIMIT_GLOBAL_MINUTE": "120",
        "RATE_LIMIT_GLOBAL_DAY": "10000",
        "HOST_ALLOWED": "mcp.caskeycoding.com",
        "PUBLIC_MCP_ENABLED": "true",
        "TELEMETRY_CLASS": "internal",
    }


def run_preflight(zip_path, tmp_path, environment, salt_exists):
    env_path = tmp_path / "environment.json"
    env_path.write_text(json.dumps(environment), encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--zip",
            str(zip_path),
            "--function",
            "offline-preflight",
            "--env-json",
            str(env_path),
            "--salt-exists",
            salt_exists,
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    return completed.returncode, completed.stdout + completed.stderr


def test_missing_salt_parameter_reproduces_live_429(
    release_zip, tmp_path, live_environment
):
    returncode, output = run_preflight(release_zip, tmp_path, live_environment, "yes")

    assert returncode == 1
    assert "FAIL initialize" in output
    assert "429" in output


def test_existing_secure_string_allows_normal_requests(
    release_zip, tmp_path, live_environment
):
    environment = {
        **live_environment,
        "RATE_LIMIT_IP_SALT_PARAMETER": SALT_PARAMETER,
    }

    returncode, output = run_preflight(release_zip, tmp_path, environment, "yes")

    assert returncode == 0, output
    assert output.count("PASS ") == 4
    assert "PASS salt-parameter" in output
    assert "PASS initialize" in output
    assert "PASS search" in output
    assert "PASS limiter" in output
    assert "package version 1.5.0" in output


def test_missing_salt_parameter_fails_metadata_and_request_checks(
    release_zip, tmp_path, live_environment
):
    environment = {
        **live_environment,
        "RATE_LIMIT_IP_SALT_PARAMETER": SALT_PARAMETER,
    }

    returncode, output = run_preflight(release_zip, tmp_path, environment, "no")

    assert returncode == 1
    assert "FAIL salt-parameter" in output
    assert "FAIL initialize: refused (429)" in output


def test_disabled_function_does_not_pass(release_zip, tmp_path, live_environment):
    environment = {
        **live_environment,
        "RATE_LIMIT_IP_SALT_PARAMETER": SALT_PARAMETER,
        "PUBLIC_MCP_ENABLED": "false",
    }

    returncode, output = run_preflight(release_zip, tmp_path, environment, "yes")

    assert returncode == 1
    assert "FAIL initialize: status 503" in output


def test_output_never_contains_environment_values(
    release_zip, tmp_path, live_environment
):
    environment = {
        **live_environment,
        "RATE_LIMIT_IP_SALT_PARAMETER": SALT_PARAMETER,
    }

    returncode, output = run_preflight(release_zip, tmp_path, environment, "yes")

    assert returncode == 0, output
    assert "PLANTED-ENV-VALUE" not in output
    for value in environment.values():
        assert value not in output
