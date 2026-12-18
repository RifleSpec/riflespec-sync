import csv
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from openai import OpenAI

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
client = OpenAI(api_key=os.environ["XAI_API_KEY"], base_url="https://api.x.ai/v1")

BLOCK_PHRASES = (
    "checking your browser",
    "just a moment",
    "cf-browser-verification",
    "attention required",
    "access denied",
    "captcha",
    "robot or human",
)


def is_clean_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if not u.startswith(("http://", "https://")):
        return False
    low = u.lower()
    if "undefined" in low or ".." in urlparse(u).path:
        return False
    return True


def discover_products(query: str, limit: int = 6) -> list[dict]:
    resp = client.responses.create(
        model="grok-4.7",
        tools=[{"type": "web_search"}],
        input=[
            {
                "role": "system",
                "content": (
                    "Return ONLY a JSON array of objects with keys: "
                    "title, brand, mpn, price_usd, url. "
                    "Include only direct product listing URLs. No markdown, no extra text."
                ),
            },
            {"role": "user", "content": f"Find up to {limit} direct product listings for: {query}"},
        ],
    )
    raw = (resp.output_text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return items if isinstance(items, list) else []


def verify_live_product(item: dict) -> dict | None:
    url = (item.get("url") or "").strip()
    if not is_clean_url(url):
        return None

    try:
        r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
    except requests.RequestException:
        return None

    if r.status_code != 200 or not is_clean_url(r.url):
        return None

    html = r.text or ""
    low = html.lower()
    if any(p in low for p in BLOCK_PHRASES):
        return None

    soup = BeautifulSoup(html, "html.parser")
    og = soup.find("meta", property="og:image")
    og_url = og.get("content", "").strip() if og and og.get("content") else None
    page_title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""

    return {
        "title": (item.get("title") or page_title or "")[:180] or None,
        "brand": item.get("brand"),
        "mpn": item.get("mpn"),
        "price_usd": item.get("price_usd"),
        "url": r.url,
        "image_url": og_url if is_clean_url(og_url) else None,
        "http_status": r.status_code,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


def load_queries(path: str = "queries.csv") -> list[str]:
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            rows = [(r.get("query") or "").strip() for r in csv.DictReader(f)]
            rows = [q for q in rows if q]
            if rows:
                return rows
    return [
        "AR-15 complete lower receiver",
        "5.56 upper receiver assembly",
        "AR-15 ambidextrous charging handle",
        "EOTech holographic sight",
        "13 inch M-LOK handguard rail",
    ]


def main(catalog_path="catalog.json", report_path="daily_report.json"):
    catalog = json.load(open(catalog_path, encoding="utf-8")) if os.path.exists(catalog_path) else {}
    queries = load_queries()
    added_or_updated = []
    rejected = 0

    for query in queries:
        candidates = discover_products(query, limit=6)
        for cand in candidates:
            verified = verify_live_product(cand)
            if not verified:
                rejected += 1
                continue

            key = verified["url"]
            prev = catalog.get(key)
            if prev != verified:
                catalog[key] = {**verified, "query": query}
                added_or_updated.append(catalog[key])
            time.sleep(0.4)

    with open(catalog_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=2)

    report = {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "total_catalog_products": len(catalog),
        "added_or_updated": len(added_or_updated),
        "rejected_candidates": rejected,
        "items": added_or_updated,
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"Catalog total: {len(catalog)} | Added/Updated: {len(added_or_updated)} | Rejected: {rejected}")


if __name__ == "__main__":
    main()
