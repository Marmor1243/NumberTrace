// Lists elements wider than the viewport at phone width (the page scrolls inside <main>, so check there too).
import { chromium } from "playwright-core";
const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const page = await (await browser.newContext({ viewport: { width: Number(process.env.W ?? 390), height: 844 } })).newPage();
const a = (await (await fetch(`${API}/api/accounts`)).json()).accounts.find((x) => x.domain === (process.env.DOMAIN ?? "whatsapp.com"));
await page.goto(`${WEB}/${process.env.ROUTE ?? `migration?account=${a.id}`}`);
await page.getByRole("heading").first().waitFor();
await page.waitForTimeout(800);
const report = await page.evaluate(() => {
  const main = document.querySelector("main");
  const out = { viewport: window.innerWidth, doc: document.documentElement.scrollWidth, main: main ? [main.clientWidth, main.scrollWidth] : null, offenders: [] };
  for (const el of document.querySelectorAll("main *")) {
    const r = el.getBoundingClientRect();
    if (r.right > window.innerWidth + 1 || r.left < -1) out.offenders.push(`${el.tagName.toLowerCase()}.${String(el.className).slice(0, 60)} [${Math.round(r.left)}..${Math.round(r.right)}] "${(el.textContent ?? "").slice(0, 40)}"`);
  }
  out.offenders = out.offenders.slice(0, 12);
  return out;
});
console.log(JSON.stringify(report, null, 1));
await browser.close();
