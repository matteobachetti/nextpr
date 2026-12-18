# nextpr

[![CI](https://github.com/matteobachetti/nextpr/actions/workflows/ci.yml/badge.svg)](https://github.com/matteobachetti/nextpr/actions/workflows/ci.yml)

Guess the number your next pull request (GitHub) or merge request (GitLab) will get,
so you can name [towncrier](https://towncrier.readthedocs.io) fragments before opening it.

```bash
pip install nextpr
nextpr                   # -> 206
nextpr -t feature        # -> 206.feature.rst
towncrier create $(nextpr).bugfix.rst
```

Run it inside a git checkout: it uses the `upstream` remote if present (the usual
fork setup), otherwise `origin`. Or pass `--repo URL` / `--remote NAME`.

| Option | Meaning |
| --- | --- |
| `--repo URL` | https or ssh URL of the repository |
| `--remote NAME` | git remote to read the URL from |
| `--forge {github,gitlab}` | for self-hosted hosts without "github"/"gitlab" in the name |
| `--gitlab-kind {mr,issue}` | GitLab numbers MRs and issues separately (default `mr`) |
| `-t TYPE`, `--ext EXT` | print a fragment name `N.TYPE.EXT` (default ext `.rst`) |
| `-v` | show the highest number found for each kind (on stderr) |

## How it works

* **GitHub** (incl. Enterprise): issues, PRs, stacks of PRs and discussions share one
  counter. The result is the highest of the four + 1. A stack takes a number of its own
  when it is created, i.e. when its second PR is added: if the first two PRs are 10
  and 11, the stack is 12 and the third PR is 13. Discussions need a token via GraphQL:
  `GITHUB_TOKEN`/`GH_TOKEN`, or `gh auth token` is used automatically. Without one,
  a warning is printed if the repo has discussions enabled.
* **GitLab** (gitlab.com or self-hosted): highest merge-request `iid` + 1. Set
  `GITLAB_TOKEN` for private projects (and to see confidential issues with
  `--gitlab-kind issue`).

No dependencies beyond the standard library.

## Development

```bash
pip install -e .[test] pre-commit
pre-commit install   # run ruff automatically before each commit
pytest
```

## Releasing

1. Update `__version__` in `src/nextpr/__init__.py` and merge the change.
2. Publish a GitHub release whose tag is `v` followed by that version, e.g. `v0.2.0`.

The release is uploaded to PyPI automatically. If the tag and the version differ,
nothing is uploaded.

## Caveats

It's a best guess: someone can open an issue/PR before you do, and on GitHub
deleted issues or spam PRs removed by staff use up numbers you can't see.
Double-check the fragment name after opening the PR.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
