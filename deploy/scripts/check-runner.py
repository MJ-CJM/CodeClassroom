#!/usr/bin/env python3
"""Read-only preflight for an operator's already isolated Judge0 endpoint.

This script does not execute student code, set runner_verified, or change config.
Passing API checks is necessary, never proof of sandbox/network isolation.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def main():
    address = os.environ.get("JUDGE0_URL", "").rstrip("/")
    token = os.environ.get("JUDGE0_TOKEN", "")
    parsed = urllib.parse.urlsplit(address)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Set JUDGE0_URL to your isolated runner HTTP(S) origin, without embedded credentials")
    if not token:
        raise ValueError("Set JUDGE0_TOKEN; this check requires authenticated runner access")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", os.environ.get("RUNNER_IMAGE_DIGEST", "")):
        raise ValueError("Record RUNNER_IMAGE_DIGEST=sha256:... from the independently inspected runner image")

    def get(path, authenticated=True):
        request = urllib.request.Request(address + path, headers={"X-Auth-Token": token} if authenticated else {})
        # Do not follow redirects carrying credentials to another origin.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError("Runner response exceeds preflight size limit")
            return json.loads(payload)

    about = get("/about")
    config = get("/config_info")
    if not isinstance(about, dict) or not isinstance(config, dict):
        raise ValueError("Runner about/config responses must be JSON objects")
    failures = []
    version = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\+[A-Za-z0-9.-]+)?", str(about.get("version", "")))
    if not version or tuple(map(int, version.groups())) < (1, 13, 1):
        failures.append("Runner must report a stable release >=1.13.1; this is only a known-CVE minimum")
    try:
        get("/submissions?per_page=1", authenticated=False)
    except urllib.error.HTTPError as exc:
        if exc.code not in {401, 403}:
            failures.append("Unauthenticated submission access must return 401 or 403")
    else:
        failures.append("Unauthenticated submission access was not rejected")
    for flag in ("enable_network", "allow_enable_network"):
        if config.get(flag) is not False:
            failures.append(f"{flag} must be reported as false by /config_info")
    expected_language = int(os.environ.get("JUDGE0_LANGUAGE_ID", "89"))
    languages = get("/languages/all")
    if not isinstance(languages, list) or any(not isinstance(item, dict) for item in languages):
        raise ValueError("Runner languages response must be a JSON object list")
    language = next((item for item in languages if item.get("id") == expected_language), None)
    if not language or language.get("is_archived"):
        failures.append("Configured multi-file language is missing or archived")
    if failures:
        for failure in failures:
            print("FAIL: " + failure, file=sys.stderr)
        return 1
    print("Read-only API preflight passed. Java 17, sandbox isolation and limits remain UNVERIFIED.")
    print("Run the deployment acceptance checklist in docs/deployment.md before enabling the runner.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        # Do not print request headers, credentials, or remote response bodies.
        print(f"Runner preflight failed ({type(exc).__name__}); check endpoint, credentials and configuration.", file=sys.stderr)
        sys.exit(1)
