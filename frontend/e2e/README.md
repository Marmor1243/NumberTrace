# Browser tests (real Chrome, headless)

**One command:** `npm run e2e` (from `frontend/`) does everything below automatically: seed, start isolated servers, run both suites, tear down.
Suites: `migration.e2e.mjs` (wizard, seed `seed_migration.py`) and `accounts.e2e.mjs` (109 services, four viewports, deep links, seed `seed_accounts.py`).

These drive the actual rendered app, which unit tests cannot: CORS preflights, layout overflow, real clicks.
They run against an **isolated test instance** with a **synthetic database**. They refuse to use ports 8000/5173 and never touch `backend/.data`.

```powershell
# 1. seed a throwaway database (the script refuses paths outside a scratch folder name containing "scratchpad")
#    or create your own with app.db.init_db + Repository.save_findings in a temp folder
# 2. start a test backend and frontend on other ports
cd backend;  $env:NUMBERTRACE_DATA_DIR="<temp dir>"; $env:NUMBERTRACE_PORT="8766"; $env:NUMBERTRACE_FRONTEND_URL="http://localhost:5188"; .\.venv\Scripts\python -m app
cd frontend; $env:VITE_API_BASE_URL="http://127.0.0.1:8766"; npx vite --port 5188 --strictPort
# 3. run the checks (Chrome is used from its default install path; set CHROME to override)
cd frontend; npm run e2e
```

`migration.e2e.mjs` clicks all three Step 2 answers, undo/correction, the full "mark as updated" workflow, account switching, the PayPal
grouping, 500/blocked-request errors, reload persistence, dashboard counters and phone/tablet layouts.
`repro.mjs` and `overflow.mjs` are small diagnostics (a single click with request logging; elements wider than the viewport).
