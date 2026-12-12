import re
from typing import Iterator, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit
import arrow
from bs4 import BeautifulSoup, Tag
from ._bibtex import format_entry, parse_entry
from .data_types import BibEntry, Mandate, Publication, PublicationSource


_SCHOLARPUBRE = r'cites=([\d,]*)'
_CITATIONPUB = '/citations?hl=en&view_op=view_citation&citation_for_view={0}'
_SCHOLARPUB = '/scholar?hl=en&oi=bibs&cites={0}'
_CITATIONPUBRE = r'citation_for_view=([\w-]*:[\w-]*)'
_BIBCITE = '/scholar?hl=en&q=info:{0}:scholar.google.com/\
&output=cite&scirp={1}&hl=en'
_CITEDBYLINK = '/scholar?hl=en&cites={0}'
_RELATED_ID = re.compile(r'related:([A-Za-z0-9_-]+):scholar\.google\.com/?')
_MANDATES_URL = '/citations?view_op=view_mandate&hl=en&citation_for_view={0}'
_DOI_NAME = re.compile(r'10\.[0-9]+(?:\.[0-9]+)*/[^\s\x00-\x1f\x7f]+')
_DOI_HOSTS = ('doi.org', 'dx.doi.org')
_AUTHOR_PROFILE_ID = re.compile(r'[A-Za-z0-9_-]+')
_SEARCH_AUTHOR_NOISE = re.compile(r'\d|Proceedings|Conference|Journal|Transactions|[()\[\]]')
_REPORTED_RESULT_COUNT = re.compile(
    r"^\s*(?:page\s+[0-9]+\s+of\s+)?(?:about\s+)?([0-9]+(?:[,.\s'’]+[0-9]+)*)\s+results?\b",
    re.IGNORECASE,
)
_PUBLICATION_CACHE_SELECTOR = 'div.gs_r.gs_or.gs_scl[data-rp] div.gs_ri h3.gs_rt, div.gsc_mpat_ttl a[href]'

_BIB_MAPPING = {
    'ENTRYTYPE': 'pub_type',
    'ID': 'bib_id',
    'year': 'pub_year',
}

_BIB_DATATYPES = {
    'number': 'str',
    'volume': 'str',
}
_BIB_REVERSE_MAPPING = {
    'pub_type': 'ENTRYTYPE',
    'bib_id': 'ID',
}


def _related_scholar_url(href):
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    if (url.scheme in ('', 'http', 'https') and url.netloc.lower() in ('', 'scholar.google.com')
            and url.path == '/scholar'):
        return url._replace(scheme='', netloc='', fragment='')
    return None


def _doi_from_link(link):
    if not isinstance(link, str):
        return None
    try:
        url = urlsplit(link.strip())
        if url.scheme in ('', 'http', 'https') and url.hostname in _DOI_HOSTS:
            name = unquote(url.path[1:], errors='strict')
            if _DOI_NAME.fullmatch(name):
                return name
    except ValueError:
        return None
    return None


def _metadata_doi(value):
    if not isinstance(value, str):
        return None
    name = value.strip()
    if name[:4].lower() == 'doi:':
        name = name[4:].strip()
    return name if _DOI_NAME.fullmatch(name) else _doi_from_link(name)


def _author_id_from_link(href: str) -> str:
    if not href:
        return ''
    try:
        url = urlsplit(href)
    except ValueError:
        return ''
    if (url.path != '/citations' or url.scheme not in ('', 'http', 'https')
            or (url.scheme and not url.netloc) or url.netloc.lower() not in ('', 'scholar.google.com')):
        return ''
    author_id = parse_qs(url.query).get('user', [''])[0]
    return author_id if _AUTHOR_PROFILE_ID.fullmatch(author_id) else ''


def _author_credit_fragments(element: Tag, remaining: Optional[int]) -> Iterator[Tuple[str, str]]:
    """Split on commas outside links so a linked name stays together."""
    name = []
    href = ''
    for node in element.strings:
        if remaining == 0:
            break
        text = str(node)[:remaining]
        if remaining is not None:
            remaining -= len(text)
        link = node.find_parent('a', href=True)
        if link is not None:
            name.append(text)
            href = href or link['href']
            continue
        parts = text.split(',')
        for part in parts[:-1]:
            name.append(part)
            yield ''.join(name), href
            name = []
            href = ''
        name.append(parts[-1])
    yield ''.join(name), href


