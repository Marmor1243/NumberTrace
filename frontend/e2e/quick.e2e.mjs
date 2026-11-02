// Real-Chrome test of the v0.4.6 quick review (list "Not linked", auto-advance, N/S/J/K/U shortcuts, undo, progress),
// against an ISOLATED synthetic backend seeded by e2e/seed_accounts.py. Refuses the default ports; never touches real data.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";

const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
const SHOTS = process.env.E2E_SHOTS ?? "e2e-shots";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = "") => { results.push(ok); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : `  -> ${detail}`}`); };
const accounts = async () => (await (await fetch(`${API}/api/accounts`)).json()).accounts;
const byId = async (id) => (await accounts()).find((a) => a.id === id);
const settled = async (fn, tries = 50) => { for (let i = 0; i < tries; i++) { if (await fn()) return true; await new Promise((r) => setTimeout(r, 120)); } return false; };
const PENDING = ["not_reviewed", "needs_update", "unable_to_verify"];

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });

for (const [name, w, h] of [["desktop", 1440, 900], ["mobile", 390, 844]]) {
  const ctx = await browser.newContext({ viewport: { width: w, height: h }, hasTouch: name === "mobile" });
  const page = await ctx.newPage();
  const tag = `${name} ${w}x${h}`;
  const title = () => page.locator('section:has([data-testid="status-badge"]) h2').first().innerText();
  const titleIs = async (t) => settled(async () => (await title().catch(() => "")) === t);
  const num = async (id) => Number(await page.getByTestId(id).innerText());
  const mainOverflow = () => page.evaluate(() => { const m = document.querySelector("main"); return m.scrollWidth - m.clientWidth; });

  await page.goto(`${WEB}/migration`);
  await page.getByTestId("progress").waitFor();
  const before = await accounts();
  const queue = before.filter((a) => a.queue_position !== null).sort((a, b) => a.queue_position - b.queue_position);
  const first = queue[0], second = queue[1];
  const pendingBefore = await num("progress-pending");
  const doneBefore = await num("progress-done");
  check(`${tag}: progress shows reviewed/open counts that match the stored data`, pendingBefore === queue.length, `${pendingBefore} vs ${queue.length}`);
  check(`${tag}: no horizontal overflow`, (await mainOverflow()) <= 1);
  await page.screenshot({ path: `${SHOTS}/quick-${name}-start.png` });

  // 1. the wizard starts on the first account; a list quick action on a LATER row leaves the selection logic intact
  check(`${tag}: the first pending account is selected`, await titleIs(first.service_name), await title());
  const third = queue[2];
  await page.getByTestId(`quick-${third.service_name}`).first().click();
  check(`${tag}: list "Not linked" saves exactly that account`, await settled(async () => (await byId(third.id)).migration_status === "not_linked"));
  check(`${tag}: only after saving, the next pending account is shown`, await titleIs(queue[3].service_name), await title());
  check(`${tag}: other accounts are untouched`, (await byId(first.id)).migration_status === first.migration_status && (await byId(second.id)).migration_status === second.migration_status);
  check(`${tag}: the undo notification is shown`, (await page.getByTestId("quick-toast").innerText()).includes("marked as not linked"));

  // 2. undo after auto-advance restores the account and selects it
  await page.getByTestId("quick-undo").click();
  check(`${tag}: undo restores the previous persisted status`, await settled(async () => (await byId(third.id)).migration_status === third.migration_status));
  check(`${tag}: the restored account is selected again`, await titleIs(third.service_name), await title());

  // 2b. grouped vendor: one decision, one atomic undo; a sibling decided separately is never touched
  const pp = (await accounts()).filter((a) => a.domain.startsWith("paypal"));
  const ppHead = pp.find((a) => a.in_queue);
  if (name === "desktop" && ppHead && PENDING.includes(ppHead.migration_status)) {
    const sibling = pp.find((a) => a.id !== ppHead.id);
    const snap = JSON.stringify(pp.map((a) => [a.id, a.migration_status, a.notes, a.importance_override]));
    await page.goto(`${WEB}/migration?account=${ppHead.id}`);
    await page.getByTestId("quick-PayPal").first().click();
    check(`${tag}: PayPal group decision saved`, await settled(async () => (await byId(ppHead.id)).migration_status === "not_linked"));
    check(`${tag}: a vendor row decided separately is not overwritten`, (await byId(sibling.id)).migration_status === sibling.migration_status || sibling.migration_status === ppHead.migration_status);
    await page.getByTestId("quick-undo").click();
    await settled(async () => (await byId(ppHead.id)).migration_status === ppHead.migration_status);
    check(`${tag}: one undo restores status, notes and priority of every PayPal row`, JSON.stringify((await accounts()).filter((a) => a.domain.startsWith("paypal")).map((a) => [a.id, a.migration_status, a.notes, a.importance_override])) === snap);
    await page.goto(`${WEB}/migration`);
    await page.getByTestId("progress").waitFor();
  }

  // 3. keyboard: 10 consecutive accounts without touching the list
  await page.getByTestId("progress").click(); // focus somewhere neutral, not a text field
  await page.evaluate(() => document.activeElement?.blur?.());
  await page.goto(`${WEB}/migration?account=${first.id}`);
  await titleIs(first.service_name);
  const sel = () => new URL(page.url()).searchParams.get("account");
  const liveQueue = async () => (await accounts()).filter((a) => a.queue_position !== null).sort((a, b) => a.queue_position - b.queue_position);
  const worked = [];
  let advancedOk = true;
  for (let i = 0; i < 10; i++) {
    // the expected next account is derived from the live queue before each decision (a vendor sibling decided separately can join it)
    const order = await liveQueue();
    const cur = Number(sel());
    const at = order.findIndex((a) => a.id === cur);
    const next = order[at + 1] ?? order[at - 1];
    await page.keyboard.press("n");
    const changed = await settled(async () => sel() !== String(cur) && !PENDING.includes((await byId(cur)).migration_status), 60);
    worked.push(cur);
    if (!changed || at < 0 || !next || sel() !== String(next.id)) { advancedOk = false; check(`${tag}: step ${i + 1}: N saved and the next pending account in list order is shown`, false, `from=${cur} at=${at} selected=${sel()} expected=${next?.id} saved=${changed}`); break; }
  }
  const done = (await accounts()).filter((a) => worked.includes(a.id) && a.migration_status === "not_linked").length;
  check(`${tag}: 10 consecutive accounts completed with N in list order, no manual selection`, advancedOk && done === 10, `done=${done}`);
  const counts = async () => { const rows = (await accounts()).filter((a) => a.in_queue && !a.dismissed); const p = rows.filter((a) => PENDING.includes(a.migration_status)).length; return [rows.length - p, p]; };
  check(`${tag}: progress equals the stored counts (a grouped vendor counts once)`, await settled(async () => { const [d, p] = await counts(); return (await num("progress-done")) === d && (await num("progress-pending")) === p && d >= doneBefore + 9; }), `now ${await num("progress-done")}/${await num("progress-pending")} stored ${await counts()} before ${doneBefore}/${pendingBefore}`);
  check(`${tag}: the advanced selection is visible in the list`, await page.locator('[aria-current="true"]').first().isVisible());
  await page.screenshot({ path: `${SHOTS}/quick-${name}-after10.png` });

  // 4. S / J / K never change a status; typing is ignored
  const snapshot = JSON.stringify((await accounts()).map((a) => [a.id, a.migration_status]));
  const here = await title();
  await page.keyboard.press("s"); await page.waitForTimeout(150);
  const afterS = await title();
  await page.keyboard.press("j"); await page.waitForTimeout(150);
  await page.keyboard.press("k"); await page.waitForTimeout(150);
  check(`${tag}: S, J and K navigate and change no status`, afterS !== here && JSON.stringify((await accounts()).map((a) => [a.id, a.migration_status])) === snapshot);
  const notes = page.getByRole("textbox", { name: /notes/i });
  await notes.click();
  await page.keyboard.type("nnsjk");
  check(`${tag}: letters typed into Notes are text, not shortcuts`, (await notes.inputValue()) === "nnsjk" && JSON.stringify((await accounts()).map((a) => [a.id, a.migration_status])) === snapshot);
  await notes.fill(""); await notes.blur();

  // 5. undo with the keyboard restores the LAST action only
  const target = Number(new URL(page.url()).searchParams.get("account"));
  await page.keyboard.press("n");
  // wait for THIS save to finish (the selection moved on and the status is stored); an older toast must not be mistaken for it, and
  // pressing U while a save is running is ignored by design
  await settled(async () => Number(new URL(page.url()).searchParams.get("account")) !== target && !PENDING.includes((await byId(target)).migration_status));
  await page.keyboard.press("u");
  check(`${tag}: U undoes the last quick action`, await settled(async () => PENDING.includes((await byId(target)).migration_status)), "the account is still marked as done");
  const lastId = target;
  check(`${tag}: earlier completed accounts stay done`, (await accounts()).filter((a) => worked.includes(a.id) && a.migration_status === "not_linked").length === 10);
  void lastId;
  check(`${tag}: no horizontal overflow after the session`, (await mainOverflow()) <= 1);
  await ctx.close();
}

// restore nothing: the database is a throwaway synthetic copy that run-all deletes
await browser.close();
const bad = results.filter((r) => !r).length;
console.log(`\n${results.length - bad}/${results.length} quick-review checks passed`);
process.exit(bad ? 1 : 0);
