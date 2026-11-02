// Real-browser test of the Migration Wizard (Chrome, headless) against an ISOLATED test instance.
// It never touches the default ports (8000/5173) or the real database. See e2e/README.md for how to start the test instance.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";

const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
const SHOTS = process.env.E2E_SHOTS ?? "e2e-shots";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  -> ${detail}`}`); };
const accounts = async () => (await (await fetch(`${API}/api/accounts`)).json());
const byDomain = async (d) => (await accounts()).accounts.find((a) => a.domain === d);

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const page = await context.newPage();
const failures = [];
page.on("requestfailed", (r) => failures.push(`${r.method()} ${r.url()} ${r.failure()?.errorText}`));
const patches = [];
page.on("response", (r) => { if (r.request().method() === "PATCH") patches.push({ url: r.url(), status: r.status(), body: r.request().postData() }); });

const radio = (re) => page.getByRole("radio", { name: re });
const open = async (domain) => { const a = await byDomain(domain); await page.goto(`${WEB}/migration?account=${a.id}`); await page.getByRole("heading", { name: a.service_name }).first().waitFor(); return a; };
const counter = async (label) => Number(await page.getByTestId(`counter-${label}`).textContent());
// Server-side counters refetch a moment after an optimistic update; wait until they settle on the expected value.
const settled = async (label, expected) => { await page.waitForFunction(([l, v]) => Number(document.querySelector(`[data-testid="counter-${l}"]`)?.textContent) === v, [label, expected], { timeout: 5000 }).catch(() => {}); return counter(label); };
const statCard = async (label) => { await page.waitForFunction((l) => { const c = [...document.querySelectorAll("section")].find((e) => e.textContent?.includes(l) && e.querySelector("p.text-3xl")); return !!c; }, label); return page.locator("section", { hasText: label }).locator("p.text-3xl").first().textContent(); };
const shot = (n) => page.screenshot({ path: `${SHOTS}/${n}.png`, fullPage: true });

// 0. Initial queue: PayPal once (two sender domains grouped), marketing-only left out
let google = await open("google.com");
check("queue shows PayPal exactly once", (await page.getByTestId("queue-PayPal").count()) === 1);
check("queue names both PayPal addresses", /paypal\.de \+ paypal\.com|paypal\.com \+ paypal\.de/.test(await page.getByTestId("queue-PayPal").textContent()));
check("marketing-only service is not in the queue", (await page.getByTestId("queue-Promo Sender").count()) === 0);
const todo0 = await counter("To do");
await shot("01-initial");

// 1. Step 2, option 1: "My old number is set here"
await radio(/old number is set here/i).click();
await page.getByTestId("decision").waitFor();
check("option 1: PATCH sent and accepted (200)", patches.at(-1)?.status === 200 && /needs_update/.test(patches.at(-1).body), JSON.stringify(patches.at(-1)));
check("option 1: answer visibly selected", (await radio(/old number is set here/i).getAttribute("aria-checked")) === "true");
check("option 1: confirmation visible", /Saved: your old number is set here/.test(await page.getByTestId("decision").textContent()));
check("option 1: status badge says Needs phone number update", /Needs phone number update/.test(await page.getByTestId("status-badge").textContent()));
check("option 1: step 3 is highlighted as the next step", (await page.getByTestId("step-3").getAttribute("data-state")) === "current");
check("option 1: backend persisted needs_update", (await byDomain("google.com")).migration_status === "needs_update");
check("option 1: NOT marked updated (button disabled)", await page.getByRole("button", { name: "Mark as updated" }).isDisabled());
check("option 1: still in To do", (await counter("To do")) === todo0);
await shot("02-option1");
await page.reload();
await page.getByTestId("decision").waitFor();
check("option 1: survives a browser reload", (await radio(/old number is set here/i).getAttribute("aria-checked")) === "true");

// dashboard counters
await page.goto(`${WEB}/`);
await page.getByText("Need a number change").waitFor();
check("dashboard: 'Need a number change' = 1", (await statCard("Need a number change")) === "1");
await shot("03-dashboard-after-option1");

