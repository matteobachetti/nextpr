import pytest

from nextpr import cli


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://github.com/StingraySoftware/HENDRICS.git",
            ("github.com", "StingraySoftware/HENDRICS"),
        ),
        (
            "https://github.com/StingraySoftware/HENDRICS/",
            ("github.com", "StingraySoftware/HENDRICS"),
        ),
        (
            "git@github.com:StingraySoftware/HENDRICS.git",
            ("github.com", "StingraySoftware/HENDRICS"),
        ),
        (
            "ssh://git@gitlab.example.org:2222/group/sub/proj.git",
            ("gitlab.example.org", "group/sub/proj"),
        ),
        (
            "https://gitlab.com/group/proj/-/merge_requests",
            ("gitlab.com", "group/proj"),
        ),
        ("github.com:owner/repo", ("github.com", "owner/repo")),
    ],
)
def test_parse_remote_url(url, expected):
    """Remote URLs in https, ssh and scp-like forms give the right host and repo path."""
    assert cli.parse_remote_url(url) == expected


@pytest.mark.parametrize("url", ["not a url", "https://github.com/onlyowner"])
def test_parse_remote_url_bad(url):
    """Unparseable URLs, or URLs without owner/repo, raise a clear error."""
    with pytest.raises(cli.NextPRError):
        cli.parse_remote_url(url)


def test_guess_forge():
    """Host names containing github/gitlab are recognized; unknown hosts return None."""
    assert cli.guess_forge("github.com") == "github"
    assert cli.guess_forge("gitlab.inaf.it") == "gitlab"
    assert cli.guess_forge("git.example.org") is None


def fake_request(responses):
    """Build a stand-in for the HTTP call, returning canned JSON by URL fragment."""

    def _request(url, headers, data=None):
        for key, value in responses.items():
            if key in url:
                return value
        raise AssertionError(f"unexpected URL {url}")

    return _request


def test_github_without_token(monkeypatch):
    """Without a token, the next number is max(issue, PR) + 1, with a warning if discussions exist."""
    monkeypatch.setattr(cli, "github_token", lambda host: None)
    monkeypatch.setattr(
        cli,
        "_request",
        fake_request(
            {
                "/issues?": [
                    {"number": 41},
                    {"number": 40, "pull_request": {}},
                    {"number": 39},
                ],
                "/stacks?": [],
                "/repos/o/r": {"has_discussions": True},
            }
        ),
    )
    number, counts, notes = cli.next_number("github", "github.com", "o/r")
    assert number == 42
    assert counts == {"issues": 41, "pulls": 40, "stacks": 0}
    assert len(notes) == 1 and "Discussions" in notes[0]


def test_github_with_discussions(monkeypatch):
    """With a token, discussion numbers (which share the counter) are included."""
    monkeypatch.setattr(cli, "github_token", lambda host: "tok")
    monkeypatch.setattr(
        cli,
        "_request",
        fake_request(
            {
                "/issues?": [{"number": 10, "pull_request": {}}],
                "/stacks?": [],
                "/graphql": {
                    "data": {
                        "repository": {
                            "hasDiscussionsEnabled": True,
                            "discussions": {"nodes": [{"number": 12}]},
                        }
                    }
                },
            }
        ),
    )
    number, _, notes = cli.next_number("github", "github.com", "o/r")
    assert number == 13
    assert notes == []


def test_github_with_stacks(monkeypatch):
    """Stacks of pull requests share the counter, but only appear in their own list."""
    monkeypatch.setattr(cli, "github_token", lambda host: None)
    responses = {
        "/issues?": [{"number": 1095, "pull_request": {}}],
        "/stacks?": [{"number": 1096}, {"number": 1070}],
        "/repos/o/r": {"has_discussions": False},
    }
    monkeypatch.setattr(cli, "_request", fake_request(responses))
    number, counts, notes = cli.next_number("github", "github.com", "o/r")
    assert number == 1097
    assert counts["stacks"] == 1096
    assert notes == []


@pytest.mark.parametrize("code, n_notes", [(404, 0), (403, 1)])
def test_github_stacks_unavailable(monkeypatch, code, n_notes):
    """Servers without stacks (404) are fine; other failures give a warning, not an error."""
    monkeypatch.setattr(cli, "github_token", lambda host: None)

    def _request(url, headers, data=None):
        if "/stacks?" in url:
            raise cli.NextPRError("no stacks", code=code)
        return [{"number": 5}] if "/issues?" in url else {}

    monkeypatch.setattr(cli, "_request", _request)
    number, _, notes = cli.next_number("github", "github.com", "o/r")
    assert number == 6
    assert len(notes) == n_notes


def test_github_enterprise_api_base(monkeypatch):
    """Self-hosted GitHub Enterprise hosts use the /api/v3 API address."""
    seen = []
    monkeypatch.setattr(cli, "github_token", lambda host: None)

    def _request(url, headers, data=None):
        seen.append(url)
        return [] if "/issues?" in url else {}

    monkeypatch.setattr(cli, "_request", _request)
    number, _, _ = cli.next_number("github", "github.corp.com", "o/r")
    assert number == 1
    assert all(u.startswith("https://github.corp.com/api/v3/") for u in seen)


def test_gitlab_mr_and_issue(monkeypatch):
    """GitLab merge requests and issues are counted separately, on nested-group projects."""
    monkeypatch.setattr(cli, "gitlab_token", lambda: None)
    monkeypatch.setattr(
        cli,
        "_request",
        fake_request(
            {
                "projects/group%2Fsub%2Fproj/merge_requests": [{"iid": 7}, {"iid": 6}],
                "projects/group%2Fsub%2Fproj/issues": [{"iid": 30}],
            }
        ),
    )
    number, _, notes = cli.next_number("gitlab", "gitlab.com", "group/sub/proj")
    assert (number, notes) == (8, [])
    number, _, notes = cli.next_number(
        "gitlab", "gitlab.com", "group/sub/proj", "issue"
    )
    assert number == 31 and len(notes) == 1


def test_main_fragment(monkeypatch, capsys):
    """The -t/--ext options print a towncrier fragment file name."""
    monkeypatch.setattr(cli, "next_number", lambda *a: (123, {"pulls": 122}, []))
    assert cli.main(["--repo", "https://github.com/o/r", "-t", "feature"]) == 0
    assert capsys.readouterr().out == "123.feature.rst\n"
    assert (
        cli.main(["--repo", "https://github.com/o/r", "-t", "bugfix", "--ext", "md"])
        == 0
    )
    assert capsys.readouterr().out == "123.bugfix.md\n"


def test_main_unknown_host(capsys):
    """An unrecognized host fails and suggests the --forge option."""
    assert cli.main(["--repo", "https://git.example.org/o/r"]) == 1
    assert "--forge" in capsys.readouterr().err
