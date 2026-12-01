"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ApiError, ContentDraft, ContentDraftSummary, DraftView, MeResponse, editContentDraft, getContentDraft, getMe, listContentDrafts, publishContentDraft, reviewContentDraft,
} from "@/lib/api";
import { getToken } from "@/lib/auth";
import Markdown from "./Markdown";
import styles from "./drafts.module.css";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong. Try again.");
const LABEL: Record<string, string> = { needs_review: "Needs your review", approved: "Approved", rejected: "Rejected", published: "Published" };
// A draft whose pull request is open is neither "approved" nor live yet: it is waiting for the merge.
const labelFor = (d: { status: string; pr_url?: string | null; sent_via?: string | null }) => (d.status === "approved" && d.pr_url ? (d.sent_via === "sanity" ? "Waiting for Publish in Studio" : "Waiting for merge") : LABEL[d.status]);
const VIEWS: [DraftView, string][] = [["active", "Active"], ["published", "Published"], ["rejected", "Rejected"]];

export default function DraftsPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const websiteId = params.id;
  const [token] = useState(() => getToken());
  const [me, setMe] = useState<MeResponse | null>(null);
  const orgId = me?.organizations[0]?.id;
  const [items, setItems] = useState<ContentDraftSummary[] | null>(null);
  const [open, setOpen] = useState<ContentDraft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ack, setAck] = useState(false);
  const [editing, setEditing] = useState<{ title: string; slug: string; meta: string; body: string } | null>(null);
  const [view, setView] = useState<DraftView>("active");
  const [counts, setCounts] = useState<Record<DraftView, number> | null>(null);

  useEffect(() => {
    if (!token) { router.push("/login"); return; }
    getMe(token).then(setMe).catch((e) => { if (e instanceof ApiError && e.status === 401) router.push("/login"); else setError(msg(e)); });
  }, [token, router]);

  const load = useCallback(() => {
    if (!token || !orgId) return;
    listContentDrafts(token, orgId, websiteId, view).then((r) => { setItems(r.items); setCounts(r.counts); }).catch((e) => setError(msg(e)));
  }, [token, orgId, websiteId, view]);
  useEffect(() => { load(); }, [load]);

  async function show(id: string) {
    if (!token || !orgId) return;
    try { setOpen(await getContentDraft(token, orgId, websiteId, id)); setError(null); } catch (e) { setError(msg(e)); }
  }
  async function review(decision: "approve" | "reject") {
    if (!token || !orgId || !open) return;
    setBusy(true);
    try { setOpen(await reviewContentDraft(token, orgId, websiteId, open.id, decision)); setError(null); load(); } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  }
  async function publish() {
    if (!token || !orgId || !open) return;
    setBusy(true);
    try { setOpen(await publishContentDraft(token, orgId, websiteId, open.id, ack)); setError(null); load(); } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  }
  async function saveEdit() {
    if (!token || !orgId || !open || !editing) return;
    setBusy(true);
    try {
      setOpen(await editContentDraft(token, orgId, websiteId, open.id, { title: editing.title, slug: editing.slug, meta_description: editing.meta, body_markdown: editing.body }));
      setEditing(null); setAck(false); setError(null); load();
    } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  }
  function download() {
    if (!open) return;
    const text = `---\ntitle: ${open.title}\nslug: ${open.slug}\ndescription: ${open.meta_description}\n---\n\n${open.body_markdown}\n`;
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url; a.download = `${open.slug}.md`; a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <main className={styles.page}>
      <div className={styles.container}>
        <Link href={`/dashboard/websites/${websiteId}`} className={styles.back}>← Back to project</Link>
        <h1>New page drafts</h1>
        <p className={styles.meta}>RankPilot researches topics for this site automatically and writes first drafts. Nothing is published to your website by this page: review, edit and publish a draft yourself, or approve it to keep it as ready.</p>
        {error && <div className={styles.error} role="alert">{error}</div>}
        {!open && (
          <div className={styles.actions} role="tablist" aria-label="Draft views">
            {VIEWS.map(([key, label]) => (
              <button key={key} role="tab" aria-selected={view === key} className={`${styles.btn} ${view === key ? styles.btnPrimary : ""}`} onClick={() => setView(key)}>
                {label}{counts ? ` (${counts[key]})` : ""}
              </button>
            ))}
          </div>
        )}
        {items && items.length === 0 && <p className={styles.note} data-testid="no-drafts">{view === "active" ? "Nothing waiting. New drafts appear after the daily growth run; drafts that went live are under Published." : `No ${view} drafts.`}</p>}
        {!open && items?.map((d) => (
          <section key={d.id} className={styles.card} aria-label={d.title}>
            <h2>{d.title}</h2>
            <p className={styles.meta}><span className={styles.badge}>{labelFor(d)}</span> Keyword: {d.keyword ?? "—"} · {d.words} words · /{d.slug}</p>
            {d.open_questions.length > 0 && <p className={styles.warn}>{d.open_questions.length} detail(s) need your confirmation before using this.</p>}
            <div className={styles.actions}><button className={styles.btn} onClick={() => show(d.id)}>Open draft</button></div>
          </section>
        ))}
        {open && (
          <article className={styles.card} data-testid="draft">
            <button className={styles.btn} style={{ alignSelf: "flex-start" }} onClick={() => setOpen(null)}>← All drafts</button>
            <h2>{open.title}</h2>
            <p className={styles.meta}><span className={styles.badge}>{labelFor(open)}</span> /{open.slug} · {open.words} words</p>
            <p className={styles.meta}>Meta description: {open.meta_description || "—"}</p>
            {open.open_questions.length > 0 && (
              <div className={styles.warn}>
                <strong>Confirm before using:</strong>
                <ul>{open.open_questions.map((q) => <li key={q}>{q}</li>)}</ul>
              </div>
            )}
            {open.internal_link_topics.length > 0 && <p className={styles.meta}>Suggested internal links to: {open.internal_link_topics.join(", ")}</p>}
            {open.pr_url && (
              <p className={styles.note} data-testid="pr-opened">
                {open.sent_via === "sanity" ? (
                  <>A draft article was created in your Sanity Studio (<a href={open.pr_url} target="_blank" rel="noreferrer">open Studio</a>). It is not live: open the draft there, add the featured image, author and publish date, review it and press Publish.</>
                ) : (
                  <>A pull request was opened on your site&apos;s repository: <a href={open.pr_url} target="_blank" rel="noreferrer">#{open.pr_number}</a>. Nothing is live until you review and merge it.</>
                )}
              </p>
            )}
            {editing ? (
              <div className={styles.card} data-testid="draft-editor">
                <label className={styles.meta}>Title<input style={{ width: "100%" }} value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} /></label>
                <label className={styles.meta}>Slug (lowercase, hyphens)<input style={{ width: "100%" }} value={editing.slug} onChange={(e) => setEditing({ ...editing, slug: e.target.value })} /></label>
                <label className={styles.meta}>Meta description (max 155)<input style={{ width: "100%" }} maxLength={155} value={editing.meta} onChange={(e) => setEditing({ ...editing, meta: e.target.value })} /></label>
                <label className={styles.meta}>Text (Markdown: ## heading, - list, **bold**, [text](/link))<textarea style={{ width: "100%", minHeight: 360 }} value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} /></label>
                <p className={styles.meta}>After saving, the draft goes back to review and must be approved again.</p>
                <div className={styles.actions}>
                  <button className={`${styles.btn} ${styles.btnPrimary}`} disabled={busy} onClick={saveEdit}>Save changes</button>
                  <button className={styles.btn} disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
                </div>
              </div>
            ) : (
              <div className={styles.body} data-testid="draft-body"><Markdown text={open.body_markdown} /></div>
            )}
            <div className={styles.actions}>
              {!editing && (open.status === "needs_review" || (open.status === "approved" && !open.pr_url)) && (
                <button className={styles.btn} onClick={() => setEditing({ title: open.title, slug: open.slug, meta: open.meta_description, body: open.body_markdown })}>Edit text</button>
              )}
              {open.status === "needs_review" && (
                <>
                  <button className={`${styles.btn} ${styles.btnPrimary}`} disabled={busy} onClick={() => review("approve")}>Approve draft</button>
                  <button className={styles.btn} disabled={busy} onClick={() => review("reject")}>Reject</button>
                </>
              )}
              {open.status === "approved" && !open.pr_url && (
                <>
                  {open.open_questions.length > 0 && (
                    <label className={styles.meta} style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} /> I have checked the open questions above
                    </label>
                  )}
                  <button className={`${styles.btn} ${styles.btnPrimary}`} disabled={busy || (open.open_questions.length > 0 && !ack)} onClick={publish}>
                    Send to my site
                  </button>
                </>
              )}
              <button className={styles.btn} onClick={download}>Download as Markdown</button>
            </div>
          </article>
        )}
      </div>
    </main>
  );
}
