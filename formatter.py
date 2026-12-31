"""Formatter module for rendering Indian Mainboard IPO reports as Telegram HTML tables."""

from __future__ import annotations

from html import escape
from typing import Sequence

from scraper import IPOReport, RecentlyListedIPO, UpcomingIPO, format_date_short


def _truncate(text: str, max_width: int) -> str:
    """Truncate text cleanly with an ellipsis when exceeding max_width."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_width:
        return cleaned
    if max_width <= 1:
        return cleaned[:max_width]
    return cleaned[: max_width - 1].rstrip() + "…"


def _render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_align_cols: set[int] | None = None,
) -> str:
    """Render an aligned plain-text table wrapped in Telegram-safe <pre> tags."""
    right_cols = right_align_cols or set()
    col_count = len(headers)
    widths = [len(h) for h in headers]

    for row in rows:
        for idx in range(min(col_count, len(row))):
            widths[idx] = max(widths[idx], len(row[idx]))

    def format_row(cells: Sequence[str]) -> str:
        formatted_cells: list[str] = []
        for idx in range(col_count):
            val = cells[idx] if idx < len(cells) else ""
            if idx in right_cols:
                formatted_cells.append(val.rjust(widths[idx]))
            else:
                formatted_cells.append(val.ljust(widths[idx]))
        return " | ".join(formatted_cells)

    header_line = format_row(headers)
    separator_line = "-+-".join("-" * w for w in widths)
    body_lines = [format_row(row) for row in rows]

    table_text = "\n".join([header_line, separator_line, *body_lines])
    return f"<pre>{escape(table_text)}</pre>"


class TelegramMessageFormatter:
    """Formats an IPOReport into a clean, tabular Telegram HTML digest."""

    def format_report(self, report: IPOReport) -> str:
        """Build the full Telegram HTML message with aligned <pre> tables."""
        date_label = format_date_short(report.report_date_ist)
        days = report.upcoming_window_days
        sections: list[str] = [
            f"<b>📊 Daily Mainboard IPO Alert — {escape(date_label)} (IST)</b>",
        ]

        # Section 1: Mainboard Upcoming / Open IPOs (within next N days)
        sections.append(
            self._format_upcoming_section(
                title=f"🏛️ Mainboard IPOs (Open &amp; Upcoming in Next {days} Days)",
                ipos=report.mainboard_upcoming_open,
                empty_text=f"No Mainboard IPOs currently Open or opening within the next {days} days.",
            )
        )

        # Section 2: Recently Listed Mainboard IPOs (Past 2 Days)
        sections.append(self._format_recently_listed_section(report.recently_listed))

        # Footer
        sections.append(
            f"<i>Source: {escape(report.source_name)} • Mainboard only • GMP is unofficial &amp; indicative only.</i>"
        )

        return "\n\n".join(sections)

    def _format_upcoming_section(
        self,
        title: str,
        ipos: list[UpcomingIPO],
        empty_text: str,
    ) -> str:
        header = f"<b>{title}</b>"
        if not ipos:
            return f"{header}\n<i>{escape(empty_text)}</i>"

        columns = (
            "IPO Name",
            "Status",
            "Sector",
            "Dates",
            "Price Band",
            "Lot",
            "Size",
            "GMP (Gain)",
            "Listing",
        )
        rows: list[list[str]] = []
        for ipo in ipos:
            gmp_display = (
                f"{ipo.gmp} ({ipo.est_listing_gain_pct})"
                if ipo.gmp != "N/A" and ipo.est_listing_gain_pct != "N/A"
                else (ipo.gmp if ipo.gmp != "N/A" else "N/A")
            )
            lot_compact = ipo.lot_size.replace(" shares", "")
            rows.append(
                [
                    _truncate(ipo.name, 26),
                    ipo.status.upper(),
                    _truncate(ipo.sector, 20),
                    ipo.date_range_text,
                    ipo.price_band,
                    lot_compact,
                    ipo.issue_size_cr,
                    gmp_display,
                    ipo.expected_listing_text,
                ]
            )

        table_html = _render_table(columns, rows, right_align_cols={4, 5, 6, 7})
        return f"{header}\n{table_html}"

    def _format_recently_listed_section(self, ipos: list[RecentlyListedIPO]) -> str:
        header = "<b>🚀 Recently Listed Mainboard IPOs (Past 2 Days)</b>"
        if not ipos:
            return f"{header}\n<i>No Mainboard IPOs listed in the past 2 days.</i>"

        columns = (
            "IPO Name",
            "Board",
            "Sector",
            "List Date",
            "Issue",
            "List",
            "Gain/Loss",
        )
        rows: list[list[str]] = []
        for ipo in ipos:
            rows.append(
                [
                    _truncate(ipo.name, 26),
                    ipo.board,
                    _truncate(ipo.sector, 22),
                    format_date_short(ipo.listing_date, fallback="N/A"),
                    ipo.issue_price,
                    ipo.listing_price,
                    ipo.listing_gain_pct,
                ]
            )

        table_html = _render_table(columns, rows, right_align_cols={4, 5, 6})
        return f"{header}\n{table_html}"
