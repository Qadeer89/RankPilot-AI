from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.connectors import sanity as sanity_connector
from app.growth import autopublish
from app.models.content_draft import AutoPublishSetting, ContentDraft, ContentDraftStatus
from app.models.website_connection import ConnectorType
from tests.billing_helpers import make_website, register

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
SAFE_BODY = "## What is physiotherapy?\n\n" + ("Physiotherapy is a health profession that helps people move and function well. " * 60)
IMAGE = "image-abc123def-1200x800-jpg"


class FakeSanity:
    def __init__(self, taken=None, fail=False):
        self.created, self.taken, self.fail = [], taken, fail

    def request(self, method, url, **kw):
        if "/data/query/" in url:
            return httpx.Response(200, json={"result": self.taken})
        if "/data/mutate/" in url:
            self.created.append(kw["json"]["mutations"][0]["create"])
            return httpx.Response(500 if self.fail else 200, json={})
        return httpx.Response(500, json={})


@pytest.fixture
def env(client, db_session, monkeypatch):
    headers, org = register(client, "ap-pub@example.com")
    site = make_website(db_session, org)
    fake = FakeSanity()
    monkeypatch.setattr(sanity_connector, "safe_request", lambda fn, url, **kw: fake.request(fn.__name__, url, **kw))
    monkeypatch.setattr(autopublish, "get_connected_content_connector", lambda db, w: ConnectorType.sanity)
    from app.api.v1.endpoints import content_drafts as endpoints
    monkeypatch.setattr(endpoints, "get_connected_content_connector", lambda db, w: ConnectorType.sanity)
    monkeypatch.setattr(autopublish, "get_sanity_credentials", lambda db, w: sanity_connector.SanityCredentials("p", "d", "t"))
    return headers, org, site, fake


def setting(db, site, **kw):
    s = AutoPublishSetting(website_id=site.id, enabled=True, delay_hours=48, weekly_limit=1, author_name="Gul's Rehab", image_ref=IMAGE, disclaimer="", **kw)
    db.add(s)
    db.commit()
    return s


def draft(db, site, slug="what-is-physio", body=SAFE_BODY, **kw):
    d = ContentDraft(website_id=site.id, keyword="what is physiotherapy", title="What is physiotherapy?", slug=slug, meta_description="A plain introduction to physiotherapy for new patients.",
                     body_markdown=body, status=ContentDraftStatus.needs_review, **kw)
    db.add(d)
    db.commit()
    return d


# ---- eligibility

def test_a_safe_long_flag_free_draft_is_eligible(db_session, env):
    _, _, site, _ = env
    assert autopublish.ineligibility(draft(db_session, site)) == []


@pytest.mark.parametrize("body,fragment", [
    (SAFE_BODY + " This will cure your back pain.", "cure"),
    (SAFE_BODY + " Take this medication twice a day.", "medicat"),
    (SAFE_BODY + " We guarantee results.", "guarantee"),
    (SAFE_BODY + " Follow this exercise program for 4 weeks.", "exercise program"),
    (SAFE_BODY + " You should stop taking painkillers.", "painkiller"),
    (SAFE_BODY + " Call [CONFIRM: number].", "[CONFIRM]"),
    ("## Short\n\nToo short to publish automatically.", "shorter than"),
])
def test_risky_flagged_or_short_drafts_stay_in_the_manual_lane(db_session, env, body, fragment):
    _, _, site, _ = env
    reasons = " ".join(autopublish.ineligibility(draft(db_session, site, body=body)))
    assert fragment in reasons


def test_open_questions_or_bad_slug_block_the_auto_lane(db_session, env):
    _, _, site, _ = env
    assert autopublish.ineligibility(draft(db_session, site, open_questions_json=["Check the wording"]))
    assert autopublish.ineligibility(draft(db_session, site, slug="Bad Slug!"))


# ---- scheduling and publishing

