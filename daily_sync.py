import csv
import hashlib
import json
import os
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup
from openai import OpenAI

HEADERS = {"User-Agent": "RifleSpecCatalogBot/0.1 (+https://riflespec.com)"}
client = OpenAI(api_key=os.environ["XAI_API_KEY"], base_url="https://api.x.ai/v1")

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "mpn": {"type": ["string", "null"]},
        "price_usd": {"type": ["number", "null"]},
        "in_stock": {"type": ["boolean", "null"]},
        "weight_oz": {"type": ["number", "null"]},
        "image_url": {"type": ["string", "null"]},
    },
    "required": ["mpn", "price_usd", "in_stock", "weight_oz", "image_url"],
}


def looks_like_bot_challenge(html: str) -> bool:
    low = html.lower()
    return (
        "checking your browser" in low
        or "just a moment" in low
        or "cf-browser-verification" in low
        or "attention required" in low
    )


def fetch_snapshot(url: str) -> dict:
    host = url.split("/")[2].lower() if "://" in url else ""
    is_psa = "palmettostatearmory.com" in host
    last_err = None

    for attempt in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
            html = r.text or ""
            challenged = r.status_code == 200 and looks_like_bot_challenge(html)

            if attempt == 0 and (
                r.status_code in (429, 503)
                or (is_psa and (r.status_code == 403 or challenged))
            ):
                time.sleep(10)
                continue

            if challenged:
                return {
                    "status": 403,
                    "final_url": r.url,
                    "og_image": None,
                    "hash": "",
                    "text": "",
                    "error": "bot_challenge",
                }

            soup = BeautifulSoup(html, "html.parser") if r.status_code == 200 else None
            text = " ".join(soup.get_text(" ", strip=True).split())[:6000] if soup else ""
            og = soup.find("meta", property="og:image") if soup else None
            return {
                "status": r.status_code,
                "final_url": r.url,
                "og_image": og["content"].strip() if og and og.get("content") else None,
                "hash": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "",
                "text": text,
            }
        except requests.RequestException as e:
            last_err = str(e)
            if attempt == 0:
                time.sleep(10)

    return {"status": 0, "final_url": url, "og_image": None, "hash": "", "text": "", "error": last_err}


def extract_with_grok(url: str, text: str) -> dict:
    resp = client.responses.create(
        model="grok-4.7",
        input=[
            {
                "role": "system",
                "content": "Extract product fields strictly from the text. Use null if not explicitly stated. Never guess weights or prices.",
            },
            {"role": "user", "content": f"URL: {url}\n\nTEXT:\n{text}"},
        ],
        text={"format": {"type": "json_schema", "name": "offer_check", "strict": True, "schema": SCHEMA}},
    )
    return json.loads(resp.output_text)


def main(in_csv="offers.csv", state_path="state.json", report_path="daily_report.json"):
    state = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else {}
    report = {"run_at": datetime.now(timezone.utc).isoformat(), "broken": [], "updated": []}

    with open(in_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    for row in rows:
        url = (row.get("url") or "").strip()
        if not url:
            continue
        snap = fetch_snapshot(url)
        if snap["status"] != 200:
            report["broken"].append({"url": url, "status": snap["status"], "error": snap.get("error")})
            continue

        prev = state.get(url, {})
        if prev.get("hash") == snap["hash"] and prev.get("final_url") == snap["final_url"]:
            continue

        parsed = extract_with_grok(snap["final_url"], snap["text"])
        if not parsed["image_url"]:
            parsed["image_url"] = snap["og_image"]

        state[url] = {"hash": snap["hash"], "final_url": snap["final_url"], **parsed}
        report["updated"].append({"url": url, "final_url": snap["final_url"], **parsed})
        time.sleep(0.5)

    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"Updated: {len(report['updated'])} | Broken: {len(report['broken'])}")


if __name__ == "__main__":
    main()
