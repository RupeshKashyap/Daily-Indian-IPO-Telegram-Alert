"""Telegram Bot API notifier with HTML-safe message splitting and retries."""

from __future__ import annotations

import logging
import os
import re
import time
from html.parser import HTMLParser
from typing import Any

import requests

logger = logging.getLogger(__name__)

TELEGRAM_MAX_MESSAGE_LENGTH = 4096
TELEGRAM_API_BASE = "https://api.telegram.org"

_TOKEN_RE = re.compile(r"(<[^>]+>|&[a-zA-Z0-9#]+;|[^<&]+)")


class _TagTracker(HTMLParser):
    """Tracks currently open HTML tags (with exact start markup) across text segments."""

    VOID_TAGS = frozenset({"br", "hr", "img"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self.VOID_TAGS:
            return
        start_text = self.get_starttag_text() or f"<{tag}>"
        self.stack.append((lower, start_text))

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == lower:
                del self.stack[idx]
                break

    def closing_tags(self) -> str:
        """Return closing tags in LIFO order for all currently open tags."""
        return "".join(f"</{tag}>" for tag, _ in reversed(self.stack))

    def opening_tags(self) -> str:
        """Return opening tags in FIFO order to reopen across the next chunk."""
        return "".join(start_text for _, start_text in self.stack)


def split_html_message(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Split an HTML-formatted message into chunks <= max_length without breaking HTML tags.

    Preserves paragraph/line boundaries where possible. If a split occurs inside open HTML
    tags (such as <b>, <i>, <a>, <code>), those tags are cleanly closed at the end of the
    current chunk and reopened at the start of the next chunk.
    """
    if max_length < 64:
        raise ValueError("max_length must be at least 64 characters.")

    if len(text) <= max_length:
        return [text]

    # Split into logical units preferring blank lines, then single newlines.
    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    tracker = _TagTracker()
    current = ""

    def flush_current() -> None:
        nonlocal current
        if not current:
            return
        closing = tracker.closing_tags()
        chunks.append((current + closing).rstrip())
        current = tracker.opening_tags()

    def append_piece(piece: str, separator: str) -> None:
        nonlocal current
        candidate_sep = separator if current and not current.endswith(tracker.opening_tags() or "\0") else ""
        # More reliable check: only insert separator if current has visible content beyond reopened tags
        reopened = tracker.opening_tags()
        has_content = len(current) > len(reopened)
        sep = separator if has_content else ""

        # Compute tags if this piece were appended
        probe = _TagTracker()
        probe.stack = list(tracker.stack)
        probe.feed(piece)
        projected_len = len(current) + len(sep) + len(piece) + len(probe.closing_tags())

        if projected_len <= max_length:
            current = f"{current}{sep}{piece}"
            tracker.feed(piece)
            return

        if has_content:
            flush_current()
            # Try placing the whole piece on the fresh chunk
            probe_fresh = _TagTracker()
            probe_fresh.stack = list(tracker.stack)
            probe_fresh.feed(piece)
            if len(current) + len(piece) + len(probe_fresh.closing_tags()) <= max_length:
                current = f"{current}{piece}"
                tracker.feed(piece)
                return

        # Piece itself is too large for a single chunk: split by lines first, then tokens.
        if "\n" in piece:
            for line in piece.split("\n"):
                append_piece(line, "\n")
            return

        _append_oversized_line(piece)

    def _append_oversized_line(line: str) -> None:
        nonlocal current
        for token in _TOKEN_RE.findall(line):
            is_tag_or_entity = token.startswith("<") or (token.startswith("&") and token.endswith(";"))
            if is_tag_or_entity:
                probe = _TagTracker()
                probe.stack = list(tracker.stack)
                probe.feed(token)
                if len(current) + len(token) + len(probe.closing_tags()) > max_length:
                    flush_current()
                current += token
                tracker.feed(token)
                continue

            # Plain text segment: split on word boundaries (or hard slice as last resort)
            remaining = token
            while remaining:
                closing_len = len(tracker.closing_tags())
                available = max_length - len(current) - closing_len
                if available <= 0:
                    flush_current()
                    closing_len = len(tracker.closing_tags())
                    available = max_length - len(current) - closing_len

                if len(remaining) <= available:
                    current += remaining
                    break

                cut = remaining.rfind(" ", 0, available + 1)
                if cut <= 0:
                    cut = available
                part = remaining[:cut]
                current += part
                remaining = remaining[cut:].lstrip(" ")
                flush_current()

    for para in paragraphs:
        append_piece(para, "\n\n")

    reopened = tracker.opening_tags()
    if len(current) > len(reopened):
        chunks.append((current + tracker.closing_tags()).rstrip())

    return [chunk for chunk in chunks if chunk]


class TelegramNotifier:
    """Sends HTML-formatted notifications via the Telegram Bot API."""

    def __init__(
        self,
        bot_token: str | None = None,
        chat_id: str | None = None,
        max_retries: int = 3,
        backoff_base: float = 1.5,
        timeout: float = 20.0,
        max_message_length: int = TELEGRAM_MAX_MESSAGE_LENGTH,
    ) -> None:
        self.bot_token = (bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.timeout = timeout
        self.max_message_length = max_message_length
        self.session = requests.Session()

    def validate_config(self) -> None:
        """Ensure required Telegram credentials are present."""
        missing: list[str] = []
        if not self.bot_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not self.chat_id:
            missing.append("TELEGRAM_CHAT_ID")
        if missing:
            raise EnvironmentError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

    def send_html(
        self,
        html_message: str,
        disable_web_page_preview: bool = True,
    ) -> list[dict[str, Any]]:
        """Split if needed and send an HTML message to the configured Telegram chat."""
        self.validate_config()
        chunks = split_html_message(html_message, max_length=self.max_message_length)
        logger.info(
            "Sending Telegram notification in %d message chunk(s) (total %d chars).",
            len(chunks),
            len(html_message),
        )

        responses: list[dict[str, Any]] = []
        for idx, chunk in enumerate(chunks, start=1):
            logger.debug("Sending chunk %d/%d (%d chars)...", idx, len(chunks), len(chunk))
            resp = self._post_chunk(chunk, disable_web_page_preview=disable_web_page_preview)
            responses.append(resp)
            if idx < len(chunks):
                time.sleep(0.5)
        return responses

    def _post_chunk(
        self,
        chunk: str,
        disable_web_page_preview: bool = True,
    ) -> dict[str, Any]:
        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_web_page_preview,
        }

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.post(url, json=payload, timeout=self.timeout)
                if response.status_code == 429:
                    retry_after = float(
                        response.json().get("parameters", {}).get("retry_after", self.backoff_base ** attempt)
                    )
                    logger.warning("Telegram rate limited (429). Sleeping %.1fs...", retry_after)
                    time.sleep(retry_after)
                    continue
                if response.status_code >= 500:
                    raise requests.HTTPError(
                        f"Telegram server error HTTP {response.status_code}: {response.text}",
                        response=response,
                    )
                response.raise_for_status()
                body: dict[str, Any] = response.json()
                if not body.get("ok"):
                    raise RuntimeError(f"Telegram API returned ok=False: {body}")
                return body
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                last_exc = exc
                if attempt == self.max_retries:
                    logger.error("Failed to send Telegram chunk after %d attempts: %s", attempt, exc)
                    raise
                delay = self.backoff_base ** attempt
                logger.warning(
                    "Telegram send attempt %d/%d failed (%s). Retrying in %.1fs...",
                    attempt,
                    self.max_retries,
                    exc,
                    delay,
                )
                time.sleep(delay)

        assert last_exc is not None
        raise last_exc
