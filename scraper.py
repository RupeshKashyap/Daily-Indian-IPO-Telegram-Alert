"""Scraper module for fetching Indian IPO data from public sources (ipowatch.in).

Uses requests + BeautifulSoup4 with retry logic (exponential backoff) to parse:
1. Upcoming and currently Open Indian IPOs (Mainboard & SME)
2. Recently listed Indian IPOs from the past 2 days (IST)
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, TypeVar
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")

BASE_URL = "https://ipowatch.in"
UPCOMING_LIST_URL = f"{BASE_URL}/upcoming-ipo-calendar-ipo-list/"
GMP_AND_LISTINGS_URL = f"{BASE_URL}/ipo-grey-market-premium-latest-ipo-gmp/"
HOME_URL = f"{BASE_URL}/"
DEFAULT_UPCOMING_WINDOW_DAYS = 7

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
}

T = TypeVar("T")


@dataclass(slots=True)
class UpcomingIPO:
    """Represents an Upcoming or currently Open Indian IPO."""

    name: str
    board: str  # "Mainboard" or "SME"
    status: str  # "Open" or "Upcoming"
    sector: str = "N/A"
    open_date: date | None = None
    close_date: date | None = None
    date_range_text: str = "TBA"
    price_band: str = "TBA"
    lot_size: str = "TBA"
    issue_size_cr: str = "TBA"
    gmp: str = "N/A"
    est_listing_gain_pct: str = "N/A"
    expected_listing_date: date | None = None
    expected_listing_text: str = "TBA"
    exchange_label: str = ""
    slug: str = ""
    url: str = ""


@dataclass(slots=True)
class RecentlyListedIPO:
    """Represents an Indian IPO listed within the past 2 days (IST)."""

    name: str
    board: str  # "Mainboard" or "SME"
    sector: str = "N/A"
    issue_price: str = "N/A"
    listing_date: date | None = None
    listing_price: str = "N/A"
    listing_gain_pct: str = "N/A"
    listing_gain_value: float | None = None
    exchange_label: str = ""
    slug: str = ""
    url: str = ""


@dataclass(slots=True)
class IPOReport:
    """Aggregated daily Mainboard IPO report snapshot."""

    report_date_ist: date
    mainboard_upcoming_open: list[UpcomingIPO] = field(default_factory=list)
    recently_listed: list[RecentlyListedIPO] = field(default_factory=list)
    upcoming_window_days: int = DEFAULT_UPCOMING_WINDOW_DAYS
    source_name: str = "ipowatch.in"


def get_today_ist() -> date:
    """Return the current calendar date in IST (Asia/Kolkata)."""
    return datetime.now(IST).date()


def normalize_board(raw_type: str | None) -> tuple[str, str]:
    """Classify raw IPO board/exchange string into ('Mainboard' | 'SME', exchange_label)."""
    cleaned = (raw_type or "").strip()
    lower = cleaned.lower()
    if any(token in lower for token in ("sme", "emerge")):
        return "SME", cleaned or "SME"
    if "mainboard" in lower or "main" in lower:
        return "Mainboard", "Mainboard"
    return "Mainboard", cleaned or "Mainboard"


def parse_date_flexible(raw: Any, default_year: int | None = None) -> date | None:
    """Parse ISO strings or human dates like '28 Dec 2026', '30 Dec', etc."""
    if raw is None:
        return None
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        return raw.date()

    text = str(raw).strip()
    if not text or text.lower() in {"-", "—", "tba", "n/a", "na", "null", "none"}:
        return None

    # ISO format e.g. 2026-12-30T00:00:00 or 2026-12-30
    iso_match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            return None

    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned.replace(",", " ")).strip()

    formats = (
        "%d %b %Y",
        "%d %B %Y",
        "%b %d %Y",
        "%B %d %Y",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
    )
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue

    # Date without year e.g. "28 Dec" -> append default_year before strptime (leap-year safe, no Python 3.14+ deprecation warning)
    if default_year is not None:
        with_year = f"{cleaned} {default_year}"
        for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(with_year, fmt).date()
            except ValueError:
                continue

    return None


def _resolve_closest_year(parsed: date, reference_date: date) -> date:
    """Shift a yearless date to the year closest to reference_date (handles Dec/Jan rollover)."""
    best = parsed
    best_dist = abs((parsed - reference_date).days)
    for delta_year in (-1, 1):
        try:
            candidate = date(parsed.year + delta_year, parsed.month, parsed.day)
        except ValueError:
            continue
        dist = abs((candidate - reference_date).days)
        if dist < best_dist:
            best = candidate
            best_dist = dist
    return best


def parse_date_range(
    raw_range: str | None,
    reference_date: date,
) -> tuple[date | None, date | None]:
    """Parse date ranges like '28 Dec 2026 – 30 Dec 2026' or '28 Dec - 30 Dec'."""
    if not raw_range:
        return None, None
    cleaned = re.sub(r"\s+", " ", raw_range).strip()
    if not cleaned or cleaned in {"-", "—", "TBA", "N/A"}:
        return None, None

    parts = re.split(r"\s*[–—-]\s*", cleaned, maxsplit=1)
    if len(parts) != 2:
        single = parse_date_flexible(cleaned, default_year=reference_date.year)
        if single and not re.search(r"\d{4}", cleaned):
            single = _resolve_closest_year(single, reference_date)
        return single, single

    start_raw, end_raw = parts[0].strip(), parts[1].strip()
    end_has_year = bool(re.search(r"\d{4}", end_raw))
    start_has_year = bool(re.search(r"\d{4}", start_raw))

    end_dt = parse_date_flexible(end_raw, default_year=reference_date.year)
    if end_dt and not end_has_year:
        end_dt = _resolve_closest_year(end_dt, reference_date)

    inferred_year = end_dt.year if end_dt else reference_date.year
    start_dt = parse_date_flexible(start_raw, default_year=inferred_year)
    if start_dt and not start_has_year:
        start_dt = _resolve_closest_year(start_dt, end_dt or reference_date)

    # Handle year rollover like "30 Dec - 02 Jan"
    if start_dt and end_dt and start_dt > end_dt and not start_has_year:
        if start_dt.month == 12 and end_dt.month == 1:
            start_dt = date(end_dt.year - 1, start_dt.month, start_dt.day)

    return start_dt, end_dt


def format_date_short(value: date | None, fallback: str = "TBA") -> str:
    """Format a date cleanly as '30 Dec 2026'."""
    if value is None:
        return fallback
    return value.strftime("%d %b %Y")


def format_rupees(value: Any, fallback: str = "N/A", show_sign: bool = False) -> str:
    """Format a numeric rupee value cleanly (e.g., ₹142 or ₹138.99)."""
    if value is None:
        return fallback
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or cleaned.lower() in {"-", "—", "tba", "n/a", "na", "null"}:
            return fallback
        numeric = _extract_float(cleaned)
        if numeric is None:
            return cleaned if "₹" in cleaned else f"₹{cleaned}"
        value = numeric

    try:
        num = float(value)
    except (TypeError, ValueError):
        return fallback

    if num == 0 and not show_sign:
        return fallback

    sign = ""
    if show_sign:
        sign = "+" if num > 0 else ("-" if num < 0 else "")
    elif num < 0:
        sign = "-"

    abs_num = abs(num)
    if abs_num.is_integer():
        return f"{sign}₹{int(abs_num):,}"
    return f"{sign}₹{abs_num:,.2f}"


def format_price_band(price_band: Any, issue_price: Any = None) -> str:
    """Normalize IPO price band string into '₹100 – ₹106' or 'TBA'."""
    if isinstance(price_band, str):
        cleaned = re.sub(r"\s+", " ", price_band).strip()
        if cleaned and cleaned.lower() not in {"-", "—", "tba", "n/a", "₹0", "₹0.00", "0"}:
            # Tidy ".00" noise like "₹100.00 - ₹106.00" -> "₹100 - ₹106"
            cleaned = re.sub(r"\.00\b", "", cleaned)
            cleaned = cleaned.replace(" - ", " – ")
            return cleaned

    if issue_price is not None:
        formatted = format_rupees(issue_price, fallback="TBA")
        if formatted != "TBA":
            return formatted
    return "TBA"


def format_lot_size(raw_lot: Any, lot_size_for_cal: Any = None) -> str:
    """Normalize lot size into '<N> shares' or 'TBA'."""
    # On detail pages, lotSize is often 1 (1 lot) while lotSizeForCal holds actual share count.
    if lot_size_for_cal is not None:
        cal_num = _extract_float(str(lot_size_for_cal))
        if cal_num and cal_num > 1:
            return f"{int(cal_num):,} shares"

    if raw_lot is None:
        return "TBA"
    if isinstance(raw_lot, (int, float)):
        if raw_lot <= 1:
            return "TBA"
        return f"{int(raw_lot):,} shares"

    cleaned = re.sub(r"\s+", " ", str(raw_lot)).strip()
    if not cleaned or cleaned.lower() in {"-", "—", "tba", "n/a", "0", "0 shares"}:
        return "TBA"
    num = _extract_float(cleaned)
    if num is not None:
        if num <= 0:
            return "TBA"
        if "share" not in cleaned.lower():
            return f"{int(num):,} shares"
    return cleaned


def format_issue_size_cr(raw_size: Any) -> str:
    """Normalize issue size from raw INR, numeric Cr string, or formatted string into '₹X.XX Cr'."""
    if raw_size is None:
        return "TBA"

    if isinstance(raw_size, str):
        cleaned = re.sub(r"\s+", " ", raw_size).strip()
        if not cleaned or cleaned.lower() in {"-", "—", "tba", "n/a", "0", "0.00", "0 cr"}:
            return "TBA"
        if "cr" in cleaned.lower():
            num = _extract_float(cleaned)
            if num is None or num <= 0:
                return "TBA"
            return f"₹{num:,.2f} Cr"
        num = _extract_float(cleaned)
        if num is None or num <= 0:
            return "TBA"
        # Values >= 10,000,000 are raw rupees (1 Cr = 10^7 INR)
        crores = num / 1e7 if num >= 10_000_000 else num
        return f"₹{crores:,.2f} Cr"

    if isinstance(raw_size, (int, float)):
        if raw_size <= 0:
            return "TBA"
        crores = raw_size / 1e7 if raw_size >= 10_000_000 else float(raw_size)
        return f"₹{crores:,.2f} Cr"

    return "TBA"


def format_gmp_and_gain(
    raw_gmp: Any = None,
    raw_est_listing: Any = None,
    premium_pct: Any = None,
    issue_price: Any = None,
) -> tuple[str, str]:
    """Return formatted (gmp_str, est_listing_gain_pct_str) with 'N/A' fallback."""
    gmp_val: float | None = None
    if isinstance(raw_gmp, (int, float)):
        gmp_val = float(raw_gmp)
    elif isinstance(raw_gmp, str):
        cleaned = raw_gmp.strip()
        if cleaned and cleaned.lower() not in {"-", "—", "n/a", "tba", "none"}:
            gmp_val = _extract_float(cleaned)

    pct_val: float | None = None
    if isinstance(premium_pct, (int, float)):
        pct_val = float(premium_pct)
    elif isinstance(raw_est_listing, str):
        pct_match = re.search(r"\(([+-]?\d+(?:\.\d+)?)\s*%\)", raw_est_listing)
        if pct_match:
            pct_val = float(pct_match.group(1))

    # Compute estimated gain % if we have GMP and issue price
    if pct_val is None and gmp_val is not None and gmp_val != 0 and issue_price:
        ip = _extract_float(str(issue_price))
        if ip and ip > 0:
            pct_val = (gmp_val / ip) * 100.0

    # If both are 0 and no real estimate exists, treat as unavailable (SEBI advisory / no quote)
    if (gmp_val is None or gmp_val == 0) and (pct_val is None or pct_val == 0):
        # Preserve explicit ₹0 only if an estimate string explicitly shows (0%)
        if isinstance(raw_est_listing, str) and "%" in raw_est_listing:
            return "₹0", "0.00%"
        return "N/A", "N/A"

    gmp_str = format_rupees(gmp_val, fallback="N/A", show_sign=True) if gmp_val is not None else "N/A"
    if pct_val is not None:
        sign = "+" if pct_val > 0 else ""
        pct_str = f"{sign}{pct_val:.2f}%"
    else:
        pct_str = "N/A"
    return gmp_str, pct_str


def format_listing_gain_pct(
    gain_pct: Any,
    issue_price: Any = None,
    listing_price: Any = None,
) -> tuple[str, float | None]:
    """Return formatted listing gain/loss % string and float value."""
    val: float | None = None
    if isinstance(gain_pct, (int, float)):
        val = float(gain_pct)
    elif isinstance(gain_pct, str):
        val = _extract_float(gain_pct)

    if val is None and issue_price is not None and listing_price is not None:
        ip = _extract_float(str(issue_price))
        lp = _extract_float(str(listing_price))
        if ip and ip > 0 and lp is not None and lp > 0:
            val = ((lp - ip) / ip) * 100.0

    if val is None:
        return "N/A", None
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%", val


def resolve_ipo_status(
    open_date: date | None,
    close_date: date | None,
    raw_status: str | None,
    today_ist: date,
) -> str:
    """Resolve authoritative IPO status ('Open', 'Upcoming', 'Closed', 'Listed')."""
    raw_lower = (raw_status or "").strip().lower()
    if raw_lower == "listed":
        return "Listed"

    if open_date and close_date:
        if open_date <= today_ist <= close_date:
            return "Open"
        if today_ist < open_date:
            return "Upcoming"
        return "Closed"

    if open_date and today_ist < open_date:
        return "Upcoming"

    if raw_lower in {"open", "live", "ongoing", "current"}:
        return "Open"
    if raw_lower == "upcoming":
        return "Upcoming"
    if raw_lower == "closed":
        return "Closed"
    return "Upcoming"


def is_within_upcoming_window(
    open_date: date | None,
    close_date: date | None,
    today_ist: date,
    window_days: int = DEFAULT_UPCOMING_WINDOW_DAYS,
) -> bool:
    """Return True if an IPO is currently Open or opens within the next `window_days` days."""
    if open_date is None:
        return False
    if close_date is not None and open_date <= today_ist <= close_date:
        return True
    days_until_open = (open_date - today_ist).days
    return 0 <= days_until_open <= window_days


def is_recently_listed(listing_date: date | None, today_ist: date, max_days: int = 2) -> bool:
    """Return True if 0 <= (today_ist - listing_date).days <= max_days."""
    if listing_date is None:
        return False
    delta_days = (today_ist - listing_date).days
    return 0 <= delta_days <= max_days


def _extract_float(text: str) -> float | None:
    """Extract the first signed float from a string (handling commas)."""
    cleaned = text.replace(",", "")
    match = re.search(r"[+-]?\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _normalize_key(name: str, slug: str = "") -> str:
    """Produce a canonical deduplication key from slug or company name."""
    if slug:
        key = slug.strip().strip("/").lower()
        key = re.sub(r"^ipo/", "", key)
        key = re.sub(r"-ipo-details$", "", key)
        key = re.sub(r"-ipo$", "", key)
        if key:
            return key
    key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    key = re.sub(r"-(ltd|limited|ipo)$", "", key)
    return key


def _make_soup(html: str) -> BeautifulSoup:
    """Create a BeautifulSoup document using lxml when available, else stdlib html.parser."""
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # noqa: BLE001
        return BeautifulSoup(html, "html.parser")


class RetryHTTPClient:
    """HTTP client wrapper with exponential backoff and polite timeouts."""

    def __init__(
        self,
        max_retries: int = 3,
        backoff_base: float = 1.5,
        timeout: float = 20.0,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(headers or DEFAULT_HEADERS)

    def get_text(self, url: str) -> str:
        """Fetch URL text with retry + exponential backoff on transient failures."""
        return self._execute_with_retry(lambda: self._fetch_once(url), url)

    def _fetch_once(self, url: str) -> str:
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code in {429, 500, 502, 503, 504}:
            raise requests.HTTPError(
                f"Transient HTTP {response.status_code} for {url}",
                response=response,
            )
        response.raise_for_status()
        response.encoding = response.encoding or "utf-8"
        return response.text

    def _execute_with_retry(self, func: Callable[[], T], label: str) -> T:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return func()
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == self.max_retries:
                    logger.error("Request failed after %d attempts (%s): %s", attempt, label, exc)
                    raise
                delay = self.backoff_base ** attempt
                logger.warning(
                    "Attempt %d/%d failed for %s (%s). Retrying in %.1fs...",
                    attempt,
                    self.max_retries,
                    label,
                    exc,
                    delay,
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc


class IPOWatchScraper:
    """Scrapes Mainboard Upcoming/Open (within 7 days) and Recently Listed IPOs from ipowatch.in."""

    def __init__(
        self,
        http_client: RetryHTTPClient | None = None,
        today_ist: date | None = None,
        upcoming_window_days: int = DEFAULT_UPCOMING_WINDOW_DAYS,
        enrich_details: bool = True,
        detail_delay_seconds: float = 0.25,
    ) -> None:
        self.http = http_client or RetryHTTPClient()
        self.today_ist = today_ist or get_today_ist()
        self.upcoming_window_days = upcoming_window_days
        self.enrich_details = enrich_details
        self.detail_delay_seconds = detail_delay_seconds
        self._detail_cache: dict[str, dict[str, Any]] = {}

    def fetch_report(self) -> IPOReport:
        """Fetch, merge, enrich, and filter the daily Mainboard Indian IPO report."""
        logger.info(
            "Fetching Mainboard Indian IPO data for IST date %s (upcoming window: %d days)...",
            self.today_ist.isoformat(),
            self.upcoming_window_days,
        )

        upcoming_candidates: dict[str, UpcomingIPO] = {}
        listed_candidates: dict[str, RecentlyListedIPO] = {}

        # 1. Fetch GMP + Recent Listings page (contains both upcoming/open list + actual listings)
        gmp_html = self._safe_fetch(GMP_AND_LISTINGS_URL)
        if gmp_html:
            for item in self.parse_gmp_page_ipos(gmp_html):
                self._merge_upcoming(upcoming_candidates, item)
            for item in self.parse_recently_listed(gmp_html):
                self._merge_listed(listed_candidates, item)

        # 2. Fetch Upcoming IPO calendar/list page (rich fields: sector, lot size, issue size, dates)
        upcoming_html = self._safe_fetch(UPCOMING_LIST_URL)
        if upcoming_html:
            for item in self.parse_upcoming_list_page(upcoming_html):
                self._merge_upcoming(upcoming_candidates, item)

        # 3. Fetch Homepage initialIpos as an additional safeguard
        home_html = self._safe_fetch(HOME_URL)
        if home_html:
            for item in self.parse_home_page(home_html):
                self._merge_upcoming(upcoming_candidates, item)

        # Keep only Mainboard IPOs that are Open or Upcoming
        mainboard_candidates = [
            ipo
            for ipo in upcoming_candidates.values()
            if ipo.board == "Mainboard" and ipo.status in {"Open", "Upcoming"}
        ]

        # Enrich Mainboard candidates missing dates or key details before applying the 7-day filter
        if self.enrich_details:
            for ipo in mainboard_candidates:
                if (ipo.open_date is None or self._needs_upcoming_enrichment(ipo)) and ipo.slug:
                    self._enrich_upcoming_ipo(ipo)

        # Apply strict Mainboard + Open/Upcoming within N-day window filter
        mainboard = [
            ipo
            for ipo in mainboard_candidates
            if ipo.board == "Mainboard"
            and ipo.status in {"Open", "Upcoming"}
            and is_within_upcoming_window(
                ipo.open_date,
                ipo.close_date,
                self.today_ist,
                window_days=self.upcoming_window_days,
            )
        ]

        # Filter recently listed IPOs to Mainboard only within past 2 days (IST)
        recent_listed = [
            ipo
            for ipo in listed_candidates.values()
            if ipo.board == "Mainboard"
            and is_recently_listed(ipo.listing_date, self.today_ist, max_days=2)
        ]

        # Enrich recently listed Mainboard IPOs to populate Sector and confirm Board/Issue Price
        if self.enrich_details:
            for ipo in recent_listed:
                if (ipo.sector in {"", "N/A", "TBA"}) and ipo.slug:
                    self._enrich_listed_ipo(ipo)
            # Re-verify board after enrichment
            recent_listed = [ipo for ipo in recent_listed if ipo.board == "Mainboard"]

        mainboard.sort(key=self._upcoming_sort_key)
        recent_listed.sort(
            key=lambda x: (
                -(x.listing_date.toordinal() if x.listing_date else 0),
                x.name.lower(),
            )
        )

        logger.info(
            "Scrape complete: %d Mainboard (Open/Upcoming within %d days), %d Recently Listed Mainboard (past 2 days).",
            len(mainboard),
            self.upcoming_window_days,
            len(recent_listed),
        )
        return IPOReport(
            report_date_ist=self.today_ist,
            mainboard_upcoming_open=mainboard,
            recently_listed=recent_listed,
            upcoming_window_days=self.upcoming_window_days,
        )

    def parse_upcoming_list_page(self, html: str) -> list[UpcomingIPO]:
        """Parse upcoming/open IPOs from ipowatch.in/upcoming-ipo-calendar-ipo-list/."""
        results: list[UpcomingIPO] = []
        grid = self._extract_next_json_object(html, "gridData")
        if isinstance(grid, dict):
            block_data = grid.get("blockData", {})
            if isinstance(block_data, dict):
                for items in block_data.values():
                    if not isinstance(items, list):
                        continue
                    for raw in items:
                        if isinstance(raw, dict) and raw.get("name"):
                            results.append(self._upcoming_from_rich_dict(raw))
        return results

    def parse_home_page(self, html: str) -> list[UpcomingIPO]:
        """Parse IPOs from ipowatch.in homepage SSR payload."""
        results: list[UpcomingIPO] = []
        initial_ipos = self._extract_next_json_object(html, "initialIpos")
        if isinstance(initial_ipos, list):
            for raw in initial_ipos:
                if isinstance(raw, dict) and raw.get("name"):
                    results.append(self._upcoming_from_rich_dict(raw))
        return results

    def parse_gmp_page_ipos(self, html: str) -> list[UpcomingIPO]:
        """Parse IPO rows (with GMP and Upcoming status) from ipowatch GMP page."""
        results: list[UpcomingIPO] = []

        # Primary: Next.js SSR gridData.blockData["0"]
        grid = self._extract_next_json_object(html, "gridData")
        if isinstance(grid, dict):
            block_data = grid.get("blockData", {})
            if isinstance(block_data, dict):
                for items in block_data.values():
                    if not isinstance(items, list) or not items:
                        continue
                    if isinstance(items[0], dict) and "ipoName" in items[0]:
                        for raw in items:
                            results.append(self._upcoming_from_gmp_dict(raw))

        if results:
            return results

        # Fallback: BeautifulSoup HTML <table> parsing
        soup = _make_soup(html)
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not headers:
                first_tr = table.find("tr")
                if first_tr:
                    headers = [c.get_text(" ", strip=True).lower() for c in first_tr.find_all(["th", "td"])]
            if not any("ipo name" in h for h in headers):
                continue

            for tr in table.find_all("tr")[1:]:
                cells = tr.find_all("td")
                if len(cells) < 4:
                    continue
                name_cell = cells[0]
                link = name_cell.find("a")
                name = name_cell.get_text(" ", strip=True)
                slug = (link.get("href", "").strip("/") if link else "")
                row_map = {headers[i]: cells[i].get_text(" ", strip=True) for i in range(min(len(headers), len(cells)))}
                results.append(
                    self._upcoming_from_gmp_dict(
                        {
                            "ipoName": name,
                            "ipo_slug": slug,
                            "priceBand": row_map.get("price band", ""),
                            "IPODate": row_map.get("date", ""),
                            "Type": row_map.get("type", ""),
                            "Status": row_map.get("status", ""),
                            "ipoGmp": row_map.get("gmp", "-"),
                            "estListing": row_map.get("est listing", "-"),
                        }
                    )
                )
        return results

    def parse_recently_listed(self, html: str) -> list[RecentlyListedIPO]:
        """Parse recently listed IPOs from SSR gridData or HTML table fallback."""
        results: list[RecentlyListedIPO] = []

        # Primary: Next.js SSR gridData.blockData containing ipoCompanyName & ipoListDate
        grid = self._extract_next_json_object(html, "gridData")
        if isinstance(grid, dict):
            block_data = grid.get("blockData", {})
            if isinstance(block_data, dict):
                for items in block_data.values():
                    if not isinstance(items, list) or not items:
                        continue
                    if isinstance(items[0], dict) and "ipoListDate" in items[0]:
                        for raw in items:
                            results.append(self._listed_from_dict(raw))

        if results:
            return results

        # Fallback: BeautifulSoup HTML <table> parsing ("Latest IPO Listing Based on Actual Numbers")
        soup = _make_soup(html)
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not headers:
                first_tr = table.find("tr")
                if first_tr:
                    headers = [c.get_text(" ", strip=True).lower() for c in first_tr.find_all(["th", "td"])]
            if not (any("list date" in h for h in headers) and any("list price" in h for h in headers)):
                continue

            for tr in table.find_all("tr")[1:]:
                cells = tr.find_all("td")
                if len(cells) < 4:
                    continue
                link = cells[0].find("a")
                slug = (link.get("href", "").strip("/") if link else "")
                slug = re.sub(r"^ipo/", "", slug)
                row_map = {headers[i]: cells[i].get_text(" ", strip=True) for i in range(min(len(headers), len(cells)))}
                results.append(
                    self._listed_from_dict(
                        {
                            "ipoCompanyName": cells[0].get_text(" ", strip=True),
                            "ipoSlug": slug,
                            "ipoListDate": row_map.get("list date"),
                            "issuePrice": row_map.get("issue price"),
                            "listPrice": row_map.get("list price"),
                            "listingGainPercent": row_map.get("returns") or row_map.get("list gain"),
                        }
                    )
                )
        return results

    def parse_detail_page(self, html: str) -> dict[str, Any]:
        """Extract initialIpo JSON object from an ipowatch.in IPO detail page."""
        detail = self._extract_next_json_object(html, "initialIpo")
        return detail if isinstance(detail, dict) else {}

    def _upcoming_from_rich_dict(self, raw: dict[str, Any]) -> UpcomingIPO:
        name = str(raw.get("name", "")).strip()
        slug = str(raw.get("slug", "")).strip().strip("/")
        board, exchange_label = normalize_board(raw.get("type"))

        open_dt = parse_date_flexible(raw.get("openDate"), default_year=self.today_ist.year)
        close_dt = parse_date_flexible(raw.get("closeDate"), default_year=self.today_ist.year)
        if not open_dt and not close_dt and raw.get("dates"):
            open_dt, close_dt = parse_date_range(str(raw.get("dates")), self.today_ist)

        listing_dt = parse_date_flexible(raw.get("listingDate"), default_year=self.today_ist.year)
        status = resolve_ipo_status(open_dt, close_dt, raw.get("issueStatus"), self.today_ist)

        if open_dt and close_dt:
            date_range_text = f"{format_date_short(open_dt)} – {format_date_short(close_dt)}"
        elif open_dt:
            date_range_text = f"{format_date_short(open_dt)} – TBA"
        else:
            date_range_text = "TBA"

        gmp_str, est_gain_str = format_gmp_and_gain(
            raw_gmp=raw.get("gmp") if raw.get("gmp") not in (None, 0) else raw.get("gmpDisplay"),
            premium_pct=raw.get("premiumPct"),
            issue_price=raw.get("issuePrice"),
        )

        sector = str(raw.get("sector") or "").strip() or "N/A"
        return UpcomingIPO(
            name=name,
            board=board,
            status=status,
            sector=sector,
            open_date=open_dt,
            close_date=close_dt,
            date_range_text=date_range_text,
            price_band=format_price_band(raw.get("priceBand"), raw.get("issuePrice")),
            lot_size=format_lot_size(raw.get("lotSize"), raw.get("lotSizeForCal")),
            issue_size_cr=format_issue_size_cr(raw.get("issueSize")),
            gmp=gmp_str,
            est_listing_gain_pct=est_gain_str,
            expected_listing_date=listing_dt,
            expected_listing_text=format_date_short(listing_dt, fallback="TBA"),
            exchange_label=exchange_label,
            slug=slug,
            url=f"{BASE_URL}/{slug}/" if slug else "",
        )

    def _upcoming_from_gmp_dict(self, raw: dict[str, Any]) -> UpcomingIPO:
        name = str(raw.get("ipoName", "")).strip()
        slug = str(raw.get("ipo_slug", "")).strip().strip("/")
        slug = re.sub(r"^ipo/", "", slug)
        board, exchange_label = normalize_board(raw.get("Type"))

        open_dt, close_dt = parse_date_range(str(raw.get("IPODate") or ""), self.today_ist)
        status = resolve_ipo_status(open_dt, close_dt, raw.get("Status"), self.today_ist)

        if open_dt and close_dt:
            date_range_text = f"{format_date_short(open_dt)} – {format_date_short(close_dt)}"
        else:
            date_range_text = "TBA"

        price_band = format_price_band(raw.get("priceBand"))
        gmp_str, est_gain_str = format_gmp_and_gain(
            raw_gmp=raw.get("ipoGmp"),
            raw_est_listing=raw.get("estListing"),
            issue_price=raw.get("priceBand"),
        )

        return UpcomingIPO(
            name=name,
            board=board,
            status=status,
            sector="N/A",
            open_date=open_dt,
            close_date=close_dt,
            date_range_text=date_range_text,
            price_band=price_band,
            lot_size="TBA",
            issue_size_cr="TBA",
            gmp=gmp_str,
            est_listing_gain_pct=est_gain_str,
            expected_listing_date=None,
            expected_listing_text="TBA",
            exchange_label=exchange_label,
            slug=slug,
            url=f"{BASE_URL}/{slug}/" if slug else "",
        )

    def _listed_from_dict(self, raw: dict[str, Any]) -> RecentlyListedIPO:
        name = str(raw.get("ipoCompanyName") or raw.get("name") or "").strip()
        slug = str(raw.get("ipoSlug") or raw.get("slug") or "").strip().strip("/")
        slug = re.sub(r"^ipo/", "", slug)
        board, exchange_label = normalize_board(raw.get("ipoType") or raw.get("type"))

        list_dt = parse_date_flexible(raw.get("ipoListDate") or raw.get("listingDate"), default_year=self.today_ist.year)
        issue_price = format_rupees(raw.get("issuePrice"), fallback="N/A")
        list_price = format_rupees(raw.get("listPrice"), fallback="N/A")
        gain_str, gain_val = format_listing_gain_pct(
            raw.get("listingGainPercent"),
            issue_price=raw.get("issuePrice"),
            listing_price=raw.get("listPrice"),
        )

        return RecentlyListedIPO(
            name=name,
            board=board,
            sector=str(raw.get("sector") or "").strip() or "N/A",
            issue_price=issue_price,
            listing_date=list_dt,
            listing_price=list_price,
            listing_gain_pct=gain_str,
            listing_gain_value=gain_val,
            exchange_label=exchange_label,
            slug=slug,
            url=f"{BASE_URL}/{slug}/" if slug else "",
        )

    def _merge_upcoming(self, store: dict[str, UpcomingIPO], candidate: UpcomingIPO) -> None:
        if not candidate.name:
            return
        key = _normalize_key(candidate.name, candidate.slug)
        existing = store.get(key)
        if existing is None:
            store[key] = candidate
            return

        # Prefer richer/non-placeholder values
        if existing.sector in {"", "N/A", "TBA"} and candidate.sector not in {"", "N/A", "TBA"}:
            existing.sector = candidate.sector
        if existing.open_date is None and candidate.open_date is not None:
            existing.open_date = candidate.open_date
        if existing.close_date is None and candidate.close_date is not None:
            existing.close_date = candidate.close_date
        if existing.date_range_text in {"", "TBA", "N/A"} and candidate.date_range_text not in {"", "TBA", "N/A"}:
            existing.date_range_text = candidate.date_range_text
        if existing.price_band in {"", "TBA", "N/A"} and candidate.price_band not in {"", "TBA", "N/A"}:
            existing.price_band = candidate.price_band
        elif "–" not in existing.price_band and "–" in candidate.price_band:
            existing.price_band = candidate.price_band
        if existing.lot_size in {"", "TBA", "N/A"} and candidate.lot_size not in {"", "TBA", "N/A"}:
            existing.lot_size = candidate.lot_size
        if existing.issue_size_cr in {"", "TBA", "N/A"} and candidate.issue_size_cr not in {"", "TBA", "N/A"}:
            existing.issue_size_cr = candidate.issue_size_cr
        if existing.gmp in {"", "N/A", "TBA"} and candidate.gmp not in {"", "N/A", "TBA"}:
            existing.gmp = candidate.gmp
        if existing.est_listing_gain_pct in {"", "N/A", "TBA"} and candidate.est_listing_gain_pct not in {"", "N/A", "TBA"}:
            existing.est_listing_gain_pct = candidate.est_listing_gain_pct
        if existing.expected_listing_date is None and candidate.expected_listing_date is not None:
            existing.expected_listing_date = candidate.expected_listing_date
            existing.expected_listing_text = candidate.expected_listing_text
        if not existing.slug and candidate.slug:
            existing.slug = candidate.slug
            existing.url = candidate.url

        # Re-resolve authoritative status
        existing.status = resolve_ipo_status(
            existing.open_date,
            existing.close_date,
            candidate.status if candidate.status == "Closed" else existing.status,
            self.today_ist,
        )

    def _merge_listed(self, store: dict[str, RecentlyListedIPO], candidate: RecentlyListedIPO) -> None:
        if not candidate.name:
            return
        key = _normalize_key(candidate.name, candidate.slug)
        if key not in store:
            store[key] = candidate

    @staticmethod
    def _needs_upcoming_enrichment(ipo: UpcomingIPO) -> bool:
        return any(
            val in {"", "N/A", "TBA"}
            for val in (ipo.sector, ipo.lot_size, ipo.issue_size_cr, ipo.expected_listing_text)
        )

    def _fetch_detail_dict(self, slug: str) -> dict[str, Any]:
        if slug in self._detail_cache:
            return self._detail_cache[slug]
        url = f"{BASE_URL}/{slug}/"
        if self.detail_delay_seconds > 0:
            time.sleep(self.detail_delay_seconds)
        html = self._safe_fetch(url)
        detail = self.parse_detail_page(html) if html else {}
        self._detail_cache[slug] = detail
        return detail

    def _enrich_upcoming_ipo(self, ipo: UpcomingIPO) -> None:
        detail = self._fetch_detail_dict(ipo.slug)
        if not detail:
            return

        if ipo.sector in {"", "N/A", "TBA"} and detail.get("sector"):
            ipo.sector = str(detail["sector"]).strip()

        open_dt = parse_date_flexible(detail.get("openDate"), default_year=self.today_ist.year)
        close_dt = parse_date_flexible(detail.get("closeDate"), default_year=self.today_ist.year)
        if open_dt:
            ipo.open_date = open_dt
        if close_dt:
            ipo.close_date = close_dt
        if ipo.open_date and ipo.close_date:
            ipo.date_range_text = f"{format_date_short(ipo.open_date)} – {format_date_short(ipo.close_date)}"
        elif ipo.open_date:
            ipo.date_range_text = f"{format_date_short(ipo.open_date)} – TBA"

        listing_dt = parse_date_flexible(detail.get("listingDate"), default_year=self.today_ist.year)
        if listing_dt:
            ipo.expected_listing_date = listing_dt
            ipo.expected_listing_text = format_date_short(listing_dt)

        if ipo.price_band in {"", "TBA", "N/A"} or "–" not in ipo.price_band:
            pb = format_price_band(detail.get("priceBand"), detail.get("issuePrice"))
            if pb != "TBA":
                ipo.price_band = pb

        if ipo.lot_size in {"", "TBA", "N/A"}:
            lot = format_lot_size(detail.get("lotSize"), detail.get("lotSizeForCal") or detail.get("minBidQty"))
            if lot != "TBA":
                ipo.lot_size = lot

        if ipo.issue_size_cr in {"", "TBA", "N/A"}:
            size = format_issue_size_cr(detail.get("issueSize"))
            if size != "TBA":
                ipo.issue_size_cr = size

        if ipo.gmp in {"", "N/A", "TBA"}:
            gmp_str, gain_str = format_gmp_and_gain(
                raw_gmp=detail.get("gmp"),
                issue_price=detail.get("issuePrice"),
            )
            if gmp_str != "N/A":
                ipo.gmp = gmp_str
                ipo.est_listing_gain_pct = gain_str

        if detail.get("type"):
            ipo.board, ipo.exchange_label = normalize_board(detail.get("type"))

        ipo.status = resolve_ipo_status(
            ipo.open_date,
            ipo.close_date,
            detail.get("issueStatus") or detail.get("status") or ipo.status,
            self.today_ist,
        )

    def _enrich_listed_ipo(self, ipo: RecentlyListedIPO) -> None:
        detail = self._fetch_detail_dict(ipo.slug)
        if not detail:
            return
        if detail.get("sector"):
            ipo.sector = str(detail["sector"]).strip()
        if detail.get("type"):
            ipo.board, ipo.exchange_label = normalize_board(detail.get("type"))
        if ipo.issue_price in {"", "N/A", "TBA"} and detail.get("issuePrice"):
            ipo.issue_price = format_rupees(detail.get("issuePrice"), fallback="N/A")

    def _safe_fetch(self, url: str) -> str | None:
        try:
            return self.http.get_text(url)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Skipping %s due to fetch error: %s", url, exc)
            return None

    @staticmethod
    def _upcoming_sort_key(ipo: UpcomingIPO) -> tuple[int, int, str]:
        status_rank = 0 if ipo.status == "Open" else 1
        date_rank = (
            ipo.close_date.toordinal()
            if ipo.status == "Open" and ipo.close_date
            else (ipo.open_date.toordinal() if ipo.open_date else 999_999_999)
        )
        return (status_rank, date_rank, ipo.name.lower())

    @staticmethod
    def _extract_next_json_object(html: str, key: str) -> Any | None:
        """Extract a JSON object/array keyed by `key` from Next.js SSR script payloads."""
        soup = _make_soup(html)
        decoder = json.JSONDecoder()
        pattern = re.compile(r'__next_f\.push\(\[1,"(.*?)"\]\)', re.DOTALL)
        key_pattern = re.compile(rf'"{re.escape(key)}":([\{{\[])')

        for script in soup.find_all("script"):
            content = script.string or script.get_text()
            if not content or key not in content:
                continue
            for match in pattern.finditer(content):
                raw_chunk = match.group(1)
                if key not in raw_chunk:
                    continue
                try:
                    unescaped = json.loads(f'"{raw_chunk}"')
                except json.JSONDecodeError:
                    continue
                key_match = key_pattern.search(unescaped)
                if not key_match:
                    continue
                try:
                    parsed, _ = decoder.raw_decode(unescaped[key_match.start(1) :])
                    return parsed
                except json.JSONDecodeError:
                    continue
        return None
