"""Optional Google Scholar publication search via the SerpAPI JSON endpoint."""

from hashlib import sha256
import re
from typing import Optional
from urllib.parse import parse_qs, urlsplit

import requests

from .data_types import BibEntry, Publication, PublicationSource
from .publication_parser import _related_scholar_url


_ENDPOINT = 'https://serpapi.com/search.json'


def _read_page(api_key: str, params: dict) -> dict:
    try:
        response = requests.get(_ENDPOINT, params=dict(params, api_key=api_key), timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise RuntimeError('Could not connect to SerpAPI.') from None
    if response.status_code != 200:
        raise RuntimeError(f'SerpAPI returned HTTP {response.status_code}.')
    try:
        page = response.json()
    except ValueError:
        raise RuntimeError('SerpAPI returned invalid JSON.') from None
    if not isinstance(page, dict):
        raise RuntimeError('SerpAPI returned an invalid search response.')
    metadata = page.get('search_metadata', {})
    information = page.get('search_information', {})
    if not isinstance(metadata, dict) or not isinstance(information, dict):
        raise RuntimeError('SerpAPI returned an invalid search response.')
    if metadata.get('status') != 'Success' or (page.get('error') and information.get('organic_results_state') != 'Fully empty'):
        raise RuntimeError('SerpAPI could not complete the search.')
    results = page.get('organic_results', [])
    if not isinstance(results, list) or any(
        not isinstance(row, dict) or not isinstance(row.get('title'), str) or not row['title'].strip()
        for row in results
    ):
        raise RuntimeError('SerpAPI returned invalid publication results.')
    return page


def _next_offset(page: dict, current: int) -> Optional[int]:
    link = (page.get('serpapi_pagination') or {}).get('next')
    if not isinstance(link, str):
        return None
    try:
        url = urlsplit(link)
        if (url.scheme, url.netloc, url.path) != ('https', 'serpapi.com', '/search.json'):
            return None
        offset = int(parse_qs(url.query).get('start', [''])[0])
    except ValueError:
        return None
    return offset if offset > current else None


def _bibliography(result: dict, summary: str) -> BibEntry:
    title = result['title']
    result_id = result.get('result_id', '')
    if not isinstance(result_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', result_id):
        result_id = 'scholar-' + sha256(title.encode('utf-8')).hexdigest()[:16]
    bib: BibEntry = {'title': title, 'pub_type': 'misc', 'bib_id': result_id}
    parts = summary.split(' - ', 2)
    if len(parts) == 3:
        match = re.fullmatch(r'(?:(.+),\s*)?([0-9]{4})', parts[1].strip())
        if match:
            bib['pub_year'] = match[2]
            if match[1]:
                bib['venue'] = match[1]
    return bib


def _publication(result: dict, rank: int) -> Publication:
    info = result.get('publication_info') or {}
    summary = info.get('summary') or ''
    bib = _bibliography(result, summary)
    publication: Publication = {'container_type': 'Publication', 'source': PublicationSource.SERPAPI_SEARCH_RESULT,
                                'filled': False, 'gsrank': rank, 'bib': bib}
    authors = info.get('authors') or []
    credits = [(author['name'], author.get('author_id') or '') for author in authors if author.get('name')]
    byline, separator, _ = summary.partition(' - ')
    if not credits and separator:
        names = [name.strip().rstrip('…').rstrip() for name in byline.split(',')]
        credits = [(name, '') for name in names if name]
    if credits:
        bib['author'] = [name for name, _ in credits]
        publication['author_id'] = [author_id for _, author_id in credits]
    if result.get('link'):
        publication['pub_url'] = result['link']
    if result.get('snippet'):
        publication['snippet'] = result['snippet']
    for resource in result.get('resources') or []:
        if resource.get('link'):
            publication['eprint_url'] = resource['link']
            break

    links = result.get('inline_links') or {}
    cited_by = links.get('cited_by') or {}
    if type(cited_by.get('total')) is int:
        publication['num_citations'] = cited_by['total']
    citedby_url = _related_scholar_url(cited_by.get('link', ''))
    if citedby_url:
        publication['citedby_url'] = citedby_url.geturl()
    related_url = _related_scholar_url(links.get('related_pages_link', ''))
    if related_url:
        publication['url_related_articles'] = related_url.geturl()
    return publication


class _SearchSerpApiIterator:
    def __init__(self, api_key: str, params: dict):
        self._api_key = api_key
        self._params = params
        self.reported_total: Optional[int] = None
        self.observed_count = 0
        self._load_page(params['start'])
        self.total_results = self.reported_total if self.reported_total is not None else self._page_size

    def _load_page(self, offset: int) -> None:
        page = _read_page(self._api_key, dict(self._params, start=offset))
        total = (page.get('search_information') or {}).get('total_results')
        if self.reported_total is None and type(total) is int and total >= 0:
            self.reported_total = total
        results = page.get('organic_results', [])
        self._page_size = len(results)
        self._results = enumerate(results, start=offset + 1)
        self._next_offset = _next_offset(page, offset) if results else None

    def __iter__(self):
        return self

    def __next__(self) -> Publication:
        row = next(self._results, None)
        while row is None:
            if self._next_offset is None:
                raise StopIteration
            self._load_page(self._next_offset)
            row = next(self._results, None)
        rank, result = row
        publication = _publication(result, rank)
        self.observed_count += 1
        return publication
