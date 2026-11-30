"""Automatic drafting of new pages: turns open "new content" growth recommendations into drafts for a person to review.

Bounded on purpose: at most `MAX_DRAFTS_PER_RUN` per site per cycle and `MAX_OPEN_DRAFTS` waiting at once, so a site is never flooded
with unreviewed content and AI spend stays small. Nothing is published; see app/models/content_draft.py."""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.ai.budget import BudgetExceeded
from app.ai.content_draft_agent import draft_new_page
from app.ai.runner import AI_CALL_FAILURES
from app.billing.entitlement import EntitlementRequired
from app.models.content_draft import ContentDraft, ContentDraftStatus
from app.models.growth_recommendation import GrowthRecommendation, RecommendationStatus
from app.models.keyword_idea import KeywordIdea
from app.models.page import Page
from app.models.website import Website

logger = logging.getLogger(__name__)

MAX_DRAFTS_PER_RUN = 2
MAX_OPEN_DRAFTS = 6


def _site_facts(db: Session, website: Website) -> list[dict]:
    """What the site itself says (title, description, headings per page), so a draft is grounded in real facts and real URLs."""
    from app.keywords.seed_generation import _latest_snapshots

    out = []
    for snap in _latest_snapshots(db, website.id)[:25]:
        page = db.get(Page, snap.page_id)
        if page is None:
            continue
        headings = [h for level in ("h1", "h2") for h in ((snap.headings_json or {}).get(level) or []) if isinstance(h, str)]
        out.append({"url": page.canonical_url, "title": snap.title, "description": snap.meta_description, "headings": headings})
    return out


def generate_drafts(db: Session, website: Website, *, limit: int = MAX_DRAFTS_PER_RUN) -> dict:
    waiting = db.query(ContentDraft).filter(ContentDraft.website_id == website.id, ContentDraft.status == ContentDraftStatus.needs_review).count()
    out = {"created": 0, "waiting": waiting, "stopped": None}
    room = min(limit, MAX_OPEN_DRAFTS - waiting)
    if room <= 0:
        out["stopped"] = "enough drafts are already waiting for review"
        return out

    drafted = {r for (r,) in db.query(ContentDraft.recommendation_id).filter(ContentDraft.website_id == website.id)}
    recs = (
        db.query(GrowthRecommendation)
        .filter(GrowthRecommendation.website_id == website.id, GrowthRecommendation.recommendation_type == "new_content",
                GrowthRecommendation.status == RecommendationStatus.open)
        .all()
    )
    candidates = []
    for rec in recs:
        if rec.id in drafted:
            continue
        idea = db.get(KeywordIdea, rec.evidence_json.get("keyword_idea_id")) if rec.evidence_json.get("keyword_idea_id") else None
        if idea is not None:
            candidates.append((idea.confidence or 0.0, rec, idea))
    candidates.sort(key=lambda c: c[0], reverse=True)
    pages = _site_facts(db, website)

    for _conf, rec, idea in candidates[:room]:
        try:
            proposal = draft_new_page(
                db, website, keyword=idea.keyword, content_type=idea.recommended_content_type or "blog_post", intent=idea.search_intent.value,
                rationale=idea.rationale or "", pages=pages, reference=rec.id,
            )
        except (BudgetExceeded, EntitlementRequired) as exc:
            db.rollback()
            out["stopped"] = str(exc)
            break
        except AI_CALL_FAILURES as exc:  # noqa: BLE001 - one bad AI response must not stop the others
            db.rollback()
            logger.warning("Draft for %s failed: %s", idea.keyword, type(exc).__name__)
            continue
        db.add(ContentDraft(
            website_id=website.id, recommendation_id=rec.id, keyword=idea.keyword, content_type=idea.recommended_content_type or "blog_post",
            title=proposal.title, slug=proposal.slug, meta_description=proposal.meta_description, body_markdown=proposal.body_markdown,
            open_questions_json=proposal.open_questions, internal_link_suggestions_json=proposal.internal_link_topics,
        ))
        db.commit()
        out["created"] += 1
    return out
