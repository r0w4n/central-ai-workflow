#!/usr/bin/env python3
"""Read Central model variables with a narrowly scoped GitHub App token."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


OWNER = "r0w4n"
REPOSITORY = "central-ai-workflow"
VARIABLES = {
    "CENTRAL_AI_MODEL": "central_model",
    "CENTRAL_AI_REVIEW_MODEL": "central_review_model",
    "CENTRAL_AI_ESCALATION_MODEL": "central_escalation_model",
}


def b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def request_json(url: str, *, token: str, method: str = "GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        payload = error.read().decode("utf-8", "replace")
        if error.code == 404:
            return 404, {}
        raise RuntimeError(f"GitHub API {method} {url} failed ({error.code}): {payload}") from error
    except (OSError, URLError) as error:
        raise RuntimeError(f"GitHub API {method} {url} failed: {error}") from error


def app_jwt(app_id: str, private_key: str) -> str:
    now = int(time.time())
    header = b64url(b'{"alg":"RS256","typ":"JWT"}')
    claims = b64url(json.dumps({"iat": now - 30, "exp": now + 540, "iss": app_id},
                               separators=(",", ":")).encode())
    message = f"{header}.{claims}".encode()
    with tempfile.TemporaryDirectory() as directory:
        key_path = Path(directory) / "app.pem"
        key_path.write_text(private_key)
        key_path.chmod(0o600)
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
            input=message, capture_output=True, check=True,
        ).stdout
    return f"{header}.{claims}.{b64url(signature)}"


def main() -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        raise RuntimeError("GITHUB_OUTPUT is required")
    values = {key: "" for key in VARIABLES.values()}
    status = "available"
    warning = ""
    central_app_id = os.environ.get("CENTRAL_MODEL_APP_ID", "")
    central_private_key = os.environ.get("CENTRAL_MODEL_APP_PRIVATE_KEY", "")
    if bool(central_app_id) != bool(central_private_key):
        raise RuntimeError(
            "CENTRAL_MODEL_APP_ID and CENTRAL_MODEL_APP_PRIVATE_KEY must be provided together"
        )
    if central_app_id:
        app_id, private_key = central_app_id, central_private_key
    else:
        # Keep existing callers working without a new secret migration. The
        # publication App must also be installed on Central with Variables: read.
        app_id = os.environ.get("APP_ID", "")
        private_key = os.environ.get("APP_PRIVATE_KEY", "")
    if bool(app_id) != bool(private_key):
        raise RuntimeError("APP_ID and APP_PRIVATE_KEY must be provided together")
    if not app_id:
        # The variable read cannot run without an App installation token. Never
        # hide that wiring gap: callers must fail loudly or publish this warning.
        status = "unavailable"
        warning = (
            "Central model variables were not read because no GitHub App credentials "
            "were supplied (missing CENTRAL_MODEL_APP_ID/CENTRAL_MODEL_APP_PRIVATE_KEY "
            "and APP_ID/APP_PRIVATE_KEY). The configured default model is used instead "
            "of CENTRAL_AI_MODEL, CENTRAL_AI_REVIEW_MODEL or CENTRAL_AI_ESCALATION_MODEL."
        )
    if app_id:
        api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        jwt = app_jwt(app_id, private_key)
        _, installation = request_json(
            f"{api}/repos/{OWNER}/{REPOSITORY}/installation", token=jwt
        )
        installation_id = installation.get("id")
        if not isinstance(installation_id, int):
            raise RuntimeError("Central repository App installation response has no numeric id")
        _, minted = request_json(
            f"{api}/app/installations/{installation_id}/access_tokens",
            token=jwt,
            method="POST",
            body={"repositories": [REPOSITORY],
                  "permissions": {"actions_variables": "read"}},
        )
        permissions = minted.get("permissions", {})
        if permissions.get("actions_variables") != "read":
            raise RuntimeError("Minted App token lacks actions_variables: read")
        if set(permissions) - {"actions_variables", "metadata"} or any(
            value != "read" for value in permissions.values()
        ):
            raise RuntimeError("Minted Central variable token has unexpected permissions")
        token = minted.get("token")
        if not isinstance(token, str) or not token:
            raise RuntimeError("GitHub did not return an installation token")
        for variable, output_name in VARIABLES.items():
            http_status, result = request_json(
                f"{api}/repos/{OWNER}/{REPOSITORY}/actions/variables/{variable}",
                token=token,
            )
            if http_status == 404:
                continue
            value = result.get("value", "")
            if not isinstance(value, str) or "\n" in value or "\r" in value:
                raise RuntimeError(f"{variable} is not a valid single-line value")
            values[output_name] = value
    with open(output, "a", encoding="utf-8") as stream:
        for name, value in values.items():
            stream.write(f"{name}={value}\n")
        stream.write(f"central_models_status={status}\n")
        stream.write(f"central_models_warning={warning}\n")
    if warning:
        print(f"::warning::{warning}", file=os.sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError) as error:
        print(f"::error::Central model-variable read failed: {error}", file=os.sys.stderr)
        raise SystemExit(1)
