"""Command-line tool printing the next available PR/MR number of a repository.

GitHub: issues, pull requests, stacks of pull requests and discussions share one
counter, so the next PR number is the highest of the four plus one.

GitLab: merge requests and issues have separate counters (``!N`` vs ``#N``);
by default the next merge request number is reported.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

PAGE_SIZE = 20
TIMEOUT = 20


class NextPRError(Exception):
    """An expected failure. ``code`` is the HTTP status, if there is one."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- remotes


def parse_remote_url(url):
    """Return ``(host, path)`` from a git remote URL.

    Supports ``https://host/owner/repo(.git)``, ``ssh://git@host[:port]/owner/repo``
    and scp-like ``git@host:owner/repo.git``. ``path`` may contain GitLab subgroups.
    """
    url = url.strip()
    if "://" in url:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        path = parsed.path
    else:
        m = re.match(r"^(?:[^@/]+@)?([^:/]+):(.+)$", url)
        if not m:
            raise NextPRError(f"Cannot parse remote URL: {url!r}")
        host, path = m.groups()
    path = path.strip("/")
    path = path.removesuffix(".git")
    # Drop GitLab UI suffixes such as /-/merge_requests
    path = path.split("/-/")[0]
    if not host or path.count("/") < 1:
        raise NextPRError(f"Cannot parse remote URL: {url!r}")
    return host.lower(), path


def guess_forge(host):
    if "github" in host:
        return "github"
    if "gitlab" in host:
        return "gitlab"
    return None


def _git(*args):
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise NextPRError(f"git {' '.join(args)} failed: {exc}") from exc
    return out.stdout.strip()


def remote_url(remote=None):
    """URL of ``remote``; by default ``upstream`` if it exists, else ``origin``."""
    if remote is None:
        remotes = _git("remote").split()
        if not remotes:
            raise NextPRError("This git repository has no remotes; use --repo.")
        remote = next((r for r in ("upstream", "origin") if r in remotes), remotes[0])
    return _git("remote", "get-url", remote)


# ---------------------------------------------------------------- HTTP


def _request(url, headers, data=None):
    req = urllib.request.Request(url, headers=headers, data=data)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:300]
        hint = ""
        if exc.code in (401, 403, 404):
            hint = " (private repo, wrong path, or rate limit? try setting a token)"
        raise NextPRError(
            f"HTTP {exc.code} for {url}{hint}: {body}", code=exc.code
        ) from exc
    except urllib.error.URLError as exc:
        raise NextPRError(f"Cannot reach {url}: {exc.reason}") from exc


def _max_number(items, key):
    return max((int(item[key]) for item in items), default=0)


# ---------------------------------------------------------------- GitHub