def _author_credits(element: Tag, *, search_snippet: bool = False) -> Iterator[Tuple[str, str]]:
    remaining = None
    if search_snippet:
        byline = element.get_text().replace('\xa0', ' ').partition(' - ')[0]
        remaining = len(byline)
    for name, href in _author_credit_fragments(element, remaining):
        name = name.strip()
        if search_snippet:
            name = name.replace('\xa0', ' ').replace('&amp;', '&')
            if _SEARCH_AUTHOR_NOISE.search(name):
                continue
            name = name.replace('…', '').strip()
        if name:
            yield name, _author_id_from_link(href)


def remap_bib(parsed_bib: dict, mapping: dict, data_types:dict ={}) -> BibEntry:
    for key, value in mapping.items():
        if key in parsed_bib:
            parsed_bib[value] = parsed_bib.pop(key)

    for key, value in data_types.items():
        if key in parsed_bib:
            if value == 'int':
                parsed_bib[key] = int(parsed_bib[key])

    return parsed_bib

class _SearchScholarIterator(object):
    """Iterator that returns Publication objects from the search page
    I have removed all logging from here for simplicity. -V
    """

    def __init__(self, nav, url: str):
        self._url = url
        self._pubtype = PublicationSource.PUBLICATION_SEARCH_SNIPPET if "/scholar?" in url else PublicationSource.JOURNAL_CITATION_LIST
        self._nav = nav
        self.reported_total = None
        self.observed_count = 0
        self._load_url(url)
        self.total_results = self.reported_total
        if self.total_results is None and not self._soup.find('div', class_='gs_pda'):
            self.total_results = len(self._rows)
        self.pub_parser = PublicationParser(self._nav)

    def _load_url(self, url: str):
        # this is temporary until setup json file
        self._soup = self._nav._get_soup(url, cache_selector=_PUBLICATION_CACHE_SELECTOR)
        self._pos = 0
        self._rows = self._soup.select("div.gs_r.gs_or.gs_scl, div.gsc_mpat_ttl")
        if self.reported_total is None and not self._soup.find('div', class_='gs_pda'):
            self.reported_total = self._get_reported_total()

    def _get_reported_total(self) -> Optional[int]:
        for summary in self._soup.find_all('div', class_='gs_ab_mdw'):
            match = _REPORTED_RESULT_COUNT.match(summary.get_text(' '))
            if match:
                return int(re.sub(r'[^0-9]', '', match[1]))
        return None

    # Iterator protocol

    def __iter__(self):
        return self

    def __next__(self):
        if self._pos < len(self._rows):
            row = self._rows[self._pos]
            self._pos += 1
            res = self.pub_parser.get_publication(row, self._pubtype)
            self.observed_count += 1
            return res
        elif self._soup.find(class_='gs_ico gs_ico_nav_next'):
            url = self._soup.find(
                class_='gs_ico gs_ico_nav_next').parent['href']
            self._url = url
            self._load_url(url)
            return self.__next__()
        else:
            raise StopIteration

    # Pickle protocol
    def __getstate__(self):
        return {'url': self._url, 'pos': self._pos}

    def __setstate__(self, state):
        # this needs validation -V
        self._load_url(state['url'])
        self._pos = state['pos']


