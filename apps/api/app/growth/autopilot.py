"""Scheduled growth cycle: the part of "grow my site automatically" that needs no write access to the site.

Per active, verified, billing-allowed website it keeps the research side current without anyone clicking:
  1. keyword and topic discovery (AI + first-party seeds), at most once every `DISCOVERY_EVERY_DAYS`;
  2. growth recommendations (improve a page, new content, cannibalization, ...) refreshed from Search Console and the ideas above.

Nothing here changes the customer's website. Writes still go through the existing execution pipeline and its risk-tier,
approval and per-connector rules, so this follows whatever CMS connector the project actually has connected. Every failure
(AI not configured, budget reached, no Search Console yet) is recorded and skipped, never raised: one site cannot stop the rest.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.ai.budget import BudgetExceeded
from app.ai.runner import AI_CALL_FAILURES
from app.billing.entitlement import allowed as billing_allowed
from app.execution.connections import get_connected_content_connector
from app.growth.service import generate_growth_recommendations
from app.history import activity
from app.keywords.discovery_service import run_keyword_discovery_detailed
from app.models.growth_recommendation import GrowthRecommendation, RecommendationStatus
from app.models.keyword_idea import KeywordIdea, KeywordIdeaSource
from app.models.website import Website

logger = logging.getLogger(__name__)

DISCOVERY_EVERY_DAYS = 7
MAX_IDEAS_PER_RUN = 20


def _discovery_due(db: Session, website: Website, now: datetime) -> bool:
    last = (
        db.query(KeywordIdea.created_at)
        .filter(KeywordIdea.website_id == website.id, KeywordIdea.source != KeywordIdeaSource.seed)
        .order_by(KeywordIdea.created_at.desc())
        .first()
    )
    return last is None or now - last[0] >= timedelta(days=DISCOVERY_EVERY_DAYS)


def run_growth_cycle(db: Session, website: Website, *, now: datetime | None = None) -> dict:
    """One website's cycle. Returns what happened, for the activity log and for tests."""
    now = now or datetime.now(timezone.utc)
    result: dict = {"discovery": "skipped", "new_ideas": 0, "recommendations": 0, "new_recommendations": 0, "connector": None}
    connector = get_connected_content_connector(db, website)
    result["connector"] = connector.value if connector is not None else None

    if billing_allowed(db, website, "keyword_discovery") and _discovery_due(db, website, now):
        try:
            outcome = run_keyword_discovery_detailed(db, website, max_ideas=MAX_IDEAS_PER_RUN)
            db.commit()
            result["discovery"] = "ran" if outcome.ai_status == "ok" else f"seeds_only ({outcome.ai_status})"
            result["new_ideas"] = len(outcome.ideas)
        except BudgetExceeded as exc:
            db.rollback()
            result["discovery"] = f"skipped: {exc}"
        except AI_CALL_FAILURES as exc:  # noqa: BLE001 - provider outage, try again next cycle
            db.rollback()
            result["discovery"] = f"failed: {type(exc).__name__}"
    elif not billing_allowed(db, website, "keyword_discovery"):
        result["discovery"] = "skipped: plan does not include keyword discovery"

    before = {r.dedupe_key for r in db.query(GrowthRecommendation.dedupe_key).filter(GrowthRecommendation.website_id == website.id)}
    recs = generate_growth_recommendations(db, website)
    open_recs = [r for r in recs if r.status == RecommendationStatus.open]
    result["recommendations"] = len(open_recs)
    result["new_recommendations"] = len([r for r in open_recs if r.dedupe_key not in before])
    from app.growth.drafts import generate_drafts

    result["drafts"] = generate_drafts(db, website)
    activity.record_event(
        db, website, "project", "growth_cycle", "Automatic growth cycle ran", detail=result,
        dedupe_key=f"growth_cycle:{website.id}:{now.date().isoformat()}",
    )
    db.commit()
    return result
