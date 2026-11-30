import uuid
from datetime import datetime, timedelta, timezone

from app.growth import autopilot
from app.keywords.discovery_service import DiscoveryOutcome
from app.models.keyword_idea import KeywordDataClassification, KeywordIdea, KeywordIdeaSource, SearchIntent
from app.models.website import Website
from tests.billing_helpers import make_website, register


def _site(client, db_session, email="ap@example.com"):
    _, org = register(client, email)
    return make_website(db_session, org)


def test_cycle_runs_discovery_and_records_activity(client, db_session, monkeypatch):
    site = _site(client, db_session)
    calls = []
    monkeypatch.setattr(autopilot, "run_keyword_discovery_detailed", lambda db, w, max_ideas: calls.append(w.id) or DiscoveryOutcome(ideas=[]))
    result = autopilot.run_growth_cycle(db_session, site)
    assert calls == [site.id] and result["discovery"] == "ran" and result["connector"] is None


def test_discovery_is_at_most_weekly(client, db_session, monkeypatch):
    site = _site(client, db_session, "ap2@example.com")
    db_session.add(KeywordIdea(website_id=site.id, keyword="x", search_intent=SearchIntent.informational, source=KeywordIdeaSource.ai_generated, data_classification=KeywordDataClassification.ai_generated_idea, relevance=0.7, confidence=0.5, rationale="t"))
    db_session.commit()
    calls = []
    monkeypatch.setattr(autopilot, "run_keyword_discovery_detailed", lambda db, w, max_ideas: calls.append(1) or DiscoveryOutcome(ideas=[]))
    autopilot.run_growth_cycle(db_session, site)
    assert calls == []
    autopilot.run_growth_cycle(db_session, site, now=datetime.now(timezone.utc) + timedelta(days=8))
    assert calls == [1]


def test_budget_reached_is_skipped_not_raised(client, db_session, monkeypatch):
    from app.ai.budget import BudgetExceeded
    site = _site(client, db_session, "ap3@example.com")

    def boom(db, w, max_ideas):
        raise BudgetExceeded("daily AI budget reached")
    monkeypatch.setattr(autopilot, "run_keyword_discovery_detailed", boom)
    assert autopilot.run_growth_cycle(db_session, site)["discovery"].startswith("skipped")


def test_scheduler_task_survives_one_failing_site(client, db_session, monkeypatch):
    from app.models.website import VerificationStatus
    from app.tasks import scheduler
    a, b = _site(client, db_session, "s1@example.com"), _site(client, db_session, "s2@example.com")
    for s in (a, b):
        s.verification_status = VerificationStatus.verified
    db_session.commit()
    seen = []

    def fake(db, w):
        seen.append(w.id)
        if w.id == a.id:
            raise RuntimeError("x")
    monkeypatch.setattr("app.growth.autopilot.run_growth_cycle", fake)
    monkeypatch.setattr(scheduler, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    assert scheduler.run_growth_cycle_for_all_websites() == 1 and set(seen) == {a.id, b.id}
