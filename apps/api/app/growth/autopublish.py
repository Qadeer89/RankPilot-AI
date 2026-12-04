"""Opt-in auto-publish for projects on Sanity, with a delay window and hard limits.

OFF by default. A person turns it on per project (with the risk acknowledged, a byline, a featured image and a disclaimer chosen), and can turn it
off or Reject any scheduled draft at any time. What it does, and the limits that cannot be configured away:

  * A draft is ELIGIBLE only if it has no open question or [CONFIRM] marker, is at least MIN_WORDS long, and contains none of the wording on the
    RISKY list (medical-advice, treatment, exercise-prescription or guarantee language). Anything else stays for a person to read and approve.
  * An eligible draft is scheduled `delay_hours` ahead (24 hours at least). Rejecting it, or editing it, cancels the schedule.
  * When due, it is checked again, and published with the owner's byline and image and the disclaimer appended. At most `weekly_limit` (3 at most)
    articles per project per rolling week.
  * The byline and image are the owner's configuration: an AI draft never credits a real person on its own.
Customer data is never deleted by any of this. Failures are recorded and retried later, never raised."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.connectors import sanity
from app.connectors.errors import ConnectorError
from app.execution.connections import get_connected_content_connector, get_sanity_credentials
from app.growth.publish import SLUG_RE, _excerpt
from app.history import activity
from app.models.content_draft import AutoPublishSetting, ContentDraft, ContentDraftStatus
from app.models.website import Website, WebsiteStatus
from app.models.website_connection import ConnectorType

logger = logging.getLogger(__name__)

MIN_WORDS = 500
MIN_DELAY_HOURS = 24
MAX_WEEKLY_LIMIT = 3
RETRY_AFTER = timedelta(hours=6)
DEFAULT_DISCLAIMER = (
    "This article is general information only and is not medical advice. For advice about your own situation, please consult a qualified healthcare professional."
)

# Wording that means "this gives advice a person should be responsible for". Applied to title, keyword and body; one hit keeps the draft in the manual lane.
RISKY = re.compile(
    r"\b(cure[sd]?|heal(s|ed|ing)? your|diagnos\w*|prescri\w*|dosage|medicat\w*|painkiller\w*|surger\w*|stop taking|"
    r"you (should|must|need to) (take|stop|start|do|avoid|use)|reps\b|sets of|exercise (program|plan|routine|protocol)s?|home remedies|"
    r"guarantee\w*|proven to|clinically proven|permanent(ly)? (relief|cure)|symptoms? (of|mean)|treat (your|the)|self[- ]treat\w*)\b",
    re.IGNORECASE,
)


def settings_for(db: Session, website_id) -> AutoPublishSetting | None:
    return db.query(AutoPublishSetting).filter(AutoPublishSetting.website_id == website_id).one_or_none()


def ineligibility(draft: ContentDraft) -> list[str]:
    """Why a draft must be read and approved by a person instead; empty means it may go through the auto lane."""
    reasons = []
    text = f"{draft.title}\n{draft.keyword or ''}\n{draft.meta_description}\n{draft.body_markdown}"
    if draft.status != ContentDraftStatus.needs_review or draft.pr_url or draft.external_ref:
        reasons.append("not waiting for review")
    if draft.open_questions_json:
        reasons.append("it has open questions to confirm")
    if "[CONFIRM" in text.upper():
        reasons.append("it contains [CONFIRM] markers")
    if len(draft.body_markdown.split()) < MIN_WORDS:
        reasons.append(f"it is shorter than {MIN_WORDS} words")
    if not SLUG_RE.match(draft.slug or ""):
        reasons.append("its slug is not valid")
    hits = sorted({m.group(0).lower() for m in RISKY.finditer(text)})
    if hits:
        reasons.append("it uses wording that needs a person's judgement (" + ", ".join(hits[:4]) + ")")
    return reasons


def _live_this_week(db: Session, website_id, now: datetime) -> int:
    return db.query(ContentDraft).filter(ContentDraft.website_id == website_id, ContentDraft.auto_published_at >= now - timedelta(days=7)).count()


def _body_with_disclaimer(draft: ContentDraft, setting: AutoPublishSetting) -> str:
    return f"{draft.body_markdown.strip()}\n\n{(setting.disclaimer or DEFAULT_DISCLAIMER).strip()}\n"


def schedule_eligible(db: Session, website: Website, setting: AutoPublishSetting, now: datetime) -> int:
    """Schedules (never publishes) eligible drafts, within the weekly limit counting what is already scheduled."""
    scheduled = db.query(ContentDraft).filter(ContentDraft.website_id == website.id, ContentDraft.status == ContentDraftStatus.needs_review,
                                              ContentDraft.auto_publish_at.isnot(None)).count()
    room = setting.weekly_limit - _live_this_week(db, website.id, now) - scheduled
    count = 0
    for draft in db.query(ContentDraft).filter(ContentDraft.website_id == website.id, ContentDraft.status == ContentDraftStatus.needs_review,
                                               ContentDraft.auto_publish_at.is_(None)).order_by(ContentDraft.created_at):
        if room <= 0:
            break
        if ineligibility(draft):
            continue
        draft.auto_publish_at = now + timedelta(hours=max(setting.delay_hours, MIN_DELAY_HOURS))
        room -= 1
        count += 1
        activity.record_event(db, website, "implementation", "auto_publish_scheduled", f"Scheduled to go live automatically: {draft.title}"[:300],
                              detail={"draft_id": str(draft.id), "at": draft.auto_publish_at.isoformat()}, dedupe_key=f"autopub_sched:{draft.id}")
    return count


def publish_due(db: Session, website: Website, setting: AutoPublishSetting, now: datetime) -> int:
    done = 0
    due = db.query(ContentDraft).filter(ContentDraft.website_id == website.id, ContentDraft.status == ContentDraftStatus.needs_review,
                                        ContentDraft.auto_publish_at.isnot(None), ContentDraft.auto_publish_at <= now).order_by(ContentDraft.auto_publish_at).all()
    for draft in due:
        if _live_this_week(db, website.id, now) >= setting.weekly_limit:
            break
        reasons = ineligibility(draft)
        if reasons:  # edited or changed since it was scheduled: back to the manual lane
            draft.auto_publish_at = None
            continue
        try:
            sanity.publish_blog_document(
                get_sanity_credentials(db, website), draft.slug, draft.title, _excerpt(draft), _body_with_disclaimer(draft, setting), draft.meta_description,
                author=setting.author_name, image_ref=setting.image_ref, alt=draft.title, published_at=now.isoformat(),
            )
        except (ConnectorError, LookupError) as exc:
            logger.warning("Auto-publish of draft %s failed: %s", draft.id, exc)
            draft.review_note = f"Auto-publish failed: {str(exc)[:300]}"
            draft.auto_publish_at = now + RETRY_AFTER
            continue
        draft.status, draft.external_ref, draft.auto_published_at = ContentDraftStatus.published, f"rankpilot-{draft.slug}", now
        draft.pr_url = f"https://{website.hostname}/blog/{draft.slug}"
        done += 1
        activity.record_event(db, website, "implementation", "auto_published", f"Published automatically: {draft.title}"[:300],
                              detail={"draft_id": str(draft.id), "url": draft.pr_url}, dedupe_key=f"autopub_done:{draft.id}")
    return done


def run_for_website(db: Session, website: Website, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    setting = settings_for(db, website.id)
    if setting is None or not setting.enabled:
        return {"enabled": False}
    if get_connected_content_connector(db, website) != ConnectorType.sanity or not setting.author_name or not setting.image_ref:
        return {"enabled": True, "skipped": "needs a Sanity connection, a byline and a featured image"}
    published = publish_due(db, website, setting, now)
    scheduled = schedule_eligible(db, website, setting, now)
    db.commit()
    return {"enabled": True, "published": published, "scheduled": scheduled}


def run_all(db: Session) -> dict:
    """Entry point for the scheduler. One project's failure never stops the others."""
    out = {"projects": 0, "published": 0, "scheduled": 0}
    ids = [s.website_id for s in db.query(AutoPublishSetting).filter(AutoPublishSetting.enabled.is_(True)).all()]
    for website_id in ids:
        website = db.get(Website, website_id)
        if website is None or website.status != WebsiteStatus.active:
            continue
        try:
            result = run_for_website(db, website)
        except Exception:  # noqa: BLE001
            logger.exception("Auto-publish run failed for website %s", website_id)
            db.rollback()
            continue
        out["projects"] += 1
        out["published"] += result.get("published", 0)
        out["scheduled"] += result.get("scheduled", 0)
    return out
