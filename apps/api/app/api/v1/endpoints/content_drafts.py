"""Review queue for AI-written drafts of new pages. Approving only marks a draft as accepted by a person; it publishes nothing."""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.ai.content_draft_agent import clean_slug, review_flags
from app.core.deps import RequireRole, get_current_user
from app.core.rate_limit import enforce_rate_limit
from app.growth.publish import PublishBlocked, publish_draft as send_draft_to_site
from app.core.resources import get_website_or_404
from app.db.session import get_db
from app.models.audit_event import AuditEvent
from app.models.content_draft import ContentDraft, ContentDraftStatus
from app.models.membership import Membership, MembershipRole
from app.models.user import User

router = APIRouter(tags=["content-drafts"])


class PublishRequest(BaseModel):
    acknowledge_open_questions: bool = False


class EditRequest(BaseModel):
    title: str | None = None
    slug: str | None = None
    meta_description: str | None = None
    body_markdown: str | None = None


class ReviewRequest(BaseModel):
    decision: str  # approve | reject
    note: str | None = None


def _view(d: ContentDraft, full: bool = False) -> dict:
    base = {
        "id": str(d.id), "keyword": d.keyword, "content_type": d.content_type, "title": d.title, "slug": d.slug, "meta_description": d.meta_description,
        "status": d.status.value, "open_questions": d.open_questions_json, "internal_link_topics": d.internal_link_suggestions_json,
        "created_at": d.created_at.isoformat() if d.created_at else None, "reviewed_at": d.reviewed_at.isoformat() if d.reviewed_at else None,
        "review_note": d.review_note, "pr_url": d.pr_url, "pr_number": d.pr_number, "sent_via": "sanity" if d.external_ref else ("github" if d.pr_number else None), "words": len(d.body_markdown.split()),
    }
    if full:
        base["body_markdown"] = d.body_markdown
    return base


def _get(db: Session, website_id: uuid.UUID, draft_id: uuid.UUID) -> ContentDraft:
    draft = db.query(ContentDraft).filter(ContentDraft.id == draft_id, ContentDraft.website_id == website_id).one_or_none()
    if draft is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found.")
    return draft


@router.get("/organizations/{organization_id}/websites/{website_id}/content-drafts")
def list_drafts(organization_id: uuid.UUID, website_id: uuid.UUID, view: str = "active", db: Session = Depends(get_db),
                _membership: Membership = Depends(RequireRole(MembershipRole.viewer))) -> dict:
    get_website_or_404(db, organization_id, website_id)
    query = db.query(ContentDraft).filter(ContentDraft.website_id == website_id)
    # "active" (default) is what still needs attention; a draft that went live (its pull request merged) or was rejected leaves it.
    views = {
        "active": (ContentDraftStatus.needs_review, ContentDraftStatus.approved),
        "published": (ContentDraftStatus.published,),
        "rejected": (ContentDraftStatus.rejected,),
    }
    if view != "all":
        if view not in views:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown view.")
        query = query.filter(ContentDraft.status.in_(views[view]))
    counts = {k: db.query(ContentDraft).filter(ContentDraft.website_id == website_id, ContentDraft.status.in_(v)).count() for k, v in views.items()}
    return {"items": [_view(d) for d in query.order_by(ContentDraft.created_at.desc()).limit(100)], "counts": counts}


@router.get("/organizations/{organization_id}/websites/{website_id}/content-drafts/{draft_id}")
def get_draft(organization_id: uuid.UUID, website_id: uuid.UUID, draft_id: uuid.UUID, db: Session = Depends(get_db),
              _membership: Membership = Depends(RequireRole(MembershipRole.viewer))) -> dict:
    get_website_or_404(db, organization_id, website_id)
    return _view(_get(db, website_id, draft_id), full=True)


