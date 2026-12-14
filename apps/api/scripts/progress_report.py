"""Read-only progress report for the websites in RankPilot. Nothing is written or sent.

    .venv/bin/python scripts/progress_report.py            # every website
    .venv/bin/python scripts/progress_report.py --host gulsrehab.com

For each website: Google's indexing state, Search Console clicks / impressions / average position for the latest
14 days against the 14 days before them, how many different searches and pages were shown, and the state of the AI drafts.
Search Console data trails by 2-3 days, so the windows end on the newest day that has data. Small numbers are
noise: a change of a few clicks is not proof of anything either way."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models.content_draft import ContentDraft  # noqa: E402
from app.models.keyword_observation import KeywordObservation as KO  # noqa: E402
from app.models.page import Page  # noqa: E402
from app.models.page_indexing_status import PageIndexingStatus  # noqa: E402
from app.models.website import Website  # noqa: E402

WINDOW_DAYS = 14


def _window(db, site_id, start: date, end: date) -> dict:
    """Totals for start..end inclusive."""
    base = (KO.website_id == site_id, KO.date >= start, KO.date <= end)
    clicks, imps, weighted = db.query(func.coalesce(func.sum(KO.clicks), 0), func.coalesce(func.sum(KO.impressions), 0), func.coalesce(func.sum(KO.average_position * KO.impressions), 0)).filter(*base).one()
    queries = db.query(func.count(func.distinct(KO.query))).filter(*base, KO.impressions > 0).scalar() or 0
    pages = db.query(func.count(func.distinct(KO.page_id))).filter(*base, KO.impressions > 0, KO.page_id.isnot(None)).scalar() or 0
    return {"clicks": int(clicks), "impressions": int(imps), "position": (float(weighted) / imps) if imps else None, "queries": int(queries), "pages": int(pages)}


def _fmt(now, before, key, lower_is_better=False, digits=0) -> str:
    a, b = now[key], before[key]
    if a is None or b is None:
        return f"{'-' if a is None else round(a, digits)} (was {'-' if b is None else round(b, digits)})"
    delta = a - b
    word = "same" if abs(delta) < 10 ** -(digits + 1) else ("better" if (delta < 0) == lower_is_better else "worse")
    return f"{round(a, digits)} (was {round(b, digits)}, {word})"


def report(db, site: Website) -> None:
    print(f"\n=== {site.hostname} ===")
    pages = db.query(func.count(Page.id)).filter(Page.website_id == site.id).scalar() or 0
    states = Counter()
    last_inspected = None
    for status in db.query(PageIndexingStatus).join(Page, Page.id == PageIndexingStatus.page_id).filter(Page.website_id == site.id):
        states[status.coverage_state or status.verdict] += 1
        last_inspected = max(filter(None, [last_inspected, status.updated_at]), default=None)
    inspected = sum(states.values())
    indexed = states.get("Submitted and indexed", 0) + states.get("Indexed, not submitted in sitemap", 0)
    print(f"Pages known to RankPilot: {pages}. Google has been asked about {inspected}; {indexed} of those are indexed"
          + (f" (last check {last_inspected:%Y-%m-%d})" if last_inspected else "") + ".")
    for state, count in states.most_common():
        print(f"    {count:4d}  {state}")

    newest = db.query(func.max(KO.date)).filter(KO.website_id == site.id).scalar()
    if newest is None:
        print("Search Console: no data yet.")
    else:
        now = _window(db, site.id, newest - timedelta(days=WINDOW_DAYS - 1), newest)
        before = _window(db, site.id, newest - timedelta(days=2 * WINDOW_DAYS - 1), newest - timedelta(days=WINDOW_DAYS))
        first = db.query(func.min(KO.date)).filter(KO.website_id == site.id).scalar()
        print(f"Search Console, last {WINDOW_DAYS} days to {newest} against the {WINDOW_DAYS} before (data since {first}):")
        print(f"    clicks:            {_fmt(now, before, 'clicks')}")
        print(f"    impressions:       {_fmt(now, before, 'impressions')}")
        print(f"    average position:  {_fmt(now, before, 'position', lower_is_better=True, digits=1)}")
        print(f"    different searches shown for: {_fmt(now, before, 'queries')}")
        print(f"    different pages shown:        {_fmt(now, before, 'pages')}")
        if before["impressions"] < 50:
            print("    (the earlier period is very small, so percentages would mislead)")

    drafts = Counter(d.status.value for d in db.query(ContentDraft).filter(ContentDraft.website_id == site.id))
    print("AI drafts: " + (", ".join(f"{n} {s}" for s, n in sorted(drafts.items())) if drafts else "none"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", help="only the website with this hostname")
    args = parser.parse_args()
    db = SessionLocal()
    query = db.query(Website).order_by(Website.hostname)
    if args.host:
        query = query.filter(Website.hostname == args.host)
    sites = query.all()
    if not sites:
        sys.exit("No matching website.")
    for site in sites:
        report(db, site)


if __name__ == "__main__":
    main()
