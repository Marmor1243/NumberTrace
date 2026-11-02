// Diagnostic: traces where the opened account sits over time after a deep link (and what moves above it).
import { chromium } from "playwright-core";
const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const page = await (await browser.newContext({ viewport: { width: Number(process.env.W ?? 390), height: Number(process.env.H ?? 844) } })).newPage();
const rep = (await (await fetch(`${API}/api/accounts`)).json()).accounts.find((a) => a.domain.startsWith("paypal") && a.in_queue);
if (process.env.SPA) {
  // in-app navigation: start on the Migration page, scrolled down like a user reading the wizard
  await page.goto(`${WEB}/migration?account=${rep.id}`);
  await page.getByTestId("view-emails").waitFor();
  await page.evaluate(() => { document.querySelector("main").scrollTop = 400; });
  await page.getByTestId("view-emails").click();
} else {
  await page.goto(`${WEB}/accounts?account=${rep.id}&from=${rep.id}`);
}
for (let i = 0; i < 14; i++) {
  const s = await page.evaluate((id) => { const r = document.querySelector(`[data-account-id="${id}"]`); const main = document.querySelector("main");
    return { t: r ? Math.round(r.getBoundingClientRect().top) : null, scroll: Math.round(main.scrollTop), aboveH: r ? Math.round(r.getBoundingClientRect().top + main.scrollTop - main.getBoundingClientRect().top) : null }; }, rep.id);
  console.log(i * 150, JSON.stringify(s));
  await page.waitForTimeout(150);
}
await browser.close();
