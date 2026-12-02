"""Tests for the process lints (issue #65, PR E): Conventional Commits title
validation (check_commit_title.py) and PR body rules (check_pr_body.py).

No database and no network: the GitHub API fetch is always stubbed with a
deterministic recording function, and the event payloads are synthetic JSON
files written to tmp_path.
"""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Callable
from pathlib import Path

import check_commit_title
import check_pr_body
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SECTION = "## Critérios de aceite"


def write_event(tmp_path: Path, payload: object) -> str:
    """Write a GitHub event payload to a temp file and return its path."""
    path = tmp_path / "event.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def make_fetch(payload: object) -> Callable[..., object]:
    """Return a deterministic fetch stub recording every issue lookup.

    `payload` may be a (status, payload-dict) tuple, an OSError to raise, or
    any other exception to raise.
    """
    calls: list[int] = []

    def fetch(repo: str, number: int) -> object:
        calls.append(number)
        if isinstance(payload, BaseException):
            raise payload
        if isinstance(payload, tuple):
            return payload
        raise AssertionError(f"unexpected stub payload: {payload!r}")

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


# ---------------------------------------------------------------------------
# Conventional Commits title
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected_ok"),
    [
        ("chore(repo): x", True),
        ("feat: x", True),
        ("feat(scope): x", True),
        ('Revert "feat: x"', True),
        ('Revert "initial commit."', True),
        ("revert: undo the thing", True),
        ("  feat: x", True),
        ("feat: worktodo handler", True),
        ("chore: add the thing", True),
        ("", False),
        ("   ", False),
        ("x", False),
        ("chore: ", False),
        ("chore: x.", False),
        ("chore: WIP x", False),
        ("chore: add TODO later", False),
        ("chore: wip x", False),
        ("wip: x", False),
        ("featx: x", False),
        ("chore(): x", False),
        ("chore:x", False),
        ("feat: two\nlines", False),
        ("feat: x\n", False),
    ],
)
def test_validate_title(title: str, expected_ok: bool) -> None:
    errors = check_commit_title.validate_title(title)
    assert (errors == []) is expected_ok


def test_title_rejections_name_the_rule() -> None:
    """Each rejected title reports the specific rule it breaks."""
    assert any(
        "period" in error for error in check_commit_title.validate_title("chore: x.")
    )
    assert any(
        "WIP/TODO" in error
        for error in check_commit_title.validate_title("chore: WIP x")
    )
    assert any(
        "unknown type" in error
        for error in check_commit_title.validate_title("featx: x")
    )
    assert any(
        "empty scope" in error
        for error in check_commit_title.validate_title("chore(): x")
    )
    assert any(
        "known type" in error
        for error in check_commit_title.validate_title('Revert ""')
    )


def test_revert_with_wip_inside_original_is_accepted() -> None:
    """`git revert` preserves the original subject verbatim (docstring)."""
    assert check_commit_title.validate_title('Revert "feat: fix TODO handling"') == []
    assert check_commit_title.validate_title('Revert "WIP: draft of the gate"') == []


def test_conventional_title_with_wip_is_still_rejected() -> None:
    """The Revert exemption does not leak to conventional titles."""
    errors = check_commit_title.validate_title("chore: WIP x")
    assert any("WIP/TODO" in error for error in errors)


def test_file_mode_reads_first_line(tmp_path: Path) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("chore(repo): ok\n\nbody\n", encoding="utf-8")
    assert check_commit_title.main(["--file", str(message)]) == 0


def test_file_mode_rejects_blank_first_line(tmp_path: Path) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("\n\nchore: ok\n", encoding="utf-8")
    assert check_commit_title.main(["--file", str(message)]) == 1


def test_file_mode_rejects_period(tmp_path: Path) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("chore: x.\n", encoding="utf-8")
    assert check_commit_title.main(["--file", str(message)]) == 1


def test_event_mode_uses_pull_request_title(tmp_path: Path) -> None:
    path = write_event(
        tmp_path, {"action": "opened", "pull_request": {"title": "feat: ok"}}
    )
    assert check_commit_title.main(["--event", path]) == 0


def test_event_mode_rejects_bad_pull_request_title(tmp_path: Path) -> None:
    path = write_event(
        tmp_path, {"action": "opened", "pull_request": {"title": "coisa errada."}}
    )
    assert check_commit_title.main(["--event", path]) == 1


