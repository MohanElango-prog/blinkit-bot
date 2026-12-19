import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from playwright.sync_api import sync_playwright

# ─── Configuration ────────────────────────────────────────────────────────────
# Hot Wheels brand pages to scan (we check multiple pages to cover the full catalog)
BASE_URL = "https://www.firstcry.com/hot-wheels/5/0/113?sort=bestseller&page={page}"
PAGES_TO_SCAN = 5   # Check first 5 pages of results

# The keyword to watch for (case-insensitive)
TARGET_KEYWORD = "Treasure Hunt"

# How often to check (seconds). 300 = every 5 minutes.
CHECK_INTERVAL_SECONDS = 300
# ──────────────────────────────────────────────────────────────────────────────

_monitor_state = {
    "status": "starting",
    "last_check": None,
    "seen_count": 0,
}


class _HealthHandler(BaseHTTPRequestHandler):
    """Lightweight HTTP handler so Render Web Service port/health checks pass."""

    def do_GET(self):
        body = json.dumps(_monitor_state).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        # Suppress per-request access logs to keep monitor output clean
        return


def start_health_server():
    """Starts the HTTP health endpoint when running on Render (or when PORT is set)."""
    port_str = os.environ.get("PORT") or ("10000" if os.environ.get("RENDER") else None)
    if not port_str:
        return None
    server = ThreadingHTTPServer(("0.0.0.0", int(port_str)), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"    Health   : listening on 0.0.0.0:{port_str}", flush=True)
    return server


def get_products(url):
    """
    Opens the Hot Wheels brand page in a headless browser, waits for products
    to render, then extracts them using the aria-label on .li_inner_block divs.
    Returns a list of {title, url} dicts that match TARGET_KEYWORD.
    """
    found = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            try:
                context = browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"
                    ),
                    viewport={"width": 1280, "height": 900},
                )
                page = context.new_page()
                # Hide automation flag to avoid bot detection redirects
                page.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )

                page.goto(url, wait_until="networkidle", timeout=30000)
                # Extra wait to ensure JS-rendered product cards are in the DOM
                page.wait_for_timeout(5000)

                # Products live in .li_inner_block elements.
                # The product title is in the aria-label attribute.
                # The product URL is in the nearest ancestor anchor href.
                products = page.evaluate("""
                    () => {
                        const results = [];
                        const blocks = document.querySelectorAll('.li_inner_block');
                        blocks.forEach(block => {
                            const title = block.getAttribute('aria-label') || '';
                            // Walk up to find the parent anchor, or find one inside
                            let href = '';
                            const a = block.closest('a') || block.querySelector('a');
                            if (a) href = a.getAttribute('href') || '';
                            if (title) results.push({title, href});
                        });
                        return results;
                    }
                """)
            finally:
                browser.close()

            for item in products:
                title = item.get("title", "")
                href  = item.get("href", "")
                if TARGET_KEYWORD.lower() in title.lower():
                    # Normalize the URL
                    if href.startswith("//"):
                        href = f"https:{href}"
                    elif href and not href.startswith("http"):
                        href = f"https://www.firstcry.com{href}"
                    found.append({"title": title, "url": href})

    except Exception as e:
        print(f"  [ERROR] {e}", flush=True)

    # Deduplicate by title
    seen = set()
    unique = []
    for item in found:
        key = item["title"]
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def send_notification(title, text, url=""):
    """Sends alerts via macOS desktop notification and/or configured webhooks."""
    if sys.platform == "darwin":
        safe_text  = text.replace('"', '\\"').replace("'", "\\'")
        safe_title = title.replace('"', '\\"').replace("'", "\\'")
        os.system(
            f'osascript -e \'display notification "{safe_text}" with title "{safe_title}" sound name "Glass"\''
        )

    full_message = f"{title}\n{text}" + (f"\n{url}" if url else "")

    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    if ntfy_topic:
        ntfy_url = ntfy_topic if ntfy_topic.startswith("http") else f"https://ntfy.sh/{ntfy_topic}"
        headers = {"Title": title}
        if url:
            headers["Click"] = url
        try:
            requests.post(ntfy_url, data=text.encode("utf-8"), headers=headers, timeout=10)
        except Exception as e:
            print(f"  [WARN] ntfy notification failed: {e}", flush=True)

    discord_webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if discord_webhook:
        try:
            requests.post(discord_webhook, json={"content": full_message}, timeout=10)
        except Exception as e:
            print(f"  [WARN] Discord notification failed: {e}", flush=True)

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat_id:
        try:
            requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat_id, "text": full_message},
                timeout=10,
            )
        except Exception as e:
            print(f"  [WARN] Telegram notification failed: {e}", flush=True)


def main():
    print("🚗  FirstCry Hot Wheels Monitor")
    print(f"    Keyword  : {TARGET_KEYWORD}")
    print(f"    Interval : every {CHECK_INTERVAL_SECONDS}s ({CHECK_INTERVAL_SECONDS//60}m)")
    print(f"    Pages    : scanning {PAGES_TO_SCAN} pages")
    start_health_server()
    print("─" * 60, flush=True)

    seen_titles = set()
    _monitor_state["status"] = "running"

    while True:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        all_items = []

        for page_num in range(1, PAGES_TO_SCAN + 1):
            url = BASE_URL.format(page=page_num)
            print(f"\n[{ts}] Checking page {page_num}/{PAGES_TO_SCAN}...", end=" ", flush=True)
            items = get_products(url)
            print(f"→ {len(items)} match(es).", flush=True)
            all_items.extend(items)

        for item in all_items:
            key = item["title"]
            if key not in seen_titles:
                print(f"  🆕  NEW: {item['title']}", flush=True)
                print(f"       URL : {item['url'] or 'N/A'}", flush=True)
                send_notification(
                    title="🔥 FirstCry Alert!",
                    text=f"{item['title']} is now listed!",
                    url=item.get("url", ""),
                )
                seen_titles.add(key)

        _monitor_state["last_check"] = ts
        _monitor_state["seen_count"] = len(seen_titles)
        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