// 2. option 2 on Sparkasse: not linked -> Done, undo
let spar = await open("sparkasse.de");
const before2 = await counter("To do");
await radio(/not linked/i).click();
await page.getByTestId("quick-toast").waitFor();
check("option 2: backend persisted not_linked", (await byDomain("sparkasse.de")).migration_status === "not_linked");
check("option 2: notification says it was marked as not linked (v0.4.6)", /marked as not linked/.test(await page.getByTestId("quick-toast").textContent()));
check("option 2: To do count decreased", (await settled("To do", before2 - 1)) === before2 - 1);
check("option 2: Done tab shows it", /Done \(1\)/.test(await page.getByRole("tab", { name: /Done/ }).textContent()));
check("option 2: not counted as updated", (await counter("Updated")) === 0);
await shot("04-option2");
await page.getByTestId("quick-undo").click();
await page.waitForFunction(() => !document.querySelector('[data-testid="quick-undo"]'));
check("option 2: undo restores not_reviewed in the backend", (await byDomain("sparkasse.de")).migration_status === "not_reviewed");
check("option 2: undo puts it back in To do", (await settled("To do", before2)) === before2);

// 3. option 3 on WhatsApp: unable to verify
await open("whatsapp.com");
await radio(/can't check/i).click();
await page.getByTestId("decision").waitFor();
check("option 3: backend persisted unable_to_verify", (await byDomain("whatsapp.com")).migration_status === "unable_to_verify");
check("option 3: stays in To do and reachable", (await page.getByTestId("queue-WhatsApp").count()) === 1 && (await settled("To do", before2)) === before2);
check("option 3: not counted as migrated", (await counter("Updated")) === 0);
check("option 3: clear feedback shown", /not counted as migrated/.test(await page.getByTestId("decision").textContent()));
await page.reload();
check("option 3: survives reload", (await radio(/can't check/i).getAttribute("aria-checked")) === "true");

// 4. switching accounts keeps independent state
await page.getByTestId("queue-Google").click();
await page.getByRole("heading", { name: "Google" }).first().waitFor();
check("switching: Google still shows its own saved answer", (await radio(/old number is set here/i).getAttribute("aria-checked")) === "true");
await page.getByTestId("queue-Sparkasse").click();
await page.getByRole("heading", { name: "Sparkasse" }).first().waitFor();
check("switching: Sparkasse has no answer", (await radio(/old number is set here/i).getAttribute("aria-checked")) === "false" && (await page.getByTestId("decision").count()) === 0);

// 5. full workflow on Steam: set -> confirm works -> mark updated -> undo
await open("steampowered.com");
await radio(/old number is set here/i).click();
await page.getByTestId("decision").waitFor();
const mark = page.getByRole("button", { name: "Mark as updated" });
check("workflow: Mark as updated disabled before confirmation", await mark.isDisabled());
await page.getByRole("checkbox", { name: /confirmed it works/i }).check();
check("workflow: enabled after explicit confirmation", await mark.isEnabled());
await mark.click();
await page.getByText("Marked as updated").first().waitFor();
check("workflow: backend persisted updated", (await byDomain("steampowered.com")).migration_status === "updated");
check("workflow: Updated counter = 1", (await settled("Updated", 1)) === 1);
await shot("05-updated");
await page.goto(`${WEB}/`);
await page.getByText(/Reviewed \(\d+ of \d+\)/).waitFor();
const progress = await page.locator("section", { hasText: "Migration progress" }).first().innerText();
check("dashboard: progress distinguishes reviewed and updated", /Reviewed \(\d+ of \d+\)/.test(progress) && /Updated \(1 of/.test(progress), progress);
await shot("06-dashboard-progress");
await open("steampowered.com");
await page.getByTestId("decision").getByRole("button", { name: /undo/i }).click();
await page.waitForFunction(() => document.querySelector('[data-testid="status-badge"]')?.textContent?.includes("Needs phone number update"));
check("workflow: undo returns to Needs phone number update", (await byDomain("steampowered.com")).migration_status === "needs_update");

// 6. PayPal: one decision applies to the untouched sibling
await open("paypal.de").catch(async () => open("paypal.com"));
await radio(/old number is set here/i).click();
await page.getByTestId("decision").waitFor();
const rows = (await accounts()).accounts.filter((a) => a.domain.startsWith("paypal"));
check("paypal: both rows carry the decision, nothing merged", rows.length === 2 && rows.every((r) => r.migration_status === "needs_update"), JSON.stringify(rows.map((r) => r.migration_status)));
check("paypal: group note visible", (await page.getByTestId("group-note").count()) === 1);
await shot("07-paypal");

// 7. API failures are visible and recoverable
await open("sparkasse.de");
await page.route("**/api/accounts/*", (route) => route.request().method() === "PATCH" ? route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: { code: "internal_error", message: "Something went wrong on the server." } }) }) : route.continue());
await radio(/not linked/i).click();
await page.getByTestId("quick-error").waitFor();
check("error 500: actionable message, account stays open (v0.4.6)", /was not saved/.test(await page.getByTestId("quick-error").textContent()));
check("error 500: choice rolled back (nothing selected, backend unchanged)", (await radio(/not linked/i).getAttribute("aria-checked")) === "false" && (await byDomain("sparkasse.de")).migration_status === "not_reviewed");
await shot("08-error");
await page.unroute("**/api/accounts/*");
await page.route("**/api/accounts/*", (route) => route.request().method() === "PATCH" ? route.abort("failed") : route.continue());
await page.getByTestId("quick-error").getByRole("button", { name: "Try again" }).click();
await page.waitForFunction(() => /backend could not be reached/.test(document.querySelector('[data-testid="quick-error"]')?.textContent ?? ""));
check("blocked request: explained as unreachable/blocked", true);
await page.unroute("**/api/accounts/*");
await page.getByTestId("quick-error").getByRole("button", { name: "Try again" }).click();
await page.getByTestId("quick-undo").waitFor();
check("retry after recovery succeeds and persists", (await byDomain("sparkasse.de")).migration_status === "not_linked");
await page.getByTestId("quick-undo").click();
await page.waitForFunction(() => !document.querySelector('[data-testid="quick-undo"]'));

// 8. responsive layout
for (const [name, w, h] of [["tablet", 820, 1100], ["phone", 390, 844]]) {
  await page.setViewportSize({ width: w, height: h });
  await open("whatsapp.com");
  // The app scrolls inside <main>, so the page-level width alone would hide real overflow: check both.
  const overflow = await page.evaluate(() => Math.max(document.documentElement.scrollWidth - window.innerWidth, (document.querySelector("main")?.scrollWidth ?? 0) - (document.querySelector("main")?.clientWidth ?? 0)));
  check(`${name} (${w}px): no horizontal page overflow`, overflow <= 1, `overflow ${overflow}px`);
  await radio(/not linked/i).scrollIntoViewIfNeeded();
  await radio(/not linked/i).click();
  await page.getByTestId("decision").waitFor();
  check(`${name} (${w}px): step 2 button works and shows confirmation`, (await byDomain("whatsapp.com")).migration_status === "not_linked");
  await shot(`09-${name}`);
  await page.getByTestId("decision").getByRole("button", { name: /undo/i }).click();
  await page.waitForFunction(() => !document.querySelector('[data-testid="decision"]'));
}

// 9. The Accounts page uses the same PATCH calls (status dropdown, priority controls): they were blocked by CORS too.
await page.setViewportSize({ width: 1280, height: 900 });
await page.goto(`${WEB}/accounts`);
const sel = page.getByLabel("Migration status for Mystery Shop");
await sel.waitFor();
await sel.selectOption("updated");
await page.waitForFunction(async ([api]) => (await (await fetch(`${api}/api/accounts`)).json()).accounts.find((a) => a.domain === "mystery.example")?.migration_status === "updated", [API]);
check("accounts page: status dropdown saves through the browser", (await byDomain("mystery.example")).migration_status === "updated");
await sel.selectOption("not_reviewed");
await page.getByRole("button", { name: /Mystery Shop/ }).first().click();
await page.getByRole("button", { name: "Change priority" }).click();
await page.getByTestId("level-critical").click();
await page.getByRole("button", { name: "Save priority" }).click();
await page.waitForFunction(async ([api]) => (await (await fetch(`${api}/api/accounts`)).json()).accounts.find((a) => a.domain === "mystery.example")?.importance_override === "critical", [API]);
check("accounts page: 'Change priority' saves through the browser", (await byDomain("mystery.example")).importance_override === "critical");
await page.getByRole("button", { name: "Change priority" }).click();
await page.getByRole("button", { name: "Reset to automatic" }).click();
await page.getByRole("button", { name: "Save priority" }).click();
await page.waitForFunction(async ([api]) => (await (await fetch(`${api}/api/accounts`)).json()).accounts.find((a) => a.domain === "mystery.example")?.importance_override === null, [API]);
check("accounts page: priority override can be reset", (await byDomain("mystery.example")).importance_override === null);

for (const route of ["", "accounts", "scans"]) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${WEB}/${route}`);
  await page.getByRole("heading").first().waitFor();
  await page.waitForTimeout(500);
  const o = await page.evaluate(() => (document.querySelector("main")?.scrollWidth ?? 0) - (document.querySelector("main")?.clientWidth ?? 0));
  check(`phone (390px): /${route} has no horizontal overflow`, o <= 1, `overflow ${o}px`);
}
check("no failed network requests in the happy path", failures.filter((f) => !/ERR_FAILED/.test(f)).length === 0, failures.join("; "));
await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} browser checks passed`);
process.exit(failed.length ? 1 : 0);
