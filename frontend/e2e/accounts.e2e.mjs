// Real-browser test of the Accounts page layout and the Migration -> Accounts evidence navigation (Chrome, headless).
// Runs against an ISOLATED test instance seeded by e2e/seed_accounts.py (synthetic data). Refuses the default ports.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";

const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
const SHOTS = process.env.E2E_SHOTS ?? "e2e-shots";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  -> ${detail}`}`); };
const accounts = async () => (await (await fetch(`${API}/api/accounts`)).json()).accounts;
const snapshot = async () => JSON.stringify((await accounts()).map((a) => [a.id, a.migration_status, a.notes, a.importance_override, a.confirmed, a.evidence.map((e) => e.feedback)]));

const VIEWPORTS = [["desktop", 1440, 900], ["laptop", 1280, 800], ["tablet", 768, 1024], ["mobile", 390, 844]];
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const before = await snapshot();
const all = await accounts();
check("test data has 100+ services", all.length >= 100, `${all.length}`);
const paypalRep = all.find((a) => a.domain.startsWith("paypal") && a.in_queue);
const paypalRows = all.filter((a) => a.domain.startsWith("paypal"));

for (const [name, w, h] of VIEWPORTS) {
  const context = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await context.newPage();
  const tag = `${name} ${w}x${h}`;
  await page.goto(`${WEB}/accounts`);
  await page.getByRole("heading", { name: "Accounts" }).waitFor();
  await page.locator('[data-testid="account-row"]').first().waitFor();

  const m = await page.evaluate(() => {
    const names = [...document.querySelectorAll('[data-testid="account-name"]')];
    const bad = names.filter((n) => !n.textContent?.trim() || n.clientWidth < 100 || n.getBoundingClientRect().right > window.innerWidth + 1).map((n) => `${n.textContent?.slice(0, 25)} (${n.clientWidth}px)`);
    const card = document.querySelector('[data-testid="filters"]').closest("section").getBoundingClientRect();
    const controls = [...document.querySelectorAll('[data-testid="filters"] select, [data-testid="search"]')];
    const outside = controls.filter((c) => { const r = c.getBoundingClientRect(); return r.left < card.left - 1 || r.right > card.right + 1; }).length;
    const widths = controls.map((c) => Math.round(c.getBoundingClientRect().width));
    const main = document.querySelector("main");
    return { rows: names.length, bad, outside, search: document.querySelector('[data-testid="search"]').getBoundingClientRect().width, minControl: Math.min(...widths),
      overflow: Math.max(main.scrollWidth - main.clientWidth, document.documentElement.scrollWidth - window.innerWidth) };
  });
  check(`${tag}: all ${m.rows} service names are readable`, m.bad.length === 0, m.bad.slice(0, 5).join("; "));
  check(`${tag}: search field keeps a useful width (${Math.round(m.search)}px)`, m.search >= 220, `${m.search}`);
  check(`${tag}: every filter control keeps a readable width (min ${m.minControl}px)`, m.minControl >= 160, `${m.minControl}`);
  check(`${tag}: filter controls stay inside their container`, m.outside === 0, `${m.outside} outside`);
  check(`${tag}: no horizontal overflow`, m.overflow <= 1, `${m.overflow}px`);
  await page.screenshot({ path: `${SHOTS}/accounts-${name}.png` });

  // status dropdown usable (synthetic data; restored afterwards)
  const target = all.find((a) => a.service_name === "Service 005");
  const sel = page.getByLabel(`Migration status for ${target.service_name}`);
  await sel.scrollIntoViewIfNeeded();
  await sel.selectOption("unable_to_verify");
  await page.waitForFunction(async ([api, id]) => (await (await fetch(`${api}/api/accounts`)).json()).accounts.find((a) => a.id === id).migration_status === "unable_to_verify", [API, target.id]);
  check(`${tag}: status dropdown is usable`, true);
  await sel.selectOption(target.migration_status);
  await page.waitForFunction(async ([api, id, s]) => (await (await fetch(`${api}/api/accounts`)).json()).accounts.find((a) => a.id === id).migration_status === s, [API, target.id, target.migration_status]);

  // filtering and sorting
  const search = page.getByTestId("search");
  await search.fill("PayPal");
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="account-row"]').length === 2);
  check(`${tag}: search narrows to the two PayPal rows`, true);
  await search.fill("");
  await page.getByLabel("Priority filter").selectOption("critical");
  const prios = await page.evaluate(() => [...document.querySelectorAll('[data-testid="account-row"]')].map((r) => r.textContent?.includes("Critical priority")));
  check(`${tag}: priority filter shows only critical accounts`, prios.length > 0 && prios.every(Boolean), `${prios.length} rows`);
  await page.getByLabel("Priority filter").selectOption("all");
  await page.getByLabel("Sort by").selectOption("alpha");
  const names = await page.evaluate(() => [...document.querySelectorAll('[data-testid="account-name"]')].slice(0, 12).map((n) => n.textContent.toLowerCase()));
  check(`${tag}: alphabetical sort works`, JSON.stringify(names) === JSON.stringify([...names].sort((a, b) => a.localeCompare(b))), names.join("|"));
  await page.getByRole("button", { name: "Clear filters" }).click();

  // expanded evidence is readable (long name, many badges)
  const longRow = page.locator('[data-testid="account-row"]', { hasText: "Gesellschaft für Zahlungsdienste" }).first();
  await longRow.scrollIntoViewIfNeeded();
  await longRow.getByRole("button", { name: /^Show details for/ }).click();
  await longRow.getByTestId("evidence-item").first().waitFor();
  const ev = await longRow.evaluate((r) => { const i = r.querySelector('[data-testid="evidence-item"]').getBoundingClientRect(); const main = document.querySelector("main"); return { w: i.width, overflow: main.scrollWidth - main.clientWidth }; });
  check(`${tag}: expanded evidence is readable and does not overflow`, ev.w >= 250 && ev.overflow <= 1, JSON.stringify(ev));
  await page.screenshot({ path: `${SHOTS}/accounts-expanded-${name}.png` });
  await context.close();
}

