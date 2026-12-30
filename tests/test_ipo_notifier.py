"""Unit tests for scraper, formatter, and HTML-safe Telegram message splitter."""

from __future__ import annotations

import unittest
from datetime import date
from html.parser import HTMLParser
from unittest.mock import MagicMock

from formatter import TelegramMessageFormatter
from notifier import TelegramNotifier, split_html_message
from scraper import (
    IPOReport,
    IPOWatchScraper,
    RecentlyListedIPO,
    UpcomingIPO,
    format_gmp_and_gain,
    format_issue_size_cr,
    format_lot_size,
    is_recently_listed,
    resolve_ipo_status,
)


class _HTMLBalanceValidator(HTMLParser):
    """Validates that every opened HTML tag is properly closed in LIFO order."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack.append(tag.lower())

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if not self.stack or self.stack[-1] != lower:
            self.errors.append(f"Unexpected closing </{lower}> with stack={self.stack}")
            return
        self.stack.pop()

    def validate(self, html_text: str) -> list[str]:
        self.feed(html_text)
        if self.stack:
            self.errors.append(f"Unclosed tags remaining: {self.stack}")
        return self.errors


class TestDateAndNormalizationHelpers(unittest.TestCase):
    def test_is_recently_listed_past_two_days_boundary(self) -> None:
        today = date(2026, 12, 31)
        self.assertFalse(is_recently_listed(date(2027, 1, 1), today))  # future (-1 days)
        self.assertTrue(is_recently_listed(date(2026, 12, 31), today))  # today (0 days)
        self.assertTrue(is_recently_listed(date(2026, 12, 30), today))  # yesterday (1 day)
        self.assertTrue(is_recently_listed(date(2026, 12, 29), today))  # 2 days ago
        self.assertFalse(is_recently_listed(date(2026, 12, 28), today))  # 3 days ago
        self.assertFalse(is_recently_listed(None, today))

    def test_resolve_ipo_status_ist_dates(self) -> None:
        today = date(2026, 12, 29)
        self.assertEqual(
            resolve_ipo_status(date(2026, 12, 28), date(2026, 12, 30), "Upcoming", today),
            "Open",
        )
        self.assertEqual(
            resolve_ipo_status(date(2027, 1, 2), date(2027, 1, 5), "Upcoming", today),
            "Upcoming",
        )
        self.assertEqual(
            resolve_ipo_status(date(2026, 12, 22), date(2026, 12, 24), "Open", today),
            "Closed",
        )
        self.assertEqual(resolve_ipo_status(None, None, "Upcoming", today), "Upcoming")

    def test_issue_size_normalization(self) -> None:
        self.assertEqual(format_issue_size_cr(4350015916), "₹435.00 Cr")
        self.assertEqual(format_issue_size_cr("400.00"), "₹400.00 Cr")
        self.assertEqual(format_issue_size_cr("429.07 Cr"), "₹429.07 Cr")
        self.assertEqual(format_issue_size_cr("0.00"), "TBA")
        self.assertEqual(format_issue_size_cr(None), "TBA")

    def test_lot_size_normalization(self) -> None:
        self.assertEqual(format_lot_size(1, "105"), "105 shares")
        self.assertEqual(format_lot_size("1,600 shares"), "1,600 shares")
        self.assertEqual(format_lot_size(1, "0"), "TBA")
        self.assertEqual(format_lot_size(None), "TBA")

    def test_gmp_and_gain_formatting(self) -> None:
        self.assertEqual(
            format_gmp_and_gain(raw_gmp="₹7.00", raw_est_listing="₹272.00 (2.64%)"),
            ("+₹7", "+2.64%"),
        )
        self.assertEqual(
            format_gmp_and_gain(raw_gmp=50, issue_price=250),
            ("+₹50", "+20.00%"),
        )
        self.assertEqual(format_gmp_and_gain(raw_gmp="-", raw_est_listing="-"), ("N/A", "N/A"))


class TestHTMLMessageSplitter(unittest.TestCase):
    def test_short_message_not_split(self) -> None:
        msg = "<b>Hello</b> <i>World</i>"
        self.assertEqual(split_html_message(msg, max_length=4096), [msg])

    def test_splits_long_report_under_4096_with_valid_html(self) -> None:
        formatter = TelegramMessageFormatter()
        mainboard = [
            UpcomingIPO(
                name=f"Acme & Sons Tech Ltd #{i}",
                board="Mainboard",
                status="Open" if i % 2 == 0 else "Upcoming",
                sector="IT & Software <Cloud>",
                date_range_text="02 Jan 2027 – 05 Jan 2027",
                price_band="₹250 – ₹265",
                lot_size="56 shares",
                issue_size_cr="₹450.00 Cr",
                gmp="+₹35",
                est_listing_gain_pct="+13.21%",
                expected_listing_text="08 Jan 2027",
                url=f"https://ipowatch.in/acme-{i}/",
            )
            for i in range(40)
        ]
        report = IPOReport(
            report_date_ist=date(2026, 12, 31),
            mainboard_upcoming_open=mainboard,
            sme_upcoming_open=[],
            recently_listed=[],
        )
        html = formatter.format_report(report)
        self.assertGreater(len(html), 4096)

        chunks = split_html_message(html, max_length=4096)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4096)
            validator = _HTMLBalanceValidator()
            self.assertEqual(validator.validate(chunk), [])

    def test_splits_inside_nested_tags_cleanly(self) -> None:
        long_text = "word " * 80
        msg = f'<b><i><a href="https://example.com">{long_text}</a></i></b>'
        chunks = split_html_message(msg, max_length=120)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 120)
            validator = _HTMLBalanceValidator()
            self.assertEqual(validator.validate(chunk), [])


class TestFormatterAndFallbackTableScraper(unittest.TestCase):
    def test_html_table_fallback_parsing(self) -> None:
        html = """
        <html><body>
        <table>
            <tr><th>IPO NAME</th><th>IPO RATING</th><th>PRICE BAND</th><th>DATE</th><th>TYPE</th><th>STATUS</th></tr>
            <tr><td><a href="/demo-ipo-details/">Demo Corp</a></td><td>-</td><td>₹100 - ₹110</td><td>31 Dec - 02 Jan</td><td>Mainboard</td><td>Open</td></tr>
        </table>
        <table>
            <tr><th>Company</th><th>List Date</th><th>Issue Price</th><th>List Price</th><th>List Gain</th><th>Returns</th></tr>
            <tr><td><a href="/ipo/recent-ipo-details/">Recent Co</a></td><td>30 Dec 2026</td><td>₹100</td><td>₹125</td><td>+₹25</td><td>+25%</td></tr>
            <tr><td><a href="/ipo/old-ipo-details/">Old Co</a></td><td>20 Dec 2026</td><td>₹100</td><td>₹110</td><td>+₹10</td><td>+10%</td></tr>
        </table>
        </body></html>
        """
        scraper = IPOWatchScraper(today_ist=date(2026, 12, 31), enrich_details=False)
        upcoming = scraper.parse_gmp_page_ipos(html)
        listed = scraper.parse_recently_listed(html)

        self.assertEqual(len(upcoming), 1)
        self.assertEqual(upcoming[0].name, "Demo Corp")
        self.assertEqual(upcoming[0].status, "Open")
        self.assertEqual(upcoming[0].board, "Mainboard")

        self.assertEqual(len(listed), 2)
        filtered = [x for x in listed if is_recently_listed(x.listing_date, date(2026, 12, 31))]
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].name, "Recent Co")
        self.assertEqual(filtered[0].listing_gain_pct, "+25.00%")

    def test_notifier_requires_env_vars(self) -> None:
        notifier = TelegramNotifier(bot_token="", chat_id="")
        with self.assertRaises(EnvironmentError):
            notifier.validate_config()

    def test_notifier_posts_html_chunks(self) -> None:
        notifier = TelegramNotifier(bot_token="fake-token", chat_id="12345")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True, "result": {"message_id": 1}}
        notifier.session.post = MagicMock(return_value=mock_resp)

        res = notifier.send_html("<b>Test Alert</b>")
        self.assertEqual(len(res), 1)
        notifier.session.post.assert_called_once()
        _, kwargs = notifier.session.post.call_args
        self.assertEqual(kwargs["json"]["parse_mode"], "HTML")
        self.assertEqual(kwargs["json"]["chat_id"], "12345")


if __name__ == "__main__":
    unittest.main()
