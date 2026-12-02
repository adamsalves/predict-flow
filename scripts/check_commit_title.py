#!/usr/bin/env python3
"""Validate a Conventional Commits title without Node (commitlint replacement).

The repository convention (AGENTS.md) requires commit and squash-merge titles
in the form `type(scope?): subject`. This script makes that rule mechanical
for the commit-msg hook and for the CI title check, with no new dependencies
(stdlib only, so it also runs on the host interpreter from pre-commit).

Accepted formats:
- `type(scope?): subject` with type in the allowed set below;
- `Revert "<original subject>"` (the subject `git revert` writes is accepted
  as-is: the original message may predate this gate, and the repo otherwise
  uses `revert:` type subjects).

Rules enforced:
- title is a single non-blank line (an empty or blank first line fails; a
  positional title containing a newline fails);
- subject is required after `type:` / `type(scope):`;
- the subject must not end with a period;
- the title must not contain the WIP/TODO markers (case-insensitive, word
  boundary, so `worktodo` stays valid); the `Revert "<original>"` form is
  exempt from this scan — the original subject is accepted as-is.

Modes:
- positional TITLE: validate the given title (CI / manual use);
- `--file PATH`: read the first line (pre-commit commit-msg stage);
- `--event PATH`: read a GitHub event JSON payload; when it contains
  `pull_request`, validate `pull_request.title`; otherwise validate the HEAD
  commit subject via `git log -1 --format=%s` (push events, and also
  workflow_call / workflow_dispatch, where HEAD is the checked-out commit —
  on main that is the squash-merge commit and it must stay conventional).

Exit codes: 0 valid/skipped, 1 validation failure, 2 usage or environment
error (argparse errors included).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# The types the repository actually uses (AGENTS.md, Conventional Commits).
_ALLOWED_TYPE_NAMES = (
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "perf",
    "test",
    "chore",
    "ci",
    "build",
    "revert",
)
ALLOWED_TYPES = frozenset(_ALLOWED_TYPE_NAMES)

# `type(scope): subject` — scope is optional, subject is required (non-blank).
CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()\r\n]*)\))?: (?P<subject>.+)$"
)

# git revert writes: Revert "<original subject>".
REVERT_RE = re.compile(r'^Revert "(?P<original>.+)"$')

# WIP/TODO markers are rejected as whole words (case-insensitive), so a
# subject word merely containing them (`worktodo`) stays valid.
WIP_RE = re.compile(r"\b(?:WIP|TODO)\b", re.IGNORECASE)


def validate_title(title: str) -> list[str]:
    """Return the list of validation errors for `title` (empty means valid)."""
    errors: list[str] = []
    if "\n" in title:
        errors.append("title must be a single line (no embedded newlines)")
        return errors
    stripped = title.strip()
    if not stripped:
        errors.append("title is empty")
        return errors

    revert_match = REVERT_RE.match(stripped)
    if revert_match is None:
        conventional = CONVENTIONAL_RE.match(stripped)
        if conventional is None:
            errors.append(
                "title must match 'type(scope): subject' with a known type, or the "
                "'Revert \"<original>\"' form produced by git revert"
            )
            return errors
        if conventional.group("type") not in ALLOWED_TYPES:
            errors.append(
                f"unknown type '{conventional.group('type')}' (allowed: "
                f"{', '.join(sorted(ALLOWED_TYPES))})"
            )
            return errors
        scope = conventional.group("scope")
        if scope is not None and not scope:
            errors.append(
                "empty scope: 'type(): subject' must name the scope or omit it"
            )
        subject = conventional.group("subject")
        if subject.endswith("."):
            errors.append("subject must not end with a period")

    # `Revert "<original>"` is accepted as-is (docstring): the original
    # subject may predate this gate, so the WIP/TODO scan applies only to
    # conventional titles.
    if revert_match is None and WIP_RE.search(stripped):
        errors.append("title must not contain the WIP/TODO markers")
    return errors


def _read_file_title(path: str) -> str:
    """Return the first line of the commit message file at `path`."""
    content = Path(path).read_text(encoding="utf-8", errors="replace")
    first_line = content.split("\n", 1)[0].rstrip("\r")
    return first_line


def _git_head_subject() -> str:
    """Return the HEAD commit subject (`git log -1 --format=%s`)."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git log failed: {result.stderr.strip()}")
    return result.stdout.rstrip("\n")


def _event_title(path: str) -> str:
    """Return the title to validate from a GitHub event payload.

    Prefers `pull_request.title`; any other event falls back to the HEAD
    commit subject (`push`, and `workflow_call` where HEAD is the
    squash-merge commit on main).
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("event payload is not a JSON object")
    pull_request = payload.get("pull_request")
    if isinstance(pull_request, dict) and isinstance(pull_request.get("title"), str):
        return str(pull_request["title"])
    return _git_head_subject()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("title", nargs="?", help="commit/PR title to validate")
    parser.add_argument(
        "--file", help="commit message file; the first line is the title"
    )
    parser.add_argument("--event", help="GitHub event JSON path (pull_request or push)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the outcome without failing (exit 0 either way)",
    )
    args = parser.parse_args(argv)

    sources = [
        name
        for name, value in (
            ("title", args.title),
            ("--file", args.file),
            ("--event", args.event),
        )
        if value is not None
    ]
    if len(sources) != 1:
        parser.error("provide exactly one of TITLE, --file or --event")

    try:
        if args.title is not None:
            title = args.title
        elif args.file is not None:
            title = _read_file_title(args.file)
        else:
            assert args.event is not None  # narrowed above
            title = _event_title(args.event)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Commit title check ERROR: {exc}", file=sys.stderr)
        return 2

    errors = validate_title(title)
    if args.dry_run:
        status = "OK" if not errors else "WOULD FAIL"
        print(f"Commit title check (dry-run) {status}: {title!r}")
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 0
    if errors:
        print(f"Commit title check FAILED: {title!r}", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"Commit title OK: {title!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