def test_scheduling_never_publishes_and_waits_at_least_the_delay(db_session, env):
    _, _, site, fake = env
    s = setting(db_session, site)
    s.delay_hours = 1  # even a tiny configured value cannot go below the 24 hour floor
    d = draft(db_session, site)
    result = autopublish.run_for_website(db_session, site, NOW)
    assert result["scheduled"] == 1 and result["published"] == 0 and fake.created == []
    db_session.refresh(d)
    assert d.auto_publish_at == NOW + timedelta(hours=24) and d.status == ContentDraftStatus.needs_review


def test_nothing_goes_live_before_it_is_due_then_it_does_with_the_owners_byline_image_and_disclaimer(db_session, env):
    _, _, site, fake = env
    setting(db_session, site)
    d = draft(db_session, site)
    autopublish.run_for_website(db_session, site, NOW)
    autopublish.run_for_website(db_session, site, NOW + timedelta(hours=47))
    assert fake.created == []
    result = autopublish.run_for_website(db_session, site, NOW + timedelta(hours=49))
    assert result["published"] == 1 and len(fake.created) == 1
    doc = fake.created[0]
    assert doc["_id"] == "rankpilot-what-is-physio" and not doc["_id"].startswith("drafts.")
    assert doc["author"] == "Gul's Rehab" and doc["featuredImage"]["asset"]["_ref"] == IMAGE and doc["publishedAt"]
    assert "not medical advice" in doc["content"][-1]["children"][0]["text"]
    db_session.refresh(d)
    assert d.status == ContentDraftStatus.published and d.auto_published_at is not None


def test_weekly_limit_holds_and_extra_drafts_wait(db_session, env):
    _, _, site, fake = env
    setting(db_session, site)  # weekly_limit 1
    draft(db_session, site, slug="one")
    draft(db_session, site, slug="two")
    autopublish.run_for_website(db_session, site, NOW)
    assert db_session.query(ContentDraft).filter(ContentDraft.auto_publish_at.isnot(None)).count() == 1  # only one scheduled
    autopublish.run_for_website(db_session, site, NOW + timedelta(hours=49))
    assert len(fake.created) == 1
    autopublish.run_for_website(db_session, site, NOW + timedelta(days=3))  # still inside the rolling week
    assert len(fake.created) == 1
    autopublish.run_for_website(db_session, site, NOW + timedelta(days=8))  # still inside the rolling week of the first publish: nothing scheduled
    assert db_session.query(ContentDraft).filter(ContentDraft.auto_publish_at.isnot(None), ContentDraft.status == ContentDraftStatus.needs_review).count() == 0
    autopublish.run_for_website(db_session, site, NOW + timedelta(days=10))  # the week has passed: the next one is scheduled
    autopublish.run_for_website(db_session, site, NOW + timedelta(days=13))
    assert len(fake.created) == 2


def test_it_is_off_unless_enabled_and_does_nothing_without_a_byline_or_image(db_session, env):
    _, _, site, fake = env
    draft(db_session, site)
    assert autopublish.run_for_website(db_session, site, NOW) == {"enabled": False}
    s = setting(db_session, site)
    s.image_ref = ""
    db_session.commit()
    assert "skipped" in autopublish.run_for_website(db_session, site, NOW)
    assert fake.created == []


def test_editing_after_scheduling_or_a_new_risky_wording_cancels_it(db_session, env):
    _, _, site, fake = env
    setting(db_session, site)
    d = draft(db_session, site)
    autopublish.run_for_website(db_session, site, NOW)
    d.body_markdown = SAFE_BODY + " This will cure everything."  # changed after it was scheduled
    db_session.commit()
    autopublish.run_for_website(db_session, site, NOW + timedelta(hours=49))
    db_session.refresh(d)
    assert fake.created == [] and d.auto_publish_at is None and d.status == ContentDraftStatus.needs_review


def test_a_failed_write_is_recorded_and_retried_later_not_raised(db_session, env):
    _, _, site, fake = env
    setting(db_session, site)
    d = draft(db_session, site)
    autopublish.run_for_website(db_session, site, NOW)
    fake.fail = True
    autopublish.run_for_website(db_session, site, NOW + timedelta(hours=49))
    db_session.refresh(d)
    assert d.status == ContentDraftStatus.needs_review and "Auto-publish failed" in d.review_note and d.auto_publish_at > NOW + timedelta(hours=49)


