from __future__ import absolute_import
from __future__ import division
from __future__ import print_function
from __future__ import unicode_literals
from threading import Lock
from typing import Generator, List, Optional
from ._proxy_generator import ProxyGenerator, MaxTriesExceededException, DOSException
from ._search_cache import _SearchCache

from bs4 import BeautifulSoup

import codecs
import logging
import random
import re
import time
from urllib.parse import urlsplit
from requests.exceptions import RequestException, Timeout
from httpx import RequestError, TimeoutException
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from .publication_parser import _PUBLICATION_CACHE_SELECTOR, _SearchScholarIterator
from .author_parser import AuthorParser, _organization_id_from_href
from .publication_parser import PublicationParser
from .data_types import Author, OrganizationResult, Publication, PublicationSource, ProxyMode


_AUTHOR_CACHE_SELECTOR = 'div.gsc_1usr h3[class*="name"] a[href]'


def _diagnostic_url(url: str) -> str:
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rsplit('@', 1)[-1], query='', fragment='').geturl()


class Singleton(type):
    _instances = {}

    def __call__(cls, *args, **kwargs):
        if cls not in cls._instances:
            cls._instances[cls] = super(Singleton, cls).__call__(*args,
                                                                 **kwargs)
        return cls._instances[cls]


class Navigator(object, metaclass=Singleton):
    """A class used to navigate pages on google scholar."""

    def __init__(self):
        super(Navigator, self).__init__()
        self.logger = logging.getLogger('scholarly')
        self._TIMEOUT = 5
        self._max_retries = 5
        self._search_cache = None
        self._cache_config_lock = Lock()
        # A Navigator instance has two proxy managers, each with their session.
        # `pm1` manages the primary, premium proxy.
        # `pm2` manages the secondary, inexpensive proxy.
        self.pm1 = ProxyGenerator()
        self.pm2 = ProxyGenerator()
        self._session1 = self.pm1.get_session()
        self._session2 = self.pm2.get_session()
        self.got_403 = False


    def set_logger(self, enable: bool) -> None:
        """Enable or disable the logger for google scholar."""

        self.logger.setLevel((logging.INFO if enable else logging.CRITICAL))

    def set_timeout(self, timeout: int) -> None:
        """Set timeout period in seconds for scholarly"""
        if timeout >= 0:
            self._TIMEOUT = timeout

    def set_cache(self, ttl: Optional[float], max_entries: int) -> None:
        cache = _SearchCache(ttl, max_entries) if ttl is not None else None
        with self._cache_config_lock:
            self._search_cache = cache

    def clear_cache(self) -> None:
        with self._cache_config_lock:
            cache = self._search_cache
            if cache is not None:
                # In-flight requests can only write to the discarded cache.
                self._search_cache = _SearchCache(cache.ttl, cache.max_entries)

    def use_proxy(self, pg1: Optional[ProxyGenerator], pg2: Optional[ProxyGenerator] = None) -> None:
        if pg1 is not None:
            self.pm1 = pg1

        if pg2 is not None:
            self.pm2 = pg2
        else:
            self.pm2 = ProxyGenerator()
            proxy_works = self.pm2.FreeProxies()
            if not proxy_works:
                self.logger.info("FreeProxy as a secondary proxy is not working. "
                                 "Using the primary proxy for all requests")
                self.pm2 = pg1

        self._session1 = self.pm1.get_session()
        self._session2 = self.pm2.get_session()
        self.clear_cache()

    def _new_session(self, premium=True, **kwargs):
        self.got_403 = False
        if premium:
            self._session1 = self.pm1._new_session(**kwargs)
            return self._session1
        self._session2 = self.pm2._new_session(**kwargs)
        return self._session2


    def _get_page(self, pagerequest: str, premium: bool = False, *,
                  remaining: Optional[int] = None, attempts: int = 0) -> str:
        """Return the data from a webpage

        :param pagerequest: the page url
        :type pagerequest: str
        :param premium: whether or not to use the premium proxy right away
        :type premium: bool
        :returns: the text from a webpage
        :rtype: {str}
        :raises: MaxTriesExceededException, DOSException
        """
        self.logger.info("Getting %s", _diagnostic_url(pagerequest))
        if remaining is None:
            remaining = self._max_retries
        tries = 0
        if ("citations?" in pagerequest) and (not premium):
            pm = self.pm2
            session = self._session2
            premium = False
        else:
            pm = self.pm1
            session = self._session1
            premium = True
        base_timeout = 60 if pm.proxy_mode is ProxyMode.SCRAPERAPI else self._TIMEOUT
        timeout = base_timeout
        status_code = None
        failure = None
        # Keep one attempt for the primary proxy when the request starts on the secondary.
        reserved = 1 if not premium and remaining > 1 else 0
        while remaining > reserved:
            remaining -= 1
            tries += 1
            attempts += 1
            can_retry = remaining > reserved
            status_code = None
            failure = None
            try:
                w = random.uniform(1,2)
                time.sleep(w)
                resp = session.get(pagerequest, timeout=timeout)
                status_code = resp.status_code

                has_captcha = self._requests_has_captcha(resp.text)

                if resp.status_code == 200 and not has_captcha:
                    return resp.text
                failure = 'captcha' if has_captcha else 'http_status'
                redirected = resp.status_code == 302 and resp.has_redirect_location and not has_captcha
                if redirected:
                    self.logger.debug("Got a redirect.")
                    pagerequest = resp.headers["location"]
                if not can_retry:
                    break
                if resp.status_code == 404:
                    # If the scholar_id was approximate, it first appears as
                    # 404 (or 302), and then gets redirected to the correct profile.
                    # In such cases, we need to try again with the same session.
                    # See https://github.com/scholarly-python-package/scholarly/issues/469.
                    self.logger.debug("Got a 404 error. Attempting with same proxy")
                    continue
                elif has_captcha:
                    self.logger.info("Got a captcha request.")
                    session = pm._handle_captcha2(pagerequest)
                    continue  # Retry request within same session
                elif resp.status_code == 403:
                    self.logger.info("Got an access denied error (403).")
                    if not pm.has_proxy():
                        self.logger.info("No other connections possible.")
                        if not self.got_403:
                            self.logger.info("Retrying immediately with another session.")
                        else:
                            if pm.proxy_mode not in (ProxyMode.LUMINATI, ProxyMode.SCRAPERAPI):
                                w = random.uniform(60, 2*60)
                                self.logger.info("Will retry after %.2f seconds (with another session).", w)
                                time.sleep(w)
                        session = self._new_session(premium=premium)
                        self.got_403 = True

                        continue # Retry request within same session
                    else:
                        self.logger.info("We can use another connection... let's try that.")
                elif not redirected:
                    self.logger.info("""Response code %d.
                                    Retrying...""", resp.status_code)

            except DOSException:
                failure = 'DOSException'
                if can_retry and not pm.has_proxy():
                    self.logger.info("No other connections possible.")
                    w = random.uniform(60, 2*60)
                    self.logger.info("Will retry after %.2f seconds (with the same session).", w)
                    time.sleep(w)
                    continue
            except (Timeout, TimeoutException) as e:
                failure = type(e).__name__
                self.logger.info("Timeout while fetching page (%s).", failure)
                if can_retry and timeout < 3 * base_timeout:
                    self.logger.info("Increasing timeout and retrying within same session.")
                    timeout += base_timeout
                    continue
                self.logger.info("Giving up this session.")
            except (RequestException, RequestError, WebDriverException) as e:
                failure = type(e).__name__
                self.logger.info("Request failed (%s).", failure)

            if not can_retry:
                break
            try:
                session, timeout = pm.get_next_proxy(num_tries = tries, old_timeout = timeout, old_proxy=pm._proxies.get('http', None))
            except MaxTriesExceededException:
                self.logger.info("No more proxy candidates for this route.")
                break

        # If secondary proxy does not work, try again primary proxy.
        if not premium and remaining:
            return self._get_page(pagerequest, True, remaining=remaining, attempts=attempts)
        raise MaxTriesExceededException("Cannot Fetch from Google Scholar.", url=_diagnostic_url(pagerequest),
                                        attempts=attempts, proxy_mode=pm.proxy_mode, status_code=status_code,
                                        failure=failure)


    def _set_retries(self, num_retries: int) -> None:
        if (num_retries < 0):
            raise ValueError("num_retries must not be negative")
        self._max_retries = num_retries


    def _requests_has_captcha(self, text) -> bool:
        """Tests whether some html text contains a captcha.

        :param text: the webpage text
        :type text: str
        :returns: whether or not the site contains a captcha
        :rtype: {bool}
        """
        return self._has_captcha(
            lambda i : f'id="{i}"' in text,
            lambda c : f'class="{c}"' in text,
        )

    def _webdriver_has_captcha(self, premium=True) -> bool:
        """Tests whether the current webdriver page contains a captcha.

        :returns: whether or not the site contains a captcha
        :rtype: {bool}
        """
        pm = self.pm1 if premium else self.pm2
        return self._has_captcha(
            lambda i : len(pm._get_webdriver().find_elements(By.ID, i)) > 0,
            lambda c : len(pm._get_webdriver().find_elements(By.CLASS_NAME, c)) > 0,
        )

    def _has_captcha(self, got_id, got_class) -> bool:
        _CAPTCHA_IDS = [
            "gs_captcha_ccl", # the normal captcha div
            "recaptcha", # the form used on full-page captchas
            "captcha-form", # another form used on full-page captchas
        ]
        _DOS_CLASSES = [
            "rc-doscaptcha-body",
        ]
        if any([got_class(c) for c in _DOS_CLASSES]):
            raise DOSException()
        return any([got_id(i) for i in _CAPTCHA_IDS])

    def _can_cache_search_page(self, soup: BeautifulSoup, selector: str) -> bool:
        if not soup.select_one(selector):
            return False
        try:
            return not self._has_captcha(lambda value: soup.find(id=value), lambda value: soup.find(class_=value))
        except DOSException:
            return False

    def _get_soup(self, url: str, *, cache_selector: Optional[str] = None) -> BeautifulSoup:
        """Return the BeautifulSoup for a page on scholar.google.com"""
        selector = cache_selector or ''
        cache = self._search_cache if selector else None
        key = (url, selector)
        cached_html = cache.get(key) if cache is not None else None
        html = cached_html
        if html is None:
            html = self._get_page('https://scholar.google.com{0}'.format(url)).replace(u'\xa0', u' ')
        res = BeautifulSoup(html, 'html.parser')
        if cache is not None and cached_html is None and self._can_cache_search_page(res, selector):
            cache.store(key, html)
        library = res.find('div', id='gs_res_glb')
        if library is not None:
            self.publib = library.get('data-sva')
        return res

    def search_authors(self, url: str) -> Generator[Author, None, None]:
        """Generator that returns Author objects from the author search page"""
        soup = self._get_soup(url, cache_selector=_AUTHOR_CACHE_SELECTOR)

        author_parser = AuthorParser(self)
        while True:
            rows = soup.find_all('div', 'gsc_1usr')
            self.logger.info("Found %d authors", len(rows))
            for row in rows:
                yield author_parser.get_author(row)
            cls1 = 'gs_btnPR gs_in_ib gs_btn_half '
            cls2 = 'gs_btn_lsb gs_btn_srt gsc_pgn_pnx'
            next_button = soup.find(class_=cls1+cls2)  # Can be improved
            if next_button and 'disabled' not in next_button.attrs:
                self.logger.info("Loading next page of authors")
                url = next_button['onclick'][17:-1]
                url = codecs.getdecoder("unicode_escape")(url)[0]
                soup = self._get_soup(url, cache_selector=_AUTHOR_CACHE_SELECTOR)
            else:
                self.logger.info("No more author pages")
                break

    def search_publication(self, url: str,
                           filled: bool = False) -> Optional[Publication]:
        """Search by scholar query and return a single Publication object

        :param url: the url to be searched at
        :type url: str
        :param filled: Whether publication should be filled, defaults to False
        :type filled: bool, optional
        :returns: the first publication, or None when the page has no results
        """
        soup = self._get_soup(url, cache_selector=_PUBLICATION_CACHE_SELECTOR)
        row = soup.find('div', class_='gs_or')
        if row is None:
            return None
        publication_parser = PublicationParser(self)
        pub = publication_parser.get_publication(row, PublicationSource.PUBLICATION_SEARCH_SNIPPET)
        if filled:
            pub = publication_parser.fill(pub)
        return pub

    def search_publications(self, url: str) -> _SearchScholarIterator:
        """Returns a Publication Generator given a url

        :param url: the url where publications can be found.
        :type url: str
        :returns: An iterator of Publications
        :rtype: {_SearchScholarIterator}
        """
        return _SearchScholarIterator(self, url)

    def search_author_id(self, id: str, filled: bool = False, sortby: str = "citedby", publication_limit: int = 0) -> Author:
        """Search by author ID and return a Author object
        :param id: the Google Scholar id of a particular author
        :type url: str
        :param filled: If the returned Author object should be filled
        :type filled: bool, optional
        :param sortby: if the object is an author, select the order of the citations in the author page. Either by 'citedby' or 'year'. Defaults to 'citedby'.
        :type sortby: string
        :param publication_limit: Select the max number of publications you want you want to fill for the author. Defaults to no limit.
        :type publication_limit: int
        :returns: an Author object
        :rtype: {Author}
        """
        author_parser = AuthorParser(self)
        res = author_parser.get_author(id)
        if filled:
            res = author_parser.fill(res, sortby=sortby, publication_limit=publication_limit)
        else:
            res = author_parser.fill(res, sections=['basics'], sortby=sortby, publication_limit=publication_limit)
        return res

    def get_organization_name(self, url: str) -> Optional[str]:
        soup = self._get_soup(url)
        heading = soup.select_one('h2.gsc_authors_header')
        if heading is None:
            return None
        for link in heading.find_all('a'):
            if link.get_text(' ', strip=True).casefold() == 'learn more':
                link.decompose()
        return heading.get_text(' ', strip=True) or None

    def search_organization(self, url: str, fromauthor: bool) -> List[OrganizationResult]:
        """Read institution results, optionally checking the first author's profile."""
        soup = self._get_soup(url)
        results: List[OrganizationResult] = []
        for link in soup.select('h3.gsc_inst_res a[href]'):
            organization_id = _organization_id_from_href(link['href'])
            name = link.get_text(' ', strip=True)
            if organization_id and name:
                results.append({'Organization': name, 'id': organization_id})
        if results or not fromauthor:
            return results

        first_author = soup.select_one(_AUTHOR_CACHE_SELECTOR)
        if first_author is None:
            return []
        author_id = re.search(r'[?&]user=([A-Za-z0-9_-]+)(?=[&#]|$)', first_author['href'])
        if author_id is None:
            return []
        author = self.search_author_id(author_id.group(1))
        if 'organization' not in author or 'organization_name' not in author:
            return []
        return [{'Organization': author['organization_name'], 'id': str(author['organization']), 'fromauthor': True}]
