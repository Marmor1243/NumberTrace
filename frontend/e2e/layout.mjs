// Diagnostic: measures the Accounts page layout at the four target viewports and saves screenshots.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";
const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
const SHOTS = process.env.E2E_SHOTS ?? "e2e-shots";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
mkdirSync(SHOTS, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
for (const [name, w, h] of [["desktop", 1440, 900], ["laptop", 1280, 800], ["tablet", 768, 1024], ["mobile", 390, 844]]) {
  const page = await (await browser.newContext({ viewport: { width: w, height: h } })).newPage();
  await page.goto(`${WEB}/accounts`);
  await page.getByRole("heading", { name: "Accounts" }).waitFor();
  await page.locator("ul.divide-y > li").first().waitFor();
  const m = await page.evaluate(() => {
    const rows = [...document.querySelectorAll("main ul.divide-y > li")];
    const names = rows.map((li) => li.querySelector("[data-name], p.truncate, p.font-medium"));
    const narrow = names.filter((p) => p && p.clientWidth < 90).map((p) => `${p.textContent?.slice(0, 30)} (${p.clientWidth}px)`);
    const clipped = names.filter((p) => p && p.scrollWidth > p.clientWidth + 1).length;
    const search = document.querySelector('input[placeholder^="Search"]');
    const main = document.querySelector("main");
    return { rows: rows.length, narrowNames: narrow.slice(0, 6), narrowCount: narrow.length, clippedNames: clipped, searchWidth: search?.getBoundingClientRect().width, mainOverflow: main.scrollWidth - main.clientWidth };
  });
  console.log(name, JSON.stringify(m));
  await page.screenshot({ path: `${SHOTS}/layout-${name}.png`, fullPage: false });
  await page.close();
}
await browser.close();
