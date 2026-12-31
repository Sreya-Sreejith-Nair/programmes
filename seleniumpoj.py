# python3 -m venv venv
# source venv/bin/activate   # Windows PowerShell: .\venv\Scripts\Activate.ps1
# pip install selenium

import os
import re
import time
from datetime import datetime
from urllib.parse import quote_plus

from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait

PRODUCT_SOURCES = [
    ("Google Shopping", "https://www.google.com/search?q={q}&tbm=shop"),
    ("Amazon.in", "https://www.amazon.in/s?k={q}"),
    ("Flipkart", "https://www.flipkart.com/search?q={q}"),
]

QUERY_SOURCES = [
    ("Google", "https://www.google.com/search?q={q}"),
    ("Wikipedia", "https://en.wikipedia.org/w/index.php?search={q}"),
    ("ChatGPT", "https://chatgpt.com/?q={q}"),
]

# Per-site completion wait settings (seconds)
WAIT_CONFIG = {
    "Google Shopping": {"max_wait": 25, "stable_checks": 3, "poll": 1.5, "min_body_len": 400},
    "Amazon.in":       {"max_wait": 25, "stable_checks": 3, "poll": 1.5, "min_body_len": 500},
    "Flipkart":        {"max_wait": 25, "stable_checks": 3, "poll": 1.5, "min_body_len": 400},
    "Google":          {"max_wait": 20, "stable_checks": 3, "poll": 1.5, "min_body_len": 400},
    "Wikipedia":       {"max_wait": 20, "stable_checks": 2, "poll": 1.0, "min_body_len": 600},
    "ChatGPT":         {"max_wait": 45, "stable_checks": 4, "poll": 2.0, "min_body_len": 300},
}


def wait_until_complete(driver, source_name):
    """Wait until document.readyState is complete AND page text stops changing (streaming/hydration finishes)."""
    cfg = WAIT_CONFIG.get(
        source_name,
        {"max_wait": 25, "stable_checks": 3, "poll": 1.5, "min_body_len": 300},
    )
    deadline = time.time() + cfg["max_wait"]
    stable_count = 0
    last_snapshot = None

    # 1. Wait for initial document readyState == "complete"
    try:
        WebDriverWait(driver, min(15, cfg["max_wait"])).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
    except Exception:
        pass

    # 2. Poll until content is non-empty and unchanged across N consecutive checks
    while time.time() < deadline:
        try:
            state = driver.execute_script(
                """
                const bodyText = (document.body ? document.body.innerText : "")
                    .replace(/\\s+/g, " ")
                    .trim();
                const busy = Boolean(
                    document.querySelector(
                        "[aria-busy='true'], .result-streaming, [data-testid*='loading'], .sk-spinner"
                    )
                );
                return {
                    len: bodyText.length,
                    tail: bodyText.slice(-160),
                    busy: busy
                };
                """
            ) or {"len": 0, "tail": "", "busy": True}
        except Exception:
            state = {"len": 0, "tail": "", "busy": True}

        snapshot = (state["len"], state["tail"])
        if (not state["busy"]) and state["len"] >= cfg["min_body_len"] and snapshot == last_snapshot:
            stable_count += 1
            if stable_count >= cfg["stable_checks"]:
                break
        else:
            stable_count = 0
            last_snapshot = snapshot

        time.sleep(cfg["poll"])

    # 3. Scroll to trigger lazy-loaded cards/results, then wait for settling again
    try:
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight * 0.45);")
    except Exception:
        pass
    time.sleep(2.5)

    settle_deadline = time.time() + 8
    prev_len = -1
    while time.time() < settle_deadline:
        try:
            cur_len = driver.execute_script(
                "return (document.body ? document.body.innerText.length : 0);"
            )
        except Exception:
            cur_len = prev_len
        if cur_len == prev_len:
            break
        prev_len = cur_len
        time.sleep(1.0)


def extract_products(driver, source_name, limit=15):
    """Extract product name and price from the current page."""
    js = """
    const limit = arguments[0];
    const priceRegex = /(?:₹|Rs\\.?|INR|\\$)\\s?[0-9][0-9,]*(?:\\.[0-9]{1,2})?/;
    const items = [];
    const seen = new Set();

    const selectors = [
        "[data-component-type='s-search-result']",
        ".s-result-item",
        ".tUxRFH",
        ".slpEwd",
        ".sh-dgr__content",
        ".i0X6df",
        "[data-id]",
        "article"
    ];

    const containers = [];
    for (const sel of selectors) {
        for (const el of document.querySelectorAll(sel)) {
            containers.push(el);
        }
    }

    for (const el of containers) {
        const text = (el.innerText || "").replace(/\\s+/g, " ").trim();
        if (text.length < 10) continue;

        const priceMatch = text.match(priceRegex);
        if (!priceMatch) continue;

        const headingEl = el.querySelector("h2, h3, .KzDlHZ, .wjcEIp, .tAxDx, a[title]");
        let name = headingEl ? (headingEl.innerText || headingEl.getAttribute("title") || "") : "";
        name = name.replace(/\\s+/g, " ").trim();
        if (!name || name.length < 3) {
            name = text.split(priceMatch[0])[0].trim().slice(0, 100);
        }

        const price = priceMatch[0].replace(/\\s+/g, " ").trim();
        const key = name.toLowerCase().slice(0, 60) + "|" + price;
        if (seen.has(key)) continue;
        seen.add(key);

        items.push({ name, price });
        if (items.length >= limit) break;
    }

    if (items.length === 0) {
        const bodyText = (document.body ? document.body.innerText : "").replace(/\\s+/g, " ");
        const matches = [...bodyText.matchAll(/(?:₹|Rs\\.?|INR|\\$)\\s?[0-9][0-9,]*(?:\\.[0-9]{1,2})?/g)];
        for (const m of matches.slice(0, limit)) {
            const idx = m.index || 0;
            const snippet = bodyText.slice(Math.max(0, idx - 90), idx).trim();
            const name = (snippet.split(/\\s{2,}|\\|/).pop() || "Product").trim().slice(0, 100);
            items.push({ name, price: m[0].trim() });
        }
    }

    return items;
    """
    try:
        return driver.execute_script(js, limit) or []
    except Exception as e:
        return [{"name": f"Error: {e}", "price": "N/A"}]


