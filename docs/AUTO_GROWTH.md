# Automatic growth (what runs by itself, and what still needs a person)

## Runs automatically (scheduler, every day 06:20 UTC)
Per active, verified, billing-allowed project (`app/growth/autopilot.py`):
1. **Keyword & topic discovery**: AI + first-party seeds, at most once every 7 days. Skipped (not failed) if AI is not configured or the daily AI budget is reached.
2. **Growth recommendations** refreshed from Search Console and the ideas above.
3. **New page drafts** (`app/growth/drafts.py`): up to 2 per run, at most 6 waiting for review at once, best ideas first. Stored in `content_drafts`.
4. An "Automatic growth cycle ran" entry in the project activity log (what ran, new ideas, new recommendations, new drafts, connected CMS).

Already automatic before: scheduled crawls, Search Console / GA4 sync, weekly report, and (Autopilot mode, connected CMS, opted-in categories) title / meta / alt-text fixes.

## Needs a person
* **Drafts are never published by RankPilot.** The *New Page Drafts* tab lists them; a person reads, resolves every `[CONFIRM: …]` marker (facts the AI cannot know), approves or rejects, and can download Markdown. Approving only marks the draft as accepted.
* Drafting rules: original text only; no invented prices, credentials, results, reviews or addresses; no medical/legal/financial claims; no ranking promises.

## Follows the connected CMS
The job records which connector each project has (Sanity, GitHub, WordPress, Shopify, Webflow). Today no connector can **create** a new page (they edit existing titles / meta / alt / canonical / schema), so publishing a draft is manual. Auto-publish per connector (Sanity draft document, GitHub pull request, WordPress draft post, …) needs that site's content structure and is the next step; it will stay behind approval.

## Deploy
`alembic upgrade head` (adds `content_drafts`), restart api, worker and **scheduler**; rebuild web.
