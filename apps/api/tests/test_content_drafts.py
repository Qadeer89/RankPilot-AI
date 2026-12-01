import json
import uuid

import pytest

from app.ai import content_draft_agent as agent
from app.ai.budget import BudgetExceeded
from app.growth import autopilot, drafts
from app.keywords.discovery_service import DiscoveryOutcome
from app.models.content_draft import ContentDraft, ContentDraftStatus
from app.models.growth_recommendation import GrowthRecommendation, RecommendationLevel
from app.models.keyword_idea import KeywordDataClassification, KeywordIdea, KeywordIdeaSource, SearchIntent
from tests.billing_helpers import make_website, register

BODY = "## Heading\n\n" + ("Helpful original text about the topic. " * 20) + "\n\nCall us on [CONFIRM: phone number]."


def _setup(client, db_session, email, ideas=3):
    headers, org = register(client, email)
    site = make_website(db_session, org)
    for i in range(ideas):
        idea = KeywordIdea(website_id=site.id, keyword=f"topic {i}", search_intent=SearchIntent.informational, source=KeywordIdeaSource.ai_generated,
                           data_classification=KeywordDataClassification.ai_generated_idea, relevance=0.8, confidence=0.5 + i / 10, rationale="r",
                           recommended_content_type="blog_post")
        db_session.add(idea)
        db_session.flush()
        db_session.add(GrowthRecommendation(
            website_id=site.id, dedupe_key=f"new_content:{idea.id}", recommendation_type="new_content", title=f"Create blog post for topic {i}",
            keyword=idea.keyword, data_source="ai_generated_idea", problem="p", recommended_action="a", expected_benefit="b",
            priority=RecommendationLevel.low, difficulty=RecommendationLevel.high, validation_method="v", evidence_json={"keyword_idea_id": str(idea.id)}))
    db_session.commit()
    return headers, org, site


@pytest.fixture
def fake_ai(monkeypatch):
    calls = []

    def fake(db, website, *, keyword, content_type, intent, rationale, pages, reference=None):
        calls.append(keyword)
        return agent._parse(json.dumps({"title": f"All about {keyword}", "slug": f"All About {keyword}!", "meta_description": 'A "quoted" description',
                                        "body_markdown": BODY, "open_questions": [], "internal_link_topics": ["services"]}))
    monkeypatch.setattr(drafts, "draft_new_page", fake)
    return calls


def test_parse_cleans_slug_meta_and_lists_every_confirm_marker():
    p = agent._parse(json.dumps({"title": "A title", "slug": "Hello  World!!", "meta_description": '"' + "x" * 300, "body_markdown": BODY, "open_questions": [], "internal_link_topics": []}))
    assert p.slug == "hello-world" and len(p.meta_description) <= 155 and '"' not in p.meta_description
    assert "[CONFIRM: phone number]" in p.open_questions


def test_parse_rejects_a_too_short_body():
    with pytest.raises(Exception):
        agent._parse(json.dumps({"title": "A title", "slug": "a", "meta_description": "", "body_markdown": "short", "open_questions": [], "internal_link_topics": []}))


def test_generates_best_ideas_first_up_to_the_per_run_limit_and_never_twice(client, db_session, fake_ai):
    _, _, site = _setup(client, db_session, "d1@example.com")
    out = drafts.generate_drafts(db_session, site)
    assert out["created"] == 2 and fake_ai == ["topic 2", "topic 1"]  # highest confidence first, limit 2
    assert drafts.generate_drafts(db_session, site)["created"] == 1  # only the remaining idea; none repeated
    assert drafts.generate_drafts(db_session, site)["created"] == 0
    assert db_session.query(ContentDraft).filter(ContentDraft.status == ContentDraftStatus.needs_review).count() == 3


def test_stops_when_enough_drafts_are_already_waiting(client, db_session, fake_ai, monkeypatch):
    _, _, site = _setup(client, db_session, "d2@example.com", ideas=3)
    monkeypatch.setattr(drafts, "MAX_OPEN_DRAFTS", 1)
    assert drafts.generate_drafts(db_session, site)["created"] == 1
    out = drafts.generate_drafts(db_session, site)
    assert out["created"] == 0 and "already waiting" in out["stopped"]


def test_budget_reached_stops_cleanly(client, db_session, monkeypatch):
    _, _, site = _setup(client, db_session, "d3@example.com")

    def boom(*a, **k):
        raise BudgetExceeded("daily AI budget reached")
    monkeypatch.setattr(drafts, "draft_new_page", boom)
    out = drafts.generate_drafts(db_session, site)
    assert out["created"] == 0 and "budget" in out["stopped"]


def test_one_bad_ai_response_does_not_stop_the_others(client, db_session, monkeypatch, fake_ai):
    _, _, site = _setup(client, db_session, "d4@example.com")
    real = drafts.draft_new_page

    def flaky(db, website, **kw):
        if kw["keyword"] == "topic 2":
            raise ValueError("bad json")
        return real(db, website, **kw)
    monkeypatch.setattr(drafts, "draft_new_page", flaky)
    # the limit counts attempts: topic 2 failed, topic 1 was still drafted, and the failed one is retried next cycle
    assert drafts.generate_drafts(db_session, site)["created"] == 1
    assert [d.keyword for d in db_session.query(ContentDraft)] == ["topic 1"]


