// Used by scripts/test-launcher.ps1: opens the app in real Chrome and checks that the UI loaded and reports the backend online.
// Usage: node scripts/launcher-chrome-check.mjs <frontend url>     (read-only: it only loads pages)
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const { chromium } = createRequire(join(root, "frontend", "package.json"))("playwright-core");
const url = process.argv[2];
if (!url || /:(5173)\b/.test(url)) { console.error("pass the test frontend URL (not the default port)"); process.exit(2); }

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe", headless: true });
try {
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  await page.goto(url);
  const title = await page.title();
  await page.getByText(/Backend online/).first().waitFor({ timeout: 20000 });
  const footer = await page.getByText(/Backend online/).first().textContent();
  if (title !== "NumberTrace") throw new Error(`unexpected title: ${title}`);
  console.log(`ok: "${title}" - ${footer?.trim()}`);
} catch (e) {
  console.error(String(e));
  process.exitCode = 1;
} finally {
  await browser.close();
}
