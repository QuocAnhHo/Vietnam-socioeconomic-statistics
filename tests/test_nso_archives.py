import unittest
from unittest.mock import Mock

from scripts.nso_archives import ArchiveUnavailable, collect_release_details, parse_archive, read_archive


URL = "https://www.nso.gov.vn/en/monthly-report/"
RELEASE = "https://www.nso.gov.vn/en/data-and-statistics/2026/11/report-october/"


def card(url=RELEASE, issued="03/11/2026"):
    # NSO's current malformed WordPress paragraph wrapper.
    return f'''<p><a href="{url}"></p><section class="item">
    <h3>Report socio-economic performance in October and 10 months of 2026</h3>
    <p><span>Date of issue: {issued}</span></p></section><p></a></p>'''


class ArchiveTests(unittest.TestCase):
    def test_incomplete_release_is_not_marked_collected_and_will_be_retried(self):
        items = [{"url": "https://example.test/broken"}, {"url": "https://example.test/healthy"}]

        def make_detail(item):
            if item["url"].endswith("broken"):
                raise OSError("Attachment 404")
            return {**item, "id": "healthy-release"}

        details, failures = collect_release_details(items, make_detail)
        self.assertEqual([item["id"] for item in details], ["healthy-release"])
        self.assertEqual(len(failures), 1)
        self.assertIn(items[0]["url"], failures[0])
        known_urls = {item["url"] for item in details}
        retry_items = [item for item in items if item["url"] not in known_urls]
        self.assertEqual(retry_items, [items[0]])

    def parse(self, raw):
        return parse_archive(raw, URL, "monthly-report", "Reports")[0]

    def test_current_malformed_wordpress_wrapper(self):
        rows = self.parse(card())
        self.assertEqual(rows[0]["url"], RELEASE)
        self.assertEqual(rows[0]["date"], "2026-11-03")

    def test_release_can_be_published_under_another_official_category(self):
        # January 2026 is filed under /en/highlight/, including on archive page 2.
        url = RELEASE.replace("/data-and-statistics/", "/highlight/")
        self.assertEqual(self.parse(card(url=url))[0]["url"], url)

    def test_attributes_classes_nested_labels_and_inner_link(self):
        raw = f'''<div data-key="12" class='featured item compact'>
        <h2><a class="release" href="{RELEASE}"><span>October</span> report</a></h2>
        <p><b>Date of issue:</b><span>3 / 11 / 2026</span></p></div>'''
        self.assertEqual(self.parse(raw)[0]["date"], "2026-11-03")
        self.assertEqual(self.parse(raw)[0]["title"], "October report")

    def test_invalid_response_is_retried(self):
        fetch = Mock(side_effect=[b"<html>Temporarily unavailable</html>", card().encode()])
        rows = read_archive("monthly-report", "2026-01-01", fetch, "Reports", sleep=lambda _: None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(fetch.call_count, 2)

    def test_invalid_date_or_non_official_link_is_not_accepted(self):
        with self.assertRaises(ValueError):
            self.parse(card(issued="32/11/2026"))
        with self.assertRaises(ArchiveUnavailable):
            self.parse(card(url="https://example.test/not-nso"))

    def test_permanent_empty_response_still_fails_after_bounded_retries(self):
        fetch = Mock(return_value=b"<html><h1>Access denied</h1></html>")
        with self.assertRaisesRegex(ArchiveUnavailable, "after 3 attempts"):
            read_archive("monthly-report", "2026-01-01", fetch, "Reports", sleep=lambda _: None)
        self.assertEqual(fetch.call_count, 3)

    def test_pagination_and_cutoff(self):
        page1 = card() + '<a href="?paged=2">Next</a>'
        page2 = card(RELEASE.replace("report-october", "report-old"), "03/11/2024")
        fetch = Mock(side_effect=[page1.encode(), page2.encode()])
        rows = read_archive("monthly-report", "2025-01-01", fetch, "Reports", sleep=lambda _: None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(fetch.call_args.args[0], URL + "?paged=2")

    def test_repeated_pagination_is_not_silently_accepted(self):
        raw = card() + '<a href="?paged=2">Next</a>'
        with self.assertRaisesRegex(ArchiveUnavailable, "repeated"):
            read_archive("monthly-report", "2025-01-01", Mock(return_value=raw.encode()), "Reports", sleep=lambda _: None)


if __name__ == "__main__":
    unittest.main()
