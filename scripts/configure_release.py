"""Configure the application version and the GitHub repository used by its updater."""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path


def next_release_version(repository: str, base_version: str) -> str:
    url = f"https://api.github.com/repos/{repository}/releases/latest"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AHF-RU-EN-ReleaseBuilder",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return base_version
        raise

    tag = str(release.get("tag_name", "")).strip()
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
    if not match:
        raise RuntimeError(f"Latest release tag {tag!r} is not MAJOR.MINOR.PATCH.")
    major, minor, patch = (int(part) for part in match.groups())
    return f"{major}.{minor}.{patch + 1}"


def replace_assignment(source: str, name: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^{re.escape(name)}\s*=\s*['\"][^'\"]*['\"]\s*$")
    updated, count = pattern.subn(f'{name} = "{value}"', source)
    if count != 1:
        raise RuntimeError(f"Expected exactly one {name} assignment in version.py, found {count}.")
    return updated


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, help="GitHub repository in owner/name form")
    parser.add_argument("--source", required=True, help="Path to the upstream version.py")
    parser.add_argument("--installer-source", required=True, help="Path to installer/AHF-Silumin.iss")
    parser.add_argument("--base-version", default="1.8.40")
    parser.add_argument("--version", help="Use this exact version when reissuing an existing release")
    args = parser.parse_args()

    owner, separator, repository_name = args.repo.partition("/")
    if not separator or not owner or not repository_name or "/" in repository_name:
        raise ValueError(f"Invalid GitHub repository name: {args.repo!r}")

    if args.version:
        version_parts = args.version.split(".")
        if len(version_parts) != 3 or any(not part.isdigit() for part in version_parts):
            raise ValueError("Explicit version must use MAJOR.MINOR.PATCH.")
        version = args.version
    else:
        version = next_release_version(args.repo, args.base_version)
    path = Path(args.source)
    source = path.read_text(encoding="utf-8-sig")
    source = replace_assignment(source, "APP_VERSION", version)
    source = replace_assignment(source, "GITHUB_OWNER", owner)
    source = replace_assignment(source, "GITHUB_REPOSITORY", repository_name)
    path.write_text(source, encoding="utf-8", newline="\n")

    installer_path = Path(args.installer_source)
    installer_source = installer_path.read_text(encoding="utf-8-sig")
    installer_pattern = re.compile(r'(?m)^\s*#define AppVersion "[^"]+"\s*$')
    installer_source, installer_count = installer_pattern.subn(f'#define AppVersion "{version}"', installer_source)
    if installer_count != 1:
        raise RuntimeError(f"Expected exactly one AppVersion directive in installer, found {installer_count}.")
    installer_path.write_text(installer_source, encoding="utf-8", newline="\n")

    github_env = os.environ.get("GITHUB_ENV")
    if github_env:
        with open(github_env, "a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"APP_VERSION={version}\n")
            stream.write(f"RELEASE_TAG=v{version}\n")

    print(f"Configured AHF Control {version}")
    print(f"In-app update channel: {args.repo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
