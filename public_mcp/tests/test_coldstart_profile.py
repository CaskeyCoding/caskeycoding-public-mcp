import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from public_mcp.registry import VERSION

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "coldstart_profile.py"
SPEC = importlib.util.spec_from_file_location("coldstart_profile", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
profile = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(profile)

MEASURES = (
    "import_wall_ms",
    "import_cpu_ms",
    "load_wall_ms",
    "load_cpu_ms",
    "rank_wall_ms",
    "rank_cpu_ms",
)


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


def test_profiles_release_zip(release_zip, tmp_path):
    output = tmp_path / "profile.json"

    returncode = profile.main(
        ["--zip", f"A={release_zip}", "--runs", "1", "--out", str(output)]
    )

    assert returncode == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    package = next(item for item in result["packages"] if item["label"] == "A")
    assert len(package["runs"]) == 1
    run = package["runs"][0]
    assert run["items"] == 108
    assert run["version"] == VERSION
    assert run["load_call"] == "cache=False"
    assert run["rank_call"] == "rank"
    for measure in MEASURES:
        assert isinstance(run[measure], (int, float))
        assert run[measure] >= 0


def test_profiles_1_0_0_release_zip(tmp_path):
    zip_path = tmp_path / "public-mcp-1.0.0.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("public_mcp/__init__.py", "")
        archive.writestr("public_mcp/registry.py", 'VERSION = "1.0.0"\n')
        archive.writestr(
            "public_mcp/content.py",
            "class Corpus:\n"
            "    def __init__(self):\n"
            "        self.items = {'a': 1}\n"
            "\n"
            "    @classmethod\n"
            "    def load(cls):\n"
            "        return cls()\n"
            "\n"
            "    def execute(self, name, args):\n"
            "        return [args.query]\n",
        )
        archive.writestr(
            "public_mcp/models.py",
            "class Search:\n"
            "    def __init__(self, query):\n"
            "        self.query = query\n",
        )
    output = tmp_path / "profile-1.0.0.json"

    returncode = profile.main(
        ["--zip", f"A={zip_path}", "--runs", "1", "--out", str(output)]
    )

    assert returncode == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    run = result["packages"][0]["runs"][0]
    assert run["version"] == "1.0.0"
    assert run["load_call"] == "default"
    assert run["rank_call"] == "execute"
    assert run["items"] == 1


def test_zip_without_content_fails(tmp_path, capsys):
    zip_path = tmp_path / "missing-content.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("public_mcp/__init__.py", "")

    returncode = profile.main(["--zip", f"A={zip_path}", "--runs", "1"])

    assert returncode != 0
    assert "public_mcp/content.py" in capsys.readouterr().err


def test_unsafe_member_path_is_rejected(tmp_path, capsys):
    zip_path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("public_mcp/../escape.py", "")

    returncode = profile.main(["--zip", f"A={zip_path}", "--runs", "1"])

    assert returncode != 0
    assert "unsafe package member path" in capsys.readouterr().err