// Migration -> Accounts deep link, grouped vendor, refresh, return navigation
for (const [name, w, h] of [VIEWPORTS[1], VIEWPORTS[3]]) {
  const context = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await context.newPage();
  const tag = `${name} ${w}x${h}`;
  await page.goto(`${WEB}/migration?account=${paypalRep.id}`);
  await page.getByRole("heading", { name: "PayPal" }).first().waitFor();
  await page.getByRole("checkbox", { name: /confirmed it works/i }).check(); // a pending decision that must survive the trip
  await page.getByRole("button", { name: /show latest findings/i }).click();
  const previewDomains = await page.getByTestId("evidence-preview").locator('[data-testid="evidence-domain"]').allTextContents();
  check(`${tag}: wizard preview names the domain of each finding`, previewDomains.length > 0 && previewDomains.every((d) => d.startsWith("paypal.")), previewDomains.join(","));
  await page.screenshot({ path: `${SHOTS}/migration-preview-${name}.png` });

  await page.getByTestId("view-emails").click();
  await page.waitForURL(new RegExp(`/accounts\\?account=${paypalRep.id}&from=${paypalRep.id}`));
  const row = page.locator(`[data-account-id="${paypalRep.id}"]`);
  await row.getByTestId("evidence-item").first().waitFor();
  check(`${tag}: deep link opens the correct account`, (await row.getAttribute("data-focused")) === "true" && /PayPal/.test(await row.getByTestId("account-name").textContent()));
  check(`${tag}: the account is expanded automatically`, (await row.getByTestId("evidence-item").count()) > 0);
  await page.waitForTimeout(900); // let the smooth scroll finish
  const pos = await row.evaluate((r) => { const b = r.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, vh: window.innerHeight }; });
  check(`${tag}: the selected account is scrolled into view`, pos.top >= -2 && pos.top < pos.vh * 0.6, JSON.stringify(pos));
  check(`${tag}: the selected account is visually highlighted`, (await row.evaluate((r) => getComputedStyle(r).boxShadow)) !== "none");
  const domains = await row.locator('[data-testid="evidence-domain"]').allTextContents();
  const stored = paypalRows.flatMap((a) => a.evidence.map((e) => e.message_id));
  const shown = await row.getByTestId("evidence-item").count();
  check(`${tag}: grouped vendor shows evidence from every PayPal domain`, domains.includes("paypal.de") && domains.includes("paypal.com"), domains.join(","));
  check(`${tag}: nothing lost or duplicated (${shown} shown, ${new Set(stored).size} stored)`, shown === new Set(stored).size, `${shown} vs ${new Set(stored).size}`);
  check(`${tag}: Back to migration is clearly visible`, await page.getByTestId("focus-banner").getByRole("link", { name: /back to migration/i }).isVisible());
  await page.screenshot({ path: `${SHOTS}/deeplink-${name}.png` });

  // one contextual action per expanded account (v0.4.3)
  const ctx = (r) => r.getByRole("link", { name: /back to migration|open in migration wizard/i }).allTextContents();
  const originCtx = await ctx(row);
  check(`${tag}: the originating account shows only "Back to migration"`, originCtx.length === 1 && /back to migration/i.test(originCtx[0]), originCtx.join("|"));
  const otherRow = page.locator('[data-testid="account-row"]', { hasText: "Amazon" }).first();
  const otherId = await otherRow.getAttribute("data-account-id");
  await otherRow.scrollIntoViewIfNeeded();
  await otherRow.getByRole("button", { name: /^Show details for/ }).click();
  await otherRow.getByTestId("evidence-item").first().waitFor();
  const otherCtx = await ctx(otherRow);
  check(`${tag}: another account opened after the deep link shows only "Open in Migration Wizard"`, otherCtx.length === 1 && /open in migration wizard/i.test(otherCtx[0]), otherCtx.join("|"));
  check(`${tag}: the originating account keeps its single action while another is open`, (await ctx(row)).length === 1);
  await otherRow.getByRole("link", { name: /open in migration wizard/i }).click();
  await page.waitForURL(new RegExp(`/migration\\?account=${otherId}$`));
  await page.getByRole("heading", { name: "Amazon" }).first().waitFor();
  check(`${tag}: "Open in Migration Wizard" selects exactly that account`, true);
  await page.goBack();
  await page.waitForURL(new RegExp(`/accounts\\?account=${paypalRep.id}&from=${paypalRep.id}`));
  await row.getByTestId("evidence-item").first().waitFor();
  check(`${tag}: browser Back returns to the deep link with the same single action`, (await ctx(row)).length === 1 && /back to migration/i.test((await ctx(row))[0]));
  await page.goForward();
  await page.waitForURL(new RegExp(`/migration\\?account=${otherId}$`));
  await page.goBack();
  await row.getByTestId("evidence-item").first().waitFor();

  await page.reload();
  await page.locator(`[data-account-id="${paypalRep.id}"]`).getByTestId("evidence-item").first().waitFor();
  check(`${tag}: browser refresh keeps the deep link working`, (await page.locator(`[data-account-id="${paypalRep.id}"]`).getAttribute("data-focused")) === "true");
  check(`${tag}: after a refresh the originating account still shows one action`, (await ctx(page.locator(`[data-account-id="${paypalRep.id}"]`))).length === 1);

  // sidebar navigation to Accounts drops the Migration context
  await page.goto(`${WEB}/accounts`);
  await page.locator('[data-testid="account-row"]').first().waitFor();
  const plain = page.locator('[data-testid="account-row"]', { hasText: "Amazon" }).first();
  await plain.getByRole("button", { name: /^Show details for/ }).click();
  await plain.getByTestId("evidence-item").first().waitFor();
  const plainCtx = await ctx(plain);
  check(`${tag}: opening Accounts normally shows only "Open in Migration Wizard" and no banner`, plainCtx.length === 1 && /open in migration wizard/i.test(plainCtx[0]) && (await page.getByTestId("focus-banner").count()) === 0, plainCtx.join("|"));
  await page.goto(`${WEB}/accounts?account=${paypalRep.id}&from=${paypalRep.id}`);
  await page.locator(`[data-account-id="${paypalRep.id}"]`).getByTestId("evidence-item").first().waitFor();

  await page.getByTestId("focus-banner").getByRole("link", { name: /back to migration/i }).click();
  await page.waitForURL(new RegExp(`/migration\\?account=${paypalRep.id}`));
  await page.getByRole("heading", { name: "PayPal" }).first().waitFor();
  check(`${tag}: returning restores the selected service in the wizard`, true);
  check(`${tag}: the pending "new number works" tick is restored`, await page.getByRole("checkbox", { name: /confirmed it works/i }).isChecked());
  await page.getByRole("checkbox", { name: /confirmed it works/i }).uncheck();

  // invalid ids
  await page.goto(`${WEB}/accounts?account=999999&from=${paypalRep.id}`);
  await page.getByText("That service could not be found").waitFor();
  check(`${tag}: an unknown service id is handled gracefully`, (await page.locator('[data-testid="account-row"]').count()) > 0);
  await page.goto(`${WEB}/accounts?account=not-a-number`);
  await page.locator('[data-testid="account-row"]').first().waitFor();
  check(`${tag}: a malformed id is ignored`, (await page.getByTestId("focus-banner").count()) === 0);

  // mobile functional: direct link also works from a fresh page
  const other = all.find((a) => a.service_name === "Amazon");
  await page.goto(`${WEB}/accounts?account=${other.id}`);
  await page.locator(`[data-account-id="${other.id}"]`).getByTestId("evidence-item").first().waitFor();
  check(`${tag}: direct navigation to an account's details works`, (await page.locator(`[data-account-id="${other.id}"]`).getAttribute("data-focused")) === "true");
  await context.close();
}

