"""Main entry point for the Daily Indian IPO Telegram Notifier."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from formatter import TelegramMessageFormatter
from notifier import TELEGRAM_MAX_MESSAGE_LENGTH, TelegramNotifier, split_html_message
from scraper import IPOWatchScraper, get_today_ist


def configure_logging(verbose: bool = False) -> None:
    """Configure structured root logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Fetch daily Indian IPO updates (Mainboard, SME & Recently Listed) and notify via Telegram."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and print the formatted Telegram message chunks without sending to Telegram.",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Override IST reference date in YYYY-MM-DD format (default: current Asia/Kolkata date).",
    )
    parser.add_argument(
        "--no-enrich",
        action="store_true",
        help="Skip fetching per-IPO detail pages (faster, but sector/lot/size fields may show N/A or TBA).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


def run(
    dry_run: bool = False,
    reference_date: date | None = None,
    enrich_details: bool = True,
) -> int:
    """Run the end-to-end scrape -> format -> notify pipeline."""
    logger = logging.getLogger("ipo_alert")
    today_ist = reference_date or get_today_ist()

    notifier = TelegramNotifier()
    if not dry_run:
        # Fail fast if credentials are missing before scraping
        notifier.validate_config()

    scraper = IPOWatchScraper(today_ist=today_ist, enrich_details=enrich_details)
    report = scraper.fetch_report()

    formatter = TelegramMessageFormatter()
    html_message = formatter.format_report(report)

    if dry_run:
        chunks = split_html_message(html_message, max_length=TELEGRAM_MAX_MESSAGE_LENGTH)
        logger.info("DRY RUN enabled — skipping Telegram API call (%d chunk(s)).", len(chunks))
        for idx, chunk in enumerate(chunks, start=1):
            print(f"\n{'=' * 20} MESSAGE CHUNK {idx}/{len(chunks)} ({len(chunk)} chars) {'=' * 20}\n")
            print(chunk)
        return 0

    responses = notifier.send_html(html_message)
    logger.info("Successfully delivered %d Telegram message(s).", len(responses))
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    args = parse_args(argv)
    configure_logging(verbose=args.verbose)
    logger = logging.getLogger("ipo_alert")

    ref_date: date | None = None
    if args.date:
        try:
            ref_date = date.fromisoformat(args.date)
        except ValueError:
            logger.error("Invalid --date value %r. Expected YYYY-MM-DD.", args.date)
            return 2

    try:
        return run(
            dry_run=args.dry_run,
            reference_date=ref_date,
            enrich_details=not args.no_enrich,
        )
    except EnvironmentError as exc:
        logger.error("%s", exc)
        return 1
    except Exception:  # noqa: BLE001
        logger.exception("Unhandled error during daily IPO alert run.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
