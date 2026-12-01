import json

import httpx
import pytest

from app.connectors import github_pr
from app.connectors.github_pr import GitHubCredentials
from app.growth import publish
from app.models.content_draft import ContentDraft, ContentDraftStatus
from app.models.website_connection import ConnectorType
from tests.billing_helpers import make_website, register

BODY = "## Heading\n\n" + ("Helpful original text about the topic. " * 20)
CREDS = GitHubCredentials(owner="o", repo="r", base_branch="main", access_token="t")


class FakeGitHub:
    """Records every request; responds like the GitHub API for the calls the publisher makes."""

    def __init__(self, *, blog_support=True, existing_files=(), existing_branches=()):
        self.calls, self.blog_support, self.files, self.branches = [], blog_support, set(existing_files), set(existing_branches)

    def request(self, method, url, **kw):
        self.calls.append((method.upper(), url.split("/repos/o/r")[-1], kw.get("json")))
        path = url.split("/repos/o/r")[-1]
        if method == "get" and path.startswith("/contents/"):
            name = path[len("/contents/"):]
            ok = (self.blog_support if name == "lib/blog.ts" else name in self.files)
            return httpx.Response(200 if ok else 404, json={})
        if method == "get" and path.startswith("/git/ref/heads/rankpilot"):
            return httpx.Response(200 if path.rsplit("/", 1)[-1].replace("%2F", "/") in self.branches else 404, json={})
        if method == "get" and path.startswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if method == "post" and path == "/git/refs":
            return httpx.Response(201, json={})
        if method == "put" and path.startswith("/contents/"):
            return httpx.Response(201, json={})
        if method == "post" and path == "/pulls":
            return httpx.Response(201, json={"html_url": "https://github.com/o/r/pull/9", "number": 9})
        return httpx.Response(500, json={"unexpected": path})

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def gh(monkeypatch):
    fake = FakeGitHub()

    def fake_safe_request(fn, url, **kw):
        return fake.request(fn.__name__, url, **kw)
    monkeypatch.setattr(github_pr, "safe_request", fake_safe_request)
    return fake


def make_draft(db, site, **kw):
    d = ContentDraft(website_id=site.id, keyword="k", title="A title", slug="a-title", meta_description="Meta", body_markdown=BODY,
                     status=ContentDraftStatus.approved, **kw)
    db.add(d)
    db.commit()
    return d


@pytest.fixture
def setup(client, db_session, monkeypatch):
    headers, org = register(client, "pub@example.com")
    site = make_website(db_session, org)
    monkeypatch.setattr(publish, "get_connected_content_connector", lambda db, w: ConnectorType.github)
    monkeypatch.setattr(publish, "get_github_credentials", lambda db, w: CREDS)
    return headers, org, site


def url(org, site, draft):
    return f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts/{draft.id}/publish"


