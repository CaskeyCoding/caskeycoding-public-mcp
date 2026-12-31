"""Measure first-request corpus cost from release zips with local child processes.

Usage: python public_mcp/tools/coldstart_profile.py --zip LABEL=PATH
[--zip LABEL=PATH ...] [--runs 5] [--out PATH]

CPU time on Windows has about 15.6 ms resolution. Local numbers are not Lambda
numbers. The deployed canary's REPORT line is the real measure.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

QUERY = "local-first CI pre-push hook"
MEASURES = (
    "import_wall_ms",
    "import_cpu_ms",
    "load_wall_ms",
    "load_cpu_ms",
    "rank_wall_ms",
    "rank_cpu_ms",
)
MEASURE_LABELS = {
    "import_wall_ms": "import wall (ms)",
    "import_cpu_ms": "import CPU (ms)",
    "load_wall_ms": "Corpus.load wall (ms)",
    "load_cpu_ms": "Corpus.load CPU (ms)",
    "rank_wall_ms": "rank wall (ms)",
    "rank_cpu_ms": "rank CPU (ms)",
}

_DRIVER = r"""
import inspect
import json
import os
import sys
import time
from pathlib import Path

os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
os.environ["AWS_CONFIG_FILE"] = os.devnull
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
sys.path.insert(0, sys.argv[1])

result = {}
wall_started = time.perf_counter()
cpu_started = time.process_time()
import public_mcp.content as content
from public_mcp.registry import VERSION

result["import_wall_ms"] = round((time.perf_counter() - wall_started) * 1000, 1)
result["import_cpu_ms"] = round((time.process_time() - cpu_started) * 1000, 1)

wall_started = time.perf_counter()
cpu_started = time.process_time()
load_parameters = inspect.signature(content.Corpus.load).parameters
if "cache" in load_parameters:
    corpus = content.Corpus.load(cache=False)
    result["load_call"] = "cache=False"
else:
    corpus = content.Corpus.load()
    result["load_call"] = "default"
result["load_wall_ms"] = round((time.perf_counter() - wall_started) * 1000, 1)
result["load_cpu_ms"] = round((time.process_time() - cpu_started) * 1000, 1)

wall_started = time.perf_counter()
cpu_started = time.process_time()
if hasattr(corpus, "rank"):
    corpus.rank("local-first CI pre-push hook")
    result["rank_call"] = "rank"
else:
    from public_mcp.models import Search

    corpus.execute(
        "search_public_content", Search(query="local-first CI pre-push hook")
    )
    result["rank_call"] = "execute"
result["rank_wall_ms"] = round((time.perf_counter() - wall_started) * 1000, 1)
result["rank_cpu_ms"] = round((time.process_time() - cpu_started) * 1000, 1)
result["items"] = len(corpus.items)
result["version"] = VERSION
Path(sys.argv[2]).write_text(json.dumps(result), encoding="utf-8")
"""


class ProfileError(Exception):
    pass


def _median(values):
    # Local median: test_atlas_parity forbids the statistics module outside atlas.py.
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _extract_package(zip_path, destination):
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                if not path.parts or path.parts[0] != "public_mcp" or member.is_dir():
                    continue
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in member.filename
                    or ":" in member.filename
                ):
                    raise ProfileError("unsafe package member path")
                target = destination.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
    except ProfileError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ProfileError(f"could not extract release package: {zip_path}") from exc
    if not (destination / "public_mcp" / "content.py").is_file():
        raise ProfileError(f"package lacks public_mcp/content.py: {zip_path}")


def _run_child(package_root, run_number):
    output_path = package_root / f"coldstart-result-{run_number}.json"
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                _DRIVER,
                str(package_root),
                str(output_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProfileError("profiling child process did not complete") from exc
    if completed.returncode:
        detail = completed.stderr.strip()
        message = f"profiling child process exited with status {completed.returncode}"
        if detail:
            message = f"{message}: {detail}"
        raise ProfileError(message)
    try:
        result = json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProfileError("profiling child process returned no result") from exc
    if not isinstance(result, dict):
        raise ProfileError("profiling child process returned an invalid result")
    return {"run": run_number, **result}


def _medians(runs):
    return {
        measure: round(float(_median([run[measure] for run in runs])), 1)
        for measure in MEASURES
    }


def _print_table(label, runs, medians, out):
    headers = ["measure", "median"] + [
        f"run {index}" for index in range(1, len(runs) + 1)
    ]
    rows = [
        [MEASURE_LABELS[measure], f"{medians[measure]:.1f}"]
        + [f"{run[measure]:.1f}" for run in runs]
        for measure in MEASURES
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def line(values):
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(values)
        ).rstrip()

    out(f"\n{label}")
    out(line(headers))
    out(line(["-" * width for width in widths]))
    for row in rows:
        out(line(row))


def _print_difference(packages, out):
    first, second = packages[:2]
    headers = ["measure", first["label"], second["label"], "difference"]
    rows = []
    for measure in MEASURES:
        first_median = first["medians"][measure]
        second_median = second["medians"][measure]
        rows.append(
            [
                MEASURE_LABELS[measure],
                f"{first_median:.1f}",
                f"{second_median:.1f}",
                f"{second_median - first_median:.1f}",
            ]
        )
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def line(values):
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(values)
        ).rstrip()

    out(f"\nMedian difference: {second['label']} - {first['label']} (ms)")
    out(line(headers))
    out(line(["-" * width for width in widths]))
    for row in rows:
        out(line(row))


def _zip_argument(value):
    label, separator, path = value.partition("=")
    if not separator or not label or not path:
        raise argparse.ArgumentTypeError("expected LABEL=PATH")
    return label, Path(path)


def main(argv=None, out=print):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", action="append", required=True, type=_zip_argument)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    labels = [label for label, _ in args.zip]
    if len(labels) != len(set(labels)):
        parser.error("zip labels must be unique")

    packages = [
        {"label": label, "zip": str(zip_path), "runs": []}
        for label, zip_path in args.zip
    ]
    try:
        with ExitStack() as stack:
            for package, (_, zip_path) in zip(packages, args.zip, strict=True):
                temporary = stack.enter_context(
                    tempfile.TemporaryDirectory(prefix="public-mcp-coldstart-")
                )
                package_root = Path(temporary)
                _extract_package(zip_path, package_root)
                package["package_root"] = package_root
            for run_index in range(1, args.runs + 1):
                for package in packages:
                    result = _run_child(package["package_root"], run_index)
                    package["runs"].append(result)
    except ProfileError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    for package in packages:
        package.pop("package_root")
        package["medians"] = _medians(package["runs"])
        _print_table(package["label"], package["runs"], package["medians"], out)
    result = {"query": QUERY, "packages": packages}
    if len(packages) >= 2:
        first, second = packages[:2]
        result["difference"] = {
            "baseline": first["label"],
            "comparison": second["label"],
            "medians": {
                measure: round(
                    second["medians"][measure] - first["medians"][measure], 1
                )
                for measure in MEASURES
            },
        }
        _print_difference(packages, out)
    if args.out is not None:
        try:
            args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        except OSError:
            print(f"FAIL: could not write results: {args.out}", file=sys.stderr)
            return 1
    out("\nCPU time on Windows has about 15.6 ms resolution.")
    out("Local numbers are not Lambda numbers.")
    out("The deployed canary's REPORT line is the real measure.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
