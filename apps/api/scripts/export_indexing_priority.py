"""Read-only: lists the pages Google has not indexed yet (and the ones it does not know about) with what is needed to decide which matter most.

    .venv/bin/python scripts/export_indexing_priority.py --site-id <website uuid> [--out /tmp/priority.csv]

For every page that is not "Submitted and indexed" it prints and saves: URL, Google's reason, the page's title, word count, how many OTHER pages link
to it (incoming internal links), and its Search Console impressions/clicks over the last 28 days. Nothing is written to the database or sent anywhere."""

from __future__ import annotations

import argparse
import csv
import sys
import uuid
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.keywords.seed_generation import _latest_snapshots  # noqa: E402
from app.models.keyword_observation import KeywordObservation  # noqa: E402
from app.models.page import Page  # noqa: E402
from app.models.page_indexing_status import PageIndexingStatus  # noqa: E402
from app.models.website import Website  # noqa: E402


def _norm(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.netloc.lower()}{parts.path.rstrip('/')}"


def build_rows(db, site) -> list[dict]:
    pages = {p.id: p for p in db.query(Page).filter(Page.website_id == site.id)}
    snaps = {s.page_id: s for s in _latest_snapshots(db, site.id)}

    incoming: Counter = Counter()
    by_norm = {_norm(p.canonical_url): p.id for p in pages.values()}
    for pid, snap in snaps.items():
        for link in set(snap.internal_links_json or []):
            target = by_norm.get(_norm(link))
            if target is not None and target != pid:
                incoming[target] += 1

    since = date.today() - timedelta(days=28)
    perf = {
        pid: (imp or 0, clk or 0)
        for pid, imp, clk in db.query(KeywordObservation.page_id, func.sum(KeywordObservation.impressions), func.sum(KeywordObservation.clicks))
        .filter(KeywordObservation.website_id == site.id, KeywordObservation.date >= since, KeywordObservation.page_id.isnot(None))
        .group_by(KeywordObservation.page_id)
    }

    rows = []
    for status in db.query(PageIndexingStatus).filter(PageIndexingStatus.page_id.in_(pages.keys())):
        if status.coverage_state == "Submitted and indexed":
            continue
        page, snap = pages[status.page_id], snaps.get(status.page_id)
        imp, clk = perf.get(page.id, (0, 0))
        rows.append({
            "url": page.canonical_url, "google_says": status.coverage_state or status.verdict, "http": page.last_status_code, "indexability": page.indexability_state.value if page.indexability_state else "",
            "title": (snap.title if snap else "") or "", "words": snap.word_count if snap else "", "incoming_links": incoming.get(page.id, 0), "impressions_28d": int(imp), "clicks_28d": int(clk),
        })
    rows.sort(key=lambda r: (-r["impressions_28d"], -r["incoming_links"], r["url"]))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-id", required=True)
    parser.add_argument("--out", default="indexing_priority.csv")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        site = db.get(Website, uuid.UUID(args.site_id))
    except ValueError:
        sys.exit("That is not a valid website id.")
    if site is None:
        sys.exit("No website with that id.")
    rows = build_rows(db, site)

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["url"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"{site.hostname}: {len(rows)} pages not indexed. Saved to {args.out}\n")
    print(f"{'imp':>5} {'clk':>4} {'in':>3} {'words':>5}  {'google says':34} url")
    for r in rows:
        print(f"{r['impressions_28d']:5d} {r['clicks_28d']:4d} {r['incoming_links']:3d} {str(r['words']):>5}  {r['google_says'][:34]:34} {urlsplit(r['url']).path or '/'}  | {r['title'][:55]}")


if __name__ == "__main__":
    main()
