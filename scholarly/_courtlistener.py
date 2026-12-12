"""Search CourtListener's opinion clusters using its public API contract."""

from typing import Iterator, Optional
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from .data_types import CaseLawResult


_HOST = 'www.courtlistener.com'
_SEARCH_PATH = '/api/rest/v4/search/'
_SEARCH_URL = f'https://{_HOST}{_SEARCH_PATH}'


def _read_page(token: str, params: dict) -> dict:
    try:
        response = requests.get(_SEARCH_URL, params=params, headers={'Authorization': f'Token {token}'},
                                timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise RuntimeError('Could not connect to CourtListener.') from None
    if response.status_code != 200:
        raise RuntimeError(f'CourtListener returned HTTP {response.status_code}.')
    try:
        page = response.json()
    except ValueError:
        raise RuntimeError('CourtListener returned invalid JSON.') from None
    if not isinstance(page, dict) or not isinstance(page.get('results'), list):
        raise RuntimeError('CourtListener returned an invalid search response.')
    return page


def _next_cursor(link) -> str:
    try:
        if isinstance(link, str):
            url = urlsplit(urljoin(_SEARCH_URL, link))
            if (url.scheme, url.netloc, url.path) == ('https', _HOST, _SEARCH_PATH):
                values = parse_qs(url.query, keep_blank_values=True).get('cursor', [])
                if len(values) == 1 and values[0]:
                    return values[0]
    except ValueError:
        pass
    raise RuntimeError('CourtListener pagination returned an invalid cursor link.')


def _text(value) -> Optional[str]:
    return (value.strip() or None) if isinstance(value, str) else None


def _case_url(value, cluster_id: int) -> Optional[str]:
    if isinstance(value, str):
        try:
            url = urlsplit(urljoin(_SEARCH_URL, value))
        except ValueError:
            return None
        if (url.scheme, url.netloc) == ('https', _HOST) and url.path.startswith(f'/opinion/{cluster_id}/'):
            return url.geturl()
    return None


def _case_result(row) -> CaseLawResult:
    if not isinstance(row, dict):
        raise RuntimeError('CourtListener returned an invalid case law result.')
    cluster_id = row.get('cluster_id')
    case_name = _text(row.get('caseName')) or _text(row.get('caseNameFull'))
    if type(cluster_id) is not int or cluster_id <= 0 or case_name is None:
        raise RuntimeError('CourtListener returned a case law result without a cluster ID or name.')
    raw_citations = row.get('citation')
    citations = [value for value in raw_citations if _text(value)] if isinstance(raw_citations, list) else []
    return {
        'cluster_id': cluster_id,
        'case_name': case_name,
        'court': _text(row.get('court')),
        'court_id': _text(row.get('court_id')),
        'date_filed': _text(row.get('dateFiled')),
        'docket_number': _text(row.get('docketNumber')),
        'citations': citations,
        'url': _case_url(row.get('absolute_url'), cluster_id),
    }


def _search_case_law(query: str, token: str) -> Iterator[CaseLawResult]:
    params = {'q': query, 'type': 'o'}
    seen_cursors = set()
    while True:
        page = _read_page(token, dict(params))
        for row in page['results']:
            yield _case_result(row)
        if page.get('next') is None:
            return
        cursor = _next_cursor(page['next'])
        if cursor in seen_cursors:
            raise RuntimeError('CourtListener pagination repeated a cursor.')
        seen_cursors.add(cursor)
        params['cursor'] = cursor
