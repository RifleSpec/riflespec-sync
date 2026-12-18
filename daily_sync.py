import csv
import json
import os
import re
from datetime import datetime, timezone

import requests
from openai import OpenAI

client = OpenAI(api_key=os.environ["XAI_API_KEY"], base_url="https://api.x.ai/v1")

SPEC_KEYS = (
    "caliber",
    "barrel_length_in",
    "twist_rate",
    "thread_pitch",
    "handguard_system",
    "handguard_length_in",
    "optic_footprint",
    "weight_oz",
    "overall_length_in",
    "finish",
)

SYSTEM_PROMPT = """Use web_search to find real product listings, read their pages, and return ONLY a JSON array.
Each item must have: title, brand, mpn, price_usd, url, image_url, specs.
- Deduplicate aggressively: if the same product (same MPN or same model/title) appears on multiple stores or listings, return ONLY the single cheapest live listing for that product today.
- Only include direct product pages you actually browsed.
- Set image_url to a real image URL from that listing (or null).
- Set specs using ONLY these keys (null if unknown):
  caliber, barrel_length_in, twist_rate, thread_pitch, handguard_system, handguard_length_in, optic_footprint, weight_oz, overall_length_in, finish.
- Never guess or invent URLs, images, prices, MPNs, or specs. No markdown."""


def clean_url(u):
    if not isinstance(u, str):
        return None
    u = u.strip()
    if not u.startswith(("http://", "https://")) or "undefined" in u.lower():
        return None
    return u


def to_price(val):
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = re.sub(r"[^0-9.]", "", val)
        return float(cleaned) if cleaned else None
    return None


def product_key(item):
    brand = (item.get("brand") or "").strip().lower()
    mpn = re.sub(r"[^a-z0-9]", "", (item.get("mpn") or "").lower())
    if mpn:
        return f"{brand}:{mpn}" if brand else mpn
    title = re.sub(r"[^a-z0-9]+", " ", (item.get("title") or "").lower()).strip()
    return title or clean_url(item.get("url"))


def alive(url, timeout=5):
    try:
        r = requests.head(url, timeout=timeout, allow_redirects=True)
        if r.status_code in (403, 405):
            r = requests.get(url, timeout=timeout, allow_redirects=True, stream=True)
        return r.status_code == 200
    except requests.RequestException:
        return False


def discover(query, limit=5):
    resp = client.responses.create(
        model="grok-4.7",
        tools=[{"type": "web_search", "enable_image_search": True}],
        input=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Find up to {limit} cheapest direct product listings for: {query}"},
        ],
    )
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.output_text or "").strip(), flags=re.I)
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def main():
    catalog = json.load(open("catalog.json", encoding="utf-8")) if os.path.exists("catalog.json") else {}
    queries = (
        [r["query"].strip() for r in csv.DictReader(open("queries.csv", encoding="utf-8")) if r.get("query", "").strip()]
        if os.path.exists("queries.csv")
        else [
            "AR-15 complete lower receiver",
            "5.56 upper receiver assembly",
            "AR-15 ambidextrous charging handle",
            "EOTech holographic sight",
            "13 inch M-LOK handguard rail",
        ]
    )

    today_best = {}
    rejected = 0

    for q in queries:
        for item in discover(q):
            url = clean_url(item.get("url"))
            if not url or not alive(url):
                rejected += 1
                continue

            img = clean_url(item.get("image_url"))
            if img and not alive(img, timeout=3):
                img = None

            price = to_price(item.get("price_usd"))
            specs = {k: (item.get("specs") or {}).get(k) for k in SPEC_KEYS}
            entry = {
                "title": item.get("title"),
                "brand": item.get("brand"),
                "mpn": item.get("mpn"),
                "price_usd": price,
                "url": url,
                "image_url": img,
                "specs": specs,
                "query": q,
                "verified_at": datetime.now(timezone.utc).isoformat(),
            }

            key = product_key(entry)
            existing = today_best.get(key)
            if not existing:
                today_best[key] = entry
                continue

            ex_price = to_price(existing.get("price_usd"))
            if price is not None and (ex_price is None or price < ex_price):
                today_best[key] = entry

    updated = []
    for key, entry in today_best.items():
        prev = catalog.get(key)
        prev_price = to_price(prev.get("price_usd")) if prev else None
        new_price = to_price(entry.get("price_usd"))

        if prev:
            if new_price is None and prev_price is not None:
                continue
            if new_price is not None and prev_price is not None and new_price > prev_price:
                continue
            prev_cmp = {k: v for k, v in prev.items() if k != "verified_at"}
            new_cmp = {k: v for k, v in entry.items() if k != "verified_at"}
            if prev_cmp == new_cmp:
                continue

        catalog[key] = entry
        updated.append(entry)

    json.dump(catalog, open("catalog.json", "w", encoding="utf-8"), indent=2)
    json.dump(
        {
            "run_at": datetime.now(timezone.utc).isoformat(),
            "total_catalog_products": len(catalog),
            "added_or_updated": len(updated),
            "rejected_candidates": rejected,
            "items": updated,
        },
        open("daily_report.json", "w", encoding="utf-8"),
        indent=2,
    )
    print(f"Catalog total: {len(catalog)} | Added/Updated: {len(updated)} | Rejected: {rejected}")


if __name__ == "__main__":
    main()
