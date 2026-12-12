# Codebase improvement plan

This document summarizes high-impact opportunities to improve maintainability, reliability, and release quality for `scholarly`.

## 1) Modernize packaging metadata (high impact, low-medium effort)

### Current state
- `pyproject.toml` only declares the build backend, while package metadata and dependencies are still maintained in `setup.py`.
- `setup.py` still marks the package as `Development Status :: 3 - Alpha`.
- Test configuration uses a legacy `test_suite` setting.

### Why improve
- Keeping metadata in a single source of truth (`pyproject.toml` under PEP 621) reduces drift between tools.
- A modern packaging layout improves compatibility with build tooling and dependency scanners.

### Recommended actions
1. Move project metadata and dependencies from `setup.py` into `pyproject.toml` (`[project]`, `[project.optional-dependencies]`).
2. Keep `setup.py` as a thin compatibility shim (or remove when downstream tooling allows).
3. Add tool config blocks for formatter/linter/test runner (`[tool.pytest.ini_options]`, etc.) if adopted.
4. Revisit package classifier maturity to match actual support expectations.

---

## 2) Split online integration tests from deterministic unit tests (high impact, medium effort)

### Current state
- `test_module.py` performs many live requests against Google Scholar and free-proxy providers.
- The default setup path calls `FreeProxies()` and can fail in CI/restricted networks with proxy errors.

### Why improve
- Network and anti-bot behavior make these tests flaky and environment-dependent.
- Contributors cannot reliably run tests offline.

### Recommended actions
1. Introduce explicit test markers/categories:
   - `unit` (pure parsing/logic, deterministic)
   - `integration` (live network)
2. Move parsing assertions to fixture-based tests with stored HTML snippets.
3. Gate live tests behind an opt-in env var (for example `SCHOLARLY_RUN_LIVE_TESTS=1`) and skip by default.
4. Add CI matrix stages for quick deterministic checks vs scheduled/optional live checks.

---

## 3) Tighten exception boundaries and diagnostics around proxy/navigation (high impact, medium effort)

### Current state
- Navigation/proxy code contains many broad `except Exception` handlers.
- Retries are spread across navigator and proxy layers with mixed logging detail.

### Why improve
- Broad exception handling can hide root causes.
- Harder to reason about retry policy and failure modes across multiple connection paths.

### Recommended actions
1. Replace generic catches with specific exception classes where feasible (`requests`, `httpx`, Selenium, parsing errors).
2. Standardize retry policy in one place (max attempts, backoff, timeout growth).
3. Return/raise structured errors that preserve context (request URL, proxy mode, status code).
4. Add focused unit tests for retry/fallback paths with mocked sessions.

---

## 4) Improve API typing and static analysis coverage (medium impact, medium effort)

### Current state
- Some modules have selective type hints; many public methods still have partial/no type coverage.
- Dynamic dictionary payloads are common and can be error-prone.

### Why improve
- Better typing helps contributors navigate the code and reduces regressions.
- Static analysis can catch interface mismatches early.

### Recommended actions
1. Incrementally type annotate public methods in `_scholarly.py`, `_navigator.py`, and parsers.
2. Introduce `TypedDict`/dataclass models for frequently used payload shapes.
3. Add `mypy` (or pyright) in non-blocking mode first, then tighten gradually.

---

## 5) Documentation and contributor experience upgrades (medium impact, low effort)

### Current state
- README and docs are comprehensive but test execution guidance assumes network-dependent flows.
- Contributor guidance could more clearly separate quick local checks from full integration validation.

### Why improve
- Faster onboarding and fewer false-negative test runs for external contributors.

### Recommended actions
1. Add a short “Local development quick checks” section with deterministic commands.
2. Document required environment variables/services for each integration test category.
3. Add troubleshooting notes for common proxy/network failures.

---

## Quick wins already applied in this branch

- Replaced two identity assertions (`assertIs(..., 0)`) with value assertions (`assertEqual(..., 0)`) in tests.
- Fixed a typo in a test docstring (`fiile` -> `file`).

These are small quality improvements that reduce brittle test style and clean up minor docs noise.

## Next implementation round

