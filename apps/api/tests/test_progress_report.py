from datetime import date, timedelta

from scripts import progress_report
from tests.ai_search_helpers import make_page, make_site, observe


def test_report_compares_the_latest_window_with_the_one_before(db_session, capsys):
    site = make_site(db_session, "report-example.com")
    page = make_page(db_session, site, "/a", "A")
    observe(db_session, site, page, "physio rawalpindi", days_ago=2, impressions=40, clicks=4, position=6.0)
    observe(db_session, site, page, "physio rawalpindi", days_ago=20, impressions=100, clicks=1, position=12.0)
    db_session.commit()

    progress_report.report(db_session, site)
    out = capsys.readouterr().out
    assert "report-example.com" in out
    assert "clicks:            4 (was 1, better)" in out  # nothing is invented
    assert "average position:  6.0 (was 12.0, better)" in out
    assert "AI drafts: none" in out


def test_a_site_with_no_search_data_says_so(db_session, capsys):
    site = make_site(db_session, "empty-example.com")
    db_session.commit()
    progress_report.report(db_session, site)
    assert "Search Console: no data yet." in capsys.readouterr().out
