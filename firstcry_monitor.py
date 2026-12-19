import time
import os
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
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled"]
            )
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
        print(f"  [ERROR] {e}")

    # Deduplicate by title
    seen = set()
    unique = []
    for item in found:
        key = item["title"]
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def send_notification(title, text):
    """Sends a macOS desktop notification with a sound."""
    text  = text.replace('"', '\\"').replace("'", "\\'")
    title = title.replace('"', '\\"').replace("'", "\\'")
    os.system(
        f'osascript -e \'display notification "{text}" with title "{title}" sound name "Glass"\''
    )


def main():
    print("🚗  FirstCry Hot Wheels Monitor")
    print(f"    Keyword  : {TARGET_KEYWORD}")
    print(f"    Interval : every {CHECK_INTERVAL_SECONDS}s ({CHECK_INTERVAL_SECONDS//60}m)")
    print(f"    Pages    : scanning {PAGES_TO_SCAN} pages")
    print("─" * 60)

    seen_titles = set()

    while True:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        all_items = []

        for page_num in range(1, PAGES_TO_SCAN + 1):
            url = BASE_URL.format(page=page_num)
            print(f"\n[{ts}] Checking page {page_num}/{PAGES_TO_SCAN}...", end=" ", flush=True)
            items = get_products(url)
            print(f"→ {len(items)} match(es).")
            all_items.extend(items)

        for item in all_items:
            key = item["title"]
            if key not in seen_titles:
                print(f"  🆕  NEW: {item['title']}")
                print(f"       URL : {item['url'] or 'N/A'}")
                send_notification(
                    title="🔥 FirstCry Alert!",
                    text=f"{item['title']} is now listed!"
                )
                seen_titles.add(key)

        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