The fork has integrated upstream `develop` and added offline regressions for proxy routing, request limits, free-proxy exhaustion, and publication result deduplication. Search annotations, BibTeX 1 and 2 compatibility, and Selenium 4 startup are covered in the same suite. Run `python -m unittest -v test_regressions` after installing the package. Keep each fix or feature in its own commit with a regression test at its public entry point.

BibTeX export from author profiles now fetches supplemental data only during export and uses profile metadata when the citation link is missing. Offline tests cover both BibTeX versions. [Upstream #557](https://github.com/scholarly-python-package/scholarly/pull/557)

Browser cookie transfer now preserves domain, path, secure and expiry attributes. Offline tests cover both transfer directions, exclude unrelated domains, and verify that HTTPX proxy routing stays unchanged. [Upstream #581](https://github.com/scholarly-python-package/scholarly/pull/581)

An empty single-publication search returns `None`. Missing citations and related-article links return empty iterators without requesting unavailable pages.

CSV exports preserve UTF-8 and row separators on Windows. Both exporters raise filesystem errors to the caller and return their data after a successful write.

BibTeX export includes an explicit DOI from existing metadata or a DOI resolver link. The DOI lookup uses only the available publication data. [Upstream #499](https://github.com/scholarly-python-package/scholarly/issues/499)

Use `scholarly.fill(publication, sections=['no_abstract'])` to omit the abstract field. When the publication is already filled, this removes the field locally. [Upstream #539](https://github.com/scholarly-python-package/scholarly/issues/539)

Publications expose `author_id` in source byline order, with an empty string for an unlinked author. IDs come from links already present in search results or author profile pages. Use `scholarly.search_author_id()` for an explicit profile lookup. [Upstream #538](https://github.com/scholarly-python-package/scholarly/issues/538)

Publication search iterators expose `reported_total` as Scholar's first available result count and `observed_count` as the number of records yielded so far. `total_results` keeps its initial-page behavior. Reading the counters does not fetch more pages. [Upstream #524](https://github.com/scholarly-python-package/scholarly/issues/524)

Enable the process-local search cache with `scholarly.set_cache(ttl=300, max_entries=128)`. It is off by default and retains successful, nonempty search pages in memory for the configured seconds. Use `scholarly.clear_cache()` to force fresh results or `scholarly.set_cache()` to disable caching. Changing proxy settings clears the cache. [Upstream #518](https://github.com/scholarly-python-package/scholarly/issues/518)

`scholarly.search_org_by_id()` reads the name from the organization directory heading. The live checks returned HTTP 429. The directory URL and heading selector are documented in [a study of Scholar organization pages](https://revistas.utp.ac.pa/index.php/id-tecnologico/article/download/1807/html?inline=1), and the parser is covered by offline fixtures. [Upstream #588](https://github.com/scholarly-python-package/scholarly/issues/588)

`scholarly.search_pubs(..., provider='serpapi')` opts into the SerpAPI Google Scholar JSON endpoint with `SERPAPI_API_KEY`. Search fields, pagination, empty results and API errors are covered with offline responses. The provider applies only to publication searches. [Upstream #425](https://github.com/scholarly-python-package/scholarly/issues/425)

`scholarly.search_case_law()` searches U.S. opinion clusters using the [CourtListener REST API](https://wiki.free.law/c/courtlistener/help/api/rest/v4/search) with `COURTLISTENER_API_TOKEN`. The live unauthenticated request returned HTTP 401. Offline cases cover the documented metadata, pagination and HTTP failures. The search returns a link to each available decision. [Upstream #505](https://github.com/scholarly-python-package/scholarly/issues/505)

| Item | Acceptance criteria |
| --- | --- |
| Publication affiliation filters ([#514](https://github.com/scholarly-python-package/scholarly/issues/514)) | Require affiliation metadata tied to each publication before offering a filter by organization or country. Scholar profile affiliations describe the author profile and may differ from the affiliation on a particular publication. |
| MCP ([#593](https://github.com/scholarly-python-package/scholarly/pull/593)) | Defer until empty-result handling is stable. Start with an optional local `stdio` server, enforce finite limits and test startup and tools with a simulated backend. |
| Documentation ([#199](https://github.com/scholarly-python-package/scholarly/issues/199), [#406](https://github.com/scholarly-python-package/scholarly/issues/406)) | Document supported search filters and operators against verified query URLs. Keep examples reproducible with small sets of saved results. |
