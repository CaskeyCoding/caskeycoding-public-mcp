"""Run a release package under a function's exact environment without live writes."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

MIN_SALT_LENGTH = 32
DUMMY_SALT = "x" * 44

_DRIVER = r"""
import json
import os
import sys
from pathlib import Path

with Path(sys.argv[1]).open(encoding="utf-8") as stream:
    request = json.load(stream)

for name in list(os.environ):
    if name.startswith(("RATE_LIMIT_", "PUBLIC_MCP_", "AWS_")) or name in {
        "HOST_ALLOWED",
        "TELEMETRY_CLASS",
    }:
        del os.environ[name]
os.environ.update(request["environment"])
sys.path.insert(0, request["package_root"])

import boto3

salt_name = request["salt_name"]
salt_exists = request["salt_exists"]
dynamodb_calls = 0


class ParameterNotFound(Exception):
    pass


class DynamoDB:
    def update_item(self, **kwargs):
        global dynamodb_calls
        dynamodb_calls += 1
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}


class SSM:
    def get_parameter(self, Name, WithDecryption):
        if Name == salt_name and salt_exists and WithDecryption is True:
            return {
                "Parameter": {
                    "Name": Name,
                    "Type": "SecureString",
                    "Value": request["dummy_salt"],
                    "Version": 1,
                }
            }
        raise ParameterNotFound()


def client(service, **kwargs):
    if service == "dynamodb":
        return DynamoDB()
    if service == "ssm":
        return SSM()
    raise RuntimeError("Unexpected AWS service")


boto3.client = client

from public_mcp import registry
from public_mcp import handler as package


def event(body):
    return {
        "version": "2.0",
        "routeKey": "ANY /mcp",
        "rawPath": "/mcp",
        "rawQueryString": "",
        "headers": {
            "host": "mcp.caskeycoding.com",
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
        },
        "requestContext": {
            "http": {
                "method": "POST",
                "path": "/mcp",
                "sourceIp": "192.0.2.10",
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def summarize(response):
    try:
        body = json.loads(response.get("body", ""))
    except (TypeError, ValueError):
        body = None
    result = isinstance(body, dict) and isinstance(body.get("result"), dict)
    server_info = body.get("result", {}).get("serverInfo") if result else None
    version = server_info.get("version") if isinstance(server_info, dict) else None
    return {
        "statusCode": response.get("statusCode"),
        "result": result,
        "serverInfo.version": version,
        "dynamodb_calls": dynamodb_calls,
    }


initialize = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "public-mcp-preflight", "version": "1"},
    },
}
search = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {
        "name": "search_public_content",
        "arguments": {"query": "local-first CI pre-push hook"},
    },
}

