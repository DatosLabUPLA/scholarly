import csv
import runpy
import unittest
from email.utils import formatdate
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import time
from typing import Generator, Optional, get_type_hints
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit


class TestLiveSuiteOptIn(unittest.TestCase):
    def test_live_suites_cannot_contact_the_network_by_default(self):
        from scholarly import ProxyGenerator
        from scholarly._navigator import Navigator

        with patch.dict('os.environ', {'SCHOLARLY_RUN_LIVE_TESTS': ''}), \
                patch.object(ProxyGenerator, 'FreeProxies') as free_proxies, \
                patch.object(Navigator, '_get_page', return_value='<html></html>') as fetch:
            module = runpy.run_path(str(Path(__file__).with_name('test_module.py')))
            test = module['TestScholarly']('test_search_author_empty_author')
            suite = unittest.TestSuite([test, module['TestFreeProxy']('test_freeproxy')])
            result = suite.run(unittest.TestResult())
        self.assertEqual(len(result.skipped), 2)
        free_proxies.assert_not_called()
        fetch.assert_not_called()

    def test_live_suites_are_enabled_by_explicit_opt_in(self):
        with patch.dict('os.environ', {'SCHOLARLY_RUN_LIVE_TESTS': '1'}):
            module = runpy.run_path(str(Path(__file__).with_name('test_module.py')))
        self.assertFalse(getattr(module['TestScholarly'], '__unittest_skip__', False))
        self.assertFalse(getattr(module['TestScholarlyWithProxy'], '__unittest_skip__', False))


class TestCitationYearBins(unittest.TestCase):
    def test_citations_are_binned_without_network(self):
        from scholarly import scholarly

        counts = {2022: 490, 2021: 340, 2020: 327, 2019: 298, 2018: 115, 2017: 49,
                  2016: 20, 2015: 8, 2014: 3, 2013: 1, 2012: 1}
        years = scholarly._bin_citations_by_year(counts, 2022)
        self.assertEqual(years, [(2022, 2021), (2020, 2012)])
        for high, low in years:
            self.assertLessEqual(sum(counts[year] for year in range(low, high + 1)), 1000)


