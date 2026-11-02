// Real-browser test of the v0.4.5 priority editor ("Change priority" slider) in Chrome, against an ISOLATED synthetic backend
// seeded by e2e/seed_accounts.py. Refuses the default ports. It restores every priority it changes.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";

const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
const SHOTS = process.env.E2E_SHOTS ?? "e2e-shots";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  -> ${detail}`}`); };
const data = async () => (await (await fetch(`${API}/api/accounts`)).json());
const accounts = async () => (await data()).accounts;
const byDomain = async (d) => (await accounts()).find((a) => a.domain === d);
const write = (id, body) => fetch(`${API}/api/accounts/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json", "X-NumberTrace": "1" }, body: JSON.stringify(body) });
const settled = (fn, tries = 40) => (async () => { for (let i = 0; i < tries; i++) { if (await fn()) return true; await new Promise((r) => setTimeout(r, 150)); } return false; })();
const overrides = async () => JSON.stringify((await accounts()).map((a) => [a.id, a.importance_override, a.migration_status, a.notes, a.confirmed]));
const LABEL = { low: "Low", medium: "Medium", high: "High", critical: "Critical" };

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const original = await overrides();
const all = await accounts();

// Pick a service with no override whose automatic level is not critical, so every level is a real change.
const target = all.find((a) => a.service_name === "Service 005");
const bere = all.find((a) => a.domain === "bere.example"); // seeded "low" override
const s003 = all.find((a) => a.domain === "service003.example"); // seeded "critical" override + confirmed
check("seed: existing Critical and Low overrides are present", bere.importance_override === "low" && s003.importance_override === "critical");

const openEditor = async (page, name) => {
  await page.goto(`${WEB}/accounts?account=${name.id}`);
  const row = page.locator(`[data-account-id="${name.id}"]`);
  await row.getByRole("button", { name: "Change priority" }).waitFor();
  await row.getByRole("button", { name: "Change priority" }).click();
  await page.getByTestId("priority-popover").waitFor();
  return row;
};
const geometry = (page) => page.evaluate(() => {
  const p = document.querySelector('[data-testid="priority-popover"]').getBoundingClientRect();
  const m = document.querySelector("main");
  return { left: p.left, right: p.right, top: p.top, bottom: p.bottom, vw: window.innerWidth, vh: window.innerHeight, overflow: m.scrollWidth - m.clientWidth };
});
const valuetext = (page) => page.getByTestId("priority-slider").getAttribute("aria-valuetext");

for (const [name, w, h, touch] of [["desktop", 1440, 900, false], ["laptop", 1280, 800, false], ["tablet", 768, 1024, true], ["mobile", 390, 844, true]]) {
  const context = await browser.newContext({ viewport: { width: w, height: h }, hasTouch: touch });
  const page = await context.newPage();
  const tag = `${name} ${w}x${h}`;
  await openEditor(page, target);

  const g = await geometry(page);
  check(`${tag}: the popover opens fully inside the screen without horizontal overflow`, g.left >= 0 && g.right <= g.vw && g.overflow <= 1, JSON.stringify(g));
  await page.screenshot({ path: `${SHOTS}/priority-${name}-open.png` });
  const slider = page.getByTestId("priority-slider");
  check(`${tag}: the slider has exactly four snapped positions`, (await slider.getAttribute("min")) === "0" && (await slider.getAttribute("max")) === "3" && (await slider.getAttribute("step")) === "1");
  check(`${tag}: all four labels are shown`, (await page.getByTestId("priority-popover").locator('[data-testid^="level-"]').count()) === 4);
  check(`${tag}: the slider has focus when the popover opens`, await slider.evaluate((el) => el === document.activeElement));

  // keyboard
  await slider.press("End");
  check(`${tag}: End selects Critical (announced as set by you)`, (await valuetext(page)) === "Critical priority, set by you", await valuetext(page));
  await slider.press("Home");
  check(`${tag}: Home selects Low`, (await valuetext(page)) === "Low priority, set by you");
  await slider.press("ArrowRight");
  await slider.press("ArrowRight");
  check(`${tag}: arrow keys step one level at a time (High)`, (await valuetext(page)) === "High priority, set by you");
  check(`${tag}: nothing is saved while choosing`, (await byDomain(target.domain)).importance_override === target.importance_override);

  // pointer: click a label, and click the track (mouse; touch contexts tap)
  const pick = async (level) => touch ? page.getByTestId(`level-${level}`).tap() : page.getByTestId(`level-${level}`).click();
  for (const level of ["low", "medium", "high", "critical"]) {
    await pick(level);
    check(`${tag}: choosing ${LABEL[level]} with ${touch ? "touch" : "the mouse"} selects it`, (await valuetext(page)) === `${LABEL[level]} priority, set by you`, await valuetext(page));
  }
  const box = await slider.boundingBox();
  if (touch) await page.touchscreen.tap(box.x + 6, box.y + box.height / 2); else await page.mouse.click(box.x + 6, box.y + box.height / 2);
  check(`${tag}: pressing the left end of the track selects Low`, (await valuetext(page)) === "Low priority, set by you", await valuetext(page));

  // cancel paths leave everything unchanged
  await page.keyboard.press("Escape");
  await page.getByTestId("priority-popover").waitFor({ state: "detached" });
  check(`${tag}: Escape closes the popover without saving`, (await byDomain(target.domain)).importance_override === target.importance_override);
  const row = page.locator(`[data-account-id="${target.id}"]`);
  check(`${tag}: focus returns to the Change priority button`, await row.getByRole("button", { name: "Change priority" }).evaluate((el) => el === document.activeElement));
  await row.getByRole("button", { name: "Change priority" }).click();
  await pick("critical");
  await page.mouse.click(5, 5);
  await page.getByTestId("priority-popover").waitFor({ state: "detached" });
  await row.getByRole("button", { name: "Change priority" }).click();
  check(`${tag}: a click outside discards the draft`, (await valuetext(page)) !== "Critical priority, set by you" && (await byDomain(target.domain)).importance_override === target.importance_override, await valuetext(page));
  await page.getByRole("button", { name: "Cancel" }).click();
  check(`${tag}: Cancel leaves the priority unchanged`, (await byDomain(target.domain)).importance_override === target.importance_override);

  // save each level, survive a refresh
  for (const level of ["high", "medium", "critical", "low"]) {
    await row.getByRole("button", { name: "Change priority" }).click();
    await pick(level);
    await page.getByRole("button", { name: "Save priority" }).click();
    await page.getByTestId("priority-saved").waitFor();
    const saved = await byDomain(target.domain);
    check(`${tag}: saving ${LABEL[level]} persists it as a user decision`, saved.importance_override === level && saved.importance === level && saved.importance_source === "user", JSON.stringify([saved.importance_override, saved.importance]));
    check(`${tag}: the badge shows ${LABEL[level]}`, (await row.textContent()).includes(`${LABEL[level]} priority`));
  }
  await page.reload();
  const afterReload = page.locator(`[data-account-id="${target.id}"]`);
  await afterReload.getByRole("button", { name: "Change priority" }).waitFor();
  check(`${tag}: after a browser refresh the manual priority is still Low`, (await afterReload.textContent()).includes("Low priority") && (await byDomain(target.domain)).importance_override === "low");
  await page.screenshot({ path: `${SHOTS}/priority-${name}-saved.png` });

  // reset to automatic
  await afterReload.getByRole("button", { name: "Change priority" }).click();
  await page.getByRole("button", { name: /reset to automatic/i }).click();
  check(`${tag}: Reset to automatic shows the automatic level in the draft`, /automatic/.test(await valuetext(page)) && /Automatic/.test(await page.getByTestId("priority-mode").textContent()));
  check(`${tag}: ...but nothing is saved until Save`, (await byDomain(target.domain)).importance_override === "low");
  await page.getByRole("button", { name: "Save priority" }).click();
  await page.getByTestId("priority-saved").waitFor();
  const reset = await byDomain(target.domain);
  check(`${tag}: after saving, the override is gone and the rule-based priority is back`, reset.importance_override === null && reset.importance === target.importance && reset.importance_source !== "user", JSON.stringify([reset.importance_override, reset.importance, target.importance]));
  await context.close();
}

// Existing Critical / Low decisions show correctly
{
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  await openEditor(page, s003);
  check("existing 'important' (Critical) shows Critical, set by you", (await valuetext(page)) === "Critical priority, set by you");
  await page.keyboard.press("Escape");
  await openEditor(page, bere);
  check("existing 'unimportant' (Low) shows Low, set by you", (await valuetext(page)) === "Low priority, set by you");
  await context.close();
}

// Migration wizard: reorder keeps the selected account, scroll position and wizard progress
for (const [name, w, h] of [["laptop", 1280, 800], ["mobile", 390, 844]]) {
  const context = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await context.newPage();
  const tag = `${name} ${w}x${h}`;
  const queue = (await accounts()).filter((a) => a.queue_position).sort((a, b) => a.queue_position - b.queue_position);
  const mover = queue.find((a) => a.importance === "low" && !a.importance_override && a.queue_position > 20) ?? queue.at(-1);
  const before = (await accounts()).find((x) => x.id === mover.id);
  const criticalBefore = (await data()).summary.queue.critical_remaining;
  await page.goto(`${WEB}/migration?account=${mover.id}`);
  await page.getByRole("heading", { name: mover.service_name }).first().waitFor();
  // Where the control the user just used is ON SCREEN. A new priority reorders the queue above it (a low account joins the visible
  // list) and can change the wizard's own text, so the raw scrollTop is expected to change; what must not change is where the
  // user's control sits under their finger.
  const top = () => page.evaluate(() => document.querySelector('[data-testid="change-priority"]').getBoundingClientRect().top);
  await page.getByRole("button", { name: "Change priority" }).click();
  const geo = await geometry(page);
  check(`${tag}: wizard popover fits the screen`, geo.left >= 0 && geo.right <= geo.vw && geo.overflow <= 1, JSON.stringify(geo));
  await page.screenshot({ path: `${SHOTS}/priority-wizard-${name}.png` });
  await page.getByTestId("level-critical").click();
  await page.getByRole("button", { name: "Save priority" }).click();
  const scrolled = await top(); // measured after the test's own clicks have brought the controls into view
  await page.getByTestId("priority-saved").waitFor();
  await page.waitForTimeout(600); // let the refetch, reordering and re-render settle
  check(`${tag}: the selected account stays selected after reordering`, page.url().includes(`account=${mover.id}`) && (await page.getByRole("heading", { name: mover.service_name }).first().isVisible()));
  const now = await accounts();
  const moved = now.find((a) => a.id === mover.id);
  check(`${tag}: its queue position improved`, moved.queue_position < before.queue_position, `${before.queue_position} -> ${moved.queue_position}`);
  check(`${tag}: the wizard does not jump on screen`, Math.abs((await top()) - scrolled) <= 2, `${scrolled} -> ${await top()}`);
  check(`${tag}: status, notes and confirmation are untouched`, moved.migration_status === before.migration_status && moved.notes === before.notes && moved.confirmed === before.confirmed);
  await page.goto(`${WEB}/`);
  await page.getByText("Critical left").first().waitFor();
  const expected = (await data()).summary.queue.critical_remaining;
  await page.waitForFunction(() => {
    const l = [...document.querySelectorAll("*")].find((e) => e.children.length === 0 && e.textContent === "Critical left");
    return /[0-9]/.test(l?.closest("section")?.textContent ?? ""); // the value appears once the summary has loaded
  });
  const statText = await page.evaluate(() => {
    const label = [...document.querySelectorAll("*")].find((e) => e.children.length === 0 && e.textContent === "Critical left");
    return label?.closest("section")?.textContent ?? "";
  });
  check(`${tag}: the dashboard shows the new Critical count (${criticalBefore} -> ${expected})`, expected === criticalBefore + 1 && Number(statText.match(/([0-9]+)/)?.[1]) === expected, statText);
  await write(mover.id, { importance: before.importance_override ?? "auto" }); // restore
  await context.close();
}

// Grouped vendor: PayPal
{
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  const de = await byDomain("paypal.de"), com = await byDomain("paypal.com");
  const rep = [de, com].find((a) => a.in_queue);
  const sib = rep === de ? com : de;
  await openEditor(page, rep);
  const box = page.getByTestId("priority-popover").getByRole("checkbox");
  check("PayPal: the vendor option is offered and on by default", await box.isChecked() && /never overwritten/.test(await page.getByTestId("priority-popover").textContent()));
  await page.getByTestId("level-medium").click();
  await page.getByRole("button", { name: "Save priority" }).click();
  await page.getByTestId("priority-saved").waitFor();
  const a = await byDomain("paypal.de"), b = await byDomain("paypal.com");
  check("PayPal: both rows of the vendor got the priority; unrelated accounts did not change", a.importance_override === "medium" && b.importance_override === "medium" && (await byDomain("google.com")).importance_override === null);

  // a sibling decided separately is not overwritten and the page says so
  await write(sib.id, { importance: "high" });
  await openEditor(page, rep);
  await page.getByTestId("level-low").click();
  await page.getByRole("button", { name: "Save priority" }).click();
  const note = await page.getByTestId("priority-saved").textContent();
  const s2 = await byDomain(sib.domain);
  check("PayPal: a sibling with its own priority is kept and named", s2.importance_override === "high" && note.includes(`${sib.domain} keeps its own priority (High)`), note);
  await write(rep.id, { importance: "auto" });
  await write(sib.id, { importance: "auto" });
  await context.close();
}

// A failed save: error shown, nothing changes, no "saved" state
{
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  const cors = { "access-control-allow-origin": new URL(WEB).origin, "access-control-allow-headers": "*", "access-control-allow-methods": "GET,POST,PATCH,PUT,DELETE,OPTIONS", "content-type": "application/json" };
  await page.route(`**/api/accounts/${target.id}`, (r) => r.request().method() === "PATCH"
    ? r.fulfill({ status: 500, headers: cors, body: JSON.stringify({ detail: { code: "internal_error", message: "Something went wrong on the server." } }) })
    : r.fallback());
  await openEditor(page, target);
  await page.getByTestId("level-critical").click();
  await page.getByRole("button", { name: "Save priority" }).click();
  await page.getByTestId("priority-error").waitFor();
  check("failed save: an error is shown, the editor stays open and nothing is marked saved", (await page.getByTestId("priority-saved").count()) === 0 && (await page.getByTestId("priority-popover").isVisible()));
  check("failed save: the stored priority is unchanged", (await byDomain(target.domain)).importance_override === null);
  await page.screenshot({ path: `${SHOTS}/priority-error.png` });
  await context.close();
}

// The server rejects invalid values
{
  const t = await byDomain(target.domain);
  const statuses = [];
  for (const bad of ["urgent", "Critical", "", "5", 3, ["high"], "none"]) statuses.push((await write(t.id, { importance: bad })).status);
  check("invalid priority values are rejected with 422", statuses.every((s) => s === 422), statuses.join(","));
  check("...and change nothing", (await byDomain(target.domain)).importance_override === null);
}

check("all priorities, statuses, notes and confirmations are back to how the test found them", (await overrides()) === original);
await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} browser checks passed`);
process.exit(failed.length ? 1 : 0);
