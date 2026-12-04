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

## Editing a draft
**Edit text** (title, slug, meta description, Markdown body) is available on any draft that has not been sent to the website. This is how a person resolves `[CONFIRM: ...]` markers, which block sending. After a save the list of things to check is recomputed from the text as it now is, and an approved draft goes back to *Needs your review* and must be approved again. Edits are audited.

## Publishing an approved draft (GitHub-connected projects)
On an approved draft, **Open a pull request on my site** adds ONE new file, `content/blog/<slug>.md`, on a new branch `rankpilot/blog-<slug>` and opens a pull request. Nothing is merged or live until a person merges it (the site's CI runs first). Refused when: the draft is not approved; a `[CONFIRM: ...]` marker remains; open questions were not acknowledged; the slug is not a plain lowercase slug; the repo has no blog scaffold (`lib/blog.ts`); the post or branch already exists. The site's own build also skips any post that contains `[CONFIRM`. Needs the blog scaffold on the site (Leadflow: merged and live).

**Lifecycle in the screen:** Needs your review → Approved → *Waiting for merge* (pull request open) → **Published** (PR merged). A scheduler task checks the open pull requests every 10 minutes: a merged PR makes the draft `published` and it leaves the Active list (it stays under the *Published* tab); a PR closed without merging releases the draft back to *Approved* so it can be sent again. Rejected drafts live under *Rejected*.

## Sanity-connected projects (Guls Rehab)
**Send to my site** creates ONE *draft* blog article in Sanity (`drafts.rankpilot-<slug>`). A `drafts.` document is never served to the live site. The fields the Studio schema requires and an AI draft must not invent (featured image with alt text, author, publish date) are left **empty on purpose**, so Studio will not let it be published until a person fills them in; no real person (for example the clinic's doctor) is credited as the author of AI-written text. A person opens Studio, completes and reviews the article and presses **Publish**; within 10 minutes the draft shows as **Published**. If the draft is deleted without publishing, it returns to *Approved*. A slug already used by any blog article is refused. Health content: review every sentence with a qualified professional before publishing.

## Automatic publishing (opt-in, Sanity projects)
OFF by default. On the *New Page Drafts* page an **admin** can *Set up automatic publishing*: it needs a Sanity connection, a **byline** (not a real person unless the owner chooses), a **Sanity image asset id** for the featured image, a **disclaimer**, an acknowledgement of the risk and a reason (all audited). Turning it **off** always works and cancels everything scheduled.

What it does (`app/growth/autopublish.py`, scheduler task every 15 minutes):
1. A draft is **eligible** only if it has no open question or `[CONFIRM]` marker, is at least **500 words**, and contains none of the **risky wording** (cure, diagnos…, prescri…, medication, surgery, dosage, “you should take/stop/start…”, exercise program/plan/routine, guarantee/proven, self-treat…). Everything else stays in the manual lane (a person reads and approves it).
2. An eligible draft is **scheduled** at least **24 hours** ahead (default 48). The Drafts page shows “Goes live <time> unless you reject it”. **Rejecting or editing it cancels the schedule.**
3. When due it is checked again, then published (a live Sanity article with the owner's byline and image and the disclaimer appended). At most **weekly_limit (max 3)** articles per project per rolling 7 days. A slug already used in Sanity is never overwritten. A failed write is recorded and retried after 6 hours.
4. The project activity log shows every scheduling and every automatic publication.

Limits that cannot be configured away: the 24 h floor, the weekly cap of 3, the word minimum and the risky-wording list. **Risk to know:** an AI article can still contain a factual error that no word list detects. For health, legal or financial content keep the manual lane, or review the scheduled list daily.

## Follows the connected CMS
The job records which connector each project has (Sanity, GitHub, WordPress, Shopify, Webflow). GitHub-connected projects with the blog scaffold publish through a pull request, Sanity projects through a draft document (above). WordPress, Shopify and Webflow cannot create a new page yet: publish those drafts manually (Download as Markdown). Each needs that site's content structure first, and will stay behind approval.

## Deploy
`alembic upgrade head` (adds `content_drafts` and the PR columns), restart api, worker and **scheduler**; rebuild web.