def test_event_mode_falls_back_to_head_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Push/workflow_call payloads have no pull_request: the HEAD subject wins."""
    path = write_event(tmp_path, {"ref": "refs/heads/main", "commits": []})
    monkeypatch.setattr(check_commit_title, "_git_head_subject", lambda: "fix: ok")
    assert check_commit_title.main(["--event", path]) == 0
    monkeypatch.setattr(
        check_commit_title, "_git_head_subject", lambda: "not conventional"
    )
    assert check_commit_title.main(["--event", path]) == 1


def test_event_mode_missing_file_returns_environment_error(tmp_path: Path) -> None:
    assert check_commit_title.main(["--event", str(tmp_path / "nope.json")]) == 2


def test_git_head_subject_smoke() -> None:
    """The real `git log -1 --format=%s` returns the checked-out subject."""
    assert check_commit_title._git_head_subject().strip() != ""


def test_title_source_must_be_unique() -> None:
    with pytest.raises(SystemExit) as excinfo:
        check_commit_title.main(["--file", "a", "--event", "b"])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        check_commit_title.main([])
    assert excinfo.value.code == 2


def test_title_dry_run_reports_without_failing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert check_commit_title.main(["--dry-run", "x"]) == 0
    output = capsys.readouterr().out
    assert "WOULD FAIL" in output


# ---------------------------------------------------------------------------
# PR body rules
# ---------------------------------------------------------------------------


def test_body_requires_the_literal_section() -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [ ] x"}))
    assert check_pr_body.check_body("Closes #65", fetch=fetch, repo="o/r") == 1  # type: ignore[arg-type]
    assert fetch.calls == []  # type: ignore[attr-defined]


def test_section_inside_code_span_does_not_count() -> None:
    fetch = make_fetch((200, {"state": "open", "body": ""}))
    body = "```\n## Critérios de aceite\n```"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 1  # type: ignore[arg-type]


def test_section_heading_is_not_normalized() -> None:
    fetch = make_fetch((200, {"state": "open", "body": ""}))
    assert (
        check_pr_body.check_body("## critérios de aceite", fetch=fetch, repo="o/r") == 1
    )  # type: ignore[arg-type]


def test_body_ok_without_closing_keyword() -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [ ] x"}))
    body = f"{SECTION}\n\n- [x] ok\n\n`Part of #65`"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]
    assert fetch.calls == []  # type: ignore[attr-defined]


def test_body_raw_close_with_open_criteria_fails() -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [ ] critério aberto"}))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 1  # type: ignore[arg-type]
    assert fetch.calls == [65]  # type: ignore[attr-defined]


def test_body_raw_close_without_open_criteria_passes() -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [x] tudo fechado"}))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]


def test_body_closed_issue_passes_even_with_open_criteria() -> None:
    fetch = make_fetch((200, {"state": "closed", "body": "- [ ] aberto"}))
    body = f"{SECTION}\n\nFixes #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]


def test_body_issue_404_passes_with_warning() -> None:
    fetch = make_fetch((404, None))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]


def test_body_issue_http_500_passes_with_warning() -> None:
    fetch = make_fetch((500, None))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]


def test_body_network_error_passes_with_warning() -> None:
    fetch = make_fetch(OSError("boom"))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "closing",
    ["`Closes #65`", "```md\nCloses #65\n```", "```sh\nFixes #65\n```"],
)
def test_body_closing_keyword_in_code_span_is_not_detected(closing: str) -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [ ] aberto"}))
    body = f"{SECTION}\n\n{closing}"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]
    assert fetch.calls == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Closes #65", [65]),
        ("closes #65", [65]),
        ("CLOSES: #65", [65]),
        ("fix #1, Fixes #2", [1, 2]),
        ("Fixes: #3", [3]),
        ("RESOLVED #4 and resolve #5", [4, 5]),
        ("recloses #7", []),
        ("Closes #", []),
        ("issue 65", []),
        ("bypasses #8", []),
        ("unfixes #9", []),
    ],
)
def test_find_raw_close_issues_variants(text: str, expected: list[int]) -> None:
    assert check_pr_body.find_raw_close_issues(text) == expected


def test_dry_run_never_fails_and_never_fetches() -> None:
    fetch = make_fetch((200, {"state": "open", "body": "- [ ] aberto"}))
    assert (
        check_pr_body.check_body(
            f"{SECTION}\n\nCloses #65", fetch=fetch, repo="o/r", dry_run=True
        )
        == 0
    )  # type: ignore[arg-type]
    assert fetch.calls == []  # type: ignore[attr-defined]
    assert (
        check_pr_body.check_body("sem seção", fetch=fetch, repo="o/r", dry_run=True)
        == 0
    )  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("- [ ] aberto", True),
        ("* [ ] aberto", True),
        ("  - [ ] aberto", True),
        ("- [ ]", True),
        ("- [x] fechado", False),
        ("texto - [ ] inline", False),
        ("- []", False),
        ("- [  ] dois espaços", False),
    ],
)
def test_has_open_checkboxes(text: str, expected: bool) -> None:
    assert check_pr_body.has_open_checkboxes(text) is expected


@pytest.mark.parametrize(
    "issue_body",
    [
        "exemplo:\n```\n- [ ] critério\n```",
        "exemplo: `- [ ] critério`",
    ],
)
def test_body_issue_checkbox_inside_code_span_is_ignored(issue_body: str) -> None:
    """A `- [ ]` inside a fence/inline span in the ISSUE is example text."""
    fetch = make_fetch((200, {"state": "open", "body": issue_body}))
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 0  # type: ignore[arg-type]
    assert fetch.calls == [65]  # type: ignore[attr-defined]


def test_body_issue_real_checkbox_after_fence_still_fails() -> None:
    """The issue-body strip is not overzealous: real criteria still count."""
    fetch = make_fetch(
        (200, {"state": "open", "body": "```md\nexemplo\n```\n\n- [ ] critério real"})
    )
    body = f"{SECTION}\n\nCloses #65"
    assert check_pr_body.check_body(body, fetch=fetch, repo="o/r") == 1  # type: ignore[arg-type]


def test_strip_code_spans_removes_fences_and_inline() -> None:
    text = (
        "antes `Closes #1` meio\n```py\nCloses #2\n```\n"
        "depois `x` fim\n```aberto\nCloses #3"
    )
    stripped = check_pr_body.strip_code_spans(text)
    assert "Closes #1" not in stripped
    assert "Closes #2" not in stripped
    assert "Closes #3" not in stripped  # unterminated fence runs to the end
    assert "antes  meio" in stripped
    assert "depois  fim" in stripped


def test_main_local_body_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body_file = tmp_path / "body.md"
    body_file.write_text(f"{SECTION}\n\n`Part of #65`", encoding="utf-8")
    assert (
        check_pr_body.main(
            ["--body-file", str(body_file), "--title", "chore(ci): lint do corpo de PR"]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "chore(ci): lint do corpo de PR" in output


def test_main_event_without_pull_request_skips(tmp_path: Path) -> None:
    path = write_event(tmp_path, {"action": "workflow_dispatch"})
    assert check_pr_body.main(["--event", path]) == 0


def test_main_event_extracts_pull_request_body(tmp_path: Path) -> None:
    path = write_event(
        tmp_path, {"pull_request": {"title": "feat: x", "body": "sem seção"}}
    )
    assert check_pr_body.main(["--event", path]) == 1


def test_main_event_echoes_pull_request_title(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_event(
        tmp_path, {"pull_request": {"title": "feat: x", "body": f"{SECTION}"}}
    )
    assert check_pr_body.main(["--event", path]) == 0
    assert "feat: x" in capsys.readouterr().out


def test_main_event_body_none_becomes_empty(tmp_path: Path) -> None:
    path = write_event(tmp_path, {"pull_request": {"title": "feat: x", "body": None}})
    assert check_pr_body.main(["--event", path]) == 1


def test_main_source_must_be_unique() -> None:
    with pytest.raises(SystemExit) as excinfo:
        check_pr_body.main(["--body", "a", "--event", "b"])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        check_pr_body.main([])
    assert excinfo.value.code == 2


def test_main_without_repository_fails_when_closing_keyword_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_event(
        tmp_path,
        {"pull_request": {"title": "feat: x", "body": f"{SECTION}\n\nCloses #65"}},
    )
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert check_pr_body.main(["--event", path]) == 2


def test_fetch_issue_builds_url_and_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"state": "open", "body": "- [x] ok"}).encode("utf-8")

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        return FakeResponse()

    monkeypatch.setattr(check_pr_body.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    status, payload = check_pr_body.fetch_issue("adamsalves/predict-flow", 65)
    assert status == 200
    assert (
        captured["url"]
        == "https://api.github.com/repos/adamsalves/predict-flow/issues/65"
    )
    assert captured["auth"] is None
    assert isinstance(payload, dict) and payload["state"] == "open"


def test_fetch_issue_uses_gh_token_and_api_url(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b"{}"

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        return FakeResponse()

    monkeypatch.setattr(check_pr_body.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("GH_TOKEN", "t0ken")
    monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example/api/v3/")
    status, payload = check_pr_body.fetch_issue("o/r", 1)
    assert status == 200
    assert captured["url"] == "https://ghe.example/api/v3/repos/o/r/issues/1"
    assert captured["auth"] == "Bearer t0ken"
    assert isinstance(payload, dict)


def test_fetch_issue_maps_http_error_to_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)  # type: ignore[arg-type]

    monkeypatch.setattr(check_pr_body.urllib.request, "urlopen", fake_urlopen)
    status, payload = check_pr_body.fetch_issue("o/r", 404)
    assert status == 404
    assert payload is None


def test_fetch_issue_unparsable_body_is_unusable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return b"not json"

    monkeypatch.setattr(
        check_pr_body.urllib.request, "urlopen", lambda request, timeout: FakeResponse()
    )
    status, payload = check_pr_body.fetch_issue("o/r", 1)
    assert status == 200
    assert payload is None
