"""Publication affiliation search using OpenAlex work-level authorships."""

import re
from typing import Dict, Iterator, Optional

import requests

from .data_types import AffiliatedWork, WorkInstitution


_WORKS_URL = 'https://api.openalex.org/works'
_INSTITUTION_ID = re.compile(r'(?:https://openalex\.org/)?(I[0-9]+)', re.IGNORECASE)


def _search_affiliations(query: str, institution_id: Optional[str], country: Optional[str],
                         api_key: str) -> Iterator[AffiliatedWork]:
    institution = _INSTITUTION_ID.fullmatch(institution_id) if isinstance(institution_id, str) else None
    if institution_id is not None and not institution:
        raise ValueError('institution_id must be an OpenAlex institution ID or URL.')
    if country is not None and (not isinstance(country, str) or not re.fullmatch(r'[A-Za-z]{2}', country)):
        raise ValueError('country must be a two-letter country code.')
    if institution is None and country is None:
        raise ValueError('Provide institution_id, country, or both.')
    if not isinstance(query, str):
        raise ValueError('query must be a string.')

    institution_code = institution[1].upper() if institution else None
    country_code = country.upper() if country else None
    filters = []
    if institution_code:
        filters.append(f'institutions.id:{institution_code}')
    if country_code:
        filters.append(f'institutions.country_code:{country_code}')
    params = {'filter': ','.join(filters), 'select': 'id,display_name,publication_year,doi,authorships'}
    if query.strip():
        params['search'] = query.strip()
    return _iter_works(params, institution_code, country_code, api_key)


def _read_works(params: dict, api_key: str) -> dict:
    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    try:
        response = requests.get(_WORKS_URL, params=params, headers=headers, timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise RuntimeError('Could not connect to OpenAlex.') from None
    if response.status_code != 200:
        raise RuntimeError(f'OpenAlex returned HTTP {response.status_code}.')
    try:
        page = response.json()
    except ValueError:
        raise RuntimeError('OpenAlex returned invalid JSON.') from None
    if not isinstance(page, dict) or not isinstance(page.get('results'), list) or not isinstance(page.get('meta'), dict):
        raise RuntimeError('OpenAlex returned an invalid works response.')
    return page


def _row_institutions(row: dict) -> Dict[str, WorkInstitution]:
    institutions: Dict[str, WorkInstitution] = {}
    for authorship in row.get('authorships') or []:
        for institution in authorship.get('institutions') or []:
            match = _INSTITUTION_ID.fullmatch(institution.get('id') or '')
            if match:
                code = match[1].upper()
                details: WorkInstitution = {'id': f'https://openalex.org/{code}',
                                            'display_name': institution.get('display_name'),
                                            'country_code': institution.get('country_code')}
                institutions.setdefault(code, details)
    return institutions


def _iter_works(params: dict, institution: Optional[str], country: Optional[str], api_key: str) -> Iterator[AffiliatedWork]:
    cursor = '*'
    seen_cursors = {cursor}
    while True:
        page = _read_works(dict(params, cursor=cursor), api_key)
        for row in page['results']:
            if not isinstance(row, dict) or not isinstance(row.get('id'), str):
                raise RuntimeError('OpenAlex returned an invalid work.')
            institutions = _row_institutions(row)
            if institution and institution not in institutions:
                continue
            if country and not any(value['country_code'] == country for value in institutions.values()):
                continue
            yield {'id': row['id'], 'title': row.get('display_name'), 'publication_year': row.get('publication_year'),
                   'doi': row.get('doi'), 'institutions': list(institutions.values())}
        cursor = page['meta'].get('next_cursor')
        if not page['results'] or cursor is None:
            return
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise RuntimeError('OpenAlex returned an invalid or repeated pagination cursor.')
        if not api_key:
            raise RuntimeError('Set OPENALEX_API_KEY to read additional OpenAlex pages.')
        seen_cursors.add(cursor)
