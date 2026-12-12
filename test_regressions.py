import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch


class TestBibtexInstallation(unittest.TestCase):
    def test_public_bibtex_round_trip(self):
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
            '<a href="https://example.org/citation.bib">BibTeX</a>', 'html.parser'
        )
        bibtex = '@article{example, title={Sample Article}, year={2026}}'
        navigator = Navigator()
        with patch.object(navigator, '_get_soup', return_value=citation), \
                patch.object(navigator, '_get_page', return_value=bibtex):
            result = scholarly.bibtex(publication)

        self.assertIn('@article{example,', result)
        self.assertIn('title = {Sample Article}', result)
        self.assertIn('url = {https://example.org/article}', result)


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

        self.assertEqual(titles, ['First Article', 'Second Article'])
        self.assertEqual(results.total_results, 2)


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
