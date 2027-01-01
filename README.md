# Daily Indian IPO Telegram Alert Bot

A zero-cost, production-ready Python 3.11+ automation powered by **GitHub Actions** that sends twice-daily Telegram digests at **7:50 AM IST (02:20 UTC)** and **3:50 PM IST (10:20 UTC)** covering **Mainboard IPOs only**:

1. **Mainboard IPOs (Open & Upcoming in Next 7 Days)** — currently Open Mainboard IPOs and Upcoming Mainboard IPOs opening within the next 7 days (`0 <= (open_date - today_ist).days <= 7`), with sector, open/close dates, status, price band, lot size, issue size, GMP & estimated listing gain, and expected listing date.
2. **Recently Listed Mainboard IPOs (Past 2 Days IST)** — filtered strictly by `0 <= (today_ist - listing_date).days <= 2`, showing board, sector, issue price, listing date, listing price, and listing gain/loss %.

## Project Structure

- `scraper.py` — `IPOWatchScraper` using `requests` + `BeautifulSoup4` (`lxml`) with retry & exponential backoff, Next.js SSR + HTML table fallback parsing, IST timezone logic, and detail-page enrichment.
- `formatter.py` — `TelegramMessageFormatter` generating clean, escaped Telegram HTML (`parse_mode="HTML"`).
- `notifier.py` — `TelegramNotifier` with Telegram Bot API POST + retry logic and HTML-safe 4,096-character message splitting (`split_html_message`).
- `main.py` — CLI entry point supporting `--dry-run`, `--date YYYY-MM-DD`, `--days N` (default `7`), `--no-enrich`, and `--verbose`.
- `requirements.txt` — Python dependencies.
- `.github/workflows/daily_ipo_alert.yml` — Scheduled daily GitHub Actions workflow + manual `workflow_dispatch`.
- `tests/test_ipo_notifier.py` — Automated unit tests.

---

## Setup Guide

### 1. Create a Telegram Bot via `@BotFather`
1. Open Telegram and search for **`@BotFather`** (verified account).
2. Send `/newbot`.
3. Enter a display name (e.g., `Indian IPO Daily Alert`) and a unique username ending in `bot` (e.g., `my_indian_ipo_alert_bot`).
4. Copy the **HTTP API Token** (`123456789:ABCdef...`) — this is your `TELEGRAM_BOT_TOKEN`.

### 2. Retrieve Your `TELEGRAM_CHAT_ID`
- **For a personal chat:**
  1. Open your newly created bot in Telegram and tap **Start** (or send `/start`).
  2. Open this URL in your browser (replace `<BOT_TOKEN>`):
     ```
     https://api.telegram.org/bot<BOT_TOKEN>/getUpdates
     ```
  3. Find `"chat": {"id": 123456789, ...}` in the JSON response — that numeric value is your `TELEGRAM_CHAT_ID`.
- **For a Telegram Channel or Group:**
  1. Add your bot as an **Administrator** (with permission to post messages) to the channel/group.
  2. Post a test message in the channel/group, then open `getUpdates` above.
  3. Copy the negative channel/group ID (e.g., `-1001234567890`) as your `TELEGRAM_CHAT_ID`.

### 3. Add GitHub Repository Secrets
1. Push this project to a GitHub repository.
2. Go to **Settings → Secrets and variables → Actions → New repository secret**.
3. Add two secrets:
   - `TELEGRAM_BOT_TOKEN` = your `@BotFather` token
   - `TELEGRAM_CHAT_ID` = your personal, group, or channel chat ID

### 4. Trigger a Manual Test Run
1. In your GitHub repository, open the **Actions** tab.
2. Select **Daily Indian IPO Telegram Alert** from the left sidebar.
3. Click **Run workflow** → choose `dry_run: true` first if you want to inspect the output in logs, or leave `false` to receive a live Telegram message immediately.
4. Going forward, GitHub Actions runs automatically twice daily at **7:50 AM IST (`20 2 * * *` UTC)** and **3:50 PM IST (`20 10 * * *` UTC)**.

---

## Local Usage & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Preview formatted Telegram message without sending
python main.py --dry-run

# Send a live test alert locally
export TELEGRAM_BOT_TOKEN="your-bot-token"
export TELEGRAM_CHAT_ID="your-chat-id"
python main.py

# Run unit tests
python -m unittest discover -s tests -v
```
# Daily-Indian-IPO-Telegram-Alert