def extract_query_answer(driver, source_name):
    """Extract main readable answer/output for a query from the current page."""
    js = """
    const sourceName = arguments[0];
    let text = "";
    if (sourceName === "Wikipedia") {
        const paras = Array.from(document.querySelectorAll("#mw-content-text .mw-parser-output > p"))
            .map(p => (p.innerText || "").replace(/\\s+/g, " ").trim())
            .filter(t => t.length > 40);
        text = paras.slice(0, 4).join("\\n\\n");
    } else if (sourceName === "ChatGPT") {
        const msgs = Array.from(document.querySelectorAll("[data-message-author-role='assistant'], article, main"))
            .map(el => (el.innerText || "").replace(/\\s+/g, " ").trim())
            .filter(t => t.length > 20);
        text = msgs.slice(-1)[0] || "";
    } else {
        const snippets = Array.from(document.querySelectorAll("h3, .VwiC3b, [data-sncf], .result__snippet"))
            .map(el => (el.innerText || "").replace(/\\s+/g, " ").trim())
            .filter(t => t.length > 15);
        text = snippets.slice(0, 12).join(" | ");
    }

    if (!text) {
        const main = document.querySelector("main, article, [role='main']") || document.body;
        text = (main ? main.innerText : "").replace(/\\s+/g, " ").trim();
    }

    return text.slice(0, 2500);
    """
    try:
        return driver.execute_script(js, source_name) or "No output extracted."
    except Exception as e:
        return f"Error: {e}"


def save_product_txt(keyword, grouped_products, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", keyword).strip("_") or "product"
    path = os.path.join(out_dir, f"product_{slug}_{stamp}.txt")

    lines = [f"PRODUCT: {keyword}", ""]
    for site_heading, items in grouped_products:
        lines.append(site_heading.upper())
        lines.append("-" * len(site_heading))
        if not items:
            lines.append("No items found")
        else:
            for i, item in enumerate(items, 1):
                lines.append(f"{i}. {item['name']} - {item['price']}")
        lines.append("")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def save_query_txt(keyword, answers_by_source, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", keyword).strip("_") or "query"
    path = os.path.join(out_dir, f"query_{slug}_{stamp}.txt")

    lines = [f"QUESTION: {keyword}", ""]
    for src in ("Google", "ChatGPT", "Wikipedia"):
        heading = f"Answer from {src}"
        lines.append(heading)
        lines.append("-" * len(heading))
        lines.append(answers_by_source.get(src, "No output extracted."))
        lines.append("")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def main():
    mode_input = input("Is this a product or a query? (product/query): ").strip().lower()
    is_product = mode_input in ("p", "prod", "product")
    sources = PRODUCT_SOURCES if is_product else QUERY_SOURCES

    keyword = input("Enter product name or question: ").strip()
    if not keyword:
        print("Input cannot be empty.")
        return

    encoded_q = quote_plus(keyword)
    driver = webdriver.Chrome()
    driver.maximize_window()

    out_dir = os.path.join(os.getcwd(), "research_outputs")

    try:
        if is_product:
            grouped_products = []
            for i, (source_name, template) in enumerate(sources):
                url = template.format(q=encoded_q)
                if i == 0:
                    driver.get(url)
                else:
                    driver.switch_to.new_window("tab")
                    driver.get(url)

                print(f"[{source_name}] waiting for page to finish loading...")
                wait_until_complete(driver, source_name)

                items = extract_products(driver, source_name, limit=15)
                grouped_products.append((source_name, items))
                print(f"[{source_name}] done -> {len(items)} products")

            txt_path = save_product_txt(keyword, grouped_products, out_dir)
        else:
            answers = {}
            for i, (source_name, template) in enumerate(sources):
                url = template.format(q=encoded_q)
                if i == 0:
                    driver.get(url)
                else:
                    driver.switch_to.new_window("tab")
                    driver.get(url)

                print(f"[{source_name}] waiting for response/page to finish...")
                wait_until_complete(driver, source_name)

                answers[source_name] = extract_query_answer(driver, source_name)
                print(f"[{source_name}] done -> captured output")

            txt_path = save_query_txt(keyword, answers, out_dir)

        driver.switch_to.new_window("tab")
        driver.get("file:///" + txt_path.replace("\\", "/"))

        print("Saved file:", txt_path)
        input("Press Enter to exit...")
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
