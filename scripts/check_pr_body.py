#!/usr/bin/env python3
"""Lint the pull-request body: acceptance-criteria section and raw closing
keywords (mechanizes the incident #57 rule).

The repository PR template requires a literal `## Critérios de aceite`
section, and issue #57 showed a partial PR closing its whole issue because
the body contained a raw `Closes #N` outside a code span. This script turns
both rules into a deterministic gate:

- the body must contain the literal section heading `## Critérios de aceite`
  (the template heading; no case/spacing variants are accepted);
- when the body contains a closing keyword (`close(s|d)`, `fix(es|ed)`,
  `resolve(s|d)`, optionally `:` before `#N`) OUTSIDE code spans, the script
  fetches each referenced issue from the GitHub API (stdlib `urllib`, token
  from `GH_TOKEN`/`GITHUB_TOKEN`) and fails when the issue body still has any
  unchecked `- [ ]` checkbox outside code spans. It passes with a warning
  when the issue has no open criteria (a legitimate closing PR), when the
  issue is already closed, or when the issue cannot be verified at all
  (404, other HTTP statuses, network errors) — unverifiable outcomes never
  block the PR, the warning stays in the log. A missing `GITHUB_REPOSITORY`
  still fails (deterministic environment error, not a transient one).

Code spans are removed before the keyword scan (inline `` ` `` spans and
fenced blocks): `Closes #N` inside backticks is the consented template-gate
pattern for partial PRs of a multi-PR issue (incident #57 lesson) and must
not trigger the check. The same stripped view feeds the section check, so a
section hidden inside a code span does not count either. The fetched issue
body is scanned for checkboxes under the same stripped view: an unchecked
`- [ ]` inside a fence or inline span in the issue is template/example
text, not open criteria.

Modes:
- `--event PATH`: read a GitHub `pull_request` event JSON payload and lint
  `pull_request.body`; events without a pull_request (workflow_dispatch)
  are skipped with a warning, exit 0. Requires `GITHUB_REPOSITORY` when a
  raw closing keyword is found.
- `--body TEXT` / `--body-file PATH`: lint an explicit body without an event
  payload (local tests). `--title TEXT` is accepted as run context echoed in
  the report only — title rules are enforced by check_commit_title.py, and
  duplicating them here would create a second weaker validator.
- `--dry-run`: run every check except the GitHub API lookups (reported, not
  performed) and always exit 0, printing what would fail.

Exit codes: 0 valid/skipped/dry-run, 1 validation failure, 2 usage or
environment error (argparse errors included).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

# The literal heading from .github/pull_request_template.md — intentionally
# not normalized (the template is fixed and every existing PR uses it).
SECTION_HEADING = "## Critérios de aceite"

# Fenced code blocks: a terminated fence strips to its closing fence; an
# unterminated fence runs to the end of the body (same as GitHub rendering).
FENCED_RE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
# Inline code spans: single-backtick, non-empty, no newline inside.
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")

# Closing keywords GitHub honors, case-insensitive, with an optional colon:
# close/closes/closed, fix/fixes/fixed, resolve/resolves/resolved.
CLOSING_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd]|es)?|resolve[sd]?)\b\s*:?\s*#(?P<issue>\d+)",
    re.IGNORECASE,
)

# Unchecked task-list checkbox: `- [ ]` (GitHub accepts `-`, `*`, `+`).
OPEN_CHECKBOX_RE = re.compile(r"(?m)^\s*[-*+] \[ \]")

DEFAULT_API_URL = "https://api.github.com"
REQUEST_TIMEOUT_SECONDS = 10.0

# Fetch function injected by tests (no test touches the real network).
FetchIssueFn = Callable[[str, int], tuple[int, dict[str, object] | None]]


def strip_code_spans(text: str) -> str:
    """Return `text` with fenced blocks and inline code spans removed."""
    without_fences = FENCED_RE.sub("", text)
    return INLINE_CODE_RE.sub("", without_fences)


def find_raw_close_issues(text: str) -> list[int]:
    """Return the issue numbers referenced by closing keywords in `text`."""
    return [int(match.group("issue")) for match in CLOSING_RE.finditer(text)]


def has_open_checkboxes(body: str) -> bool:
    """Return True when `body` still contains an unchecked `- [ ]` item."""
    return OPEN_CHECKBOX_RE.search(body) is not None


def fetch_issue(repo: str, number: int) -> tuple[int, dict[str, object] | None]:
    """Fetch one issue from the GitHub API; never raise for HTTP statuses.

    Returns (http_status, payload). The payload is None when the response is
    unusable (not found, empty body). Network failures raise OSError/URLError
    and are handled by the caller (warning + pass — an unverifiable issue
    never blocks the PR). Authentication uses GH_TOKEN or GITHUB_TOKEN when
    present; the repo base URL comes from GITHUB_API_URL when set (GitHub
    Enterprise), else api.github.com.
    """
    api_url = _env("GITHUB_API_URL", DEFAULT_API_URL).rstrip("/")
    url = f"{api_url}/repos/{repo}/issues/{number}"
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json"}
    )
    token = _env("GH_TOKEN", None) or _env("GITHUB_TOKEN", None)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except ValueError:
        # 200 with a body we cannot parse — treat the response as unusable.
        return 200, None
    if not isinstance(payload, dict):
        return 200, None
    return 200, payload


def _env(name: str, default: str | None) -> str | None:
    value = os.environ.get(name)
    return value if value is not None else default


def check_body(
    body: str,
    *,
    fetch: FetchIssueFn,
    repo: str | None,
    dry_run: bool = False,
) -> int:
    """Run every body check and return the process exit code."""
    canonical = strip_code_spans(body)
    if SECTION_HEADING not in canonical:
        print(
            "PR body check FAILED: required section "
            f"{SECTION_HEADING!r} not found in the PR body (repo template).",
            file=sys.stderr,
        )
        return 0 if dry_run else 1

    issues = find_raw_close_issues(canonical)
    if not issues:
        print(
            "PR body OK: acceptance-criteria section present, no raw closing keyword."
        )
        return 0
    if dry_run:
        print(
            f"DRY-RUN: would verify closing keywords against issues {issues} "
            "via the GitHub API (no request made)."
        )
        return 0
    if repo is None:
        print(
            "PR body check FAILED: GITHUB_REPOSITORY is not set, so issues "
            f"{issues} cannot be verified (refusing to pass silently).",
            file=sys.stderr,
        )
        return 2

    failures: list[str] = []
    for number in issues:
        try:
            status, payload = fetch(repo, number)
        except OSError as exc:
            print(
                f"PR body WARNING: issue #{number} could not be fetched "
                f"({exc}); treating as pass.",
                file=sys.stderr,
            )
            continue
        if status != 200 or payload is None:
            print(
                f"PR body WARNING: issue #{number} not fetchable "
                f"(HTTP {status}); treating as pass.",
                file=sys.stderr,
            )
            continue
        state = str(payload.get("state", ""))
        issue_body = payload.get("body")
        if state == "closed":
            print(
                f"PR body WARNING: issue #{number} is already closed; "
                "treating as pass.",
                file=sys.stderr,
            )
            continue
        if not isinstance(issue_body, str):
            issue_body = ""
        if has_open_checkboxes(strip_code_spans(issue_body)):
            failures.append(
                f"issue #{number} is open and its body still has unchecked "
                "'- [ ]' criteria: a raw closing keyword here would close the "
                "whole issue prematurely (incident #57)."
            )
    if failures:
        print("PR body check FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(
        f"PR body OK: acceptance-criteria section present; closing keyword "
        f"issues {issues} have no open criteria."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", help="GitHub event JSON path (pull_request)")
    parser.add_argument("--body", help="explicit PR body to lint (local tests)")
    parser.add_argument(
        "--body-file", help="file with the PR body to lint (local tests)"
    )
    parser.add_argument(
        "--title",
        help="optional run context echoed in the report; title rules live in "
        "check_commit_title.py",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would fail and exit 0 (skips GitHub API lookups)",
    )
    args = parser.parse_args(argv)

    sources = [
        name
        for name, value in (
            ("event", args.event),
            ("body", args.body),
            ("body-file", args.body_file),
        )
        if value is not None
    ]
    if len(sources) != 1:
        parser.error("provide exactly one of --event, --body or --body-file")

    try:
        if args.body is not None:
            body = args.body
        elif args.body_file is not None:
            body = Path(args.body_file).read_text(encoding="utf-8")
        else:
            assert args.event is not None  # narrowed above
            payload = json.loads(Path(args.event).read_text(encoding="utf-8"))
            pull_request = (
                payload.get("pull_request") if isinstance(payload, dict) else None
            )
            if not isinstance(pull_request, dict):
                print(
                    "PR body check SKIPPED: event payload has no pull_request "
                    "(nothing to lint)."
                )
                return 0
            event_title = pull_request.get("title")
            raw_body = pull_request.get("body")
            body = raw_body if isinstance(raw_body, str) else ""
            if args.title is None and isinstance(event_title, str):
                args.title = event_title
    except (OSError, ValueError) as exc:
        print(f"PR body check ERROR: {exc}", file=sys.stderr)
        return 2

    repo = _env("GITHUB_REPOSITORY", None)
    if args.title:
        print(f"PR: {args.title!r}")
    return check_body(body, fetch=fetch_issue, repo=repo, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
