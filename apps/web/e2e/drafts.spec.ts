import { expect, test } from "@playwright/test";
import { SITE } from "./support/fakeApi";

const ORG = "00000000-0000-4000-8000-000000000001";
const summary = { id: "d1", keyword: "topic one", content_type: "blog_post", title: "All about topic one", slug: "topic-one", meta_description: "Meta", status: "needs_review", open_questions: ["[CONFIRM: phone number]"], internal_link_topics: ["services"], created_at: "2026-11-30T10:00:00Z", reviewed_at: null, review_note: null, words: 420 };

async function open(page: import("@playwright/test").Page, health = { broken: false }) {
  const reviewed: string[] = [];
  const published: string[] = [];
  const edited: string[] = [];
  const autoSaved: string[] = [];
  const autoState = { enabled: false };
  await page.addInitScript(() => localStorage.setItem("rankpilot_access_token", "test-token"));
  await page.route("**/api/v1/**", (route) => {
    const p = new URL(route.request().url()).pathname;
    const h = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "*" };
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204, headers: h });
    let json: unknown = { detail: "x" };
    if (p.endsWith("/me")) json = { user: { id: "u1", email: "o@example.com", is_platform_admin: false, is_super_admin: false, email_verified: true }, organizations: [{ id: ORG, name: "Org", slug: "org", role: "owner" }] };
    else if (p.endsWith("/integrations/health")) json = { items: [], needs_attention: health.broken ? [{ provider: "google_search_console", label: "Google Search Console" }] : [] };
    else if (p.endsWith("/auto-publish")) {
      // like the real server: a saved setting is remembered, so the page's re-fetch after saving sees it
      if (route.request().method() === "PUT") { autoSaved.push(route.request().postData() ?? ""); autoState.enabled = JSON.parse(route.request().postData() ?? "{}").enabled; }
      json = { enabled: autoState.enabled, delay_hours: 48, weekly_limit: 1, author_name: "Clinic", image_ref: "", disclaimer: "General information only.", scheduled: [], rules: { min_words: 500, min_delay_hours: 24, max_weekly_limit: 3 } };
    }
    else if (p.endsWith("/content-drafts")) json = { items: [summary], counts: { active: 1, published: 3, rejected: 0 } };
    else if (route.request().method() === "PATCH") { edited.push(route.request().postData() ?? ""); json = { ...summary, status: "needs_review", open_questions: ["[CONFIRM: phone number]"], body_markdown: "## Hi\n\nEdited body **bold** [CONFIRM: phone number]\n\n- one\n- two\n\n<img src=x onerror=alert(1)> [bad](javascript:alert(1))" }; }
    else if (p.endsWith("/publish")) { published.push(route.request().postData() ?? ""); json = { ...summary, status: "approved", pr_url: "https://github.com/o/r/pull/9", pr_number: 9, body_markdown: "## Hi\n\nBody" }; }
    else if (p.endsWith("/review")) { reviewed.push(route.request().postData() ?? ""); json = { ...summary, status: "approved", body_markdown: "## Hi\n\nBody **bold** [CONFIRM: phone number]\n\n- one\n- two\n\n<img src=x onerror=alert(1)> [bad](javascript:alert(1))" }; }
    else if (p.endsWith("/content-drafts/d1")) json = { ...summary, body_markdown: "## Hi\n\nBody **bold** [CONFIRM: phone number]\n\n- one\n- two\n\n<img src=x onerror=alert(1)> [bad](javascript:alert(1))" };
    return route.fulfill({ status: 200, contentType: "application/json", headers: h, body: JSON.stringify(json) });
  });
  await page.goto(`/dashboard/websites/${SITE}/drafts`);
  return { reviewed, published, edited, autoSaved };
}

test("drafts are listed with what needs confirming, and approving never claims anything was published", async ({ page }) => {
  const { reviewed, published, edited } = await open(page);
  await expect(page.getByText("All about topic one")).toBeVisible();
  await expect(page.getByRole("tab", { name: "Published (3)" })).toBeVisible();
  await expect(page.getByText("1 detail(s) need your confirmation")).toBeVisible();
  await page.getByRole("button", { name: "Open draft" }).click();
  await expect(page.getByTestId("draft")).toContainText("[CONFIRM: phone number]");
  // a person can fix the text (e.g. resolve a [CONFIRM] marker); saving sends it back to review
  await page.getByRole("button", { name: "Edit text" }).click();
  await page.getByTestId("draft-editor").locator("textarea").fill("## Hi\n\nEdited body ".repeat(20));
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect.poll(() => edited.length).toBe(1);
  expect(edited[0]).toContain("body_markdown");
  await expect(page.getByTestId("draft")).toContainText("Edited body");
  const body = page.getByTestId("draft-body");
  await expect(body.getByRole("heading", { name: "Hi" })).toBeVisible();
  await expect(body.locator("strong")).toHaveText("bold");
  await expect(body.locator("mark")).toContainText("CONFIRM: phone number");
  await expect(body.locator("li")).toHaveCount(2);
  await expect(body.locator("img")).toHaveCount(0); // draft text can never inject markup
  await expect(body.locator("a[href^='javascript']")).toHaveCount(0);
  await page.getByRole("button", { name: "Approve draft" }).click();
  await expect.poll(() => reviewed.length).toBe(1);
  expect(reviewed[0]).toContain("approve");
  await expect(page.getByTestId("draft")).toContainText("Approved");
  await expect(page.getByTestId("draft")).not.toContainText("Published");
  // sending it to the site needs the open questions acknowledged first, and only ever opens a pull request
  const send = page.getByRole("button", { name: "Send to my site" });
  await expect(send).toBeDisabled();
  await page.getByLabel("I have checked the open questions above").check();
  await send.click();
  await expect.poll(() => published.length).toBe(1);
  expect(published[0]).toContain('"acknowledge_open_questions":true');
  await expect(page.getByTestId("draft")).toContainText("Waiting for merge");
  await expect(page.getByTestId("pr-opened")).toContainText("Nothing is live until you review and merge it");
});


test("automatic publishing is off by default and cannot be turned on without acknowledging the risk", async ({ page }) => {
  const { autoSaved } = await open(page);
  const panel = page.getByTestId("auto-publish");
  await expect(panel).toContainText("Automatic publishing: off");
  await panel.getByRole("button", { name: "Set up automatic publishing" }).click();
  await expect(panel).toContainText("WITHOUT you reading them first");
  const turnOn = panel.getByRole("button", { name: "Turn on" });
  await expect(turnOn).toBeDisabled();
  await panel.getByLabel(/Byline/).fill("Gul's Rehab");
  await panel.getByLabel(/Featured image/).fill("image-abc123def-1200x800-jpg");
  await panel.getByLabel(/Why you are turning/).fill("clinic info posts");
  await expect(turnOn).toBeDisabled(); // still blocked until the risk is acknowledged
  await panel.getByLabel(/I understand articles can go live/).check();
  await turnOn.click();
  await expect.poll(() => autoSaved.length).toBe(1);
  expect(autoSaved[0]).toContain('"acknowledge_risk":true');
  await expect(panel).toContainText("Automatic publishing: ON");
});


test("a broken Google connection shows a red banner on the dashboard, and a healthy one shows none", async ({ page }) => {
  await open(page, { broken: true });
  await expect(page.getByTestId("reconnect-banner")).toContainText("Google Search Console needs to be reconnected");
});

test("no banner when every connection works", async ({ page }) => {
  await open(page);
  await expect(page.getByTestId("draft")).toHaveCount(0);
  await expect(page.getByTestId("reconnect-banner")).toHaveCount(0);
});