class PublicationParser(object):
    """Returns an object for a single publication"""

    def __init__(self, nav):
        self.nav = nav

    def _citation_pub(self, __data, publication: Publication):
        # create the bib entry in the dictionary
        publication['bib']['title'] = __data.find('a', class_='gsc_a_at').text
        publication['author_pub_id'] = re.findall(_CITATIONPUBRE, __data.find(
            'a', class_='gsc_a_at')['href'])[0]
        citedby = __data.find(class_='gsc_a_ac')

        publication["num_citations"] = 0
        if citedby and not (citedby.text.isspace() or citedby.text == ''):
            publication["num_citations"] = int(citedby.text.strip())
            publication["citedby_url"] = citedby["href"]
            publication["cites_id"] = re.findall(_SCHOLARPUBRE, citedby["href"])[0].split(',')

        year = __data.find(class_='gsc_a_h')
        if (year and year.text
                and not year.text.isspace()
                and len(year.text) > 0):
            publication['bib']['pub_year'] = year.text.strip()

        author_citation = __data.find_all('div', class_='gs_gray')
        if author_citation and author_citation[0].find('a', href=True):
            self._set_profile_authors(publication, author_citation[0], only_linked=True)
        try:
            citation = author_citation[1].text
        except IndexError:
            citation = ""
        publication['bib']['citation'] = citation

        return publication

    def get_publication(self, __data, pubtype: PublicationSource)->Publication:
        """Returns a publication that has either 'citation' or 'scholar' source
        """

        publication: Publication = {'container_type': 'Publication'}
        publication['source'] = pubtype
        publication['bib'] = {}
        publication['filled'] = False

        if publication['source'] == PublicationSource.AUTHOR_PUBLICATION_ENTRY:
            return self._citation_pub(__data, publication)
        elif publication['source'] == PublicationSource.PUBLICATION_SEARCH_SNIPPET:
            return self._scholar_pub(__data, publication)
        elif publication['source'] == PublicationSource.JOURNAL_CITATION_LIST:
            return publication
            # TODO: self._journal_pub(__data, publication)
        else:
            return publication

    def _get_author_id_list(self, authorinfo_inner_html):
        authorinfo = BeautifulSoup(authorinfo_inner_html, 'html.parser')
        return [author_id for _, author_id in _author_credits(authorinfo, search_snippet=True)]

    @staticmethod
    def _set_profile_authors(publication: Publication, element: Tag, *, only_linked: bool = False) -> None:
        credits = list(_author_credits(element))
        author_ids = [author_id for _, author_id in credits]
        if only_linked and not any(author_ids):
            return
        authors = ' and '.join(name for name, _ in credits)
        previous_ids = publication.get('author_id', [])
        if authors == publication['bib'].get('author') and len(previous_ids) == len(author_ids):
            author_ids = [author_id or previous_id for author_id, previous_id in zip(author_ids, previous_ids)]
        publication['bib']['author'] = authors
        publication['author_id'] = author_ids

    def _scholar_pub(self, __data, publication: Publication):
        databox = __data.find('div', class_='gs_ri')
        title = databox.find('h3', class_='gs_rt')

        cid = __data.get('data-cid')
        pos = __data.get('data-rp')

        publication['gsrank'] = int(pos) + 1

        if title.find('span', class_='gs_ctu'):  # A citation
            title.span.extract()
        elif title.find('span', class_='gs_ctc'):  # A book or PDF
            title.span.extract()

        publication['bib']['title'] = title.text.strip()

        if title.find('a'):
            publication['pub_url'] = title.find('a')['href']

        pdf_div = __data.find('div', class_='gs_ggs gs_fl')
        if pdf_div and pdf_div.find('a', href=True):
            publication['eprint_url'] = pdf_div.find('a')['href']

        author_div_element = databox.find('div', class_='gs_a')
        authorinfo = author_div_element.text
        authorinfo = authorinfo.replace(u'\xa0', u' ')       # NBSP
        authorinfo = authorinfo.replace(u'&amp;', u'&')      # Ampersand
        credits = list(_author_credits(author_div_element, search_snippet=True))
        publication['bib']['author'] = [name for name, _ in credits]
        publication['author_id'] = [author_id for _, author_id in credits]

        # There are 4 (known) patterns in the author/venue/year/host line:
        #  (A) authors - host
        #  (B) authors - venue, year - host
        #  (C) authors - venue - host
        #  (D) authors - year - host
        # The authors are handled above so below is only concerned with
        # the middle venue/year part. In principle the venue is separated
        # from the year by a comma. However, there exist venues with commas
        # and as shown above there might not always be a venue AND a year...
        venueyear = authorinfo.split(' - ')
        # If there is no middle part (A) then venue and year are unknown.
        if len(venueyear) <= 2:
            publication['bib']['venue'], publication['bib']['pub_year'] = 'NA', 'NA'
        else:
            venueyear = venueyear[1].split(',')
            venue = 'NA'
            year = venueyear[-1].strip()
            if year.isnumeric() and len(year) == 4:
                publication['bib']['pub_year'] = year
                if len(venueyear) >= 2:
                    venue = ','.join(venueyear[0:-1]) # everything but last
            else:
                venue = ','.join(venueyear) # everything
                publication['bib']['pub_year'] = 'NA'
            publication['bib']['venue'] = venue

        if databox.find('div', class_='gs_rs'):
            publication['bib']['abstract'] = databox.find('div', class_='gs_rs').text
            publication['bib']['abstract'] = publication['bib']['abstract'].replace(u'\u2026', u'')
            publication['bib']['abstract'] = publication['bib']['abstract'].replace(u'\n', u' ')
            publication['bib']['abstract'] = publication['bib']['abstract'].strip()

            if publication['bib']['abstract'][0:8].lower() == 'abstract':
                publication['bib']['abstract'] = publication['bib']['abstract'][9:].strip()

        publication['url_scholarbib'] = _BIBCITE.format(cid, pos)
        sclib = self.nav.publib.format(id=cid)
        publication['url_add_sclib'] = sclib

        lowerlinks = databox.find('div', class_='gs_fl').find_all('a')

        publication["num_citations"] = 0

        for link in lowerlinks:
            if 'Cited by' in link.text:
                publication['num_citations'] = int(re.findall(r'\d+', link.text)[0].strip())
                publication['citedby_url'] = link['href']

            if 'Related articles' in link.text:
                publication['url_related_articles'] = link['href']

        if __data.find('div', class_='gs_ggs gs_fl'):
            publication['eprint_url'] = __data.find(
                'div', class_='gs_ggs gs_fl').a['href']
        return publication


    def fill(self, publication: Publication, *, include_abstract: bool = True) -> Publication:
        """Populate the Publication with information from its profile

        :param publication: Scholar or Citation publication container object that is not filled
        :type publication: PublicationCitation or PublicationScholar
        :param include_abstract: whether to keep the abstract in the bibliographic metadata
        """
        if not include_abstract and publication.get('filled'):
            publication['bib'].pop('abstract', None)
            return publication

        if publication['source'] == PublicationSource.AUTHOR_PUBLICATION_ENTRY:
            url = _CITATIONPUB.format(publication['author_pub_id'])
            soup = self.nav._get_soup(url)
            publication['bib']['title'] = soup.find('div', id='gsc_oci_title').text
            if publication['bib']['title'][-1] == '\u2026':
                merged_snippet = soup.find('div', class_='gsc_oci_merged_snippet')
                if merged_snippet:
                    title_div = merged_snippet.find('div')
                    if title_div:
                        publication['bib']['title'] = title_div.text
            if soup.find('a', class_='gsc_oci_title_link'):
                publication['pub_url'] = soup.find(
                    'a', class_='gsc_oci_title_link')['href']
            if soup.find('div', class_='gsc_oci_title_ggi'):
                link = soup.find('a', attrs={'data-clk': True})
                if link:
                    publication['eprint_url'] = link['href']
            for item in soup.find_all('div', class_='gs_scl'):
                key = item.find(class_='gsc_oci_field').text.strip().lower()
                val = item.find(class_='gsc_oci_value')
                if key in ('authors', 'inventors'):
                    self._set_profile_authors(publication, val)
                elif key == 'journal':
                    publication['bib']['journal'] = val.text
                elif key == 'conference':
                    publication['bib']['conference'] = val.text
                elif key == 'volume':
                    publication['bib']['volume'] = val.text
                elif key == 'issue':
                    publication['bib']['number'] = val.text
                elif key == 'pages':
                    publication['bib']['pages'] = val.text
                elif key == 'publisher':
                    publication['bib']['publisher'] = val.text
                elif key == 'doi' and val is not None:
                    doi = _metadata_doi(val.get_text(strip=True))
                    if doi is None:
                        for link in val.find_all('a', href=True):
                            doi = _doi_from_link(link['href'])
                            if doi:
                                break
                    if doi:
                        publication['bib']['doi'] = doi
                elif key == 'publication date':

                    patterns = ['YYYY/M',
                                'YYYY/MM/DD',
                                'YYYY',
                                'YYYY/M/DD',
                                'YYYY/M/D',
                                'YYYY/MM/D']
                    try:
                        publication['bib']['pub_year'] = arrow.get(val.text, patterns).year
                    except ValueError:
                        # fallback to regex year extraction if arrow fails
                        match = re.search(r'\d{4}', val.text)
                        publication['bib']['pub_year'] = match.group() if match else ""
                    publication['bib']['pub_date'] = val.text
                elif key == 'description' and include_abstract:
                    # try to find all the gsh_csp if they exist
                    abstract = val.find_all(class_='gsh_csp')
                    result = ""

                    # append all gsh_csp together as there can be multiple in certain scenarios
                    for item in abstract:
                        if item.text[0:8].lower() == 'abstract':
                            result += item.text[9:].strip()
                        else:
                            result += item.text

                    if len(abstract) == 0:  # if no gsh_csp were found
                        abstract = val.find(class_='gsh_small')
                        if abstract:
                            if abstract.text[0:8].lower() == 'abstract':
                                result = abstract.text[9:].strip()
                            else:
                                result = abstract.text
                        else:
                            result = ' '.join([description_part for description_part in val])

                    publication['bib']['abstract'] = result
                elif key == 'total citations':
                    publication['cites_id'] = re.findall(
                        _SCHOLARPUBRE, val.a['href'])[0].split(',')
                    publication['citedby_url'] = _CITEDBYLINK.format(','.join(publication['cites_id']))
                elif key == 'scholar articles':
                    for entry in val.find_all('a', href=True):
                        if entry.get_text(strip=True).lower() == 'related articles':
                            related = _related_scholar_url(entry['href'])
                            if related is not None:
                                publication['url_related_articles'] = related.geturl()
                                break
            # number of citation per year
            years = [int(y.text) for y in soup.find_all(class_='gsc_oci_g_t')]
            cites = [int(c.text) for c in soup.find_all(class_='gsc_oci_g_al')]
            cites_year = [int(c.get('href')[-4:]) for c in soup.find_all(class_='gsc_oci_g_a')]
            nonzero_cites_per_year = dict(zip(cites_year, cites))
            res_dict = {}
            for year in years:
                res_dict[year] = (nonzero_cites_per_year[year] if year in nonzero_cites_per_year else 0)
            publication['cites_per_year'] = res_dict

            if soup.find('div', class_='gsc_vcd_title_ggi'):
                publication['eprint_url'] = soup.find(
                    'div', class_='gsc_vcd_title_ggi').a['href']

            if publication.get('public_access', None):
                publication['mandates'] = []
                self._fill_public_access_mandates(publication)

            publication['filled'] = True
        elif publication['source'] == PublicationSource.PUBLICATION_SEARCH_SNIPPET:
            parsed_bib = self._read_bibtex(publication['url_scholarbib'])
            if not parsed_bib:
                raise ValueError('The citation menu contains no BibTeX link.')
            publication['bib'].update(parsed_bib)
            publication['filled'] = True
        if not include_abstract:
            publication['bib'].pop('abstract', None)
        return publication


    def citedby(self, publication: Publication) -> Iterator[Publication]:
        """Searches Google Scholar for other articles that cite this Publication and
        returns a Publication generator.

        :param publication: Scholar or Citation publication container object
        :type publication: Publication

        :getter: Returns a Generator of Publications that cited the current.
        :type: Iterator[:class:`Publication`]
        """
        if publication.get('num_citations') == 0:
            return iter(())
        if not publication['filled']:
            publication = self.fill(publication)
        url = publication.get('citedby_url')
        return _SearchScholarIterator(self.nav, url) if url else iter(())

    def bibtex(self, publication: Publication) -> str:
        """Returns the publication as a Bibtex entry

        :param publication: Scholar or Citation publication container object
        :type publication: Publication

        :getter: Returns a Bibtex entry in text format
        :type: str
        """
        if not publication['filled']:
            publication = self.fill(publication)
        if publication.get('source') == PublicationSource.AUTHOR_PUBLICATION_ENTRY:
            converted_dict = self._author_profile_bibtex(publication)
        else:
            converted_dict = publication['bib'].copy()
        if publication.get('source') == PublicationSource.SERPAPI_SEARCH_RESULT:
            if isinstance(converted_dict.get('author'), list):
                converted_dict['author'] = ' and '.join(converted_dict['author'])
            if 'pub_year' in converted_dict:
                converted_dict['year'] = converted_dict.pop('pub_year')
        doi = (
            _metadata_doi(converted_dict.get('doi'))
            or _metadata_doi(converted_dict.get('DOI'))
            or _metadata_doi(publication.get('doi'))
            or _doi_from_link(publication.get('pub_url'))
            or _doi_from_link(converted_dict.get('url'))
            or _doi_from_link(publication.get('eprint_url'))
        )
        try:
            url = publication['eprint_url']
        except KeyError:
            url = publication.get('pub_url', '')
        converted_dict['url'] = url
        converted_dict = remap_bib(converted_dict, _BIB_REVERSE_MAPPING)
        str_dict = {key: str(value) for key, value in converted_dict.items() if key not in ('doi', 'DOI')}
        if doi:
            str_dict['doi'] = doi
        return format_entry(str_dict)

    def _author_profile_bibtex(self, publication):
        bib = publication['bib'].copy()
        if not (bib.get('bib_id') and bib.get('pub_type')):
            related = _related_scholar_url(publication.get('url_related_articles', ''))
            if related is not None:
                query = parse_qs(related.query).get('q', [''])[0]
                match = _RELATED_ID.fullmatch(query)
                if match:
                    bib.update(self._read_bibtex(_BIBCITE.format(match[1], 0)))

        bib['pub_type'] = bib.get('pub_type') or 'misc'
        bib['bib_id'] = bib.get('bib_id') or publication['author_pub_id']
        return bib

    def _read_bibtex(self, citation_url):
        download_url = self._get_bibtex(citation_url)
        if not download_url:
            return {}
        bibtex = self.nav._get_page(download_url)
        return remap_bib(parse_entry(bibtex), _BIB_MAPPING, _BIB_DATATYPES)

    def _get_bibtex(self, bib_url) -> str:
        """Retrieves the bibtex url"""

        soup = self.nav._get_soup(bib_url)
        styles = soup.find_all('a', class_='gs_citi', href=True)

        for link in styles:
            if link.get_text(strip=True).lower() == 'bibtex':
                return link['href']
        return ''

    def _fill_public_access_mandates(self, publication: Publication) -> None:
        """Fills the public access mandates"""
        if publication.get('public_access', None):
            soup = self.nav._get_soup(_MANDATES_URL.format(publication['author_pub_id']))
            mandates = soup.find_all('li')
            for mandate in mandates:
                m = Mandate()
                m['agency'] = mandate.find('span', class_='gsc_md_mndt_name').text
                m['url_policy'] = mandate.find('div', class_='gsc_md_mndt_title').a['href']
                m['url_policy_cached'] = mandate.find('span', class_='gs_a').a['href']
                for desc in mandate.find_all('div', class_='gsc_md_mndt_desc'):
                    match = re.search("Effective date: [0-9]{4}/[0-9]{1,2}", desc.text)
                    if match:
                        m['effective_date'] = re.sub(pattern="Effective date: ", repl="",
                                                     string=desc.text[match.start() : match.end()])

                    match = re.search("Embargo: ", desc.text)
                    if match:
                        m['embargo'] = re.sub(pattern="Embargo: ", repl="", string=desc.text[match.end():])

                    if "Grant: " in desc.text:
                        m['grant'] = desc.text.split("Grant: ")[1]

                    if "Funding acknowledgment" in desc.text:
                        m['acknowledgement'] = desc.find('span', class_='gs_gray').text

                publication['mandates'].append(m)
