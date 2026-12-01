#!/usr/bin/env python3
"""Scrape an FD MealPlanner school lunch calendar and publish it as an ICS file.

The FD MealPlanner site is a JavaScript app, so this script opens the public
menu page in headless Chromium (via Playwright), picks the configured menu
(e.g. the K-4 grade band), and records the menu data the page itself loads for
the current month and the following month(s). Results are merged into a JSON
store so past days are kept, and an .ics file is regenerated from that store.

Usage:
    python lunch_scraper.py                      # uses config.json
    python lunch_scraper.py --config other.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

MEALS_PATH = "/meals?"  # API path the page uses to load a month of menus


# --------------------------------------------------------------------------- #
# Scraping
# --------------------------------------------------------------------------- #
def scrape(url: str, menu_match: str, months: int, debug: bool = False) -> list[dict]:
    """Return the raw day records for the current month plus `months - 1` more."""
    captured: dict[str, list[dict]] = {}  # "YYYY-MM" -> day records

    def on_response(resp):
        if MEALS_PATH not in resp.url or resp.status != 200:
            return
        qs = parse_qs(urlparse(resp.url).query)
        if qs.get("menuId", ["0"])[0] == "0":
            return  # the "which menu?" probe, not real data
        try:
            body = resp.json()
        except Exception:
            return
        days = body.get("result") or []
        start = qs.get("startDate", [""])[0].replace("/", "-")[:7]
        if debug:
            print(f"  captured {len(days)} days for {start}", file=sys.stderr)
        if start:
            captured[start] = days

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1300, "height": 1000})
        page.on("response", on_response)
        page.goto(url, wait_until="networkidle", timeout=90_000)

        for i in range(months):
            if i > 0:
                page.locator('button[aria-label^="Go to Next Month"]').first.click()
                page.wait_for_load_state("networkidle")
            _choose_menu_if_asked(page, menu_match)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(1500)

        browser.close()

    if not captured:
        raise RuntimeError("No menu data was captured; the site layout may have changed.")
    return [day for key in sorted(captured) for day in captured[key]]


def _choose_menu_if_asked(page, menu_match: str) -> None:
    """If the site shows its 'Change menu' picker, click the configured row."""
    rows = page.locator('[role="dialog"] tr[role="button"]')
    try:
        rows.first.wait_for(timeout=6_000)
    except PWTimeout:
        return  # single-menu location or menu already chosen
    labels = [rows.nth(i).get_attribute("aria-label") or "" for i in range(rows.count())]
    for i, label in enumerate(labels):
        if menu_match.lower() in label.lower():
            rows.nth(i).click()
            return
    raise RuntimeError(f"No menu matching {menu_match!r}. Available: {labels}")


# --------------------------------------------------------------------------- #
# Data shaping
# --------------------------------------------------------------------------- #
def simplify(days: list[dict]) -> dict[str, dict]:
    """Reduce raw API day records to {date: {closed, items:[{name, category, ...}]}}."""
    out: dict[str, dict] = {}
    for day in days:
        date = day.get("strMenuForDate")
        if not date:
            continue
        items = []
        for r in day.get("allMenuRecipes") or []:
            if str(r.get("isShowOnMenu", "1")) != "1":
                continue
            name = (r.get("englishAlternateName") or r.get("componentName") or "").strip()
            if not name:
                continue
            items.append(
                {
                    "name": re.sub(r"\s+", " ", name),
                    "category": (r.get("category") or "Other").strip(),
                    "description": (r.get("descriptionEnglish") or "").strip(),
                    "allergens": (r.get("allergenName") or "").strip(),
                    "calories": (r.get("calories") or "").strip(),
                }
            )
        out[date] = {"closed": bool(int(day.get("isLocationClosed") or 0)), "items": items}
    return out


def load_store(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {"days": {}}


def merge(store: dict, fresh: dict[str, dict], keep_days: int) -> dict:
    store["days"].update(fresh)
    cutoff = (dt.date.today() - dt.timedelta(days=keep_days)).isoformat()
    store["days"] = {d: v for d, v in sorted(store["days"].items()) if d >= cutoff}
    return store


# --------------------------------------------------------------------------- #
# ICS output
# --------------------------------------------------------------------------- #
CATEGORY_ORDER = ["Entree", "Side", "Beverage", "Condiment"]


def everyday_entrees(days: dict[str, dict], threshold: float = 0.6) -> set[str]:
    """Entrées served on most days (e.g. the daily sandwich) are left out of titles."""
    open_days = [d for d in days.values() if not d["closed"] and d["items"]]
    if len(open_days) < 5:
        return set()
    counts: Counter[str] = Counter()
    for d in open_days:
        for name in {i["name"] for i in d["items"] if i["category"] == "Entree"}:
            counts[name] += 1
    return {n for n, c in counts.items() if c / len(open_days) >= threshold}


def build_ics(store: dict, cfg: dict) -> str:
    days = store["days"]
    skip_in_title = everyday_entrees(days)
    hide = {c.lower() for c in cfg.get("hide_categories", [])}
    prefix = cfg.get("title_prefix", "Lunch: ")
    uid_ns = cfg.get("uid_namespace", "school-lunch")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//school-lunch-ics//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_esc(cfg.get('calendar_name', 'School Lunch'))}",
        f"X-WR-TIMEZONE:{cfg.get('timezone', 'America/Chicago')}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]

    for date, day in sorted(days.items()):
        if day["closed"] or not day["items"]:
            continue
        d = dt.date.fromisoformat(date)
        entrees = [i["name"] for i in day["items"] if i["category"] == "Entree"]
        featured = [n for n in entrees if n not in skip_in_title] or entrees
        summary = prefix + " / ".join(dict.fromkeys(featured))

        by_cat: dict[str, list[str]] = {}
        for i in day["items"]:
            if i["category"].lower() in hide:
                continue
            by_cat.setdefault(i["category"], []).append(i["name"])
        cats = sorted(by_cat, key=lambda c: (CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99, c))
        desc = "\n\n".join(f"{c}:\n" + "\n".join(f"• {n}" for n in dict.fromkeys(by_cat[c])) for c in cats)
        if cfg.get("url"):
            desc += f"\n\nFull menu: {cfg['url']}"

        stamp = hashlib.sha1((summary + desc).encode()).hexdigest()[:8]
        lines += [
            "BEGIN:VEVENT",
            f"UID:{date}-{uid_ns}@school-lunch-ics",
            # Fixed DTSTAMP keeps the file byte-identical when nothing changed.
            f"DTSTAMP:{d.strftime('%Y%m%d')}T000000Z",
            f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(d + dt.timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{_esc(summary)}",
            f"DESCRIPTION:{_esc(desc)}",
            f"X-CONTENT-HASH:{stamp}",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


def _esc(text: str) -> str:
    return (
        text.replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,").replace("\n", r"\n")
    )


def _fold(line: str) -> str:
    """Fold lines to 75 octets per RFC 5545."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    store_path = Path(cfg.get("data_file", "data/menus.json"))
    ics_path = Path(cfg.get("output", "docs/lunch.ics"))

    raw = scrape(cfg["url"], cfg.get("menu_match", ""), int(cfg.get("months", 2)), args.debug)
    fresh = simplify(raw)
    store = merge(load_store(store_path), fresh, int(cfg.get("keep_days", 120)))

    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(store, indent=1, ensure_ascii=False) + "\n")
    ics_path.parent.mkdir(parents=True, exist_ok=True)
    ics_path.write_text(build_ics(store, cfg), newline="")

    served = sum(1 for d in fresh.values() if not d["closed"] and d["items"])
    print(f"Scraped {len(fresh)} days ({served} with lunch). Wrote {ics_path}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