def test_opens_one_pr_adding_exactly_one_new_file_and_never_merges(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["pr_url"] == "https://github.com/o/r/pull/9"
    writes = gh.writes()
    assert [w[0] for w in writes] == ["POST", "PUT", "POST"]  # branch, file, pull request: nothing else, no merge, no existing file touched
    put = next(w for w in writes if w[0] == "PUT")
    assert put[1] == "/contents/content/blog/a-title.md" and put[2]["branch"] == "rankpilot/blog-a-title" and "sha" not in put[2]
    import base64
    text = base64.b64decode(put[2]["content"]).decode()
    assert text.startswith("---\ntitle: A title\nslug: a-title\ndescription: Meta\ndate: ") and "## Heading" in text
    db_session.refresh(draft)
    assert draft.pr_number == 9 and draft.status == ContentDraftStatus.approved  # not "published": a person still merges


def test_second_publish_is_refused(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    assert client.post(url(org, site, draft), json={}, headers=headers).status_code == 200
    n = len(gh.writes())
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_sent" and len(gh.writes()) == n


def test_only_approved_drafts(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    draft.status = ContentDraftStatus.needs_review
    db_session.commit()
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_approved" and gh.calls == []


def test_unresolved_confirm_markers_block_everything(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    draft.body_markdown = BODY + "\nCall [CONFIRM: phone number]."
    db_session.commit()
    r = client.post(url(org, site, draft), json={"acknowledge_open_questions": True}, headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "unresolved_markers" and gh.calls == []


def test_open_questions_need_an_explicit_acknowledgement(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site, open_questions_json=["Check the result claims"])
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "open_questions" and gh.calls == []
    assert client.post(url(org, site, draft), json={"acknowledge_open_questions": True}, headers=headers).status_code == 200


def test_requires_a_connected_github_repo(client, db_session, setup, gh, monkeypatch):
    headers, org, site = setup
    monkeypatch.setattr(publish, "get_connected_content_connector", lambda db, w: ConnectorType.wordpress)
    draft = make_draft(db_session, site)
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_publish_route" and gh.calls == []


@pytest.mark.parametrize("slug", ["../../.github/workflows/x", "Has Space", "a/b", "", "a--"])
def test_unsafe_slugs_never_reach_github(client, db_session, setup, gh, slug):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    draft.slug = slug
    db_session.commit()
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 409 and gh.calls == []


def test_repo_without_blog_scaffold_existing_post_and_existing_branch_are_refused(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    gh.blog_support = False
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 502 and "no blog support" in r.json()["detail"]["message"] and gh.writes() == []
    gh.blog_support, gh.files = True, {"content/blog/a-title.md"}
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 502 and "already exists" in r.json()["detail"]["message"] and gh.writes() == []
    gh.files, gh.branches = set(), {"rankpilot/blog-a-title"}
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 502 and "already exists" in r.json()["detail"]["message"] and gh.writes() == []


def test_another_customer_cannot_publish_it(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    other_h, other_org = register(client, "pub2@example.com")
    assert client.post(url(other_org, site, draft), json={}, headers=other_h).status_code in (403, 404)
    assert client.post(url(org, site, draft), json={}, headers=other_h).status_code in (401, 403, 404)
    assert client.post(url(org, site, draft), json={}).status_code in (401, 403)
    assert gh.calls == []


def test_blog_path_allowlist_is_enforced_by_the_connector_itself():
    with pytest.raises(Exception):
        github_pr.open_new_blog_post_pull_request(CREDS, "../x", "m", "t", "b")


# ---- following the pull request: merged => published (leaves the active list); closed unmerged => released

def _sent(db, site, **kw):
    d = make_draft(db, site, **kw)
    d.pr_url, d.pr_number = "https://github.com/o/r/pull/9", 9
    db.commit()
    return d


def _pr_state(monkeypatch, **state):
    monkeypatch.setattr(publish.github_pr, "get_pull_request", lambda creds, n: state)


def test_merged_pr_marks_the_draft_published_and_it_leaves_the_active_list(client, db_session, setup, monkeypatch):
    headers, org, site = setup
    draft = _sent(db_session, site)
    base = f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts"
    assert [i["id"] for i in client.get(base, headers=headers).json()["items"]] == [str(draft.id)]
    _pr_state(monkeypatch, merged=True, state="closed")
    assert publish.sync_pull_request_states(db_session) == {"published": 1, "closed": 0, "checked": 1}
    body = client.get(base, headers=headers).json()
    assert body["items"] == [] and body["counts"] == {"active": 0, "published": 1, "rejected": 0}
    assert [i["status"] for i in client.get(f"{base}?view=published", headers=headers).json()["items"]] == ["published"]


def test_an_open_pr_changes_nothing(client, db_session, setup, monkeypatch):
    headers, org, site = setup
    draft = _sent(db_session, site)
    _pr_state(monkeypatch, merged=False, state="open")
    assert publish.sync_pull_request_states(db_session)["published"] == 0
    db_session.refresh(draft)
    assert draft.status == ContentDraftStatus.approved and draft.pr_number == 9


def test_a_pr_closed_without_merging_releases_the_draft(client, db_session, setup, monkeypatch):
    headers, org, site = setup
    draft = _sent(db_session, site)
    _pr_state(monkeypatch, merged=False, state="closed")
    assert publish.sync_pull_request_states(db_session)["closed"] == 1
    db_session.refresh(draft)
    assert draft.status == ContentDraftStatus.approved and draft.pr_number is None and "closed without merging" in draft.review_note


def test_github_being_unreachable_leaves_the_draft_alone(client, db_session, setup, monkeypatch):
    headers, org, site = setup
    draft = _sent(db_session, site)

    def boom(creds, n):
        raise RuntimeError("network")
    monkeypatch.setattr(publish.github_pr, "get_pull_request", boom)
    assert publish.sync_pull_request_states(db_session)["checked"] == 0
    db_session.refresh(draft)
    assert draft.status == ContentDraftStatus.approved and draft.pr_number == 9


def test_rejected_drafts_leave_the_active_list_and_unknown_views_are_refused(client, db_session, setup):
    headers, org, site = setup
    make_draft(db_session, site)  # slug "a-title"
    rejected = make_draft(db_session, site)
    rejected.status, rejected.slug = ContentDraftStatus.rejected, "rejected-one"
    db_session.commit()
    base = f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts"
    assert [i["slug"] for i in client.get(base, headers=headers).json()["items"]] == ["a-title"]
    assert [i["slug"] for i in client.get(f"{base}?view=rejected", headers=headers).json()["items"]] == ["rejected-one"]
    assert len(client.get(f"{base}?view=all", headers=headers).json()["items"]) == 2
    assert client.get(f"{base}?view=bogus", headers=headers).status_code == 422


# ---- Sanity: a DRAFT document only (never published), required fields left for a person

from app.connectors import sanity as sanity_connector


class FakeSanity:
    def __init__(self, taken=None, state_rows=None, fail=False):
        self.mutations, self.taken, self.state_rows, self.fail = [], taken, state_rows or [], fail

    def request(self, method, url, **kw):
        if "/data/query/" in url:
            q = kw["params"]["query"]
            if "_id in [$pub, $draft]]{_id}" in q:
                return httpx.Response(200, json={"result": self.state_rows})
            return httpx.Response(200, json={"result": self.taken})
        if "/data/mutate/" in url:
            self.mutations.append(kw["json"])
            return httpx.Response(500 if self.fail else 200, json={})
        return httpx.Response(500, json={})


@pytest.fixture
def sn(monkeypatch, setup):
    fake = FakeSanity()
    monkeypatch.setattr(sanity_connector, "safe_request", lambda fn, url, **kw: fake.request(fn.__name__, url, **kw))
    monkeypatch.setattr(publish, "get_connected_content_connector", lambda db, w: ConnectorType.sanity)
    monkeypatch.setattr(publish, "get_sanity_credentials", lambda db, w: sanity_connector.SanityCredentials("p", "d", "t"))
    return fake


def test_sanity_gets_one_draft_document_with_the_required_human_fields_left_empty(client, db_session, setup, sn):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 200, r.text
    assert len(sn.mutations) == 1 and list(sn.mutations[0]["mutations"][0]) == ["create"]  # one create, no patch, no publish
    doc = sn.mutations[0]["mutations"][0]["create"]
    assert doc["_id"] == "drafts.rankpilot-a-title" and doc["_type"] == "blog" and doc["slug"]["current"] == "a-title"
    for must_stay_empty in ("author", "publishedAt", "featuredImage"):
        assert must_stay_empty not in doc  # a person fills these in Studio; the schema will not let it be published without them
    assert doc["content"][0]["style"] == "h2" and all(b["_key"] for b in doc["content"])
    db_session.refresh(draft)
    assert draft.external_ref == "rankpilot-a-title" and draft.status == ContentDraftStatus.approved
    assert r.json()["sent_via"] == "sanity"


def test_sanity_refuses_a_taken_slug_unresolved_markers_and_a_failed_write(client, db_session, setup, sn):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    sn.taken = "blog-existing"
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 502 and "already exists" in r.json()["detail"]["message"] and sn.mutations == []
    sn.taken = None
    draft.body_markdown = BODY + " [CONFIRM: x]"
    db_session.commit()
    assert client.post(url(org, site, draft), json={}, headers=headers).status_code == 409 and sn.mutations == []
    draft.body_markdown, sn.fail = BODY, True
    db_session.commit()
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 502
    db_session.refresh(draft)
    assert draft.external_ref is None


def test_sanity_draft_becomes_published_when_a_person_publishes_it_in_studio(client, db_session, setup, sn, monkeypatch):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    draft.external_ref, draft.pr_url = "rankpilot-a-title", "https://shop.example/studio"
    db_session.commit()
    sn.state_rows = [{"_id": "drafts.rankpilot-a-title"}]  # still only a draft
    assert publish.sync_pull_request_states(db_session)["published"] == 0
    sn.state_rows = [{"_id": "rankpilot-a-title"}]  # published in Studio
    assert publish.sync_pull_request_states(db_session)["published"] == 1
    db_session.refresh(draft)
    assert draft.status == ContentDraftStatus.published
    d2 = make_draft(db_session, site)
    d2.slug, d2.external_ref, d2.pr_url = "gone", "rankpilot-gone", "x"
    db_session.commit()
    sn.state_rows = []  # deleted in Studio without publishing
    assert publish.sync_pull_request_states(db_session)["closed"] == 1
    db_session.refresh(d2)
    assert d2.external_ref is None and d2.status == ContentDraftStatus.approved


def test_portable_text_conversion_cannot_create_links_images_or_script():
    blocks = sanity_connector.markdown_to_portable_text("## H\n\n[ok](/x) [bad](javascript:alert(1)) <img src=x onerror=alert(1)>\n- one")
    assert all(b["_type"] == "block" for b in blocks)
    hrefs = [d["href"] for b in blocks for d in b["markDefs"]]
    assert hrefs == ["/x"]


# ---- editing a draft (so a person can resolve [CONFIRM] markers before it is sent)

def _edit_url(org, site, draft):
    return f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts/{draft.id}"


def test_editing_resolves_markers_recomputes_flags_and_requires_approval_again(client, db_session, setup, gh):
    headers, org, site = setup
    draft = make_draft(db_session, site, open_questions_json=["[CONFIRM: opening hours]", "Check the pricing wording"])
    draft.body_markdown = BODY + "\nWe open at [CONFIRM: opening hours]."
    db_session.commit()
    assert client.post(url(org, site, draft), json={"acknowledge_open_questions": True}, headers=headers).status_code == 409  # marker blocks sending
    r = client.patch(_edit_url(org, site, draft), json={"body_markdown": BODY + "\nWe open at 9am."}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "needs_review" and "[CONFIRM" not in body["body_markdown"]
    assert body["open_questions"] == ["Check the pricing wording"]  # the writer's own question stays, the resolved marker is gone
    assert client.post(url(org, site, draft), json={}, headers=headers).status_code == 409  # approved again first
    assert client.post(f"{_edit_url(org, site, draft)}/review", json={"decision": "approve"}, headers=headers).status_code == 200
    assert client.post(url(org, site, draft), json={"acknowledge_open_questions": True}, headers=headers).status_code == 200


def test_an_edit_that_adds_a_claim_or_marker_is_flagged_and_bad_input_is_refused(client, db_session, setup):
    headers, org, site = setup
    draft = make_draft(db_session, site)
    r = client.patch(_edit_url(org, site, draft), json={"body_markdown": BODY + "\nWe guarantee results within weeks. Call [CONFIRM: number]."}, headers=headers)
    flags = " ".join(r.json()["open_questions"]).lower()
    assert "results or timeframes" in flags and "[confirm: number]" in flags
    for bad in ({"slug": "Bad Slug!"}, {"slug": "a--b"}, {"title": "x"}, {"body_markdown": "short"}):
        assert client.patch(_edit_url(org, site, draft), json=bad, headers=headers).status_code == 422
    assert client.patch(_edit_url(org, site, draft), json={"slug": "new-slug", "title": "A better title"}, headers=headers).json()["slug"] == "new-slug"


def test_a_sent_or_published_draft_cannot_be_edited_and_other_customers_cannot_edit(client, db_session, setup):
    headers, org, site = setup
    sent = make_draft(db_session, site)
    sent.pr_url = "https://github.com/o/r/pull/9"
    db_session.commit()
    assert client.patch(_edit_url(org, site, sent), json={"title": "Changed title"}, headers=headers).status_code == 409
    other = make_draft(db_session, site)
    other.slug = "other-one"
    other.status = ContentDraftStatus.published
    db_session.commit()
    assert client.patch(_edit_url(org, site, other), json={"title": "Changed title"}, headers=headers).status_code == 409
    free = make_draft(db_session, site)
    free.slug = "free-one"
    db_session.commit()
    other_h, other_org = register(client, "edit2@example.com")
    assert client.patch(_edit_url(other_org, site, free), json={"title": "Hacked title"}, headers=other_h).status_code in (403, 404)
    assert client.patch(_edit_url(org, site, free), json={"title": "Hacked title"}, headers=other_h).status_code in (401, 403, 404)
    assert client.patch(_edit_url(org, site, free), json={"title": "Hacked title"}).status_code in (401, 403)
