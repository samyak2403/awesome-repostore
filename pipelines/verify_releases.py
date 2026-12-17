#!/usr/bin/env python3
"""
Verify release dates and APK assets in `catalog/new-releases.json` against GitHub's API.

Usage:
    python pipelines/verify_releases.py
"""

import json
import os
import sys
from pathlib import Path

import requests
from sync_catalog import find_latest_android_release

CATALOG_FILE = Path(__file__).resolve().parent.parent / "catalog" / "new-releases.json"


def check_repo_release(owner: str, repo_name: str, expected_date: str, token: str = "") -> dict:
    """Check the newest stable Android APK release against expected `latestReleaseDate`."""
    headers = {"Accept": "application/vnd.github.v3+json"}
    if token:
        headers["Authorization"] = f"token {token}"

    url = f"https://api.github.com/repos/{owner}/{repo_name}/releases?per_page=30"
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return {"status": "ERROR", "error": f"HTTP {resp.status_code}"}

        stable = [r for r in resp.json() if not r.get("draft") and not r.get("prerelease")]
        found = find_latest_android_release(stable)
        if not found:
            return {"status": "ERROR", "error": "No valid Android APK release found"}

        release, apk_asset = found
        actual_date = release.get("published_at")
        match = actual_date == expected_date
        return {
            "status": "OK" if match else "MISMATCH",
            "expected": expected_date,
            "actual": actual_date,
            "tag": release.get("tag_name"),
            "apk": apk_asset.get("name"),
        }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}


def main() -> int:
    if not CATALOG_FILE.exists():
        print(f"File not found: {CATALOG_FILE}", file=sys.stderr)
        return 1

    token = os.environ.get("GITHUB_TOKEN", "")
    with open(CATALOG_FILE, encoding="utf-8") as f:
        repos = json.load(f).get("repositories", [])

    sample = repos[:10]
    ok = mismatches = errors = 0

    for idx, repo in enumerate(sample, 1):
        full_name = repo["fullName"]
        owner, name = full_name.split("/", 1)
        expected_date = repo.get("latestReleaseDate") or ""
        print(f"[{idx}/{len(sample)}] {full_name}... ", end="", flush=True)

        if not expected_date:
            print("ERROR (missing latestReleaseDate)")
            errors += 1
            continue

        result = check_repo_release(owner, name, expected_date, token=token)
        status = result["status"]
        if status == "OK":
            print(f"OK ({result['tag']} / {result['apk']})")
            ok += 1
        elif status == "MISMATCH":
            print(f"MISMATCH (expected {result['expected']}, got {result['actual']})")
            mismatches += 1
        else:
            print(f"ERROR ({result['error']})")
            errors += 1

    print(f"\nSummary: {len(sample)} checked | {ok} OK | {mismatches} mismatches | {errors} errors")
    return 1 if mismatches > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
