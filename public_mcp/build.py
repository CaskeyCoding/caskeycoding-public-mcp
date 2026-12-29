"""Build an isolated Linux Lambda asset from a hash-locked wheelhouse.

Run as a module from the backend root. Output must be a new directory.
No existing deployment script or finance asset participates.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

RUNTIME_FILES = (
    "__init__.py",
    "art_provenance.py",
    "atlas.py",
    "blueprints.py",
    "bridge.py",
    "changes.py",
    "contact.py",
    "content.py",
    "diff_checks.py",
    "education.py",
    "evidence.py",
    "handler.py",
    "lab_guides.py",
    "limiter.py",
    "models.py",
    "prompts.py",
    "public_labs.py",
    "registry.py",
    "resources.py",
    "server.py",
    "usage_report.py",
)


DATA_FILES = (
    "approved_ids.json",
    "public_content.json",
    "signal-atlas.json",
    "atlas_receipt.json",
    "content-bundle.json",
    "content-index.json",
)


def build(wheels, output):
    from . import atlas, bundle
    from .content import Corpus
    from .registry import generated_catalog

    corpus = Corpus.load()
    if not corpus.bundle_ids:
        raise ValueError("Cannot package without the content bundle")
    if not corpus.items:
        raise ValueError("Cannot package empty release snapshot")
    root = Path(__file__).parent
    raw = (root / "data" / "content-bundle.json").read_bytes()
    packaged_index = json.loads(
        (root / "data" / "content-index.json").read_text(encoding="utf-8")
    )
    if packaged_index != bundle.build_index(raw):
        raise ValueError("content index does not match the bundle")
    # Spec 005 R6.2: never package a bundle that fails its own load checks.
    atlas.reset()
    atlas_bundle_sha256 = atlas.load().raw_sha256
    expected = json.loads(
        (root / "generated" / "catalog.json").read_text(encoding="utf-8")
    )
    if expected != generated_catalog():
        raise ValueError("Generated catalog drift")
    output.mkdir(parents=True, exist_ok=False)
    asset = output / "asset"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--no-deps",
            "--no-index",
            "--find-links",
            str(wheels),
            "--only-binary=:all:",
            "--platform",
            "manylinux2014_x86_64",
            "--implementation",
            "cp",
            "--python-version",
            "3.12",
            "--abi",
            "cp312",
            "--no-compile",
            "--target",
            str(asset),
            "-r",
            str(root / "requirements-linux.lock"),
        ],
        check=True,
    )
    # pip creates host-platform command launchers even for a cross-platform target.
    # Lambda imports libraries and needs none of these command entry points.
    launchers = (asset / "bin").resolve()
    if launchers.exists():
        if launchers.parent != asset.resolve():
            raise ValueError("Unsafe launcher cleanup path")
        shutil.rmtree(launchers)
    package = asset / "public_mcp"
    package.mkdir()
    for filename in RUNTIME_FILES:
        shutil.copy2(root / filename, package / filename)
    shutil.copy2(root / "server.json", package / "server.json")
    (package / "generated").mkdir()
    shutil.copy2(
        root / "generated" / "catalog.json",
        package / "generated" / "catalog.json",
    )
    (package / "data").mkdir()
    for filename in DATA_FILES:
        shutil.copy2(root / "data" / filename, package / "data" / filename)
    inventory = []
    zip_path = output / "public-mcp.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(asset.rglob("*")):
            if not file.is_file():
                continue
            relative = file.relative_to(asset).as_posix()
            if (
                relative.startswith(("src/", "finance/", "coach/"))
                or "__pycache__" in relative
                or relative.endswith((".pyc", ".exe"))
            ):
                raise ValueError("Unexpected package entry")
            data = file.read_bytes()
            archive.writestr(relative, data)
            inventory.append(
                {
                    "path": relative,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
            )
    manifest = {
        "runtime": "python3.12",
        "architecture": "x86_64",
        "snapshot_sha256": corpus.digest,
        "atlas_bundle_sha256": atlas_bundle_sha256,
        "zip_sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
        "files": inventory,
        "linux_imports_verified": False,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "zip": str(zip_path),
                "sha256": manifest["zip_sha256"],
                "files": len(inventory),
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheels", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.wheels.resolve(), args.output.resolve())
