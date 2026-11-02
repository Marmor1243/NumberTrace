// Quick manual repro: clicks Step 2 on the Migration page of a TEST instance and prints what the browser really did.
// Usage: node e2e/repro.mjs   (needs the isolated test servers; see e2e/README.md)
import { chromium } from "playwright-core";

const WEB = process.env.E2E_WEB ?? "http://localhost:5188";
const API = process.env.E2E_API ?? "http://127.0.0.1:8766";
if (/:(8000|5173)\b/.test(WEB + API)) throw new Error("refusing to run against the default app ports");

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
const log = [];
page.on("console", (m) => m.type() === "error" && log.push(`console.error: ${m.text()}`));
page.on("requestfailed", (r) => log.push(`REQUEST FAILED ${r.method()} ${r.url()} :: ${r.failure()?.errorText}`));
page.on("response", (r) => r.url().includes("/api/accounts/") && log.push(`${r.request().method()} ${r.url()} -> ${r.status()}`));

const accounts = await (await fetch(`${API}/api/accounts`)).json();
const google = accounts.accounts.find((a) => a.domain === "google.com");
await page.goto(`${WEB}/migration?account=${google.id}`);
await page.getByRole("button", { name: "My old number is set here" }).click();
await page.waitForTimeout(1500);
console.log(log.join("\n") || "(no request or console error recorded)");
console.log("status after click (API):", (await (await fetch(`${API}/api/accounts`)).json()).accounts.find((a) => a.id === google.id).migration_status);
await page.screenshot({ path: process.env.SHOT ?? "repro.png", fullPage: true });
await browser.close();
