"""Formatter module for rendering Indian IPO reports as Telegram HTML."""

from __future__ import annotations

from html import escape

from scraper import IPOReport, RecentlyListedIPO, UpcomingIPO, format_date_short


class TelegramMessageFormatter:
    """Formats an IPOReport into a clean, readable Telegram HTML digest."""

    def format_report(self, report: IPOReport) -> str:
        """Build the full Telegram HTML message for the daily IPO alert."""
        date_label = format_date_short(report.report_date_ist)
        sections: list[str] = [
            f"<b>📊 Daily Indian IPO Alert — {escape(date_label)} (IST)</b>",
        ]

        # Section 1: Mainboard Upcoming / Open IPOs
        sections.append(
            self._format_upcoming_section(
                title="🏛️ Mainboard IPOs (Open &amp; Upcoming)",
                ipos=report.mainboard_upcoming_open,
                empty_text="No Open or Upcoming Mainboard IPOs currently listed.",
            )
        )

        # Section 2: SME Upcoming / Open IPOs
        sections.append(
            self._format_upcoming_section(
                title="🏢 SME IPOs (Open &amp; Upcoming)",
                ipos=report.sme_upcoming_open,
                empty_text="No Open or Upcoming SME IPOs currently listed.",
            )
        )

        # Section 3: Recently Listed IPOs (Past 2 Days)
        sections.append(self._format_recently_listed_section(report.recently_listed))

        # Footer
        sections.append(
            f"<i>Source: {escape(report.source_name)} • GMP is unofficial &amp; indicative only.</i>"
        )

        return "\n\n".join(sections)

    def _format_upcoming_section(
        self,
        title: str,
        ipos: list[UpcomingIPO],
        empty_text: str,
    ) -> str:
        lines: list[str] = [f"<b>{title}</b>"]
        if not ipos:
            lines.append(f"<i>{escape(empty_text)}</i>")
            return "\n".join(lines)

        blocks = [self._format_upcoming_item(ipo) for ipo in ipos]
        return "\n\n".join([lines[0], *blocks])

    @staticmethod
    def _format_upcoming_item(ipo: UpcomingIPO) -> str:
        status_badge = "🟢 OPEN" if ipo.status == "Open" else "🗓️ UPCOMING"
        name_html = (
            f'<a href="{escape(ipo.url, quote=True)}"><b>{escape(ipo.name)}</b></a>'
            if ipo.url
            else f"<b>{escape(ipo.name)}</b>"
        )

        board_suffix = (
            f" ({escape(ipo.exchange_label)})"
            if ipo.board == "SME" and ipo.exchange_label and ipo.exchange_label != "SME"
            else ""
        )

        gmp_display = (
            f"{escape(ipo.gmp)} ({escape(ipo.est_listing_gain_pct)})"
            if ipo.gmp != "N/A" and ipo.est_listing_gain_pct != "N/A"
            else (escape(ipo.gmp) if ipo.gmp != "N/A" else "N/A")
        )

        return "\n".join(
            [
                f"• {name_html}{board_suffix} — <b>{status_badge}</b>",
                f"  <b>Sector:</b> {escape(ipo.sector)}",
                f"  <b>Dates:</b> {escape(ipo.date_range_text)}",
                f"  <b>Price Band:</b> {escape(ipo.price_band)} | <b>Lot Size:</b> {escape(ipo.lot_size)}",
                f"  <b>Issue Size:</b> {escape(ipo.issue_size_cr)}",
                f"  <b>GMP / Est. Gain:</b> {gmp_display}",
                f"  <b>Expected Listing:</b> {escape(ipo.expected_listing_text)}",
            ]
        )

    def _format_recently_listed_section(self, ipos: list[RecentlyListedIPO]) -> str:
        header = "<b>🚀 Recently Listed IPOs (Past 2 Days)</b>"
        if not ipos:
            return f"{header}\n<i>No IPOs listed in the past 2 days.</i>"

        blocks = [self._format_listed_item(ipo) for ipo in ipos]
        return "\n\n".join([header, *blocks])

    @staticmethod
    def _format_listed_item(ipo: RecentlyListedIPO) -> str:
        name_html = (
            f'<a href="{escape(ipo.url, quote=True)}"><b>{escape(ipo.name)}</b></a>'
            if ipo.url
            else f"<b>{escape(ipo.name)}</b>"
        )
        board_label = (
            f"SME ({ipo.exchange_label})"
            if ipo.board == "SME" and ipo.exchange_label and ipo.exchange_label != "SME"
            else ipo.board
        )

        if ipo.listing_gain_value is None:
            gain_icon = "⚪"
        elif ipo.listing_gain_value > 0:
            gain_icon = "📈"
        elif ipo.listing_gain_value < 0:
            gain_icon = "📉"
        else:
            gain_icon = "➖"

        list_date_str = format_date_short(ipo.listing_date, fallback="N/A")
        return "\n".join(
            [
                f"• {name_html} [{escape(board_label)}]",
                f"  <b>Sector:</b> {escape(ipo.sector)}",
                f"  <b>Listing Date:</b> {escape(list_date_str)}",
                f"  <b>Issue Price:</b> {escape(ipo.issue_price)} → <b>Listing Price:</b> {escape(ipo.listing_price)}",
                f"  <b>Listing Gain/Loss:</b> {gain_icon} <b>{escape(ipo.listing_gain_pct)}</b>",
            ]
        )
