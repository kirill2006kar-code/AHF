#!/usr/bin/env python3
"""Apply the maintained RU/EN presentation patch without Git worktree EOL ambiguity."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path


HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_lines: list[str] = field(default_factory=list)
    new_lines: list[str] = field(default_factory=list)


@dataclass
class FilePatch:
    old_path: str
    new_path: str
    hunks: list[Hunk] = field(default_factory=list)


def parse_patch(text: str) -> list[FilePatch]:
    lines = text.splitlines()
    patches: list[FilePatch] = []
    index = 0

    while index < len(lines):
        if not lines[index].startswith("--- a/"):
            index += 1
            continue

        old_path = lines[index][6:]
        index += 1
        if index >= len(lines) or not lines[index].startswith("+++ b/"):
            raise ValueError(f"Missing destination file header for {old_path}")
        new_path = lines[index][6:]
        index += 1
        file_patch = FilePatch(old_path, new_path)

        while index < len(lines) and not lines[index].startswith("--- a/"):
            match = HUNK_HEADER.match(lines[index])
            if not match:
                index += 1
                continue

            old_start = int(match.group(1))
            old_count = int(match.group(2) or 1)
            new_start = int(match.group(3))
            new_count = int(match.group(4) or 1)
            index += 1

            hunk = Hunk(old_start, old_count, new_start, new_count)
            old_seen = 0
            new_seen = 0
            last_prefix = ""

            while old_seen < old_count or new_seen < new_count:
                if index >= len(lines):
                    raise ValueError(f"Truncated hunk in {old_path} at line {old_start}")

                line = lines[index]
                if line.startswith("\\ No newline at end of file"):
                    if last_prefix in (" ", "-") and hunk.old_lines:
                        hunk.old_lines[-1] = hunk.old_lines[-1].removesuffix("\n")
                    if last_prefix in (" ", "+") and hunk.new_lines:
                        hunk.new_lines[-1] = hunk.new_lines[-1].removesuffix("\n")
                    index += 1
                    continue

                if not line:
                    raise ValueError(f"Invalid unprefixed blank line in {old_path} hunk {old_start}")

                prefix, body = line[0], line[1:]
                if prefix == " ":
                    hunk.old_lines.append(body + "\n")
                    hunk.new_lines.append(body + "\n")
                    old_seen += 1
                    new_seen += 1
                elif prefix == "-":
                    hunk.old_lines.append(body + "\n")
                    old_seen += 1
                elif prefix == "+":
                    hunk.new_lines.append(body + "\n")
                    new_seen += 1
                else:
                    raise ValueError(
                        f"Unexpected patch line prefix {prefix!r} in {old_path} hunk {old_start}"
                    )
                last_prefix = prefix
                index += 1

            if old_seen != old_count or new_seen != new_count:
                raise ValueError(f"Hunk count mismatch in {old_path} at line {old_start}")
            file_patch.hunks.append(hunk)

        if not file_patch.hunks:
            raise ValueError(f"No hunks found for {old_path}")
        patches.append(file_patch)

    if not patches:
        raise ValueError("The localization patch contains no file changes.")
    return patches


def locate_hunk(source_lines: list[str], expected: int, old_lines: list[str], floor: int) -> int:
    if expected >= floor and source_lines[expected:expected + len(old_lines)] == old_lines:
        return expected

    matches = [
        position
        for position in range(floor, len(source_lines) - len(old_lines) + 1)
        if source_lines[position:position + len(old_lines)] == old_lines
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(f"Patch context not found near original line {expected + 1}")
    raise ValueError(f"Patch context is ambiguous near original line {expected + 1}")


def apply_file_patch(root: Path, patch: FilePatch) -> tuple[str, int]:
    if patch.old_path != patch.new_path:
        raise ValueError(f"Renames are not supported: {patch.old_path} -> {patch.new_path}")

    relative_path = Path(patch.old_path)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"Unsafe patch path: {patch.old_path}")

    target = (root / relative_path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"Patch path escapes source directory: {patch.old_path}")
    if not target.is_file():
        raise FileNotFoundError(f"Upstream file does not exist: {patch.old_path}")

    with target.open("r", encoding="utf-8", newline=None) as source_file:
        source_text = source_file.read()
    source_lines = source_text.splitlines(keepends=True)

    output: list[str] = []
    cursor = 0
    delta = 0

    for hunk in patch.hunks:
        expected_new_start = hunk.old_start + delta
        if hunk.new_start != expected_new_start:
            raise ValueError(
                f"Invalid hunk offset in {patch.old_path}: expected new line "
                f"{expected_new_start}, found {hunk.new_start}"
            )

        expected_position = max(0, hunk.old_start - 1)
        position = locate_hunk(source_lines, expected_position, hunk.old_lines, cursor)
        output.extend(source_lines[cursor:position])
        output.extend(hunk.new_lines)
        cursor = position + len(hunk.old_lines)
        delta += len(hunk.new_lines) - len(hunk.old_lines)

    output.extend(source_lines[cursor:])
    result = "".join(output)

    with target.open("w", encoding="utf-8", newline="\n") as destination:
        destination.write(result)

    return patch.old_path, len(patch.hunks)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Upstream source directory")
    parser.add_argument("--patch", required=True, type=Path, help="Unified localization patch")
    args = parser.parse_args()

    source_root = args.source.resolve()
    if not source_root.is_dir():
        parser.error(f"Source directory does not exist: {source_root}")

    try:
        with args.patch.open("r", encoding="utf-8", newline=None) as patch_file:
            patch_text = patch_file.read()
        patches = parse_patch(patch_text)

        # Validate and prepare every changed file before writing any of them.
        prepared: list[tuple[Path, str, str, int]] = []
        for file_patch in patches:
            relative_path, hunk_count = apply_file_patch_preview(source_root, file_patch)
            target = (source_root / relative_path).resolve()
            prepared.append((target, relative_path, file_patch.old_path, hunk_count))

        for target, relative_path, _display_path, _hunk_count in prepared:
            # Recreate the already validated output from the same patch content.
            file_patch = next(p for p in patches if p.old_path == relative_path)
            apply_file_patch(source_root, file_patch)

        summary = ", ".join(f"{p.old_path} ({len(p.hunks)} hunks)" for p in patches)
        print(f"Applied presentation patch to {len(patches)} files: {summary}")
        return 0
    except Exception as exc:
        print(f"Could not apply presentation patch: {exc}", file=sys.stderr)
        return 1


def apply_file_patch_preview(root: Path, patch: FilePatch) -> tuple[str, str]:
    if patch.old_path != patch.new_path:
        raise ValueError(f"Renames are not supported: {patch.old_path} -> {patch.new_path}")
    relative_path = Path(patch.old_path)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"Unsafe patch path: {patch.old_path}")
    target = (root / relative_path).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise FileNotFoundError(f"Upstream file missing or unsafe: {patch.old_path}")

    with target.open("r", encoding="utf-8", newline=None) as source_file:
        source_lines = source_file.read().splitlines(keepends=True)

    output: list[str] = []
    cursor = 0
    delta = 0
    for hunk in patch.hunks:
        expected_new_start = hunk.old_start + delta
        if hunk.new_start != expected_new_start:
            raise ValueError(
                f"Invalid hunk offset in {patch.old_path}: expected {expected_new_start}, "
                f"found {hunk.new_start}"
            )
        expected_position = max(0, hunk.old_start - 1)
        position = locate_hunk(source_lines, expected_position, hunk.old_lines, cursor)
        output.extend(source_lines[cursor:position])
        output.extend(hunk.new_lines)
        cursor = position + len(hunk.old_lines)
        delta += len(hunk.new_lines) - len(hunk.old_lines)
    output.extend(source_lines[cursor:])
    return patch.old_path, "".join(output)


if __name__ == "__main__":
    raise SystemExit(main())