// v0.4.4: privacy-relay attribution transparency and the correction flow (UI in real Chrome).
// The Gmail-dependent API answers are mocked at the network layer (this suite never contacts Gmail); the real logic behind
// them is covered by the backend tests with a Gmail test double.
const vintedRow = all.find((a) => a.domain === "vinted.de");
const appleidRow = all.find((a) => a.domain === "appleid.com");
const appleRow = all.find((a) => a.domain === "apple.com");
check("relay test data: Vinted, the legacy Appleid row and genuine Apple are three separate services", !!vintedRow && !!appleidRow && !!appleRow && new Set([vintedRow.id, appleidRow.id, appleRow.id]).size === 3);
const cors = { "access-control-allow-origin": new URL(WEB).origin, "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,PATCH,PUT,DELETE,OPTIONS", "content-type": "application/json" };
const PLAN = (applied = null) => ({
  service: { id: appleidRow.id, domain: "appleid.com", service_name: "Appleid", status: "not_reviewed", has_notes: false, emails: 1 },
  items: [{ message_id: "m", subject: "Telefonnummer erfolgreich angegeben und verifiziert", sent_at: null, outcome: "moves", to_domain: "vinted.de", to_name: "Vinted" }],
  moves: 1, stays: 0, unresolved: 0, unreadable: 0, truncated: false,
  targets: [{ domain: "vinted.de", service_name: "Vinted", exists: true, incoming: 1, id: vintedRow.id, status: "needs_update", has_notes: true, dismissed: false }],
  conflicts: ["Vinted already exists with your own decisions (status “needs update”, notes). They are kept exactly as they are."],
  source_after: { remaining: 0, will_hide: true, has_decisions: false }, requires_confirmation: true, applied,
});
for (const [name, w, h] of [VIEWPORTS[1], VIEWPORTS[3]]) {
  const context = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await context.newPage();
  const tag = `${name} ${w}x${h}`;
  const posted = [];
  await page.route("**/api/gmail/status", (r) => r.request().method() === "OPTIONS" ? r.fulfill({ status: 204, headers: cors }) : r.fulfill({ status: 200, headers: cors, body: JSON.stringify({ oauth_configured: true, config_error: null, connected: true, needs_reauth: false, email: "test@example.com", connected_at: null, scope: "", token_protection: "file-permissions" }) }));
  await page.route(`**/api/accounts/${appleidRow.id}/attribution`, async (r) => {
    if (r.request().method() === "OPTIONS") return r.fulfill({ status: 204, headers: cors });
    const body = r.request().postDataJSON();
    posted.push(body);
    return r.fulfill({ status: 200, headers: cors, body: JSON.stringify(PLAN(body.confirm ? { moved: 1, created: [], source_hidden: true } : null)) });
  });

  await page.goto(`${WEB}/accounts?account=${vintedRow.id}`);
  const vr = page.locator(`[data-account-id="${vintedRow.id}"]`);
  await vr.getByTestId("evidence-item").first().waitFor();
  const note = vr.getByTestId("attribution");
  check(`${tag}: Vinted evidence names the resolved service`, (await note.getByTestId("attribution-service").textContent()) === "vinted.de");
  check(`${tag}: it names Apple Private Relay as a technical domain, not an account`, /Apple Private Relay \(privaterelay\.appleid\.com\).*not an account/.test(await note.getByTestId("attribution-via").textContent()));
  check(`${tag}: it explains why this service was chosen`, /both point to vinted\.de/.test(await note.getByTestId("attribution-reason").textContent()));
  const itemText = await vr.getByTestId("evidence-item").first().textContent();
  check(`${tag}: weak partial match, persistent account phone and SMS security are shown, with the limitation`, /Weak partial match/.test(itemText) && /SMS security mentioned/.test(itemText) && /last 2 digits/.test(itemText), itemText.slice(0, 200));
  check(`${tag}: no email address is displayed`, !/@/.test(await note.textContent()));
  check(`${tag}: attribution box fits the screen`, (await page.evaluate(() => { const m = document.querySelector("main"); return m.scrollWidth - m.clientWidth; })) <= 1);
  await page.screenshot({ path: `${SHOTS}/relay-vinted-${name}.png` });

  await page.goto(`${WEB}/accounts?account=${appleRow.id}`);
  await page.locator(`[data-account-id="${appleRow.id}"]`).getByTestId("evidence-item").first().waitFor();
  check(`${tag}: genuine Apple has no correction panel`, (await page.locator(`[data-account-id="${appleRow.id}"]`).getByTestId("attribution-check").count()) === 0);

  await page.goto(`${WEB}/accounts?account=${appleidRow.id}`);
  const ar = page.locator(`[data-account-id="${appleidRow.id}"]`);
  const panel = ar.getByTestId("attribution-check");
  await panel.waitFor();
  check(`${tag}: the legacy Appleid row explains that it is a relay's technical address`, /technical address of Apple Private Relay/.test(await panel.textContent()));
  check(`${tag}: opening the details contacts nothing`, posted.length === 0);
  await panel.getByRole("button", { name: /check which service/i }).click();
  const plan = ar.getByTestId("attribution-plan");
  await plan.waitFor();
  check(`${tag}: the plan names the target, the existing status and that nothing is duplicated`, /Vinted \(vinted\.de\)/.test(await plan.textContent()) && /no duplicate is created/.test(await plan.textContent()) && /Needs phone number update/.test(await plan.textContent()));
  check(`${tag}: your decisions are explained, nothing is moved yet`, /already exists with your own decisions/.test(await plan.getByTestId("attribution-conflicts").textContent()) && posted.length === 1 && posted[0].confirm === false);
  await page.screenshot({ path: `${SHOTS}/relay-plan-${name}.png` });
  await plan.getByRole("button", { name: /^Move 1 email/ }).click();
  await ar.getByText("Correction applied").waitFor();
  check(`${tag}: confirming sends exactly the confirmed plan`, posted.length === 2 && posted[1].confirm === true && posted[1].expect_moves === 1, JSON.stringify(posted));
  await context.close();
}

const after = await snapshot();
check("migration progress, notes, priorities, confirmations and feedback are unchanged by all of this navigation", before === after);
await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} browser checks passed`);
process.exit(failed.length ? 1 : 0);
