---
permalink: /contributing.html
---

# Developers' Notes

We welcome contributions from you!

If you find a feature in Google Scholar missing in `scholarly`, or find a bug, please feel free to open an appropriate issue based on the two templates you will find.
Additionally, if you are interesting in contributing to the codebase, submit a pull request *after* you open an issue.

## What to contribute

1. If you are new to open-source projects, go through the Issues page and pick one that interests you. The ones with the label "good first issue" are usually simple enough and are new-contributor friendly.
2. If you use `scholarly` in your projects and encounter a bug or need a feature, create an issue first before working on a solution. The issue page can be used for decision-making and design-choices and is meant to utilize your efforts better.

## How to contribute

1. Create a fork of `scholarly-python-package/scholarly` repository. Make sure that "Copy the main branch only" is **not** checked off.
2. Check out `develop` and run the local checks below in a virtual environment.
3. Add tests for changed behavior to `test_regressions.py`. Use saved HTML or JSON responses for parsing and mock the network boundary.
4. Check that the documentation builds and submit a PR with `develop` as the base branch.

## Local checks

Use the latest available patch release of Python 3.13. Create a new virtual
environment with that interpreter when upgrading from an older Python version.
Run these commands from the repository root after activating the environment.
Installation needs package access. Test discovery uses saved responses and local
fixtures, so it needs neither external network access nor proxy credentials.

```console
python -m pip install -e . -r requirements-dev.txt
python -m unittest discover -v
python -m flake8
python -m sphinx -b html docs docs/_build/html
```

Run `python -m unittest discover -v` in separate environments with
`bibtexparser>=1.4,<2` and `bibtexparser>=2,<3` when changing dependencies that
affect publication parsing or export. GitHub Actions also validates both
BibTeX versions and tests Python 3.13 on Linux, macOS and Windows.

For advisory type checking, run `python -m pip install mypy` and `python -m mypy`
in a supported Python environment. If the working directory cannot host the cache,
pass `--cache-dir` with a writable local directory.

## Live checks

Enable the live suite only when testing an integration. Google Scholar may
limit requests or return different data from the saved fixtures.

```bash
SCHOLARLY_RUN_LIVE_TESTS=1 python -m unittest -v test_module.TestScholarly
```

```powershell
$env:SCHOLARLY_RUN_LIVE_TESTS = '1'
python -m unittest -v test_module.TestScholarly
Remove-Item Env:SCHOLARLY_RUN_LIVE_TESTS
```

Run `test_module.TestScholarlyWithProxy` for the configured proxy route. Set
`CONNECTION_METHOD` to `freeproxy`, `scraperapi`, `luminati`, `tor` or
`tor_internal`. ScraperAPI uses `SCRAPER_API_KEY`. Bright Data uses `USERNAME`,
`PASSWORD` and `PORT`. For Tor, install the `tor` extra (`python -m pip install
-e '.[tor]'`) and make the executable or running Tor service available as
appropriate. The direct Scholar suite attempts to configure free proxies.

External search adapters use mocked credentials in the regression suite. To
exercise them manually, set `SERPAPI_API_KEY`, `COURTLISTENER_API_TOKEN`, or
`OPENALEX_API_KEY` for the corresponding provider. OpenAlex permits a first
page without a key.

For a live Scholar failure, check `MaxTriesExceededException.status_code`,
`proxy_mode`, `attempts` and `failure`. A `403` or `429` in a live run can
reflect upstream access limits. Run the offline suite to verify the code and
check the selected integration's connectivity and credentials before retrying.
