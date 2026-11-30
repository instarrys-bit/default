from __future__ import annotations

import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from scripts import assess_sources


class _Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other%20lists/My%20filters.txt"

    def read(self, limit):
        return b"example.com"


class AssessSourceUrlTests(unittest.TestCase):
    def test_normalize_raw_url_encodes_spaces_and_preserves_slashes(self):
        actual = assess_sources.normalize_raw_url(
            "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other lists/My filters.txt"
        )
        self.assertEqual(
            actual,
            "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other%20lists/My%20filters.txt",
        )
        self.assertEqual(urlsplit(actual).path.count("/"), 5)

    def test_normalize_raw_url_preserves_existing_percent_escapes(self):
        actual = assess_sources.normalize_raw_url(
            "https://raw.githubusercontent.com/example/repo/main/a%20b/list.txt"
        )
        self.assertIn("a%20b/list.txt", actual)
        self.assertNotIn("%2520", actual)

    def test_normalize_raw_url_rejects_untrusted_hosts_and_controls(self):
        with self.assertRaises(ValueError):
            assess_sources.normalize_raw_url("https://example.com/a list.txt")
        with self.assertRaises(ValueError):
            assess_sources.normalize_raw_url("https://raw.githubusercontent.com/a/b/main/list.txt" + chr(10))

    @patch("scripts.assess_sources.urllib.request.urlopen", return_value=_Response())
    def test_fetch_raw_uses_encoded_url(self, urlopen):
        payload = assess_sources.fetch_raw(
            "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other lists/My filters.txt",
            "JohnyP36/Personal-List",
        )
        self.assertEqual(payload, b"example.com")
        self.assertIn("other%20lists/My%20filters.txt", urlopen.call_args.args[0].full_url)

    def test_flatten_candidate_urls_normalizes_before_deduplication(self):
        items = assess_sources.flatten_candidate_urls([{
            "repository": "JohnyP36/Personal-List",
            "rule_list_urls": [
                "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other lists/My filters.txt",
                "https://raw.githubusercontent.com/JohnyP36/Personal-List/main/other%20lists/My%20filters.txt",
            ],
        }])
        self.assertEqual(len(items), 1)
        self.assertIn("other%20lists/My%20filters.txt", items[0]["url"])


if __name__ == "__main__":
    unittest.main()
