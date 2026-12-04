import runpy
from datetime import datetime, timezone

from app.models.page_indexing_status import PageIndexingStatus
from app.models.page_snapshot import PageSnapshot
from tests.ai_search_helpers import observe
from tests.billing_helpers import make_website, register


def _page(db, site, path, title, words=300, links=()):
    from app.models.crawl_job import CrawlJob, CrawlStatus, CrawlTrigger
    from app.models.page import Page

    now = datetime.now(timezone.utc)
    page = Page(website_id=site.id, canonical_url=f"https://{site.hostname}{path}", normalized_url=f"https://{site.hostname}{path}", first_seen_at=now, last_seen_at=now, last_status_code=200)
    db.add(page)
    db.flush()
    crawl = db.query(CrawlJob).filter(CrawlJob.website_id == site.id).first() or CrawlJob(website_id=site.id, status=CrawlStatus.completed, trigger=CrawlTrigger.manual)
    db.add(crawl)
    db.flush()
    db.add(PageSnapshot(page_id=page.id, crawl_job_id=crawl.id, fetched_at=now, status_code=200, title=title, word_count=words, internal_links_json=list(links)))
    db.flush()
    return page


def test_the_export_ranks_unindexed_pages_by_demand_and_counts_incoming_links(client, db_session, tmp_path, capsys):
    _, org = register(client, "export@example.com")
    site = make_website(db_session, org, "clinic.example")
    home = _page(db_session, site, "/", "Home", links=["https://clinic.example/physio", "https://clinic.example/old/"])
    physio = _page(db_session, site, "/physio", "Physiotherapy")
    old = _page(db_session, site, "/old", "Old page")
    done = _page(db_session, site, "/done", "Done")
    for page, state in ((home, "Submitted and indexed"), (physio, "Discovered - currently not indexed"), (old, "URL is unknown to Google"), (done, "Submitted and indexed")):
        db_session.add(PageIndexingStatus(page_id=page.id, verdict="PASS" if "indexed" in state and "not" not in state else "NEUTRAL", coverage_state=state))
    observe(db_session, site, physio, "physiotherapy near me", days_ago=3, impressions=120, clicks=4)
    db_session.commit()

    rows = runpy.run_path("scripts/export_indexing_priority.py")["build_rows"](db_session, site)
    assert [r["url"].rsplit("/", 1)[-1] for r in rows] == ["physio", "old"]  # indexed pages are left out; demand first
    assert rows[0]["impressions_28d"] == 120 and rows[0]["clicks_28d"] == 4 and rows[0]["incoming_links"] == 1
    assert rows[1]["incoming_links"] == 1 and rows[1]["google_says"] == "URL is unknown to Google"  # linked as /old/ with a trailing slash