result = {
    "package_version": registry.VERSION,
    "initialize": summarize(package.handler(event(initialize), None)),
    "search": summarize(package.handler(event(search), None)),
}
Path(request["output"]).write_text(json.dumps(result), encoding="utf-8")
"""


class PreflightError(Exception):
    pass


def _read_environment(function_name, region, profile, env_json):
    if env_json is not None:
        try:
            environment = json.loads(Path(env_json).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PreflightError("could not read environment JSON") from exc
        if not isinstance(environment, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in environment.items()
        ):
            raise PreflightError("environment JSON must be an object of strings")
        return environment, None

    import boto3

    session = boto3.Session(profile_name=profile, region_name=region)
    try:
        configuration = session.client("lambda").get_function_configuration(
            FunctionName=function_name
        )
        environment = configuration["Environment"]["Variables"]
    except Exception as exc:
        raise PreflightError("could not read function environment") from exc
    return environment, session


def _salt_metadata(environment, session, salt_exists):
    name = environment.get("RATE_LIMIT_IP_SALT_PARAMETER")
    if not name:
        return {"name": None, "exists": False, "type": None, "tier": None}
    if salt_exists is not None:
        return {
            "name": name,
            "exists": salt_exists == "yes",
            "type": "SecureString" if salt_exists == "yes" else None,
            "tier": None,
        }
    try:
        response = session.client("ssm").describe_parameters(
            ParameterFilters=[{"Key": "Name", "Values": [name]}]
        )
        parameters = response.get("Parameters", [])
    except Exception as exc:
        raise PreflightError("could not inspect salt parameter metadata") from exc
    exists = len(parameters) == 1
    parameter = parameters[0] if exists else {}
    return {
        "name": name,
        "exists": exists,
        "type": parameter.get("Type"),
        "tier": parameter.get("Tier"),
    }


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
                    raise PreflightError("unsafe package member path")
                target = destination.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PreflightError("could not extract release package") from exc


def _run_package(zip_path, environment, salt):
    with tempfile.TemporaryDirectory(prefix="public-mcp-preflight-") as temporary:
        root = Path(temporary)
        _extract_package(zip_path, root)
        request_path = root / "request.json"
        output_path = root / "result.json"
        request_path.write_text(
            json.dumps(
                {
                    "environment": environment,
                    "package_root": str(root),
                    "salt_name": salt["name"],
                    "salt_exists": salt["exists"],
                    "dummy_salt": DUMMY_SALT,
                    "output": str(output_path),
                }
            ),
            encoding="utf-8",
        )
        try:
            completed = subprocess.run(
                [sys.executable, "-c", _DRIVER, str(request_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreflightError("package child process did not complete") from exc
        if completed.returncode:
            raise PreflightError(
                f"package child process exited with status {completed.returncode}"
            )
        try:
            result = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PreflightError("package child process returned no result") from exc
        if not isinstance(result, dict):
            raise PreflightError("package child process returned an invalid result")
        return result


def _request_passed(result):
    return result.get("statusCode") == 200 and result.get("result") is True


def _print_request_check(name, result, out):
    if _request_passed(result):
        out(f"PASS {name}")
        return True
    status = result.get("statusCode")
    if status == 429:
        out(f"FAIL {name}: refused (429); the limiter rejected a normal request")
    elif status != 200:
        out(f"FAIL {name}: status {status}; expected 200")
    else:
        out(f"FAIL {name}: missing JSON-RPC result")
    return False


def run(
    zip_path,
    function_name,
    region="us-east-1",
    profile="default",
    env_json=None,
    salt_exists=None,
    out=print,
):
    try:
        environment, session = _read_environment(
            function_name, region, profile, env_json
        )
        salt = _salt_metadata(environment, session, salt_exists)
        result = _run_package(zip_path, environment, salt)
    except PreflightError as exc:
        out(f"FAIL salt-parameter: {exc}")
        for check in ("initialize", "search", "limiter"):
            out(f"FAIL {check}: not run")
        return 1

    version = result.get("package_version")
    out(f"package version {version if isinstance(version, str) else 'unavailable'}")
    names = ", ".join(sorted(environment)) or "none"
    out(f"environment variable names: {names}")

    initialize = result.get("initialize", {})
    search = result.get("search", {})
    initialize_passed = _request_passed(initialize)
    search_passed = _request_passed(search)
    calls = max(
        (
            value.get("dynamodb_calls", 0)
            for value in (initialize, search)
            if isinstance(value, dict) and isinstance(value.get("dynamodb_calls"), int)
        ),
        default=0,
    )
    direct_salt = environment.get("RATE_LIMIT_IP_SALT")
    has_direct_salt = (
        isinstance(direct_salt, str) and len(direct_salt) >= MIN_SALT_LENGTH
    )

    passed = True
    if salt["name"] is None:
        if has_direct_salt or (initialize_passed and search_passed and calls):
            out("PASS salt-parameter")
        else:
            out("FAIL salt-parameter: no usable salt configured")
            passed = False
    elif not salt["exists"]:
        out("FAIL salt-parameter: named parameter does not exist")
        passed = False
    elif salt["type"] != "SecureString":
        out(
            "FAIL salt-parameter: "
            f"type {salt['type'] or 'unknown'}; expected SecureString"
        )
        passed = False
    else:
        out("PASS salt-parameter")

    passed = _print_request_check("initialize", initialize, out) and passed
    passed = _print_request_check("search", search, out) and passed
    if calls:
        out("PASS limiter")
    else:
        out("FAIL limiter: no DynamoDB admission calls")
        passed = False
    return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--function", required=True)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--env-json", type=Path)
    parser.add_argument("--salt-exists", choices=("yes", "no"))
    args = parser.parse_args(argv)
    return run(
        args.zip,
        args.function,
        region=args.region,
        profile=args.profile,
        env_json=args.env_json,
        salt_exists=args.salt_exists,
    )


if __name__ == "__main__":
    sys.exit(main())
