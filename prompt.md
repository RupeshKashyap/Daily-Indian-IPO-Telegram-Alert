You are a senior Python automation engineer. Build a complete, production-ready, zero-cost automation project that sends a daily Telegram notification covering:
1. Upcoming and currently Open Indian IPOs (Mainboard & SME)
2. IPOs that were listed in the **past 2 days** (with their listing price and listing gain/loss % if available)

### Tech Stack & Constraints
- Language: Python 3.11+ (with type hints, modular OOP design, and proper logging)
- Scraping/Fetching: Use `requests` + `BeautifulSoup4` (fallback to `playwright` only if JS rendering is required) to parse public Indian IPO data (e.g., from ipowatch.in or similar free public tables). Include retry logic with exponential backoff and graceful handling if a field is missing (use "TBA" or "N/A").
- Scheduler & Hosting: **GitHub Actions** (`.github/workflows/daily_ipo_alert.yml`) configured to run daily at **8:30 AM IST (03:00 UTC)**, plus a `workflow_dispatch` trigger for manual testing.
- Notification: Telegram Bot API via HTTP POST (`parse_mode="HTML"`).

### Required Data Fields
For **Upcoming / Open IPOs** (split clearly into **Mainboard** and **SME** sections):
- IPO Name
- Sector / Industry
- Open Date – Close Date & Status (Upcoming / Open)
- Price Band (₹) & Lot Size
- Issue Size (₹ Cr)
- Current GMP (₹) & Estimated Listing Gain (%)
- Expected Listing Date

For **Recently Listed IPOs (Past 2 Days)**:
- Check `listing_date` against the current IST date (`Asia/Kolkata`). Include any IPO listed today, yesterday, or 2 days ago (`0 <= (today_ist - listing_date).days <= 2`).
- Display: IPO Name, Board (Mainboard/SME), Sector, Issue Price, Listing Date, Listing Price, and Listing Gain/Loss (%).

### Deliverables Required
1. **Project Structure**: `scraper.py`, `formatter.py`, `notifier.py`, `main.py`, `requirements.txt`, and `.github/workflows/daily_ipo_alert.yml`.
2. **Message Splitting Logic**: Ensure the Telegram sender automatically splits messages if they exceed Telegram's 4,096-character limit without breaking HTML tags.
3. **Environment Variables**: Read `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` strictly from environment variables / GitHub Secrets.
4. **Setup Guide**: Concise step-by-step instructions to create the Telegram bot via `@BotFather`, retrieve the `CHAT_ID`, add GitHub Repository Secrets, and trigger a test run.
