import unittest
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