class TestSearchTyping(unittest.TestCase):
    def test_public_mutators_and_organization_records_have_accurate_types(self):
        from typing import List

        from scholarly import scholarly, ProxyGenerator
        from scholarly.data_types import OrganizationResult

        self.assertEqual(get_type_hints(scholarly.use_proxy)['secondary_proxy_generator'], Optional[ProxyGenerator])
        self.assertEqual(get_type_hints(scholarly.set_timeout)['return'], type(None))
        self.assertEqual(get_type_hints(scholarly.search_org)['return'], List[OrganizationResult])
        self.assertEqual(get_type_hints(OrganizationResult), {'Organization': str, 'id': str, 'fromauthor': bool})

    def test_year_filters_are_optional_and_still_build_the_same_query(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for method in (scholarly.search_pubs, scholarly._construct_url):
            hints = get_type_hints(method)
            self.assertEqual(hints['year_low'], Optional[int])
            self.assertEqual(hints['year_high'], Optional[int])

        with patch.object(Navigator(), 'search_publications') as search:
            scholarly.search_pubs('testing', year_low=None, year_high=2026)
        url = search.call_args.args[0]
        self.assertIn('as_yhi=2026', url)
        self.assertNotIn('as_ylo=', url)

    def test_author_search_methods_return_generators(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import Author

        navigator = Navigator()
        searches = (
            (navigator.search_authors, '/citations?user=example'),
            (scholarly.search_author, 'Example'),
            (scholarly.search_author_custom_url, '/citations?user=example'),
            (scholarly.search_author_by_organization, 42),
            (scholarly.search_keyword, 'testing'),
            (scholarly.search_keywords, ['testing', 'typing']),
        )
        with patch.object(navigator, '_get_page', return_value='<html></html>'):
            for method, argument in searches:
                with self.subTest(method=method.__name__):
                    self.assertEqual(get_type_hints(method)['return'], Generator[Author, None, None])
                    self.assertEqual(list(method(argument)), [])


class TestDocumentedSearch(unittest.TestCase):
    def test_scholar_author_phrase_and_filters_match_the_documented_url(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        query = 'author:"d knuth" "sorting and searching"'
        with patch.object(Navigator(), '_get_page', return_value=_publication_search_page('Example')) as fetch:
            publications = scholarly.search_pubs(query, year_low=2000, year_high=2020, patents=False,
                                                 citations=False, sort_by='date', start_index=10)
            self.assertEqual([entry['bib']['title'] for entry in publications], ['Example'])
        url = urlsplit(fetch.call_args.args[0])
        self.assertEqual((url.netloc, url.path), ('scholar.google.com', '/scholar'))
        self.assertEqual(parse_qs(url.query), {'hl': ['en'], 'q': [query], 'as_ylo': ['2000'],
                                              'as_yhi': ['2020'], 'as_vis': ['1'], 'as_sdt': ['1,33'],
                                              'scisbd': ['1'], 'start': ['10']})


class TestOrganizationLookup(unittest.TestCase):
    def test_id_lookup_uses_the_organization_heading_and_one_request(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        page = '''<h2 class="gsc_authors_header">Universidad <b>Técnica</b>
            <a href="/intl/en/scholar/citations.html">Learn more</a></h2>
            <div class="gsc_1usr"><div class="gs_ai_aff">Department of Science</div></div>'''
        url = 'https://scholar.google.com/citations?view_op=view_org&hl=en&org=4736061867397421563'
        for organization_id in (4736061867397421563, '4736061867397421563'):
            with self.subTest(organization_id=organization_id):
                with patch.object(Navigator(), '_get_page', return_value=page) as fetch:
                    self.assertEqual(scholarly.search_org_by_id(organization_id), 'Universidad Técnica')
                fetch.assert_called_once_with(url)

    def test_id_lookup_returns_none_without_an_organization_heading(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        pages = ('<title>Google Scholar</title><h2>Researchers</h2>',
                 '<h2 class="gsc_authors_header"><a href="/help">Learn more</a></h2>',
                 '<div class="gs_ai_aff">Example University</div>')
        for page in pages:
            with self.subTest(page=page), patch.object(Navigator(), '_get_page', return_value=page) as fetch:
                self.assertIsNone(scholarly.search_org_by_id(42))
                self.assertEqual(fetch.call_count, 1)

    def test_id_lookup_rejects_non_decimal_ids_before_requesting_a_page(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        with patch.object(Navigator(), '_get_page') as fetch:
            for organization_id in ('', '42&hl=fr', -1, True, '４２', 4.2):
                with self.subTest(organization_id=organization_id), self.assertRaises(ValueError):
                    scholarly.search_org_by_id(organization_id)
        fetch.assert_not_called()

    def test_name_lookup_preserves_result_shape_and_skips_invalid_links(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        page = '''<h3 class="gsc_inst_res">Missing link</h3>
            <h3 class="gsc_inst_res"><a href="/citations?user=author42">Wrong link</a></h3>
            <h3 class="gsc_inst_res"><a href="/citations?org=42&amp;view_op=view_org&amp;hl=en">
            Example <b>University</b></a></h3>
            <h3 class="gsc_inst_res"><a href="/citations?view_op=view_org&amp;org=43">
            Example Institute</a></h3>'''
        with patch.object(Navigator(), '_get_page', return_value=page) as fetch:
            self.assertEqual(scholarly.search_org('Example & Partners', fromauthor=True), [
                {'Organization': 'Example University', 'id': '42'},
                {'Organization': 'Example Institute', 'id': '43'},
            ])
        fetch.assert_called_once_with(
            'https://scholar.google.com/citations?hl=en&view_op=search_authors&mauthors=Example%20%26%20Partners')

    def test_name_lookup_fallback_reads_at_most_one_profile_and_requires_an_explicit_link(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        results = '''<div class="gsc_1usr"><h3 class="gs_ai_name">
            <a href="/citations?user=author42">Example Author</a></h3></div>
            <div class="gsc_1usr"><h3 class="gs_ai_name">
            <a href="/citations?user=author43">Second Author</a></h3></div>'''
        lookup_url = 'https://scholar.google.com/citations?hl=en&view_op=search_authors&mauthors=Example'
        profile_url = 'https://scholar.google.com/citations?hl=en&user=author42&pagesize=100'
        with patch.object(Navigator(), '_get_page', return_value=results) as fetch:
            self.assertEqual(scholarly.search_org('Example'), [])
        fetch.assert_called_once_with(lookup_url)
        with patch.object(Navigator(), '_get_page', return_value='<html></html>') as fetch:
            self.assertEqual(scholarly.search_org('Example', fromauthor=True), [])
        fetch.assert_called_once_with(lookup_url)
        for affiliation, expected in (
            ('Professor at <a href="/citations?view_op=view_org&amp;org=42">Example University</a>',
             [{'Organization': 'Example University', 'id': '42', 'fromauthor': True}]),
            ('Professor at Example University', []),
        ):
            profile = TestAuthorAffiliations._profile(affiliation)
            with self.subTest(affiliation=affiliation), \
                    patch.object(Navigator(), '_get_page', side_effect=[results, profile]) as fetch:
                self.assertEqual(scholarly.search_org('Example', fromauthor=True), expected)
                self.assertEqual(fetch.call_args_list, [call(lookup_url), call(profile_url)])


class TestAuthorAffiliations(unittest.TestCase):
    def test_profile_exposes_explicit_organization_without_an_extra_request(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for host in ('', 'https://scholar.google.com.tr'):
            page = self._profile(f'Professor, <a href="{host}/citations?org=42&amp;hl=en&amp;view_op=view_org&amp;oi=io">'
                                 'Example <b>University</b></a>, Emeritus')
            with self.subTest(host=host), patch.object(Navigator(), '_get_page', return_value=page) as fetch:
                author = scholarly.search_author_id('author42')
                self.assertEqual(author['affiliation'], 'Professor, Example University, Emeritus')
                self.assertEqual(author['organization'], 42)
                self.assertEqual(author['organization_name'], 'Example University')
                self.assertEqual(fetch.call_count, 1)

    def test_profile_keeps_affiliation_text_without_inferring_an_organization(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for affiliation, expected in (
            ('Example University', 'Example University'),
            ('<a href="https://example.org/citations?view_op=view_org&amp;org=42">Faculty</a>', 'Faculty'),
            ('<a href="/citations?view_op=view_org&amp;org=42&amp;org=43">Faculty</a>', 'Faculty'),
            ('<a href="/citations?view_op=view_org&amp;org=42a">Faculty</a>', 'Faculty'),
            ('<a href="/citations?org=42">Faculty</a>', 'Faculty'),
            (None, None),
        ):
            with self.subTest(affiliation=affiliation), \
                    patch.object(Navigator(), '_get_page', return_value=self._profile(affiliation)) as fetch:
                author = scholarly.search_author_id('author42')
                self.assertEqual(author.get('affiliation'), expected)
                self.assertNotIn('organization', author)
                self.assertNotIn('organization_name', author)
                self.assertEqual(fetch.call_count, 1)

    @staticmethod
    def _profile(affiliation):
        affiliation_html = f'<div class="gsc_prf_il">{affiliation}</div>' if affiliation is not None else ''
        return ('<link rel="canonical" href="/citations?user=author42">'
                '<div id="gsc_prf_in">Example Author</div>' + affiliation_html
                + '<div id="gsc_prf_ivh" class="gsc_prf_il">Verified email at example.edu</div>')


class TestSerpApiSearch(unittest.TestCase):
    @staticmethod
    def _response(payload, status=200):
        return Mock(status_code=status, json=Mock(return_value=payload))

    def test_opt_in_maps_publications_and_fetches_later_pages_on_demand(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        first = self._response({
            'search_metadata': {'status': 'Success'},
            'search_information': {'total_results': 450},
            'organic_results': [{
                'position': 0, 'title': 'An example', 'result_id': 'result1', 'link': 'https://doi.org/10.5555/example',
                'snippet': 'Text from the results page',
                'publication_info': {'summary': 'A One, B Two - Example Journal, 2025 - Publisher',
                                     'authors': [{'name': 'A One', 'author_id': 'author1'}, {'name': 'B Two'}]},
                'resources': [{'link': 'https://example.org/file.pdf', 'file_format': 'PDF'}],
                'inline_links': {'cited_by': {'total': 2, 'link': 'https://scholar.google.com/scholar?cites=123'},
                                 'related_pages_link': 'https://scholar.google.com/scholar?q=related:result1'},
            }],
            'serpapi_pagination': {'next': 'https://serpapi.com/search.json?start=30&q=ignore&api_key=ignore'},
        })
        second = self._response({'search_metadata': {'status': 'Success'}, 'organic_results': [{
            'title': 'Second', 'publication_info': {'summary': 'C Three… - 2020 - Publisher'},
        }]})
        with patch.dict('os.environ', {'SERPAPI_API_KEY': 'fixture-key'}), \
                patch('requests.get', side_effect=[first, second]) as api, \
                patch.object(Navigator(), '_get_page') as direct:
            results = scholarly.search_pubs('Música & science', patents=False, citations=False,
                                            year_low=2019, year_high=2025, sort_by='date',
                                            include_last_year='everything', start_index=20, provider='serpapi')
            self.assertEqual((results.reported_total, results.total_results, results.observed_count), (450, 450, 0))
            publication = next(results)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(publication['source'], PublicationSource.SERPAPI_SEARCH_RESULT)
            self.assertEqual(publication['bib']['author'], ['A One', 'B Two'])
            self.assertEqual(publication['bib']['pub_year'], '2025')
            self.assertEqual(publication['bib']['venue'], 'Example Journal')
            self.assertEqual(publication['author_id'], ['author1', ''])
            self.assertEqual(publication['num_citations'], 2)
            self.assertEqual(publication['citedby_url'], '/scholar?cites=123')
            self.assertEqual(publication['url_related_articles'], '/scholar?q=related:result1')
            self.assertEqual(publication['eprint_url'], 'https://example.org/file.pdf')
            self.assertEqual(publication['snippet'], 'Text from the results page')
            self.assertIn('@misc{result1,', scholarly.bibtex(publication))
            self.assertIn('doi = {10.5555/example}', scholarly.bibtex(publication))
            second_publication = next(results)
            self.assertEqual(second_publication['bib']['title'], 'Second')
            self.assertEqual(second_publication['bib']['author'], ['C Three'])
            self.assertEqual(second_publication['author_id'], [''])
            self.assertEqual(list(results), [])
            self.assertEqual((results.reported_total, results.observed_count), (450, 2))
        direct.assert_not_called()
        params = {'engine': 'google_scholar', 'q': 'Música & science', 'hl': 'en', 'as_sdt': 0, 'as_vis': 1,
                  'as_ylo': 2019, 'as_yhi': 2025, 'scisbd': 2, 'start': 20, 'api_key': 'fixture-key'}
        self.assertEqual(api.call_args_list, [
            call('https://serpapi.com/search.json', params=params, timeout=30, allow_redirects=False),
            call('https://serpapi.com/search.json', params=dict(params, start=30), timeout=30, allow_redirects=False),
        ])

    def test_default_search_ignores_the_key_and_explicit_provider_requires_it(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        with patch.dict('os.environ', {'SERPAPI_API_KEY': 'fixture-key'}), patch('requests.get') as api, \
                patch.object(Navigator(), '_get_page', return_value='<html></html>') as direct:
            self.assertEqual(list(scholarly.search_pubs('example')), [])
            direct.assert_called_once()
            with patch.dict('os.environ', {'SERPAPI_API_KEY': ''}), self.assertRaisesRegex(ValueError, 'SERPAPI_API_KEY'):
                scholarly.search_pubs('example', provider='serpapi')
            with self.assertRaisesRegex(ValueError, 'provider'):
                scholarly.search_pubs('example', provider='typo')
            api.assert_not_called()

    def test_documented_empty_response_is_distinct_from_errors(self):
        from requests import RequestException
        from scholarly import scholarly

        empty = self._response({'search_metadata': {'status': 'Success'},
                                'search_information': {'organic_results_state': 'Fully empty'},
                                'error': "Google hasn't returned any results for this query."})
        failures = [self._response({'error': 'fixture-key'}, 401), self._response({}, 429),
                    self._response({'search_metadata': {'status': 'Error'}, 'error': 'fixture-key'}),
                    self._response(['not an object']), Mock(status_code=200, json=Mock(side_effect=ValueError())),
                    RequestException('request URL contained fixture-key')]
        with patch.dict('os.environ', {'SERPAPI_API_KEY': 'fixture-key'}):
            with patch('requests.get', return_value=empty):
                results = scholarly.search_pubs('example', provider='serpapi')
                self.assertEqual(list(results), [])
                self.assertEqual((results.reported_total, results.total_results, results.observed_count), (None, 0, 0))
            for failure in failures:
                with self.subTest(failure=failure), patch('requests.get', side_effect=[failure]) as api:
                    with self.assertRaisesRegex(RuntimeError, 'SerpAPI') as error:
                        scholarly.search_pubs('example', provider='serpapi')
                    self.assertNotIn('fixture-key', str(error.exception))
                    api.assert_called_once()

    def test_external_or_non_advancing_pagination_is_not_followed(self):
        from scholarly import scholarly

        for next_page in ('https://example.org/search.json?start=10', 'https://serpapi.com/search.json?start=0'):
            page = self._response({'search_metadata': {'status': 'Success'}, 'organic_results': [{'title': 'First'}],
                                   'serpapi_pagination': {'next': next_page}})
            with self.subTest(next_page=next_page), patch.dict('os.environ', {'SERPAPI_API_KEY': 'fixture-key'}), \
                    patch('requests.get', return_value=page) as api:
                results = scholarly.search_pubs('example', provider='serpapi')
                self.assertEqual([pub['bib']['title'] for pub in results], ['First'])
                api.assert_called_once()

    def test_invalid_second_page_preserves_observed_count(self):
        from scholarly import scholarly

        first = self._response({'search_metadata': {'status': 'Success'}, 'organic_results': [{'title': 'First'}],
                                'serpapi_pagination': {'next': 'https://serpapi.com/search.json?start=10'}})
        second = self._response({'search_metadata': {'status': 'Success'}, 'organic_results': [None]})
        with patch.dict('os.environ', {'SERPAPI_API_KEY': 'fixture-key'}), \
                patch('requests.get', side_effect=[first, second]) as api:
            results = scholarly.search_pubs('example', provider='serpapi')
            self.assertEqual(next(results)['bib']['title'], 'First')
            with self.assertRaisesRegex(RuntimeError, 'SerpAPI returned invalid publication results'):
                next(results)
            self.assertEqual(results.observed_count, 1)
            self.assertEqual(api.call_args.kwargs['params']['as_sdt'], 7)


class TestCaseLawSearch(unittest.TestCase):
    ENDPOINT = 'https://www.courtlistener.com/api/rest/v4/search/'

    @staticmethod
    def _response(payload, status=200):
        return Mock(status_code=status, json=Mock(return_value=payload))

    def test_search_maps_case_metadata_and_loads_pages_as_consumed(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        first = self._response({'count': 2, 'next': self.ENDPOINT + '?cursor=abc%2B%3D&q=override&type=r',
                                'results': [{'cluster_id': 100, 'caseName': 'Example v. Sample',
                                             'court': 'Supreme Court of the United States', 'court_id': 'scotus',
                                             'dateFiled': '2024-05-01', 'docketNumber': '23-101',
                                             'citation': ['123 U.S. 456', '12 S. Ct. 34'],
                                             'absolute_url': '/opinion/100/example-v-sample/',
                                             'opinions': [{'id': 99, 'snippet': 'Excerpt'}]}]})
        second = self._response({'count': 2, 'next': None, 'results': [
            {'cluster_id': 101, 'caseName': 'Second v. Sample', 'citation': None, 'dateFiled': None},
        ]})
        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': 'fixture-token'}), \
                patch('requests.get', side_effect=[first, second]) as api, \
                patch.object(Navigator(), '_get_page') as scholar_fetch:
            query = 'court_id:scotus AND "free speech"'
            results = scholarly.search_case_law(query)
            api.assert_not_called()
            self.assertEqual(next(results), {
                'cluster_id': 100, 'case_name': 'Example v. Sample', 'court': 'Supreme Court of the United States',
                'court_id': 'scotus', 'date_filed': '2024-05-01', 'docket_number': '23-101',
                'citations': ['123 U.S. 456', '12 S. Ct. 34'],
                'url': 'https://www.courtlistener.com/opinion/100/example-v-sample/',
            })
            self.assertEqual(api.call_count, 1)
            self.assertEqual(next(results), {
                'cluster_id': 101, 'case_name': 'Second v. Sample', 'court': None, 'court_id': None,
                'date_filed': None, 'docket_number': None, 'citations': [], 'url': None,
            })
            self.assertEqual(list(results), [])
        scholar_fetch.assert_not_called()
        params = {'q': query, 'type': 'o'}
        options = {'headers': {'Authorization': 'Token fixture-token'}, 'timeout': 30, 'allow_redirects': False}
        self.assertEqual(api.call_args_list, [call(self.ENDPOINT, params=params, **options),
                                             call(self.ENDPOINT, params=dict(params, cursor='abc+='), **options)])

    def test_missing_token_and_empty_queries_fail_before_request(self):
        from scholarly import scholarly

        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': ' '}), patch('requests.get') as api:
            with self.assertRaisesRegex(ValueError, 'COURTLISTENER_API_TOKEN'):
                scholarly.search_case_law('free speech')
            with self.assertRaisesRegex(ValueError, 'query'):
                scholarly.search_case_law('  ')
        api.assert_not_called()

    def test_empty_results_and_failed_requests_are_distinct(self):
        from requests import RequestException
        from scholarly import scholarly

        failures = [self._response({'detail': 'fixture-token'}, 401), self._response({}, 429),
                    self._response({}, 302), self._response({'results': [{}]}), self._response({}),
                    Mock(status_code=200, json=Mock(side_effect=ValueError('fixture-token'))),
                    RequestException('Authorization: Token fixture-token')]
        with patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': 'fixture-token'}):
            with patch('requests.get', return_value=self._response({'results': [], 'next': None})):
                self.assertEqual(list(scholarly.search_case_law('no match')), [])
            for failure in failures:
                with self.subTest(failure=failure), patch('requests.get', side_effect=[failure]) as api:
                    with self.assertRaisesRegex(RuntimeError, 'CourtListener') as error:
                        list(scholarly.search_case_law('example'))
                    self.assertNotIn('fixture-token', str(error.exception))
                    api.assert_called_once()

    def test_pagination_rejects_external_destinations_and_repeated_cursors(self):
        from scholarly import scholarly

        base = {'results': [{'cluster_id': 100, 'caseName': 'Example',
                             'absolute_url': '//example.org/opinion/100/example/'}]}
        for link, requests_made in (('https://example.org/api/rest/v4/search/?cursor=a', 1),
                                    (self.ENDPOINT + '?cursor=a', 2)):
            with self.subTest(link=link), patch.dict('os.environ', {'COURTLISTENER_API_TOKEN': 'fixture-token'}), \
                    patch('requests.get', return_value=self._response(dict(base, next=link))) as api:
                results = scholarly.search_case_law('example')
                self.assertIsNone(next(results)['url'])
                with self.assertRaisesRegex(RuntimeError, 'CourtListener pagination'):
                    list(results)
                self.assertEqual(api.call_count, requests_made)


class TestAffiliationSearch(unittest.TestCase):
    def test_filters_use_work_affiliations_and_paginate_on_demand(self):
        from scholarly import scholarly

        institution = {'id': 'https://openalex.org/I42', 'display_name': 'Example University', 'country_code': 'CL'}
        wrong_country = dict(institution, country_code='US')
        work = {'id': 'https://openalex.org/W1', 'display_name': 'A paper', 'publication_year': 2024,
                'doi': None, 'authorships': [{'institutions': [institution]}, {'institutions': [institution]}]}
        unrelated = dict(work, id='https://openalex.org/W2', authorships=[{'institutions': [wrong_country]}])
        no_evidence = dict(work, id='https://openalex.org/W3', authorships=[], institutions=[institution])
        pages = [Mock(status_code=200, json=Mock(return_value={'results': [work, unrelated, no_evidence],
                                                              'meta': {'next_cursor': 'opaque+='}})),
                 Mock(status_code=200, json=Mock(return_value={'results': [dict(work, id='https://openalex.org/W4')],
                                                              'meta': {'next_cursor': None}}))]
        with patch.dict('os.environ', {'OPENALEX_API_KEY': 'fixture-key'}), \
                patch('requests.get', side_effect=pages) as fetch:
            results = scholarly.search_pubs_by_affiliation('marine biodiversity', institution_id='https://openalex.org/I42',
                                                            country='cl')
            fetch.assert_not_called()
            first = next(results)
            self.assertEqual(first['title'], 'A paper')
            self.assertEqual(first['institutions'], [institution])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual([work['id'] for work in results], ['https://openalex.org/W4'])
        params = {'search': 'marine biodiversity', 'filter': 'institutions.id:I42,institutions.country_code:CL',
                  'select': 'id,display_name,publication_year,doi,authorships'}
        self.assertEqual(fetch.call_args_list, [
            call('https://api.openalex.org/works', params=dict(params, cursor='*'),
                 headers={'Authorization': 'Bearer fixture-key'}, timeout=30, allow_redirects=False),
            call('https://api.openalex.org/works', params=dict(params, cursor='opaque+='),
                 headers={'Authorization': 'Bearer fixture-key'}, timeout=30, allow_redirects=False),
        ])

    def test_invalid_filters_do_not_make_requests(self):
        from scholarly import scholarly

        with patch('requests.get') as fetch:
            for args in ({}, {'country': 'Chile'}, {'country': 'C1'}, {'institution_id': '42'},
                         {'institution_id': 'https://example.org/I42'}, {'institution_id': 'I42|I43'}):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    scholarly.search_pubs_by_affiliation('test', **args)
        fetch.assert_not_called()

    def test_empty_anonymous_search_and_http_errors(self):
        from scholarly import scholarly

        with patch.dict('os.environ', {'OPENALEX_API_KEY': ''}), patch('requests.get') as fetch:
            fetch.return_value = Mock(status_code=200, json=Mock(return_value={'results': [], 'meta': {}}))
            self.assertEqual(list(scholarly.search_pubs_by_affiliation(country='CL')), [])
            self.assertEqual(fetch.call_args.kwargs['headers'], {})
            self.assertNotIn('search', fetch.call_args.kwargs['params'])
            fetch.return_value = Mock(status_code=429)
            with self.assertRaisesRegex(RuntimeError, 'OpenAlex returned HTTP 429'):
                list(scholarly.search_pubs_by_affiliation(institution_id='I42'))


class TestBibtexInstallation(unittest.TestCase):
    def _export_bibtex(self, bibtex):
        from bs4 import BeautifulSoup

        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        publication = {
            'container_type': 'Publication',
            'source': PublicationSource.PUBLICATION_SEARCH_SNIPPET,
            'filled': False,
            'bib': {},
            'pub_url': 'https://example.org/article',
            'url_scholarbib': '/scholar?output=cite',
        }
        citation = BeautifulSoup(
            '<a class="gs_citi" href="https://example.org/citation.bib">BibTeX</a>', 'html.parser'
        )
        navigator = Navigator()
        with patch.object(navigator, '_get_soup', return_value=citation), \
                patch.object(navigator, '_get_page', return_value=bibtex) as get_page:
            result = scholarly.bibtex(publication)
        get_page.assert_called_once_with('https://example.org/citation.bib')
        return result

    def test_public_bibtex_round_trip(self):
        result = self._export_bibtex('@article{example, title={Sample Article}, year={2026}}')
        self.assertIn('@article{example,', result)
        self.assertIn('title = {Sample Article}', result)
        self.assertIn('url = {https://example.org/article}', result)

    def test_export_resolves_string_macros_and_preserves_literal_hashes(self):
        result = self._export_bibtex('''
            @string{org = "Instituto"}
            @string{department = ORG # " de " # {Datos}}
            @article{older, title={Earlier entry}}
            @article{example, Title = department # " {I#D}", month = JAN,
                     author = {Pérez, Ana}, note = {jan}, year = 2026}
        ''')
        self.assertEqual(result, '''@article{example,
 author = {Pérez, Ana},
 month = {January},
 note = {jan},
 pub_year = {2026},
 title = {Instituto de Datos {I#D}},
 url = {https://example.org/article}
}
''')

    def test_response_without_entries_has_a_clear_error(self):
        with self.assertRaisesRegex(ValueError, 'no entries'):
            self._export_bibtex('<html>Unexpected response</html>')

    def test_export_preserves_v1_multiline_and_duplicate_field_rules(self):
        result = self._export_bibtex('@article{example, title={First\n  Line}, TITLE={Ignored}}')
        self.assertIn('title = {First\nLine}', result)
        self.assertNotIn('Ignored', result)


class TestAuthorProfileBibtex(unittest.TestCase):
    def setUp(self):
        from scholarly.data_types import PublicationSource

        self.publication = {
            'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
            'author_pub_id': 'author:entry', 'bib': {}, 'filled': False,
        }

    def _profile(self, related_link=''):
        from bs4 import BeautifulSoup

        return BeautifulSoup(f'''
            <div id="gsc_oci_title">Profile Title</div>
            <div class="gs_scl"><div class="gsc_oci_field">Authors</div>
            <div class="gsc_oci_value">Ana Pérez, João Lima</div></div>
            <div class="gs_scl"><div class="gsc_oci_field">Scholar articles</div>
            <div class="gsc_oci_value">{related_link}</div></div>
        ''', 'html.parser')

    def test_fetches_bibtex_only_when_exporting_and_preserves_profile_metadata(self):
        from bs4 import BeautifulSoup

        from scholarly import scholarly
        from scholarly._navigator import Navigator

        profile = self._profile('<a href="/scholar?q=related%3Aitem_1%3Ascholar.google.com%2F">Related articles</a>')
        menu = BeautifulSoup('<a class="gs_citi" href="https://example.org/citation.bib">'
                             '<span>BibTeX</span></a>', 'html.parser')
        with patch.object(Navigator(), '_get_soup', side_effect=[profile, menu]) as get_soup, \
                patch.object(Navigator(), '_get_page', return_value='@article{paper, year={2026}}') as get_page:
            self.assertIs(scholarly.fill(self.publication), self.publication)
            get_soup.assert_called_once()
            get_page.assert_not_called()
            result = scholarly.bibtex(self.publication)

        self.assertEqual(get_soup.call_count, 2)
        query = parse_qs(urlsplit(get_soup.call_args.args[0]).query)
        self.assertEqual(query['q'], ['info:item_1:scholar.google.com/'])
        self.assertEqual(query['output'], ['cite'])
        get_page.assert_called_once_with('https://example.org/citation.bib')
        self.assertIn('@article{paper,', result)
        self.assertIn('author = {Ana Pérez and João Lima}', result)
        self.assertIn('pub_year = {2026}', result)
        self.assertNotIn('pub_year', self.publication['bib'])

    def test_missing_or_invalid_related_links_use_the_profile_only(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for link in ('', '<a>Related articles</a>',
                     '<a href="/scholar?q=related:">Related articles</a>',
                     '<a href="https://example.org/scholar?q=related:x:scholar.google.com/">Related articles</a>'):
            with self.subTest(link=link):
                publication = dict(self.publication, bib={})
                with patch.object(Navigator(), '_get_soup', return_value=self._profile(link)) as get_soup, \
                        patch.object(Navigator(), '_get_page') as get_page:
                    result = scholarly.bibtex(publication)
                get_soup.assert_called_once()
                get_page.assert_not_called()
                self.assertIn('@misc{author:entry,', result)
                self.assertIn('title = {Profile Title}', result)

    def test_missing_bibtex_link_in_citation_menu_uses_the_profile_only(self):
        from bs4 import BeautifulSoup

        from scholarly import scholarly
        from scholarly._navigator import Navigator

        profile = self._profile('<a href="https://scholar.google.com/scholar?q=related:x:scholar.google.com/">'
                                'Related articles</a>')
        menu = BeautifulSoup('<div>No citation download link</div>', 'html.parser')
        with patch.object(Navigator(), '_get_soup', side_effect=[profile, menu]) as get_soup, \
                patch.object(Navigator(), '_get_page') as get_page:
            result = scholarly.bibtex(self.publication)

        self.assertEqual(get_soup.call_count, 2)
        get_page.assert_not_called()
        self.assertIn('@misc{author:entry,', result)


class TestBibtexDoi(unittest.TestCase):
    def _publication(self, **fields):
        from scholarly.data_types import PublicationSource

        publication = {
            'container_type': 'Publication', 'source': PublicationSource.PUBLICATION_SEARCH_SNIPPET,
            'filled': True, 'bib': {'pub_type': 'article', 'bib_id': 'paper', 'title': 'Test Paper'},
        }
        publication.update(fields)
        return publication

    def test_export_prefers_an_explicit_metadata_doi_and_normalizes_it(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        publication = self._publication(doi='10.1234/secondary', pub_url='https://doi.org/10.1234/other',
                                        eprint_url='https://files.example/paper.pdf')
        original = ' DOI: https://dx.doi.org/10.1000.1/Primary%28S1%29 '
        publication['bib']['DOI'] = original
        with patch.object(Navigator(), '_get_page') as get_page:
            exported = scholarly.bibtex(publication)

        self.assertIn('doi = {10.1000.1/Primary(S1)}', exported)
        self.assertIn('url = {https://files.example/paper.pdf}', exported)
        self.assertNotIn('\n DOI = ', exported)
        self.assertEqual(publication['bib']['DOI'], original)
        get_page.assert_not_called()

    def test_export_extracts_resolver_links_from_existing_urls(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for field, link in (
            ('pub_url', 'https://doi.org/10.1234/Mixed%2FCase?tracking=1#section'),
            ('eprint_url', 'http://dx.doi.org/10.1234/Mixed/Case'),
            ('bib_url', '//doi.org/10.1234/Mixed/Case'),
        ):
            with self.subTest(field=field):
                publication = self._publication()
                if field == 'bib_url':
                    publication['bib']['url'] = link
                else:
                    publication[field] = link
                with patch.object(Navigator(), '_get_page') as get_page:
                    exported = scholarly.bibtex(publication)
                    self.assertEqual(scholarly.bibtex(publication), exported)

                self.assertIn('doi = {10.1234/Mixed/Case}', exported)
                self.assertNotIn('doi', publication['bib'])
                get_page.assert_not_called()

    def test_export_preserves_legacy_punctuation_in_an_explicit_doi(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        doi = '10.1002/(SICI)ABC<1>;2'
        with patch.object(Navigator(), '_get_page') as get_page:
            self.assertIn(f'doi = {{{doi}}}', scholarly.bibtex(self._publication(doi=f'doi: {doi}')))
        get_page.assert_not_called()

    def test_export_ignores_unrelated_links_and_invalid_doi_metadata(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for link in ('https://publisher.example/article?doi=10.1234/Example',
                     'https://doi.org.example/10.1234/Example', 'https://doi.org/10.1234/'):
            with self.subTest(link=link):
                publication = self._publication(pub_url=link)
                publication['bib']['doi'] = 'not a DOI'
                with patch.object(Navigator(), '_get_page') as get_page:
                    exported = scholarly.bibtex(publication)
                self.assertEqual(exported, f'@article{{paper,\n title = {{Test Paper}},\n url = {{{link}}}\n}}\n')
                get_page.assert_not_called()

    def test_export_keeps_the_doi_present_in_an_author_profile(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        for value in ('10.1234/Author', '<a href="https://doi.org/10.1234/Author">View DOI</a>'):
            with self.subTest(value=value):
                publication = self._publication(source=PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                                                author_pub_id='author:paper', filled=False, bib={})
                html = ('<div id="gsc_oci_title">Paper</div><div class="gs_scl">'
                        '<div class="gsc_oci_field">DOI</div>'
                        f'<div class="gsc_oci_value">{value}</div></div>')
                with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
                    exported = scholarly.bibtex(publication)
                self.assertIn('doi = {10.1234/Author}', exported)
                self.assertEqual(publication['bib']['doi'], '10.1234/Author')
                get_page.assert_called_once()


class TestPublicationAbstract(unittest.TestCase):
    def test_author_publication_fill_can_skip_its_description(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        html = ('<div id="gsc_oci_title">Paper</div><div class="gs_scl">'
                '<div class="gsc_oci_field">Description</div>'
                '<div class="gsc_oci_value"><div class="gsh_csp">Abstract: Profile summary</div></div></div>')
        for sections in ([], ['no_abstract']):
            with self.subTest(sections=sections):
                publication = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                               'author_pub_id': 'author:paper', 'filled': False, 'bib': {}}
                with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
                    self.assertIs(scholarly.fill(publication, sections=sections), publication)
                self.assertEqual(publication['bib']['title'], 'Paper')
                self.assertTrue(publication['filled'])
                if sections:
                    self.assertNotIn('abstract', publication['bib'])
                else:
                    self.assertEqual(publication['bib']['abstract'], 'Profile summary')
                get_page.assert_called_once()

    def test_search_publication_fill_omits_both_old_and_downloaded_abstracts(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        publication = {'container_type': 'Publication', 'source': PublicationSource.PUBLICATION_SEARCH_SNIPPET,
                       'filled': False, 'bib': {'abstract': 'Search summary'},
                       'url_scholarbib': '/scholar?output=cite'}
        menu = '<a class="gs_citi" href="https://example.org/paper.bib">BibTeX</a>'
        bibtex = '@article{paper, title={Paper}, abstract={Full summary}}'
        with patch.object(Navigator(), '_get_page', side_effect=[menu, bibtex]) as get_page:
            self.assertIs(scholarly.fill(publication, sections=['no_abstract']), publication)

        self.assertNotIn('abstract', publication['bib'])
        self.assertEqual(publication['bib']['bib_id'], 'paper')
        self.assertEqual(get_page.call_count, 2)

    def test_omitting_an_abstract_from_a_filled_record_is_local(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        publication = {'container_type': 'Publication', 'source': PublicationSource.PUBLICATION_SEARCH_SNIPPET,
                       'filled': True, 'bib': {'title': 'Paper', 'abstract': 'Stored summary'}}
        with patch.object(Navigator(), '_get_page') as get_page:
            self.assertIs(scholarly.fill(publication, sections=['no_abstract']), publication)

        self.assertEqual(publication['bib'], {'title': 'Paper'})
        get_page.assert_not_called()


class TestPublicationAuthorIds(unittest.TestCase):
    credits = ('<a href="/citations?user=Ana_1"><span>Pérez, Ana</span></a>, Plain Author, '
               '<a href="https://scholar.google.com/citations?hl=en&amp;user=Joao-2">João Lima</a>, '
               '<a href="https://example.org/citations?user=Unrelated">Foreign Author</a>')
    names = ['Pérez, Ana', 'Plain Author', 'João Lima', 'Foreign Author']
    profile_ids = ['Ana_1', '', 'Joao-2', '']

    def test_search_snippet_keeps_ids_aligned_with_displayed_names(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        html = f'''
            <div id="gs_res_glb" data-sva="/save?id={{id}}"></div>
            <div class="gs_r gs_or gs_scl" data-cid="paper" data-rp="0">
                <div class="gs_ri"><h3 class="gs_rt">Paper</h3>
                    <div class="gs_a">{self.credits}…&nbsp;<span>- </span>
                    <a href="/citations?user=Venue">Journal</a></div>
                    <div class="gs_fl"></div>
                </div>
            </div>'''
        with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
            result = next(scholarly.search_pubs('paper'))

        self.assertEqual(result['bib']['author'], self.names)
        self.assertEqual(result['author_id'], self.profile_ids)
        get_page.assert_called_once()

    def test_filled_author_publication_exposes_only_ids_in_the_details(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        record = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                  'author_pub_id': 'author:paper', 'filled': False, 'bib': {}}
        html = ('<div id="gsc_oci_title">Paper</div><div class="gs_scl">'
                '<div class="gsc_oci_field">Authors</div>'
                f'<div class="gsc_oci_value">{self.credits}</div></div>')
        with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
            self.assertIs(scholarly.fill(record), record)

        self.assertEqual(record['bib']['author'], ' and '.join(self.names))
        self.assertEqual(record['author_id'], self.profile_ids)
        get_page.assert_called_once()

    def test_author_publication_listing_reuses_links_without_filling_the_publication(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        author = {'container_type': 'Author', 'scholar_id': 'owner', 'filled': []}
        html = f'''
            <link rel="canonical" href="https://scholar.google.com/citations?user=owner">
            <table><tr class="gsc_a_tr"><td>
                <a class="gsc_a_at" href="/citations?citation_for_view=owner:paper">Paper</a>
                <div class="gs_gray">{self.credits}</div><div class="gs_gray">Journal, 2026</div>
            </td></tr><tr class="gsc_a_tr"><td>
                <a class="gsc_a_at" href="/citations?citation_for_view=owner:other">Other</a>
                <div class="gs_gray">Authors without links</div><div class="gs_gray">Journal, 2026</div>
            </td></tr></table>
            <button id="gsc_bpf_more" disabled>More</button>'''
        with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
            publications = scholarly.fill(author, sections=['publications'])['publications']

        self.assertFalse(publications[0]['filled'])
        self.assertEqual(publications[0]['bib']['author'], ' and '.join(self.names))
        self.assertEqual(publications[0]['author_id'], self.profile_ids)
        self.assertNotIn('author_id', publications[1])
        self.assertNotIn('author', publications[1]['bib'])
        get_page.assert_called_once()

    def test_filling_preserves_known_ids_when_the_same_names_have_no_links(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        record = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                  'author_pub_id': 'author:paper', 'filled': False,
                  'bib': {'author': 'Ana Pérez and João Lima'}, 'author_id': ['Ana_1', 'Joao-2']}
        html = ('<div id="gsc_oci_title">Paper</div><div class="gs_scl">'
                '<div class="gsc_oci_field">Authors</div>'
                '<div class="gsc_oci_value">Ana Pérez, João Lima</div></div>')
        with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
            scholarly.fill(record)

        self.assertEqual(record['bib']['author'], 'Ana Pérez and João Lima')
        self.assertEqual(record['author_id'], ['Ana_1', 'Joao-2'])
        get_page.assert_called_once()


class TestSearchResults(unittest.TestCase):
    def test_a_result_with_an_extra_class_is_returned_once_in_page_order(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        html = '''
            <div id="gs_res_glb" data-sva="/save?id={id}"></div>
            <div class="gs_r gs_or gs_scl gs_fmar" data-cid="first" data-rp="0">
              <div class="gs_ri">
                <h3 class="gs_rt">First Article</h3>
                <div class="gs_a">A Author - example.org</div>
                <div class="gs_fl"></div>
              </div>
            </div>
            <div class="gs_r gs_or gs_scl" data-cid="second" data-rp="1">
              <div class="gs_ri">
                <h3 class="gs_rt">Second Article</h3>
                <div class="gs_a">B Author - example.org</div>
                <div class="gs_fl"></div>
              </div>
            </div>
        '''
        with patch.object(Navigator(), '_get_page', return_value=html):
            results = scholarly.search_pubs('article')
            titles = [publication['bib']['title'] for publication in results]
            first = scholarly.search_single_pub('article')

        self.assertEqual(titles, ['First Article', 'Second Article'])
        self.assertEqual(results.total_results, 2)
        self.assertEqual(first['bib']['title'], 'First Article')

    def test_search_single_pub_returns_none_for_an_empty_results_page(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        html = '<div id="gs_res_ccl_mid">No results found</div>'
        for filled in (False, True):
            with self.subTest(filled=filled):
                with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
                    self.assertIsNone(scholarly.search_single_pub('unmatched title', filled=filled))
                get_page.assert_called_once()


def _publication_search_page(*titles, summary=None, next_url=None):
    rows = ''.join(f'''
        <div class="gs_r gs_or gs_scl" data-cid="paper{index}" data-rp="{index}">
          <div class="gs_ri"><h3 class="gs_rt">{escape(title)}</h3>
            <div class="gs_a">A Author - example.org</div><div class="gs_fl"></div>
          </div>
        </div>''' for index, title in enumerate(titles))
    counter = f'<div class="gs_ab_mdw">{escape(summary)}</div>' if summary is not None else ''
    next_page = f'<a href="{escape(next_url)}"><span class="gs_ico gs_ico_nav_next"></span></a>' if next_url else ''
    return f'<div id="gs_res_glb" data-sva="/save?id={{id}}">{counter}{rows}{next_page}</div>'


class TestPublicationCounts(unittest.TestCase):
    def test_reported_total_stays_separate_from_consumed_results(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        pages = [
            _publication_search_page('First', 'Second', summary='About 1,234 results', next_url='/scholar?start=2'),
            _publication_search_page('Third', summary='Page 2 of about 1,200 results'),
        ]
        with patch.object(Navigator(), '_get_page', side_effect=pages) as get_page:
            results = scholarly.search_pubs('paper')
            self.assertEqual(results.reported_total, 1234)
            self.assertEqual(results.total_results, 1234)
            self.assertEqual(results.observed_count, 0)
            self.assertEqual(next(results)['bib']['title'], 'First')
            self.assertEqual(results.observed_count, 1)
            get_page.assert_called_once()
            self.assertEqual([pub['bib']['title'] for pub in results], ['Second', 'Third'])

        self.assertEqual(results.reported_total, 1234)
        self.assertEqual(results.observed_count, 3)
        self.assertEqual(get_page.call_count, 2)

    def test_reported_count_can_appear_on_a_later_page_without_changing_legacy_total(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        pages = [
            _publication_search_page('First', next_url='/scholar?start=1'),
            _publication_search_page('Second', summary='Page 2 of about 1’234 results'),
        ]
        with patch.object(Navigator(), '_get_page', side_effect=pages):
            results = scholarly.search_pubs('paper')
            self.assertIsNone(results.reported_total)
            self.assertEqual(results.total_results, 1)
            self.assertEqual(len(list(results)), 2)

        self.assertEqual(results.reported_total, 1234)
        self.assertEqual(results.observed_count, 2)
        self.assertEqual(results.total_results, 1)

    def test_explicit_zero_is_distinct_from_a_missing_or_unreadable_total(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        for summary, reported in ((None, None), ('0 results', 0), ('0.05 seconds', None)):
            with self.subTest(summary=summary):
                with patch.object(Navigator(), '_get_page', return_value=_publication_search_page(summary=summary)):
                    results = scholarly.search_pubs('no match')
                    self.assertEqual(list(results), [])
                self.assertEqual(results.reported_total, reported)
                self.assertEqual(results.observed_count, 0)
                self.assertEqual(results.total_results, 0)


class TestSearchCache(unittest.TestCase):
    def setUp(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        self.scholarly = scholarly
        self.navigator = Navigator()
        scholarly.set_cache()
        self.addCleanup(scholarly.set_cache)

    def _publication_title(self, query):
        return next(self.scholarly.search_pubs(query))['bib']['title']

    def test_cache_is_off_by_default_and_can_be_disabled_again(self):
        with patch.object(self.navigator, '_get_page', return_value=_publication_search_page('Fresh')) as fetch:
            self._publication_title('paper')
            self._publication_title('paper')
            self.assertEqual(fetch.call_count, 2)
            self.scholarly.set_cache(ttl=60)
            self._publication_title('paper')
            self._publication_title('paper')
            self.assertEqual(fetch.call_count, 3)
            self.scholarly.set_cache()
            self._publication_title('paper')
            self.assertEqual(fetch.call_count, 4)

    def test_repeated_publication_pages_and_author_searches_reuse_fresh_records(self):
        self.scholarly.set_cache(ttl=60)
        pages = [
            _publication_search_page('First', next_url='/scholar?start=1'),
            _publication_search_page('Second'),
            '<div class="gsc_1usr"><h3 class="gs_ai_name"><a href="/citations?user=author">A Author</a></h3></div>',
        ]
        with patch.object(self.navigator, '_get_page', side_effect=pages) as fetch:
            first_run = list(self.scholarly.search_pubs('paper'))
            first_run[0]['bib']['title'] = 'Changed by the caller'
            repeated = self.scholarly.search_pubs('paper')
            self.assertEqual(repeated.observed_count, 0)
            self.assertEqual([p['bib']['title'] for p in repeated], ['First', 'Second'])
            self.assertEqual(repeated.observed_count, 2)
            self.assertEqual(next(self.scholarly.search_author('A Author'))['scholar_id'], 'author')
            self.assertEqual(next(self.scholarly.search_author('A Author'))['name'], 'A Author')
        self.assertEqual(fetch.call_count, 3)

    def test_single_publication_search_is_cached_while_profile_filling_is_not(self):
        from scholarly.data_types import PublicationSource

        self.scholarly.set_cache(ttl=60)
        profile = '<div id="gsc_oci_title">Profile result</div>'
        with patch.object(self.navigator, '_get_page', side_effect=[_publication_search_page('Paper'), profile, profile]) as fetch:
            for _ in range(2):
                self.assertEqual(self.scholarly.search_single_pub('paper')['bib']['title'], 'Paper')
                record = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                          'author_pub_id': 'author:paper', 'filled': False, 'bib': {}}
                self.assertEqual(self.scholarly.fill(record)['bib']['title'], 'Profile result')
        self.assertEqual(fetch.call_count, 3)

    def test_cache_expires_and_explicit_clear_forces_a_refresh(self):
        pages = [_publication_search_page(title) for title in ('Initial', 'Expired', 'Cleared')]
        self.scholarly.set_cache(ttl=5)
        with patch('scholarly._search_cache.monotonic', return_value=10) as clock, \
                patch.object(self.navigator, '_get_page', side_effect=pages) as fetch:
            self.assertEqual(self._publication_title('paper'), 'Initial')
            clock.return_value = 14
            self.assertEqual(self._publication_title('paper'), 'Initial')
            clock.return_value = 15
            self.assertEqual(self._publication_title('paper'), 'Expired')
            self.scholarly.clear_cache()
            self.assertEqual(self._publication_title('paper'), 'Cleared')
            self.assertEqual(self._publication_title('paper'), 'Cleared')
        self.assertEqual(fetch.call_count, 3)

    def test_cache_evicts_the_least_recently_used_url_at_capacity(self):
        self.scholarly.set_cache(ttl=60, max_entries=2)
        with patch.object(self.navigator, '_get_page', return_value=_publication_search_page('Paper')) as fetch:
            for query in ('first', 'second', 'first', 'third', 'first', 'second'):
                self._publication_title(query)

        queries = [parse_qs(urlsplit(request.args[0]).query)['q'][0] for request in fetch.call_args_list]
        self.assertEqual(queries, ['first', 'second', 'third', 'second'])

    def test_cache_does_not_reuse_failed_empty_or_blocked_pages(self):
        from scholarly import MaxTriesExceededException

        self.scholarly.set_cache(ttl=60)
        blocked_page = "<form id='captcha-form'></form>" + _publication_search_page('Interruption')
        malformed = '<div class="gs_r gs_or gs_scl" data-rp="0"><div class="gs_ri"></div></div>'
        pages = [MaxTriesExceededException('Blocked'), _publication_search_page(), malformed,
                 blocked_page, _publication_search_page('Recovered')]
        with patch.object(self.navigator, '_get_page', side_effect=pages) as fetch:
            with self.assertRaises(MaxTriesExceededException):
                self.scholarly.search_pubs('paper')
            self.assertEqual(list(self.scholarly.search_pubs('paper')), [])
            self.scholarly.search_pubs('paper')
            self.scholarly.search_pubs('paper')
            self.assertEqual(self._publication_title('paper'), 'Recovered')
            self.assertEqual(self._publication_title('paper'), 'Recovered')
        self.assertEqual(fetch.call_count, 5)

    def test_clearing_cache_during_a_fetch_does_not_resurrect_its_response(self):
        self.scholarly.set_cache(ttl=60)

        def fetch_and_clear(url):
            self.scholarly.clear_cache()
            fetch.side_effect = None
            fetch.return_value = _publication_search_page('Fresh')
            return _publication_search_page('Before clear')

        with patch.object(self.navigator, '_get_page', side_effect=fetch_and_clear) as fetch:
            self.assertEqual(self._publication_title('paper'), 'Before clear')
            self.assertEqual(self._publication_title('paper'), 'Fresh')
            self.assertEqual(self._publication_title('paper'), 'Fresh')
        self.assertEqual(fetch.call_count, 2)

    def test_replacing_configured_proxies_invalidates_cached_results(self):
        self.scholarly.set_cache(ttl=60)
        pages = [_publication_search_page('Before'), _publication_search_page('After')]
        with patch.multiple(self.navigator, pm1=self.navigator.pm1, pm2=self.navigator.pm2,
                            _session1=self.navigator._session1, _session2=self.navigator._session2), \
                patch.object(self.navigator, '_get_page', side_effect=pages) as fetch:
            self.assertEqual(self._publication_title('paper'), 'Before')
            self.scholarly.use_proxy(Mock(), Mock())
            self.assertEqual(self._publication_title('paper'), 'After')
        self.assertEqual(fetch.call_count, 2)

    def test_invalid_cache_settings_are_rejected(self):
        for options in ({'ttl': 0}, {'ttl': -1}, {'ttl': float('inf')}, {'ttl': float('nan')},
                        {'ttl': 10, 'max_entries': 0}, {'ttl': 10, 'max_entries': 2.5}):
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    self.scholarly.set_cache(**options)


class TestPublicationLinks(unittest.TestCase):
    def test_known_zero_citations_never_fetches_the_publication_or_citation_page(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        with patch.object(Navigator(), '_get_page') as get_page:
            for source in (PublicationSource.AUTHOR_PUBLICATION_ENTRY, PublicationSource.PUBLICATION_SEARCH_SNIPPET):
                with self.subTest(source=source):
                    publication = {'container_type': 'Publication', 'source': source, 'bib': {},
                                   'filled': False, 'num_citations': 0, 'author_pub_id': 'author:paper',
                                   'url_scholarbib': '/scholar?output=cite'}
                    self.assertEqual(list(scholarly.citedby(publication)), [])
        get_page.assert_not_called()

    def test_unknown_citation_count_can_be_resolved_from_a_profile(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        publication = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                       'bib': {}, 'filled': False, 'author_pub_id': 'author:paper'}
        with patch.object(Navigator(), '_get_page', return_value='<div id="gsc_oci_title">Paper</div>') as get_page:
            self.assertEqual(list(scholarly.citedby(publication)), [])
        get_page.assert_called_once()
        self.assertIn('citation_for_view=author:paper', get_page.call_args.args[0])

    def test_positive_citations_still_use_the_citation_url(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        html = '''
            <div id="gs_res_glb" data-sva="/save?id={id}"></div>
            <div class="gs_r gs_or gs_scl" data-cid="citing" data-rp="0">
              <div class="gs_ri"><h3 class="gs_rt">Citing Article</h3>
                <div class="gs_a">A Author - example.org</div><div class="gs_fl"></div>
              </div>
            </div>
        '''
        publication = {'container_type': 'Publication', 'source': PublicationSource.PUBLICATION_SEARCH_SNIPPET,
                       'filled': True, 'num_citations': 1, 'citedby_url': '/scholar?cites=42'}
        with patch.object(Navigator(), '_get_page', return_value=html) as get_page:
            self.assertEqual([record['bib']['title'] for record in scholarly.citedby(publication)], ['Citing Article'])
        get_page.assert_called_once_with('https://scholar.google.com/scholar?cites=42')

    def test_related_search_does_not_refetch_records_that_cannot_supply_a_link(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        with patch.object(Navigator(), '_get_page') as get_page:
            for source, filled in ((PublicationSource.AUTHOR_PUBLICATION_ENTRY, True),
                                   (PublicationSource.PUBLICATION_SEARCH_SNIPPET, False)):
                with self.subTest(source=source, filled=filled):
                    publication = {'container_type': 'Publication', 'source': source, 'filled': filled,
                                   'bib': {}, 'author_pub_id': 'author:paper'}
                    self.assertEqual(list(scholarly.get_related_articles(publication)), [])
        get_page.assert_not_called()

    def test_related_search_fills_an_author_publication_once(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator
        from scholarly.data_types import PublicationSource

        for link in ('', '<a href="/scholar?q=related:x:scholar.google.com/">Related articles</a>'):
            with self.subTest(link=link):
                publication = {'container_type': 'Publication', 'source': PublicationSource.AUTHOR_PUBLICATION_ENTRY,
                               'filled': False, 'bib': {}, 'author_pub_id': 'author:paper'}
                html = ('<div id="gsc_oci_title">Paper</div><div class="gs_scl">'
                        '<div class="gsc_oci_field">Scholar articles</div>'
                        f'<div class="gsc_oci_value">{link}</div></div>')
                with patch.object(Navigator(), '_get_page', side_effect=[html, '<html></html>']) as get_page:
                    self.assertEqual(list(scholarly.get_related_articles(publication)), [])
                urls = [request.args[0] for request in get_page.call_args_list]
                self.assertIn('citation_for_view=author:paper', urls[0])
                if link:
                    self.assertEqual(urls[1:], ['https://scholar.google.com/scholar?q=related:x:scholar.google.com/'])
                else:
                    self.assertEqual(len(urls), 1)


class TestCsvExports(unittest.TestCase):
    def test_mandates_preserve_utf8_bom_unicode_and_downloaded_line_endings(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        contents = '\ufeffFunder,Overall\r\nFundación 東京,95%\r\n'
        with TemporaryDirectory() as directory:
            destination = Path(directory) / 'mandates.csv'
            with patch.object(Navigator(), '_get_page', return_value=contents):
                result = scholarly.download_mandates_csv(destination, include_links=False)

            self.assertEqual(result, contents)
            self.assertEqual(destination.read_bytes(), contents.encode('utf-8'))
            with destination.open(encoding='utf-8-sig', newline='') as source:
                self.assertEqual(list(csv.DictReader(source)), [{'Funder': 'Fundación 東京', 'Overall': '95%'}])

    def test_journals_keep_single_crlf_separators_and_quoted_multiline_fields(self):
        from scholarly import scholarly

        journals = {1: {'name': 'Revista 東京', 'h5_index': 12, 'h5_median': 15, 'comment': 'Área, sección\nLínea 2'}}
        with TemporaryDirectory() as directory:
            destination = Path(directory) / 'journals.csv'
            with patch.object(scholarly, 'get_journals', return_value=journals):
                result = scholarly.save_journals_csv(destination, include_comments=True)

            self.assertIs(result, journals)
            expected = 'Publication,h5-index,h5-median,Comment\r\nRevista 東京,12,15,"Área, sección\nLínea 2"\r\n'
            self.assertEqual(destination.read_bytes(), expected.encode('utf-8'))
            with destination.open(encoding='utf-8', newline='') as source:
                self.assertEqual(list(csv.DictReader(source)), [{
                    'Publication': 'Revista 東京', 'h5-index': '12', 'h5-median': '15', 'Comment': 'Área, sección\nLínea 2',
                }])

    def test_exports_report_missing_directories_and_locked_files(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        exports = ((scholarly.download_mandates_csv, {'include_links': False, 'overwrite': True}),
                   (scholarly.save_journals_csv, {}))
        with TemporaryDirectory() as directory, \
                patch.object(Navigator(), '_get_page', return_value='Funder,Overall\r\nA,95%\r\n'), \
                patch.object(scholarly, 'get_journals', return_value={}):
            for export, options in exports:
                with self.subTest(export=export.__name__):
                    missing = Path(directory) / 'missing' / 'export.csv'
                    with self.assertRaises(FileNotFoundError):
                        export(missing, **options)
                    self.assertFalse(missing.exists())

                    locked = Path(directory) / 'locked.csv'
                    locked.write_bytes(b'existing export')
                    with patch('scholarly._scholarly.open', create=True,
                               side_effect=PermissionError('File is locked')):
                        with self.assertRaisesRegex(PermissionError, 'File is locked'):
                            export(locked, **options)
                    self.assertEqual(locked.read_bytes(), b'existing export')

    def test_mandates_preserve_existing_file_without_overwrite_permission(self):
        from scholarly import scholarly
        from scholarly._navigator import Navigator

        with TemporaryDirectory() as directory, patch.object(Navigator(), '_get_page') as get_page:
            destination = Path(directory) / 'mandates.csv'
            destination.write_bytes(b'existing export')
            with self.assertRaisesRegex(ValueError, 'already exists'):
                scholarly.download_mandates_csv(destination, include_links=False)

            get_page.assert_not_called()
            self.assertEqual(destination.read_bytes(), b'existing export')


class TestRequestAttempts(unittest.TestCase):
    def setUp(self):
        from scholarly._navigator import Navigator

        self.navigator = Navigator()
        self.primary = Mock(proxy_mode=None)
        self.primary.has_proxy.return_value = False
        self.secondary = Mock(proxy_mode=None)
        self.secondary.has_proxy.return_value = False
        self.session = Mock()
        self.secondary_session = Mock()
        self.enter_patch(patch.multiple(
            self.navigator, pm1=self.primary, pm2=self.secondary,
            _session1=self.session, _session2=self.secondary_session,
            _max_retries=1, got_403=False,
        ))
        self.enter_patch(patch('scholarly._navigator.time.sleep'))

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_terminal_failures_consume_the_attempt_without_renewing_session(self):
        from requests.exceptions import Timeout

        from scholarly import MaxTriesExceededException

        cases = {
            'forbidden': Mock(status_code=403, text='Forbidden'),
            'rate_limited': Mock(status_code=429, text='Too many requests'),
            'captcha': Mock(status_code=200, text='<div id="recaptcha">'),
            'dos': Mock(status_code=200, text='<div class="rc-doscaptcha-body">'),
            'timeout': Timeout(),
        }
        success = Mock(status_code=200, text='unexpected extra request')
        for kind, failure in cases.items():
            with self.subTest(kind=kind):
                self.navigator._session1 = self.session
                self.navigator.got_403 = False
                self.primary.reset_mock()
                self.session.get.reset_mock(side_effect=True)
                self.session.get.side_effect = [failure, success]
                self.primary._handle_captcha2.return_value = self.session
                self.primary.get_next_proxy.return_value = (self.session, 5)
                with self.assertRaises(MaxTriesExceededException):
                    self.navigator._get_page('https://example.invalid/scholar')
                self.session.get.assert_called_once()
                self.primary._new_session.assert_not_called()
                self.primary._handle_captcha2.assert_not_called()
                self.primary.get_next_proxy.assert_not_called()

    def test_retry_after_403_uses_the_renewed_session(self):
        self.navigator._set_retries(2)
        self.session.get.side_effect = [
            Mock(status_code=403, text='Forbidden'),
            Mock(status_code=200, text='stale session'),
        ]
        renewed = self.primary._new_session.return_value
        renewed.get.return_value = Mock(status_code=200, text='renewed session')

        self.assertEqual(self.navigator._get_page('https://example.invalid/scholar'), 'renewed session')
        self.session.get.assert_called_once()
        renewed.get.assert_called_once()

    def test_fallback_shares_the_budget_between_proxies(self):
        from scholarly import MaxTriesExceededException

        self.navigator._set_retries(2)
        self.secondary_session.get.return_value = Mock(status_code=404, text='Not found')
        self.session.get.return_value = Mock(status_code=404, text='Not found')

        with self.assertRaises(MaxTriesExceededException):
            self.navigator._get_page('https://example.invalid/citations?user=test')

        self.secondary_session.get.assert_called_once()
        self.session.get.assert_called_once()

    def test_zero_attempts_makes_no_requests(self):
        from scholarly import MaxTriesExceededException

        self.navigator._set_retries(0)
        with self.assertRaises(MaxTriesExceededException):
            self.navigator._get_page('https://example.invalid/citations?user=test')

        self.session.get.assert_not_called()
        self.secondary_session.get.assert_not_called()

    def test_exhaustion_reports_status_route_and_total_attempts_without_query_secrets(self):
        from scholarly import MaxTriesExceededException
        from scholarly.data_types import ProxyMode

        self.navigator._set_retries(2)
        self.primary.proxy_mode = ProxyMode.SINGLEPROXY
        self.secondary_session.get.return_value = Mock(status_code=404, text='Not found')
        self.session.get.return_value = Mock(status_code=429, text='Rate limited')
        with self.assertRaises(MaxTriesExceededException) as error:
            self.navigator._get_page('https://example.invalid/citations?user=private')

        self.assertEqual(error.exception.url, 'https://example.invalid/citations')
        self.assertEqual(error.exception.attempts, 2)
        self.assertEqual(error.exception.proxy_mode, ProxyMode.SINGLEPROXY)
        self.assertEqual(error.exception.status_code, 429)
        self.assertNotIn('private', str(error.exception))

    def test_network_errors_keep_safe_context_and_code_errors_propagate(self):
        from httpx import ConnectError
        from scholarly import MaxTriesExceededException

        url = 'https://name:private@example.invalid/scholar'
        self.session.get.side_effect = ConnectError('sensitive proxy URL')
        with self.assertRaises(MaxTriesExceededException) as error:
            self.navigator._get_page(url)
        self.assertEqual(error.exception.url, 'https://example.invalid/scholar')
        self.assertEqual(error.exception.failure, 'ConnectError')
        self.assertIsNone(error.exception.status_code)

        self.session.get.side_effect = TypeError('unexpected code error')
        with self.assertRaisesRegex(TypeError, 'unexpected code error'):
            self.navigator._get_page(url)


class _ProxyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(('GET', self.path))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"origin": "proxy"}')

    def do_CONNECT(self):
        self.server.requests.append(('CONNECT', self.path))
        self.send_error(502)

    def log_message(self, *args):
        pass


class TestSeleniumDrivers(unittest.TestCase):
    def setUp(self):
        from scholarly import ProxyGenerator

        self.proxy = ProxyGenerator()
        self.addCleanup(self.proxy._close_session)

    def test_chrome_uses_service_for_an_explicit_driver_and_passes_proxy_in_options(self):
        from selenium import webdriver

        http_session = self.proxy.get_session()
        with patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.SingleProxy('http://localhost:8080', 'http://[::1]:8443'))
        self.assertTrue(http_session.is_closed)
        http_session = self.proxy.get_session()
        with patch('shutil.which', return_value='path/to/chromedriver'), \
                patch.object(webdriver, 'Chrome', autospec=True) as chrome:
            self.assertIs(self.proxy._get_chrome_webdriver(), chrome.return_value)

        kwargs = chrome.call_args.kwargs
        self.assertEqual(kwargs['service'].path, 'path/to/chromedriver')
        self.assertEqual(kwargs['options'].to_capabilities()['proxy'], {
            'proxyType': 'manual', 'httpProxy': 'localhost:8080', 'sslProxy': '[::1]:8443',
        })
        chrome.return_value.get.assert_called_once_with('https://scholar.google.com')
        self.assertIs(self.proxy.get_session(), http_session)
        self.assertFalse(http_session.is_closed)

    def test_firefox_can_delegate_driver_discovery_and_use_a_socks_proxy(self):
        from selenium import webdriver

        with patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.SingleProxy('socks5://127.0.0.1:9050'))
        with patch('shutil.which', return_value=None), \
                patch.object(webdriver, 'Firefox', autospec=True) as firefox:
            self.assertIs(self.proxy._get_firefox_webdriver(), firefox.return_value)

        kwargs = firefox.call_args.kwargs
        self.assertIsNone(kwargs.get('service'))
        self.assertEqual(kwargs['options'].to_capabilities()['proxy'], {
            'proxyType': 'manual', 'socksProxy': '127.0.0.1:9050', 'socksVersion': 5,
        })

    def test_browser_rejects_authenticated_proxy_without_launching(self):
        from selenium import webdriver
        from selenium.common.exceptions import WebDriverException

        with patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.SingleProxy('http://user:secret@localhost:8080'))
        session = self.proxy.get_session()
        with patch.object(webdriver, 'Firefox', autospec=True) as firefox:
            with self.assertRaisesRegex(WebDriverException, 'proxy authentication') as error:
                self.proxy._get_firefox_webdriver()

        self.assertNotIn('secret', str(error.exception))
        firefox.assert_not_called()
        self.assertIs(self.proxy.get_session(), session)
        self.assertFalse(session.is_closed)

    def test_unproxied_fallback_keeps_browser_options_direct(self):
        from selenium import webdriver
        from selenium.common.exceptions import WebDriverException

        with patch('shutil.which', return_value=None), \
                patch.object(webdriver, 'Firefox', side_effect=WebDriverException), \
                patch.object(webdriver, 'Chrome', autospec=True) as chrome:
            self.assertIs(self.proxy._get_webdriver(), chrome.return_value)

        kwargs = chrome.call_args.kwargs
        self.assertIsNone(kwargs['service'])
        self.assertNotIn('proxy', kwargs['options'].to_capabilities())


class TestBrowserCookieTransfer(unittest.TestCase):
    url = 'https://scholar.example/papers'

    def setUp(self):
        from scholarly import ProxyGenerator

        self.proxy = ProxyGenerator()
        self.session = self.proxy.get_session()
        self.addCleanup(self.session.close)
        self.driver = Mock(current_url=self.url)
        self.driver.get_cookies.return_value = []
        self.expires = int(time()) + 3600

    def _transfer(self):
        with patch.object(self.proxy, '_get_webdriver', return_value=self.driver), \
                patch('scholarly._proxy_generator.WebDriverWait'):
            return self.proxy._handle_captcha2(self.url)

    def test_import_preserves_attributes_and_keeps_cookies_scoped(self):
        browser_cookie = {
            'name': 'persistent', 'value': 'example', 'domain': '.scholar.example',
            'path': '/papers', 'secure': True, 'httpOnly': True, 'sameSite': 'Lax',
            'expiry': self.expires, 'unknownAttribute': True,
        }
        original = browser_cookie.copy()
        self.driver.get_cookies.return_value = [
            browser_cookie,
            {'name': 'session', 'value': 'local', 'path': '/'},
            {'name': 'foreign', 'value': 'excluded', 'domain': 'other.example'},
            {'name': 'suffix', 'value': 'excluded', 'domain': 'olar.example'},
            {'name': 'expired', 'value': 'old', 'expiry': self.expires - 7200},
        ]

        self.assertIs(self._transfer(), self.session)

        self.assertEqual(browser_cookie, original)
        cookies = {cookie.name: cookie for cookie in self.session.cookies.jar}
        self.assertEqual(set(cookies), {'persistent', 'session', 'expired'})
        persistent = cookies['persistent']
        self.assertEqual((persistent.domain, persistent.path), ('.scholar.example', '/papers'))
        self.assertEqual(persistent.expires, self.expires)
        self.assertTrue(persistent.secure)
        self.assertTrue(persistent.has_nonstandard_attr('HttpOnly'))
        self.assertEqual(persistent.get_nonstandard_attr('SameSite'), 'Lax')
        self.assertTrue(cookies['session'].discard)
        self.assertFalse(cookies['session'].domain_specified)
        request_cookies = self.session.build_request('GET', self.url).headers['cookie']
        self.assertIn('persistent=example', request_cookies)
        self.assertNotIn('expired=', request_cookies)
        for url in ('http://scholar.example/papers', 'https://scholar.example/elsewhere'):
            with self.subTest(url=url):
                self.assertNotIn('persistent=', self.session.build_request('GET', url).headers.get('cookie', ''))
        self.assertNotIn('cookie', self.session.build_request('GET', 'https://other.example/papers').headers)

    def test_cookies_from_httpx_keep_their_flags_in_webdriver(self):
        import httpx

        headers = {'Set-Cookie': 'existing=value; Path=/papers; Secure; HttpOnly; SameSite=Strict; '
                                f'Expires={formatdate(self.expires, usegmt=True)}'}
        self.session.cookies.extract_cookies(httpx.Response(200, headers=headers,
                                                           request=httpx.Request('GET', self.url)))
        self.session.cookies.set('foreign', 'excluded', domain='other.example')

        self._transfer()

        self.driver.add_cookie.assert_called_once_with({
            'name': 'existing', 'value': 'value', 'path': '/papers', 'secure': True,
            'httpOnly': True, 'sameSite': 'Strict', 'expiry': self.expires,
        })

    def test_cross_domain_navigation_does_not_import_browser_cookies(self):
        def redirect(_url):
            self.driver.current_url = 'https://other.example/papers'

        self.driver.get.side_effect = redirect
        self._transfer()

        self.driver.get_cookies.assert_not_called()
        self.assertFalse(self.session.cookies)


class TestProxyTransport(unittest.TestCase):
    def setUp(self):
        from scholarly import ProxyGenerator

        self.proxy = ProxyGenerator()
        self.addCleanup(lambda: self.proxy.get_session().close())

    def _start_proxy(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), _ProxyHandler)
        server.requests = []
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return f'127.0.0.1:{server.server_port}', server.requests

    def test_http_and_https_use_distinct_proxy_routes(self):
        import httpx

        http_address, http_requests = self._start_proxy()
        https_address, https_requests = self._start_proxy()
        with patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.SingleProxy(http_address, f'http://{https_address}'))

        session = self.proxy.get_session()
        self.assertEqual(session.get('http://first.invalid', timeout=2).status_code, 200)
        with self.assertRaisesRegex(httpx.ProxyError, '502'):
            session.get('https://second.invalid', timeout=2)
        self.assertEqual(http_requests, [('GET', 'http://first.invalid/')])
        self.assertEqual(https_requests, [('CONNECT', 'second.invalid:443')])

    def test_proxy_validation_uses_the_https_proxy(self):
        http_address, http_requests = self._start_proxy()
        https_address, https_requests = self._start_proxy()
        with patch.dict('os.environ', {'NO_PROXY': '*'}):
            self.assertFalse(self.proxy.SingleProxy(http_address, f'http://{https_address}'))

        self.assertEqual(http_requests, [])
        self.assertEqual(https_requests, [('CONNECT', 'httpbin.org:443')])

    def test_a_failed_replacement_keeps_the_previous_proxy(self):
        address, proxy_requests = self._start_proxy()
        with patch.object(self.proxy, '_check_proxy', side_effect=[True, False]):
            self.assertTrue(self.proxy.SingleProxy(https=address))
            self.assertFalse(self.proxy.SingleProxy(http='replacement.invalid'))

        session, _ = self.proxy.get_next_proxy()
        self.assertEqual(session.get('http://target.invalid', timeout=2).status_code, 200)
        self.assertEqual(proxy_requests, [('GET', 'http://target.invalid/')])

    def test_client_creation_failure_leaves_the_active_session_open(self):
        session = self.proxy.get_session()
        with patch.object(self.proxy, '_check_proxy', return_value=True), \
                patch.object(self.proxy, '_create_session', side_effect=ValueError):
            with self.assertRaises(ValueError):
                self.proxy.SingleProxy('replacement.invalid')

        self.assertIs(self.proxy.get_session(), session)
        self.assertFalse(session.is_closed)

    def test_socks_transport_can_be_created(self):
        with patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.SingleProxy('socks5://127.0.0.1:9050'))

        self.assertFalse(self.proxy.get_session().is_closed)


class TestFreeProxies(unittest.TestCase):
    def setUp(self):
        from scholarly import ProxyGenerator

        self.proxy = ProxyGenerator()
        self.addCleanup(lambda: self.proxy.get_session().close())
        self.clock = 0
        clock = patch('scholarly._proxy_generator.time', new=Mock(
            time=lambda: self.clock, monotonic=lambda: self.clock, sleep=self.advance_clock,
        ))
        clock.start()
        self.addCleanup(clock.stop)

    def advance_clock(self, seconds):
        self.clock += seconds

    def test_empty_lists_return_false_after_the_wait_window(self):
        from fp.fp import FreeProxy

        direct = self.proxy.get_session()
        with patch.object(FreeProxy, 'get_proxy_list', autospec=True, return_value=[]) as lists, \
                patch.object(self.proxy, '_check_proxy') as check_proxy:
            self.assertFalse(self.proxy.FreeProxies(wait_time=2))

        self.assertEqual([entry.kwargs for entry in lists.call_args_list],
                         [{'repeat': False}, {'repeat': True}])
        check_proxy.assert_not_called()
        self.assertIs(self.proxy.get_session(), direct)
        self.assertFalse(self.proxy.has_proxy())

    def test_an_initially_empty_list_can_recover(self):
        from fp.fp import FreeProxy

        with patch.object(FreeProxy, 'get_proxy_list', autospec=True,
                          side_effect=[[], ['127.0.0.1:9000']]), \
                patch.object(self.proxy, '_check_proxy', return_value=True) as check_proxy:
            self.assertTrue(self.proxy.FreeProxies(wait_time=2))

        check_proxy.assert_called_once_with({
            'http://': 'http://127.0.0.1:9000', 'https://': 'http://127.0.0.1:9000',
        })

    def test_a_rejected_address_is_not_checked_again_in_the_next_list(self):
        from fp.fp import FreeProxy

        with patch.object(FreeProxy, 'get_proxy_list', autospec=True,
                          return_value=['127.0.0.1:9000']), \
                patch.object(self.proxy, '_check_proxy', return_value=False) as check_proxy:
            self.assertFalse(self.proxy.FreeProxies(wait_time=2))

        check_proxy.assert_called_once()

    def test_last_candidate_is_used_before_refreshing_the_list(self):
        from fp.fp import FreeProxy

        address = '127.0.0.1:9000'
        replacement = '127.0.0.1:9001'
        with patch.object(FreeProxy, 'get_proxy_list', autospec=True,
                          side_effect=[[address], [replacement, address]]) as lists, \
                patch.object(self.proxy, '_check_proxy', return_value=True) as check_proxy:
            self.assertTrue(self.proxy.FreeProxies(wait_time=2))
            lists.assert_called_once()
            active = self.proxy.get_session()
            session, _ = self.proxy.get_next_proxy()

        self.assertIsNot(session, active)
        self.assertTrue(active.is_closed)
        self.assertEqual(check_proxy.call_args_list, [
            call({'http://': f'http://{url}', 'https://': f'http://{url}'})
            for url in (address, replacement)
        ])
        self.assertEqual(lists.call_args.kwargs, {'repeat': True})

    def test_exhaustion_after_a_working_proxy_raises_the_public_error(self):
        from fp.errors import FreeProxyException
        from fp.fp import FreeProxy

        from scholarly import MaxTriesExceededException

        with patch.object(FreeProxy, 'get_proxy_list', autospec=True,
                          side_effect=[['127.0.0.1:9000'], FreeProxyException('unavailable')]), \
                patch.object(self.proxy, '_check_proxy', return_value=True):
            self.assertTrue(self.proxy.FreeProxies(wait_time=2))
            active = self.proxy.get_session()
            with self.assertRaises(MaxTriesExceededException):
                self.proxy.get_next_proxy()

        self.assertIs(self.proxy.get_session(), active)
        self.assertFalse(active.is_closed)
        self.assertFalse(self.proxy.has_proxy())
