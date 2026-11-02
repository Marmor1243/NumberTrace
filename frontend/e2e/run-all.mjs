// One command for the browser tests: seeds a throwaway synthetic database, starts an ISOLATED backend (8766) and frontend (5188),
// runs both suites in real Chrome and tears everything down. It never uses ports 8000/5173 or backend/.data.
//   npm run e2e            (set E2E_SHOTS to keep screenshots somewhere specific, CHROME to use another browser)
import { spawn, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const ROOT = resolve(import.meta.dirname, "..", "..");
const PY = join(ROOT, "backend", ".venv", "Scripts", "python.exe");
const API_PORT = 8766, WEB_PORT = 5188;
const env = { ...process.env, E2E_API: `http://127.0.0.1:${API_PORT}`, E2E_WEB: `http://localhost:${WEB_PORT}`, E2E_SHOTS: process.env.E2E_SHOTS ?? join(tmpdir(), "numbertrace-e2e-shots") };
mkdirSync(env.E2E_SHOTS, { recursive: true });
const data = mkdtempSync(join(tmpdir(), "numbertrace-e2e-"));
const procs = [];
const stop = () => { for (const p of procs) spawnSync("taskkill", ["/pid", String(p.pid), "/T", "/F"], { stdio: "ignore" }); rmSync(data, { recursive: true, force: true }); };
process.on("exit", stop);

const up = async (url) => { for (let i = 0; i < 60; i++) { try { if ((await fetch(url)).ok) return; } catch { /* not up yet */ } await new Promise((r) => setTimeout(r, 500)); } throw new Error(`${url} did not start`); };
const run = (cmd, args, opts = {}) => spawnSync(cmd, args, { stdio: "inherit", env, cwd: join(ROOT, "frontend"), ...opts }).status;

procs.push(spawn("npx", ["vite", "--port", String(WEB_PORT), "--strictPort"], { cwd: join(ROOT, "frontend"), shell: true, stdio: "ignore", env: { ...env, VITE_API_BASE_URL: env.E2E_API } }));
await up(env.E2E_WEB);

let failed = 0;
const SUITES = [["seed_migration.py", "migration.e2e.mjs"], ["seed_accounts.py", "accounts.e2e.mjs"], ["seed_accounts.py", "priority.e2e.mjs"], ["seed_accounts.py", "quick.e2e.mjs"]];
for (const [seed, suite] of SUITES.filter(([, name]) => !process.env.E2E_ONLY || process.env.E2E_ONLY.split(",").includes(name))) {  // E2E_ONLY=quick.e2e.mjs runs a single suite
  // E2E_SCHEMA=8 seeds a disposable schema-8 database (explicit opt-in, temporary folder only); the default is the production schema 7.
  const seedEnv = process.env.E2E_SCHEMA === "8" ? { ...env, E2E_SCHEMA: "8", NUMBERTRACE_ALLOW_SCHEMA8_MIGRATION: "disposable-database-only" } : env;
  if (run(PY, [join("e2e", seed), data], { env: seedEnv }) !== 0) throw new Error("seeding failed");
  const backend = spawn(PY, ["-m", "app"], { cwd: join(ROOT, "backend"), stdio: "ignore", env: { ...env, NUMBERTRACE_DATA_DIR: data, NUMBERTRACE_PORT: String(API_PORT), NUMBERTRACE_FRONTEND_URL: env.E2E_WEB } });
  procs.push(backend);
  await up(`${env.E2E_API}/api/health`);
  console.log(`\n=== ${suite} ===`);
  failed += run("node", [join("e2e", suite)]) === 0 ? 0 : 1;
  spawnSync("taskkill", ["/pid", String(backend.pid), "/T", "/F"], { stdio: "ignore" });
  await new Promise((r) => setTimeout(r, 800));
}
console.log(`\nscreenshots: ${env.E2E_SHOTS}`);
process.exit(failed ? 1 : 0);