def test_cycle_reports_drafts(client, db_session, monkeypatch, fake_ai):
    _, _, site = _setup(client, db_session, "d5@example.com")
    monkeypatch.setattr(autopilot, "run_keyword_discovery_detailed", lambda db, w, max_ideas: DiscoveryOutcome(ideas=[]))
    assert autopilot.run_growth_cycle(db_session, site)["drafts"]["created"] == 2


def test_review_flow_permissions_audit_and_isolation(client, db_session, fake_ai):
    headers, org, site = _setup(client, db_session, "d6@example.com")
    drafts.generate_drafts(db_session, site)
    base = f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts"
    items = client.get(base, headers=headers).json()["items"]
    assert len(items) == 2 and all(i["status"] == "needs_review" for i in items) and "body_markdown" not in items[0]
    full = client.get(f"{base}/{items[0]['id']}", headers=headers).json()
    assert "[CONFIRM: phone number]" in full["body_markdown"] and full["open_questions"]
    assert client.post(f"{base}/{items[0]['id']}/review", json={"decision": "maybe"}, headers=headers).status_code == 422
    r = client.post(f"{base}/{items[0]['id']}/review", json={"decision": "approve", "note": "ok"}, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert client.post(f"{base}/{items[0]['id']}/review", json={"decision": "reject"}, headers=headers).status_code == 409
    assert client.post(f"{base}/{items[1]['id']}/review", json={"decision": "reject"}, headers=headers).json()["status"] == "rejected"
    # nothing was published or sent anywhere: the status never reaches "published" through this API
    assert db_session.query(ContentDraft).filter(ContentDraft.status == ContentDraftStatus.published).count() == 0
    # another customer cannot see or review it
    other_h, other_org = register(client, "d7@example.com")
    assert client.get(f"/api/v1/organizations/{other_org}/websites/{site.id}/content-drafts", headers=other_h).status_code in (403, 404)
    assert client.get(f"/api/v1/organizations/{org}/websites/{site.id}/content-drafts", headers=other_h).status_code in (401, 403, 404)
    assert client.get(base).status_code in (401, 403)


def _raw(body, **over):
    return json.dumps({"title": "A title", "slug": "a", "meta_description": "", "body_markdown": body, "open_questions": [], "internal_link_topics": [], **over})


def test_invented_links_are_replaced_and_listed_but_real_pages_stay_linked():
    body = "## H\n\n" + "Text. " * 60 + "\nSee [our services](https://shop.example/services) and [made up](https://shop.example/n8n-automation)."
    p = agent._parse_with({"https://shop.example/services/"})(_raw(body))
    assert "[our services](https://shop.example/services)" in p.body_markdown
    assert "https://shop.example/n8n-automation" not in p.body_markdown and "made up [CONFIRM: link]" in p.body_markdown
    assert any("n8n-automation" in q for q in p.open_questions)


def test_results_and_timeframe_claims_are_flagged_for_a_person():
    body = "## H\n\n" + "Text. " * 60 + "\nMany users start seeing improvements within the first few weeks. We guarantee 30% more leads."
    p = agent._parse_with(set())(_raw(body))
    flagged = " ".join(p.open_questions).lower()
    assert "results or timeframes" in flagged and "guarantee" in flagged


def test_prompt_only_offers_facts_and_urls_the_site_actually_has(client, db_session):
    _, _, site = _setup(client, db_session, "d8@example.com", ideas=0)
    text = agent.build_user_prompt(site, keyword="k", content_type="blog_post", intent="informational", rationale="r",
                                   pages=[{"url": "https://shop.example/a", "title": "A", "description": "D", "headings": ["H1", "H2"]}])
    assert "https://shop.example/a | title: A | description: D | headings: H1; H2" in text
    empty = agent.build_user_prompt(site, keyword="k", content_type="blog_post", intent="informational", rationale="r", pages=[])
    assert "state nothing about the business" in empty


def test_a_bare_placeholder_question_is_dropped_but_real_ones_stay():
    body = "## H\n\n" + "Text. " * 60 + "\nOpen on [CONFIRM: opening hours]."
    p = agent._parse_with(set())(_raw(body, open_questions=["[CONFIRM: what is needed]", "[CONFIRM: ...]", "Check the pricing wording"]))
    assert "[CONFIRM: what is needed]" not in p.open_questions and "[CONFIRM: ...]" not in p.open_questions
    assert "Check the pricing wording" in p.open_questions and "[CONFIRM: opening hours]" in p.open_questions


def test_the_writers_own_instructions_leaking_into_the_text_are_flagged():
    body = "## H\n\n" + "Text. " * 60 + "\n- **Client Reviews**: although no testimonials or statistics can be referenced, check case studies."
    p = agent._parse_with(set())(_raw(body))
    assert any("own instructions" in q for q in p.open_questions)
