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
    monkeypatch.setattr(publish, "get_connected_content_connector", lambda db, w: ConnectorType.sanity)
    draft = make_draft(db_session, site)
    r = client.post(url(org, site, draft), json={}, headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_github" and gh.calls == []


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