def github_token(host):
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    if shutil.which("gh"):
        try:
            out = subprocess.run(
                ["gh", "auth", "token", "--hostname", host],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def github_numbers(host, path, token=None):
    """Return ``(counts, notes)``: highest known number per kind and warnings."""
    if host == "github.com":
        api, graphql = "https://api.github.com", "https://api.github.com/graphql"
    else:  # GitHub Enterprise Server
        api, graphql = f"https://{host}/api/v3", f"https://{host}/api/graphql"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"nextpr/{__version__}",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    owner, _, repo = path.partition("/")
    notes = []
    counts = {}

    # The issues endpoint returns both issues and pull requests.
    items = _request(
        f"{api}/repos/{owner}/{repo}/issues?state=all&sort=created"
        f"&direction=desc&per_page={PAGE_SIZE}",
        headers,
    )
    counts["issues"] = _max_number(
        [i for i in items if "pull_request" not in i], "number"
    )
    counts["pulls"] = _max_number([i for i in items if "pull_request" in i], "number")

    # A stack of pull requests takes a number when it is created, but it is only
    # visible in its own list.
    try:
        stacks = _request(
            f"{api}/repos/{owner}/{repo}/stacks?per_page={PAGE_SIZE}", headers
        )
        counts["stacks"] = _max_number(stacks, "number")
    except NextPRError as exc:
        if exc.code != 404:  # 404: this server does not support stacks
            notes.append(f"Could not check stacks; the number may be too low. {exc}")

    # Discussions share the counter but are only reachable via GraphQL (auth required).
    if token:
        query = (
            "query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){"
            "discussions(first:$n,"
            "orderBy:{field:CREATED_AT,direction:DESC}){nodes{number}}}}"
        )
        payload = json.dumps(
            {"query": query, "variables": {"o": owner, "r": repo, "n": PAGE_SIZE}}
        ).encode()
        result = _request(
            graphql, {**headers, "Content-Type": "application/json"}, payload
        )
        repo_data = (result.get("data") or {}).get("repository")
        if repo_data is None:
            notes.append(f"Could not query discussions: {result.get('errors')}")
        else:
            counts["discussions"] = _max_number(
                repo_data["discussions"]["nodes"], "number"
            )
    else:
        info = _request(f"{api}/repos/{owner}/{repo}", headers)
        if info.get("has_discussions"):
            notes.append(
                "Discussions are enabled but can't be checked without a token "
                "(set GITHUB_TOKEN or log in with `gh auth login`); "
                "the number may be too low."
            )
    return counts, notes


# ---------------------------------------------------------------- GitLab


def gitlab_token():
    for var in ("GITLAB_TOKEN", "GL_TOKEN", "GITLAB_PRIVATE_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    return None


def gitlab_numbers(host, path, token=None, kinds=("merge_requests", "issues")):
    headers = {"User-Agent": f"nextpr/{__version__}"}
    if token:
        headers["PRIVATE-TOKEN"] = token
    project = urllib.parse.quote(path, safe="")
    base = f"https://{host}/api/v4/projects/{project}"
    counts = {}
    for kind in kinds:
        items = _request(
            f"{base}/{kind}?state=all&scope=all&order_by=created_at&sort=desc"
            f"&per_page={PAGE_SIZE}",
            headers,
        )
        counts[kind] = _max_number(items, "iid")
    notes = []
    if not token and "issues" in kinds:
        notes.append(
            "No GitLab token (GITLAB_TOKEN): confidential issues are invisible, "
            "so the issue count may be too low."
        )
    return counts, notes


# ---------------------------------------------------------------- main


def next_number(forge, host, path, gitlab_kind="mr"):
    """Return ``(number, counts, notes)``."""
    if forge == "github":
        counts, notes = github_numbers(host, path, github_token(host))
        return max(counts.values()) + 1, counts, notes

    key = {"mr": "merge_requests", "issue": "issues"}[gitlab_kind]
    counts, notes = gitlab_numbers(host, path, gitlab_token(), kinds=(key,))
    return counts[key] + 1, counts, notes


def build_parser():
    p = argparse.ArgumentParser(
        prog="nextpr",
        description=(
            "Print the number the next pull request (GitHub) or merge request "
            "(GitLab) will most likely get. Handy for towncrier fragments: "
            "towncrier create $(nextpr).feature.rst"
        ),
    )
    p.add_argument(
        "--repo",
        help="Repository URL (https/ssh). Default: the 'upstream' remote, "
        "else 'origin', of the git repository in the current directory.",
    )
    p.add_argument("--remote", help="Name of the git remote to use.")
    p.add_argument(
        "--forge",
        choices=("github", "gitlab"),
        help="Force forge type (needed for self-hosted instances whose host "
        "name contains neither 'github' nor 'gitlab').",
    )
    p.add_argument(
        "--gitlab-kind",
        choices=("mr", "issue"),
        default="mr",
        help="On GitLab, MRs and issues are numbered separately. Default: mr.",
    )
    p.add_argument(
        "-t",
        "--type",
        metavar="TYPE",
        help="Print a towncrier fragment name, e.g. '-t feature' -> 123.feature.rst",
    )
    p.add_argument(
        "--ext",
        default=".rst",
        help="Fragment extension used with --type (default: .rst; '' for none).",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show the highest number found for each kind.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        url = args.repo or remote_url(args.remote)
        host, path = parse_remote_url(url)
        forge = args.forge or guess_forge(host)
        if forge is None:
            raise NextPRError(
                f"Cannot tell whether {host} is GitHub or GitLab; use --forge."
            )
        number, counts, notes = next_number(forge, host, path, args.gitlab_kind)
    except NextPRError as exc:
        print(f"nextpr: error: {exc}", file=sys.stderr)
        return 1

    for note in notes:
        print(f"nextpr: warning: {note}", file=sys.stderr)
    if args.verbose:
        print(f"{forge}: {host}/{path}", file=sys.stderr)
        for kind, value in counts.items():
            print(f"  highest {kind}: {value}", file=sys.stderr)

    if args.type:
        ext = args.ext if not args.ext or args.ext.startswith(".") else "." + args.ext
        print(f"{number}.{args.type}{ext}")
    else:
        print(number)
    return 0


if __name__ == "__main__":
    sys.exit(main())
