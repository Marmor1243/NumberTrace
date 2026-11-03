# NumberTrace

Find online accounts that may still be tied to an **old phone number**, so you can update the number before you lose access.

You enter the **old number you are replacing**. NumberTrace connects to your Gmail (read-only, via Google's official OAuth 2.0), searches your history for sign-up, verification and security emails, and tells you which services *may* still be tied to **that specific number**, so you can update them. Everything runs **locally on your PC**.

> **Evidence is historical and never proof of current settings.** An email shows what a service once sent, not what its account settings say today. Results are conservative and explained, with no confidence percentages.

| Level (UI label) | Meaning |
|---|---|
| **Exact old-number match** | An account email shows your *complete* old number (any equivalent format) |
| **Partial match** | A *masked* number whose visible digits are consistent with your old number. Many numbers can share an ending |
| **Phone-related** | An account email mentions SMS/phone security, but nothing ties it to your old number |
| **Account discovered** | The service sent account emails; nothing links your old number to it |
| **Different number seen** | An email showed a *different* number. **Not a match**, and it does not prove the account was migrated |

A different number is never a match, and a masked ending that contradicts your number is never "partial". Numbers in footers, hotlines, verification codes, dates, order ids or card endings are ignored. Newsletters don't count as accounts.

## Privacy & security design

- Google sign-in happens on Google's own page (Desktop-app OAuth, authorization code + PKCE, random `state`, loopback redirect). NumberTrace never sees your password.
- Only the `gmail.readonly` scope is requested: it cannot send, delete or modify mail.
- Tokens are stored **only** in `backend\.data\tokens.bin`, encrypted with **Windows DPAPI** (bound to your Windows user). They are never sent to the browser, never logged, never in SQLite.
- Email content is analysed in memory and discarded. Stored per finding: sender domain, subject (≤140 chars), date, evidence type, and at most the **last 2 digits** of a phone number. Full bodies and full phone numbers are never stored.
- Your phone number is stored **encrypted (DPAPI) in `backend\.data\phone.bin`**, never in SQLite, logs, error messages, or the browser. The API returns it only masked (`+49 •••••••••78`) and validation errors never echo what you typed.
- Nothing is uploaded anywhere; no AI services are used.
- The API binds to `127.0.0.1`. Requests with a foreign `Origin` (reads included) are refused, CORS allows only the frontend origin, state-changing requests need a custom header + allowed `Origin` (blocks other websites from poking the local API), and unknown `Host` headers are rejected.
- Email content is treated as untrusted: size caps, bounded regexes, and subjects are rendered as plain text.
- uvicorn access logging is off because the OAuth callback URL contains a one-time code.
- **Revoking access:** use *Disconnect* in the app (deletes local tokens and asks Google to revoke), or remove NumberTrace any time at <https://myaccount.google.com/permissions>.
- **Delete local data:** Settings → *Delete scan results* (keeps services you reviewed) or *Delete everything* (all data, phone numbers, Gmail connection).
- **Credential storage (internal, 1.0 preparation).** Gmail tokens and the phone number are stored exactly as above. A provider-neutral `SecretStore` (`backend/app/security`) is the foundation for credentials of future mailboxes: one encrypted file per secret under `backend.datamailbox-secrets`, separated by provider and an opaque mailbox id (never an email address), with "missing", "unreadable" and "unavailable" kept apart. It never stores plaintext: where no real encryption exists it refuses and reports *unavailable*. **Implemented: Windows DPAPI only.** macOS Keychain, Linux Secret Service, Android Keystore and iOS Keychain are not implemented and are not claimed. On a non-Windows system the older Gmail token file still falls back to owner-only file permissions without encryption (shown as `token_protection: file-permissions`); fixing that is a later, separate decision. `GET /api/mailboxes` lists the configured mailbox as metadata only (no tokens, no paths, no network request, read-only).

## Prerequisites (Windows 11)

- Python 3.12 (`winget install Python.Python.3.12 --scope user`) — open a **new** terminal afterwards
- Node.js 20+ and npm
- A Google account and a free Google Cloud project (see below)

## Setup (PowerShell)

```powershell
# 1. Backend
cd C:\Users\mnmor\Documents\NumberTrace\backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env          # optional; defaults work

# 2. Frontend
cd ..\frontend
npm install
```

(The commands call the venv's `python.exe` directly, so no PowerShell execution-policy change is needed.)

## Google Cloud setup (one time, ~10 minutes)

1. Go to <https://console.cloud.google.com/> and create a project, e.g. **NumberTrace**.
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **Google Auth Platform** (formerly *OAuth consent screen*) → **Get started**:
   - App name `NumberTrace`, your email as support/developer contact.
   - Audience: **External**.
4. **Data Access** → **Add or remove scopes** → add `https://www.googleapis.com/auth/gmail.readonly` → Save.
5. **Audience** → keep publishing status **Testing** → **Test users → Add users** → add the Gmail address you want to scan.
6. **Clients → Create client**:
   - Application type: **Desktop app**, name `NumberTrace Desktop` → **Create** → **Download JSON**.
7. Save the downloaded file as:

   ```
   C:\Users\mnmor\Documents\NumberTrace\backend\secrets\client_secret.json
   ```

   (This path is git-ignored. Never commit or share this file.)

Notes:
- Desktop clients accept any `http://127.0.0.1:<port>` redirect automatically — nothing to register. NumberTrace uses `http://127.0.0.1:8000/api/gmail/callback`.
- While the app is in **Testing**, Google shows an *"app isn't verified"* screen — click **Advanced → Go to NumberTrace (unsafe)**. It's your own app.
- In Testing mode Google **expires refresh tokens after 7 days**. NumberTrace then shows "Reconnect required"; just connect again.

## Run with one command (Windows launcher)

```powershell
.\nt            # from the project folder, no setup needed (same as .\bin\nt)
nt              # from ANY folder, after the one-time setup below
```

| Command | What it does |
|---|---|
| `nt` / `nt start` | Starts backend and frontend hidden in the background, waits until both really answer over HTTP, opens <http://localhost:5173>. Running it again starts nothing twice. `--no-browser` skips the browser. |
| `nt stop` | Stops only what `nt` started. A NumberTrace you started by hand, or any other Python/Node process, is never touched. |
| `nt restart` | Stop, then start and verify again. |
| `nt status` | Per server: URL, recorded PID, and whether it answers HTTP 200. Exit code 0 = both up. Cleans up stale records. |
| `nt logs [backend\|frontend] [-n 100]` | Tail of each server's stdout and stderr. |
| `nt help` (`--help`, `-h`) | Command reference. Also shown with an error for an unknown command. |

**One-time setup for the global `nt`** (changes only your *user* PATH; no profile, no execution policy, no admin):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-nt.ps1          # preview, changes nothing
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-nt.ps1 -Apply   # appends <repo>\bin to your user PATH
```

Open a new PowerShell window afterwards. A backup of your old PATH is written to `.nt\`. Undo with `-Uninstall -Apply`. Why a PATH folder instead of a profile function: with the default execution policy PowerShell refuses to run `.ps1` files, including your profile, whereas `bin\nt.cmd` runs the script with `-ExecutionPolicy Bypass` for that one process only.

**How it works.** `scripts\nt.ps1` starts each server through WMI (hidden, detached from your terminal, stdout/stderr redirected to files), so closing the terminal does not stop them. Every started process is recorded in `.nt\state.json` with its creation time; a PID is only acted on if that time still matches, so a recycled PID is never killed. A port held by an unrelated program is reported and nothing is started. If one server fails to start, whatever that command started is stopped again. The API is checked to listen on loopback only. Application data (`backend\.data`) is never read, written or deleted by the launcher.

**Logs and state** (gitignored, in `.nt\`): `backend.out.log`, `backend.err.log`, `frontend.out.log`, `frontend.err.log` (the previous run is kept as `*.prev`), `state.json`, `run-*.cmd` (the generated start scripts).

**Troubleshooting.** `nt status` first, then `nt logs`. *"port N is already in use by …"*: close that program or run `nt stop` if it is an old NumberTrace you started with `nt`; a NumberTrace started by hand shows as "started outside nt" and is deliberately left alone. *"node_modules is missing"*: `cd frontend; npm.cmd install`. *"Python virtual environment not found"*: see Setup. A stale record after a crash or reboot is cleared automatically by `nt status`/`nt start`. Tests: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test-launcher.ps1` (uses alternate ports 8770/5190 and a temporary data folder) and `scripts\test-installer.ps1` (uses a throwaway registry key).

## Run manually (two terminals)

Each part starts independently.

```powershell
# Terminal 1 — API on http://127.0.0.1:8000
cd C:\Users\mnmor\Documents\NumberTrace\backend
.\.venv\Scripts\python.exe -m app
```

```powershell
# Terminal 2 — UI on http://localhost:5173
cd C:\Users\mnmor\Documents\NumberTrace\frontend
npm run dev
```

Open <http://localhost:5173>. The dashboard always shows the next step:

1. **Phone number** → enter your old number (Germany default; `0176…`, `+49176…`, `0049176…` all work). It is shown masked afterwards; edit or remove it any time.
2. **Gmail** → *Connect Gmail* → approve on Google's page → *Verify Gmail API*. (Existing connections keep working after the upgrade.)
3. **Scans** → pick a mode and start (see below).
4. **Accounts** → review each service, set its status, add notes, open the service's official settings page when one is available.

## Running a scan

On **Scans** (the *Mailbox coverage* panel at the top shows what is already known):

| Mode | What it covers |
|---|---|
| **Quick** | A small sample (default 25 emails) of search results. A test, not a scan of the mailbox |
| **Historical** | Emails that Gmail's German + English account-keyword searches return, for the last **12 months**, **3 years** or **all history** |
| **Deep** | Historical **plus sender-based searches** (`noreply`/`no-reply` senders, account-style senders, Gmail's *Updates* tab) |
| **Comprehensive** (checkbox on Historical/Deep) | **Every message** in scope: all headers are read, **every** account email is opened in full, **no** per-sender or message cap, and emails earlier scans only judged from headers are re-opened. Slower; needs an explicit confirmation. Can be cancelled and resumed |

**Keyword-based scans are not mailbox scans.** Quick/Historical/Deep only examine messages the Gmail searches return (in one real mailbox: 1,892 of 6,767 messages). Only *Comprehensive* looks at the rest. Even then a message is opened in full only if its sender/subject/snippet looks account-related (newsletters are excluded), so mail with no recognisable account wording can still be missed.

**Which mail is in scope:** inbox, archived mail ("All Mail") and any label. **Not in scope:** Spam, Trash, Drafts, Chats and mail you sent yourself. All dates are covered unless you pick 12 months / 3 years.

**How a scan works:** Gmail searches are paged to the very last page; every message id is deduplicated; each new message's headers + snippet are checked once; account-like messages are opened in full (normal scans: max 10 per sender domain, 15 in deep; comprehensive: all), analysed in memory and discarded. Requests are rate-limited and retried with exponential backoff and jitter. Messages that still cannot be read get a second, gentler attempt at the end of the scan; if that fails they go on a **retry list** that every later scan (even a Quick one) works through first. They are never marked as analysed. Cancelling keeps all results, and anything not fully analysed is queued, so **resuming = running the scan again** (the *Resume* button in the history does exactly that). Emails analysed earlier are not downloaded again.

### Reading the scan statistics

Each row of **Scan history** expands to explain exactly what happened:

| Number | Meaning |
|---|---|
| **Unique emails found** | Distinct message ids Gmail returned. This is the real count of candidates |
| **Search hits (with overlap)** | Sum over all searches. One email matching three searches counts three times, so this is *larger* than the unique count (3,031 vs 1,892 in a real deep scan) |
| **Gmail's rough estimate** | Gmail's own `resultSizeEstimate`. It is often far off (e.g. 261 for a search with 1,761 results), shown only as "about", never used as a count |
| **Mailbox total** | Gmail's count of *all* messages, including Spam and Trash. Not the number of scannable or candidate messages |
| **New emails examined / Reused** | Headers read in this scan / already analysed in earlier scans (not downloaded again) |
| **Analysed in full text / Judged from headers only** | Account emails opened in full / account emails only judged by sender+subject (per-sender limit; comprehensive scans re-open these) |
| **Skipped by the message cap** | Found but not examined because of the configured cap. Counted, never lost |
| **Could not read / Waiting for retry** | Messages that failed after retries and are queued for the next scan |
| **New / updated services, total after** | Services created by this scan / existing services that received new evidence / all services afterwards. Reused emails are not re-counted, so a rescan can show "0 new" |

The numbers always add up: **unique found = reused + examined + unreadable + skipped**. A scan ends as **Completed** (clean), **Completed with warnings** (e.g. unreadable messages remain, the cap stopped it, or some emails were judged from headers only), **Cancelled** or **Failed**. Only a clean comprehensive scan claims every message in scope was covered.

### Running a genuinely comprehensive scan
1. **Scans** → *Historical* or *Deep* → period *All history* → tick **Comprehensive** → read the estimate → tick the confirmation → **Start**.
2. It runs in the background (check *Mailbox coverage* for an estimate; roughly 20 headers per second). **Cancel** any time and **Resume** later without re-downloading.
3. When it ends, expand its row in the history: it should read *Completed* with no warnings. If it says *Completed with warnings*, the notes tell you what is left (usually a few unreadable emails that the next scan retries).

## How findings are classified (v0.3.1)

Each email gets two independent labels, then a migration relevance:

| | Values |
|---|---|
| **Number match** | Exact · Strong partial (4+ visible ending digits) · Weak partial (1-3 digits) · Different number · Phone mentioned, no match · None |
| **Association context** | Security / SMS 2FA · Account recovery · Profile phone number · Registration · Order / reservation contact · Business contact · Unknown |
| **Relevance** | High · Medium · Low · Not relevant |

Contexts come from *phrases* ("phone number was added", "two-step verification … by SMS", "recovery phone"), never from isolated words, so a product called "Handy Stativ" or an "SMS offers" footer is not evidence. An exact number in an order or reservation email is shown as **Exact + Order/reservation contact → Low relevance**, because it is usually a one-off contact detail. A service's headline is its most relevant email, so a real security email is kept even if the service also sends order mail. Unknown contexts are treated conservatively.

**Your feedback** (Relevant / Not relevant / Incorrect classification / Unsure) is stored locally, survives rescans and is reversible by clicking it again. It only changes your own ranking; nothing is trained or sent anywhere.

**Older findings** were stored before contexts existed. They are marked *Needs re-analysis*, capped below High relevance, and re-read by your next scan. Nothing is silently reclassified, and statuses/notes are never touched.

**Re-analyze service (v0.3.2).** Open a service marked *Needs re-analysis* and click **Re-analyze service**. Only the Gmail messages behind its stale findings are read again (read-only, by stored message id; no mailbox scan), classified with the current rules and updated in place. The flag disappears only for messages that were re-read successfully; deleted or unreadable messages keep their old finding and flag. Statuses, notes and your feedback are never touched, no message body is stored, and updates are transactional per batch. *Re-analyze all stale findings* (Accounts banner) runs the same job for every service, with progress and Cancel in the top bar. One job runs at a time, and not while a scan is running.

## Scans run in the backend

A scan is a backend job. Navigating between pages, refreshing or closing the browser does not affect it; only **Cancel** or a real failure stops it. A bar at the top of every page shows the running scan. Each running scan writes a heartbeat; if the backend dies, the scan is shown as *Failed (interrupted)* once the heartbeat is stale (never as Completed or Running), partial results are kept, and running the scan again continues.

## Migration assistant (v0.4)

Open **Migration** in the sidebar. It shows your accounts as a prioritised queue and walks you through each one: open the service, check whether your old number is set, replace it, confirm the new number works, then mark it updated. NumberTrace never signs in, never changes a number and never asks for passwords or codes; **only you** set an account to "updated".

**Priority (importance) is separate from phone evidence.** It comes from a data-driven registry (`backend/app/data/service_registry.json`: categories such as email, banking, payments, identity -> Critical; messaging, social, shopping, work, telecom -> High; gaming, subscriptions -> Medium). Rules then adjust it and always explain why: marketing-only senders and one-off reservation/order contacts are Low, unknown services get conservative defaults (Medium only if they sent registration/verification/security mail), long-inactive non-critical services drop to Low. A critical account (a bank) is Critical even with no phone evidence, and an exact number in a reservation does not make a restaurant important. **You can override** any priority ("Mark important" / "Mark unimportant" / back to automatic) and mark "This is my account"; both are stored locally and survive scans, re-analysis and classifier upgrades.

**The required queue** excludes marketing-only services unless you confirm the account. The dashboard reports *reviewed* (you looked at it) separately from *updated* (you changed the number).

**Guidance** lives in `backend/app/data/guides.json` (Google, Apple, Microsoft, WhatsApp, PayPal, Amazon, Instagram, TikTok, Discord, GitHub, Steam, Kleinanzeigen, plus generic and generic-banking). Each guide is labelled verified (steps and an official help article located on the vendor's own domain, with the date) or unverified. Unverified guides have **no links at all**; links must be https URLs on the vendor's own domains (checked when the data loads and by tests). Menu names change, so always trust what the service shows you. To add a service, add its domain to the registry and, optionally, a guide.

**Re-analysis diagnostics:** if findings stay marked "Needs re-analysis", each one records why (no longer in Gmail, read failed with the Gmail error code, analysis error with the exception class, not reached because of a cancel, or unexplained). A job is "completed" only if nothing is left stale, and one bounded retry round recovers transient Gmail failures.

**Faster review (v0.4.6).** On the Migration page, every open account in the list has a compact **Not linked** button (marks it *Old number is not linked*, which means Done, with no confirmation dialog), and choosing *Old number is not linked* in the wizard does the same. Only after the backend confirmed the save, the next open account in list order is shown (the preceding one if it was the last; a completion card when none is left). A failed save keeps the account selected, shows the error with *Try again* and never skips it. A notification "X marked as not linked" offers **Undo** (also with `U`), which puts back exactly the previous status of that account (and of vendor rows the same decision moved), keeps notes, priority and evidence, and refuses to overwrite a change you made since. Undo is one atomic, idempotent request (`POST /api/accounts/undo-status`): it either restores every affected row or none, a retry after a lost answer reports the rows as already restored instead of a conflict, and only a row that really holds a different status now is reported as changed and left alone. Shortcuts: **N** = Old number is not linked (save, then next), **S** = Skip to the next open account (navigation only, changes nothing), **J** / **K** = next / previous account in list order, **U** = Undo the last quick action. They are ignored while typing, with Ctrl/Cmd/Alt, while a dialog or the priority popover is open, and holding a key never repeats a decision. The progress card shows reviewed (updated, not linked, no longer used) of all accounts and how many are still open; a vendor with several rows counts once, and skipping or opening an account never counts. No new API and no database change; *Needs phone number update* still continues in the wizard and *Mark as updated* still needs your confirmation that the new number works.

**Priority slider (v0.4.5).** *Change priority* (Migration wizard and Accounts page, one shared editor) opens a small popover with a four-position slider: Low, Medium, High, Critical, or *Reset to automatic*. Nothing is stored until *Save priority*; Cancel, Escape or a click outside discard the draft, and the screen only says "Priority saved" after the backend confirmed it. The interface shows whether a priority is automatic (rule-based) or set by you, and what automatic would be while you have an override. A manual priority is never changed by scans or re-analysis. For vendors with several rows (PayPal) the editor offers to apply the priority to the other rows that still have the same setting; a row you decided separately is never overwritten and is named after saving. No database change: the override column always held all four levels (the old "Mark important" / "Mark unimportant" buttons simply wrote Critical and Low), so existing decisions keep their level.

**Privacy-relay attribution and phone-linking evidence (v0.4.4).** Mail forwarded by Apple Private Relay carries the relay's domain (`privaterelay.appleid.com`), which used to create a bogus "Appleid" service. The relay is now treated as a technical sender: the real service is taken from the encoded original sender in the relay address and must not be contradicted by the sender name (a display name alone never decides anything; unclear mail stays unattributed instead of being guessed). Evidence details show the resolved service, the technical relay domain, the sender name and why. Wording such as "Telefonnummer erfolgreich angegeben und verifiziert", "Nummer endet auf 99" or "Phone number added to your account" now counts as an account phone number being stored; a two-digit ending is kept as a *weak* partial match, never upgraded. A row left over from before (e.g. "Appleid") offers **Check which service these emails belong to**: it re-reads only that service's stored emails (read-only, no scan), shows what would move, and moves them only after you confirm. Existing statuses, notes and priorities are never copied or overwritten, and an emptied service is hidden (restorable), not deleted. Database schema 7 adds one column (`findings.meta`), with an automatic backup.

**One navigation action per account (v0.4.3).** In an expanded account, *Back to migration* appears only on the account you opened from Migration (URL has both `account` and `from`); every other account offers *Open in migration wizard*. A `from` without an `account` is ignored, and opening Accounts from the sidebar never shows a way back.

**Analyzed emails from Migration (v0.4.2).** In the wizard, *View analyzed emails* opens `/accounts?account=<id>&from=<id>` (stable service ids): the account is highlighted and expanded, scrolled into view, and a *Back to migration* link restores your wizard selection and your pending "new number works" tick. A vendor with several sender domains (for example `paypal.de` + `paypal.com`) shows the evidence of all its rows, each email labelled with its domain; the database rows stay separate. Opening this view uses stored findings only and never contacts Gmail. The wizard also has a collapsible preview of the latest findings. Unknown or malformed ids show a message instead of failing, and your Accounts filters persist for the tab.

**Browser tests.** `npm run e2e` (in `frontend/`) seeds a throwaway synthetic database, starts an isolated backend (port 8766) and frontend (5188), runs the real-Chrome suites (layout at 1440/1280/768/390 px, the Migration wizard, deep links, grouped evidence) and tears everything down. It never touches ports 8000/5173 or `backend/.data`. See `frontend/e2e/README.md`.

## Migration tracker

Each service has a status: *Not reviewed · Needs phone number update · Successfully updated · Old number not linked · Unable to verify · No longer using this account*, plus notes. Decisions are saved in SQLite and **survive rescans and restarts**. You can add services manually and remove wrong ones (removed services stay hidden after rescans; restore any time). "Open account settings" appears only for a few hand-verified official pages (`backend/app/services/known_services.py`); NumberTrace never guesses URLs and never changes anything on a third-party service. Changing your old number removes number-dependent matches and marks the rest for re-checking; your decisions are kept.

## Backups (preparation for 1.0 database changes)

Before any future change to the database structure, take a backup. The tool never chooses a folder for you and never touches your data on its own; nothing in the app calls it yet.

```powershell
nt stop                                   # recommended: a stopped app cannot change files while they are copied
backend\.venv\Scripts\python.exe -m app.backup create --data-dir backend\.data --backup-dir "$env:USERPROFILE\NumberTrace-backups"
backend\.venv\Scripts\python.exe -m app.backup verify "$env:USERPROFILE\NumberTrace-backups\numbertrace-backup-<timestamp>-<id>"
```

- **What is saved:** a consistent copy of the database made with SQLite's own backup function (safe even while the app runs, and in WAL mode), plus `tokens.bin`, `phone.bin` and `mailbox-secrets\` copied **byte for byte, never decrypted**. The manifest holds only file names, sizes, hashes and row counts, no content.
- **What is refused:** a missing or corrupted database, a scan that is actively running, a backup folder inside the data folder or inside a Git work tree, an existing backup folder (nothing is ever overwritten), and a backup during which an encrypted file keeps changing. A backup is built as `...partial` and renamed only when complete, so an interrupted run never leaves something that looks like a backup.
- **Keep backups private:** they contain your encrypted credentials and your email-derived evidence. Keep them under your own user profile (not in the repository, not in a shared or cloud-synced folder you do not control). On Windows, access rights are inherited from the parent folder; the tool cannot tighten them for you.
- **Restoring** (the tool restores into a NEW, empty folder and never overwrites the current data):
  1. `nt stop`
  2. `python -m app.backup verify <backup folder>` must say OK
  3. `python -m app.backup restore <backup folder> --target backend\.data-restored`
  4. rename `backend\.data` to `backend\.data-before-restore` and `backend\.data-restored` to `backend\.data`
  5. `nt start`; keep the old folder until you are sure everything is right.
- Encrypted files only work for the Windows user that created them (DPAPI): restore on the same Windows account.

## Mailbox-aware database (schema 8): prepared, NOT active

The code for a database that can hold several mailboxes is implemented and tested, but **your installation stays on schema 7**. Normal startup never migrates to schema 8, on any database: the production target (`LATEST_VERSION`) is still 7, and schema 8 can only be reached through `init_db(path, target_version=8)`, which refuses unless the environment variable `NUMBERTRACE_ALLOW_SCHEMA8_MIGRATION=disposable-database-only` is set **and** the file is outside the application's data folder.

- **What it changes (when it is eventually authorized):** a `mailboxes` table (your existing Gmail becomes `gmail/default`), `mailbox_id` on services, findings and scans, and "one service per vendor **per mailbox**". Your service ids, statuses, notes, priorities, confirmations, feedback, evidence and scan history are carried over unchanged, and existing Gmail message ids stay exactly as they are.
- **Separate mailboxes stay separate:** the same vendor in two mailboxes is two records. Vendor groups, status and priority changes, Quick Review, Undo, re-attribution and cleanup only ever act inside one mailbox. Nothing is merged automatically.
- **Rehearse on a copy first.** The rehearsal tool never touches its source, never overwrites files and writes a report with counts only:

```powershell
backend\.venv\Scripts\python.exe -m app.rehearsal --source <a COPY of the database, e.g. from a verified backup> --report "$env:USERPROFILE\NumberTrace-backups\rehearsal-report.json" --rollback-drill
```

It refuses a source inside the data folder, a source with a pending journal, anything that is not a clean schema 7, and an existing output file. Take a verified backup first (see Backups above).

## Controlled migration to schema 8 (prepared, never automatic)

Moving a real installation from schema 7 to schema 8 is a **separate, deliberate procedure** with its own commands. Nothing in the app or in `nt start` / `nt restart` can run it, and the environment variable used for disposable test databases is deliberately ignored by it. Until you decide to run it, your installation stays on schema 7.

All commands take explicit paths. The real data folder is only touched with `--production`, and `apply` additionally needs the typed phrase `MIGRATE-MY-REAL-DATA-TO-SCHEMA-8`. Output is limited to check names, counts, hashes and short messages: no email text, notes, tokens, phone numbers or domain names.

1. **Stop NumberTrace** (`nt stop`) and make sure nothing else uses the database.
2. **Back up and verify** (the backup must live outside the data folder and outside the repository):
   `python -m app.backup create --data-dir backend\.data --backup-dir "$env:USERPROFILE\NumberTrace-backups"` then `python -m app.backup verify <that backup>`.
3. **Rehearse on a disposable copy made from that verified backup** (never from the live database; the backup stays unchanged):
   `python -m app.schema_migration rehearse --backup <backup> --report "$env:USERPROFILE\NumberTrace-backups\rehearsal.json"`. It migrates a temporary copy, compares every decision and record with the original, injects a failure at each step to prove rollback and retry, and writes a counts-only report.
4. **Preflight** (read-only): `python -m app.schema_migration preflight --data-dir backend\.data --backup <backup> --production`. It checks that the app is stopped (port, `nt` records, journals, write activity), that the database is a healthy schema 7 (integrity, foreign keys, no running scan, migration constraints), that there is enough free space, and that the backup is fully verified, holds identical encrypted files and **exactly the same data as the live database**. On success it prints a **plan code** that is bound to that exact state.
5. **Migrate**: `python -m app.schema_migration apply --data-dir backend\.data --backup <backup> --plan <code> --production --confirm MIGRATE-MY-REAL-DATA-TO-SCHEMA-8`. It repeats the preflight, takes an exclusive lock, confirms under the lock that nothing changed, migrates and verifies inside one transaction (any error or interruption rolls back completely), then compares the result with the backup and writes an audit record next to your backups.
6. **Check**: `python -m app.schema_migration verify --data-dir backend\.data --backup <backup> --smoke --production`. The smoke test works on a temporary copy and exercises the accounts API, the Migration Wizard statuses, Quick Review and the atomic Undo. Then `nt start`.

**If anything goes wrong**, the database is either unchanged (every refusal and rollback says so) or you restore the verified backup: `nt stop`, `python -m app.backup restore <backup> --target backend\.data-restored`, rename `backend\.data` to `backend\.data-before-migration` and `backend\.data-restored` to `backend\.data`, `nt start`. Nothing in this procedure ever deletes or overwrites a backup.

**Keep backups private.** They contain your encrypted credentials and your email-derived evidence. The credential files stay encrypted (they only work for your Windows user) but the database does not. Keep backups under your user profile, never inside the repository or a cloud-synced folder; no tool here uploads or commits anything. Windows access rights of a new folder are inherited from its parent and the tools cannot tighten them: choose a parent that only you can read.

## Upgrading

Start the app as usual. On first start the database is **migrated automatically** after a backup copy is saved next to it (`numbertrace.db.bak-v0` / `.bak-v2`). Nothing is deleted: scan history, tokens, phone number, services, statuses and notes carry over. v0.3 adds coverage columns to the scan history (older scans show what they recorded) and a retry list.

Matching rules improved in v0.3 (e.g. `0176/1234567`, `…`-masked numbers, "Endziffern 78", "Mobilnummer", "Bestätigungscode an …"), so results cached under the old rules are marked *Waiting for re-analysis*. **The next scan re-checks them**: nothing is lost in the meantime and nothing is re-scanned automatically.

Run `pip install -r requirements.txt` once if you are upgrading from v0.1.

## Tests and checks

```powershell
cd C:\Users\mnmor\Documents\NumberTrace\backend
.\.venv\Scripts\python.exe -m pytest

cd ..\frontend
npm test             # frontend unit tests (vitest)
npm run build        # typecheck + production build
```

Backend tests (~270) cover phone parsing and masking, old-number matching (exact, partial, mismatching suffixes, footers, codes, dates, hostile input, and the **DFB false-positive regression**), the Gmail client (pagination, retries, backoff, quota), the scan engine (overlapping searches, unreliable Gmail estimates, pagination, caps, comprehensive mode and cache reprocessing, retries and the failure ledger, cancel/resume, memory), database migration from v0.1 and v0.2 databases, the migration tracker, the API flows, and security/privacy (no phone numbers or tokens in logs/responses/disk, local-only access, hostile email content). They use HTTP-level fakes for Google; the app itself never uses mock data.

## Project layout

```
backend/
  app/
    api/         HTTP routers (system, gmail, scans, accounts)
    gmail/       oauth.py, tokens.py (DPAPI), session.py (refresh), client.py, messages.py
    analysis/    classifier.py, matching.py, phone.py, explain.py, domains.py, models.py   (pure logic, no I/O)
    phone/       numbers.py (phonenumbers), store.py (DPAPI-encrypted)
    services/    scan_service.py (engine), repository.py (SQLite), views.py, known_services.py
    config.py db.py context.py main.py
  tests/
  secrets/       <- put client_secret.json here (git-ignored)
  .data/         <- SQLite, encrypted tokens + phone numbers, DB backups (git-ignored)
frontend/        React + TypeScript + Vite + Tailwind
  src/pages      Dashboard, Phone, Accounts, Gmail, Scans, Settings
```

## Configuration

Optional `backend\.env` (see `.env.example`): `NUMBERTRACE_PORT`, `NUMBERTRACE_FRONTEND_URL`, `NUMBERTRACE_DATA_DIR`, `NUMBERTRACE_GOOGLE_CLIENT_SECRETS_FILE`. If you change the API port, also set `VITE_API_BASE_URL` in `frontend\.env`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Gmail page: "OAuth client not configured" | Complete the Google Cloud setup; the file must be a **Desktop app** client |
| "Gmail API is not enabled" | Enable the Gmail API in the same Google Cloud project, wait a minute, retry |
| Google error `access_denied` / "app not verified" | Add your address under **Test users** |
| "Reconnect required" after a week | Expected in Testing mode (7-day refresh tokens). Reconnect |
| `py` not found | Open a new terminal after installing Python, or use the full path to `python.exe` |
| Port in use | Set `NUMBERTRACE_PORT` (and `VITE_API_BASE_URL`) |

## Known limitations (v0.3)

- Keyword scans (Quick/Historical/Deep) only examine what Gmail's searches return. Use **Comprehensive** to read the headers of every message. Even then a message is opened in full only if its sender/subject/snippet looks account-related.
- Services that never mailed you, or whose emails you deleted, are invisible. Most services don't print your number in emails at all, so most results will be *Account discovered* or *Phone-related*.
- Normal scans open at most 10 (deep: 15) emails per sender domain in full; the rest are judged from headers (flagged *Judged from headers only* and re-opened by a comprehensive scan).
- The `From` header is unauthenticated and can be spoofed; sender domains are a hint, not proof.
- Rules cover English and German phrasing; other languages are mostly classified as "discovered".
- Gmail's estimates and "mailbox total" are Gmail's own numbers; the total includes Spam and Trash.
- "Open message in Gmail" links are best-effort. Gmail only. Windows is the supported platform for encrypted storage.
