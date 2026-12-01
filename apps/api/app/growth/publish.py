"""Publishing an approved content draft as a pull request on the site's own repository.

Nothing goes live from here: the result is an OPEN pull request that a person reviews and merges (the site's CI runs on it first). What is
checked before anything is sent:
  * the draft was approved by a person;
  * the project has a connected GitHub repository that already has the blog scaffold;
  * no unresolved [CONFIRM: ...] marker remains in the text (the site's own build also refuses such a post), and any remaining open
    questions were explicitly acknowledged by the person publishing;
  * the slug is a plain lowercase slug, and the pull request is the only thing created (one new file, no existing file touched)."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.connectors import github_pr
from app.connectors.errors import ConnectorError
from app.execution.connections import get_connected_content_connector, get_github_credentials
from app.models.content_draft import ContentDraft, ContentDraftStatus
from app.models.website import Website
from app.models.website_connection import ConnectorType

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class PublishBlocked(Exception):
    def __init__(self, code: str, message: str, http_status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


def _frontmatter_value(value: str) -> str:
    return " ".join((value or "").replace('"', "'").split())


def render_markdown(draft: ContentDraft, today: datetime | None = None) -> str:
    date = (today or datetime.now(timezone.utc)).date().isoformat()
    return (
        "---\n"
        f"title: {_frontmatter_value(draft.title)}\n"
        f"slug: {draft.slug}\n"
        f"description: {_frontmatter_value(draft.meta_description)}\n"
        f"date: {date}\n"
        "---\n\n"
        f"{draft.body_markdown.strip()}\n"
    )


def publish_as_pull_request(db: Session, website: Website, draft: ContentDraft, *, acknowledged_open_questions: bool) -> dict:
    if draft.status != ContentDraftStatus.approved:
        raise PublishBlocked("not_approved", "Only an approved draft can be sent to the website.")
    if draft.pr_url:
        raise PublishBlocked("already_sent", f"A pull request was already opened for this draft: {draft.pr_url}")
    if get_connected_content_connector(db, website) != ConnectorType.github:
        raise PublishBlocked("no_github", "Publishing as a pull request needs a connected GitHub repository for this project.")
    if not SLUG_RE.match(draft.slug or ""):
        raise PublishBlocked("bad_slug", "The draft's slug is not a plain lowercase slug.")
    text = f"{draft.title}\n{draft.meta_description}\n{draft.body_markdown}"
    if "[CONFIRM" in text.upper():
        raise PublishBlocked("unresolved_markers", "The draft still contains [CONFIRM: ...] markers. Resolve every one before it can be published.")
    if draft.open_questions_json and not acknowledged_open_questions:
        raise PublishBlocked("open_questions", "This draft has open questions. Confirm you have checked them before publishing.", 422)

    credentials = get_github_credentials(db, website)
    body = (
        f"RankPilot AI drafted this post for the keyword **{draft.keyword or 'n/a'}** and it was approved by a person in RankPilot.\n\n"
        "- Adds one new file only: `content/blog/" + draft.slug + ".md`. No existing file is changed.\n"
        "- The site's CI runs on this PR; review the text and merge when you are happy. Close the PR to discard it.\n"
        + ("- Open questions that were acknowledged before sending:\n" + "\n".join(f"  - {q}" for q in draft.open_questions_json) + "\n" if draft.open_questions_json else "")
        + "\nNo ranking or traffic result is promised by publishing this page."
    )
    try:
        pr = github_pr.open_new_blog_post_pull_request(credentials, draft.slug, render_markdown(draft), draft.title, body)
    except ConnectorError as exc:
        raise PublishBlocked("github_error", str(exc), 502) from exc
    draft.pr_url, draft.pr_number, draft.pr_opened_at = pr["html_url"], pr["number"], datetime.now(timezone.utc)
    return {"pr_url": draft.pr_url, "pr_number": draft.pr_number}


def sync_pull_request_states(db: Session) -> dict:
    """Follows the pull requests this app opened. A merged PR means the post is live: the draft becomes `published` and leaves the active
    list. A PR closed without merging is forgotten, so the draft returns to "approved, not sent". Anything that cannot be checked right now
    (GitHub unreachable, connector disconnected) is left as it is and tried again on the next run."""
    result = {"published": 0, "closed": 0, "checked": 0}
    drafts = db.query(ContentDraft).filter(ContentDraft.status == ContentDraftStatus.approved, ContentDraft.pr_number.isnot(None)).all()
    for draft in drafts:
        website = db.get(Website, draft.website_id)
        if website is None:
            continue
        try:
            pr = github_pr.get_pull_request(get_github_credentials(db, website), draft.pr_number)
        except Exception:  # noqa: BLE001 - try again next time
            continue
        result["checked"] += 1
        if pr.get("merged"):
            draft.status = ContentDraftStatus.published
            result["published"] += 1
        elif pr.get("state") == "closed":
            draft.review_note = ((draft.review_note + " | ") if draft.review_note else "") + f"Pull request #{draft.pr_number} was closed without merging."
            draft.pr_url = draft.pr_number = draft.pr_opened_at = None
            result["closed"] += 1
    db.commit()
    return result