@router.post("/organizations/{organization_id}/websites/{website_id}/content-drafts/{draft_id}/review")
def review_draft(organization_id: uuid.UUID, website_id: uuid.UUID, draft_id: uuid.UUID, payload: ReviewRequest, db: Session = Depends(get_db),
                 _membership: Membership = Depends(RequireRole(MembershipRole.editor)), user: User = Depends(get_current_user)) -> dict:
    get_website_or_404(db, organization_id, website_id)
    draft = _get(db, website_id, draft_id)
    if payload.decision not in ("approve", "reject"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Decision must be approve or reject.")
    if draft.status != ContentDraftStatus.needs_review:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This draft was already reviewed.")
    if payload.decision == "approve" and draft.open_questions_json and "[CONFIRM:" in draft.body_markdown:
        # Not blocked: the person may fill the markers in elsewhere. They are told plainly instead of being let to assume it is final.
        pass
    draft.status = ContentDraftStatus.approved if payload.decision == "approve" else ContentDraftStatus.rejected
    draft.reviewed_by, draft.reviewed_at, draft.review_note = user.id, datetime.now(timezone.utc), (payload.note or None)
    db.add(AuditEvent(organization_id=organization_id, actor_user_id=user.id, action=f"content_draft.{payload.decision}", resource_type="content_draft",
                      resource_id=str(draft.id), metadata_json={"website_id": str(website_id), "title": draft.title[:200]}))
    db.commit()
    return _view(draft, full=True)


@router.post("/organizations/{organization_id}/websites/{website_id}/content-drafts/{draft_id}/publish")
def publish_draft(organization_id: uuid.UUID, website_id: uuid.UUID, draft_id: uuid.UUID, payload: PublishRequest, db: Session = Depends(get_db),
                  _membership: Membership = Depends(RequireRole(MembershipRole.editor)), user: User = Depends(get_current_user)) -> dict:
    """Opens a pull request with this approved draft on the project's GitHub repository. It does not merge and does not publish anything by itself."""
    website = get_website_or_404(db, organization_id, website_id)
    draft = _get(db, website_id, draft_id)
    enforce_rate_limit(f"draft_publish:{website_id}", max_attempts=10, window_seconds=3600)
    try:
        result = send_draft_to_site(db, website, draft, acknowledged_open_questions=payload.acknowledge_open_questions)
    except PublishBlocked as exc:
        raise HTTPException(exc.http_status, detail={"code": exc.code, "message": exc.message}) from exc
    db.add(AuditEvent(organization_id=organization_id, actor_user_id=user.id, action="content_draft.sent_to_site", resource_type="content_draft",
                      resource_id=str(draft.id), metadata_json={"website_id": str(website_id), "pr_url": result["pr_url"]}))
    db.commit()
    return _view(draft, full=True)


@router.patch("/organizations/{organization_id}/websites/{website_id}/content-drafts/{draft_id}")
def edit_draft(organization_id: uuid.UUID, website_id: uuid.UUID, draft_id: uuid.UUID, payload: EditRequest, db: Session = Depends(get_db),
               _membership: Membership = Depends(RequireRole(MembershipRole.editor)), user: User = Depends(get_current_user)) -> dict:
    """Edit the text of a draft that has not been sent to the website. Any edit sends an approved draft back to review (it must be approved again),
    and the list of things to check is recomputed from the text as it now is."""
    get_website_or_404(db, organization_id, website_id)
    draft = _get(db, website_id, draft_id)
    if draft.status not in (ContentDraftStatus.needs_review, ContentDraftStatus.approved) or draft.pr_url or draft.external_ref:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This draft can no longer be edited.")
    if payload.title is not None:
        if not 3 <= len(payload.title.strip()) <= 300:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The title must be 3 to 300 characters.")
        draft.title = payload.title.strip()
    if payload.slug is not None:
        slug = clean_slug(payload.slug)
        if not slug or slug != payload.slug.strip().lower():
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The slug may only contain lowercase letters, numbers and single hyphens.")
        draft.slug = slug
    if payload.meta_description is not None:
        draft.meta_description = payload.meta_description.replace('"', "").strip()[:155]
    if payload.body_markdown is not None:
        if len(payload.body_markdown.strip()) < 200 or len(payload.body_markdown) > 60000:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The text must be between 200 and 60,000 characters.")
        draft.body_markdown = payload.body_markdown.strip()
    # Questions the writer asked the person stay; every automatic flag is recomputed from the current text.
    kept = [q for q in (draft.open_questions_json or []) if not q.startswith("[CONFIRM")]
    draft.open_questions_json = list(dict.fromkeys(kept + review_flags(f"{draft.title}\n{draft.meta_description}\n{draft.body_markdown}")))
    if draft.status == ContentDraftStatus.approved:
        draft.status, draft.reviewed_by, draft.reviewed_at = ContentDraftStatus.needs_review, None, None
    db.add(AuditEvent(organization_id=organization_id, actor_user_id=user.id, action="content_draft.edited", resource_type="content_draft",
                      resource_id=str(draft.id), metadata_json={"website_id": str(website_id)}))
    db.commit()
    return _view(draft, full=True)