def test_a_slug_already_used_in_sanity_is_never_overwritten(db_session, env):
    _, _, site, fake = env
    setting(db_session, site)
    d = draft(db_session, site)
    fake.taken = "blog-existing"
    autopublish.run_for_website(db_session, site, NOW)
    autopublish.run_for_website(db_session, site, NOW + timedelta(hours=49))
    db_session.refresh(d)
    assert fake.created == [] and d.status == ContentDraftStatus.needs_review


# ---- the settings API: opt-in, risk acknowledged, kill switch, permissions

def url(org, site):
    return f"/api/v1/organizations/{org}/websites/{site.id}/auto-publish"


GOOD = {"enabled": True, "delay_hours": 48, "weekly_limit": 1, "author_name": "Gul's Rehab", "image_ref": IMAGE, "acknowledge_risk": True, "reason": "clinic info posts"}


def test_default_is_off_and_enabling_needs_every_safeguard(client, db_session, env):
    headers, org, site, _ = env
    assert client.get(url(org, site), headers=headers).json()["enabled"] is False
    for bad in ({"acknowledge_risk": False}, {"reason": ""}, {"author_name": ""}, {"image_ref": "https://x/img.jpg"}, {"delay_hours": 2}, {"weekly_limit": 9}):
        assert client.put(url(org, site), json={**GOOD, **bad}, headers=headers).status_code in (422,), bad
    r = client.put(url(org, site), json=GOOD, headers=headers)
    assert r.status_code == 200 and r.json()["enabled"] is True and "not medical advice" in r.json()["disclaimer"]


def test_it_cannot_be_enabled_without_a_sanity_connection(client, db_session, env, monkeypatch):
    headers, org, site, _ = env
    from app.api.v1.endpoints import content_drafts as ep
    monkeypatch.setattr(ep, "get_connected_content_connector", lambda db, w: ConnectorType.github)
    assert client.put(url(org, site), json=GOOD, headers=headers).status_code == 409


def test_turning_it_off_cancels_everything_scheduled(client, db_session, env):
    headers, org, site, _ = env
    assert client.put(url(org, site), json=GOOD, headers=headers).status_code == 200
    d = draft(db_session, site)
    autopublish.run_for_website(db_session, site, NOW)
    db_session.refresh(d)
    assert d.auto_publish_at is not None
    assert len(client.get(url(org, site), headers=headers).json()["scheduled"]) == 1
    assert client.put(url(org, site), json={**GOOD, "enabled": False}, headers=headers).status_code == 200
    db_session.refresh(d)
    assert d.auto_publish_at is None


def test_rejecting_or_editing_a_scheduled_draft_cancels_it(client, db_session, env):
    headers, org, site, _ = env
    setting(db_session, site)
    d = draft(db_session, site)
    autopublish.run_for_website(db_session, site, NOW)
    base = f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts/{d.id}"
    assert client.post(f"{base}/review", json={"decision": "reject"}, headers=headers).status_code == 200
    db_session.refresh(d)
    assert d.status == ContentDraftStatus.rejected and d.auto_publish_at is None
    d2 = draft(db_session, site, slug="second")
    autopublish.run_for_website(db_session, site, NOW + timedelta(days=9))
    db_session.refresh(d2)
    assert d2.auto_publish_at is not None
    assert client.patch(f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts/{d2.id}", json={"title": "A changed title"}, headers=headers).status_code == 200
    db_session.refresh(d2)
    assert d2.auto_publish_at is None


def test_other_customers_cannot_read_or_change_the_settings(client, db_session, env):
    headers, org, site, _ = env
    other_h, other_org = register(client, "ap-other@example.com")
    assert client.get(url(other_org, site), headers=other_h).status_code in (403, 404)
    assert client.put(url(org, site), json=GOOD, headers=other_h).status_code in (401, 403, 404)
    assert client.put(url(org, site), json=GOOD).status_code in (401, 403)
    assert db_session.query(AutoPublishSetting).count() == 0
