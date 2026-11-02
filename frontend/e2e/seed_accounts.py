"""Seeds a SYNTHETIC database for the browser tests: 100+ services with long/short names, long domains, every status,
badge combinations, a grouped PayPal pair, marketing-only senders, notes, priority overrides and feedback.

Usage: python seed_accounts.py <empty target folder>
Refuses to write inside the real data folder (backend/.data) so a typo can never touch real migration progress.
"""

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.analysis.models import EmailKind, Finding  # noqa: E402
from app.analysis.models import EvidenceLevel as L  # noqa: E402
from app.db import init_db  # noqa: E402
from app.services.repository import Repository  # noqa: E402

target = Path(sys.argv[1]).resolve()
real = (ROOT / "backend" / ".data").resolve()
if real in (target, *target.parents):
    raise SystemExit("refusing to seed inside the real data folder")
target.mkdir(parents=True, exist_ok=True)
db = target / "numbertrace.db"
if db.exists():
    db.unlink()
init_db(db, target_version=int(os.environ.get("E2E_SCHEMA", "7")))  # E2E_SCHEMA=8: a disposable schema-8 database (opt-in)
repo = Repository(db)
scan = repo.create_scan("deep", "all", 10, True)
repo.finish_scan(scan, "completed")

n = 0


def mid() -> str:
    global n
    n += 1
    return f"{n:08x}"


def finding(domain, name, kind=EmailKind.REGISTRATION, level=L.DISCOVERED, ctx="registration", rule="account_email", subject="Welcome", detail=None, year=2026, hint=None):
    return Finding(mid(), domain, name, kind, level, rule, hint, detail, subject, datetime(year, 5, 1, tzinfo=UTC), ctx)


F: list[Finding] = []
# registry-known services (priorities come from the registry)
for domain, name in [("google.com", "Google"), ("sparkasse.de", "Sparkasse"), ("whatsapp.com", "WhatsApp"), ("steampowered.com", "Steam"),
                     ("amazon.de", "Amazon"), ("github.com", "GitHub"), ("instagram.com", "Instagram"), ("netflix.com", "Netflix")]:
    F.append(finding(domain, name))
# PayPal under two sender domains, with different evidence
F += [finding("paypal.com", "PayPal"), finding("paypal.de", "PayPal"),
      finding("paypal.de", "PayPal", EmailKind.VERIFICATION, ctx="security_2fa", subject="Ihr PayPal-Bestätigungscode"),
      finding("paypal.de", "PayPal", EmailKind.SECURITY, L.PARTIAL, "security_2fa", "partial_number_match", "Security alert", '{"suffix_digits": 4, "visible_digits": 4}', hint="last 4 digits match")]
# names from the user's screenshots + short and very long names
for domain, name in [("bere.example", "Bere"), ("eurowings.com", "Eurowings"), ("netease.com", "NetEase"), ("x.io", "X"), ("ab.de", "AB")]:
    F.append(finding(domain, name))
LONG = [
    ("kunden-portal.gesellschaft-fuer-zahlungsdienste-und-finanzdienstleistungen-europa.example-corporation-international.co.uk",
     "Gesellschaft für Zahlungsdienste und Finanzdienstleistungen Europa GmbH Online-Banking Kundenportal"),
    ("a-very-long-subdomain-name-that-never-ends.mail.example-organisation-with-a-long-name.org", "The International Association of Extremely Long Service Names"),
    ("supercalifragilisticexpialidocious-account-management-system.example", "Supercalifragilisticexpialidocious Account Management System Professional Edition"),
]
for domain, name in LONG:
    F.append(finding(domain, name))
    F.append(finding(domain, name, EmailKind.SECURITY, L.EXACT, "account_recovery", "exact_number_match", "Account recovery", None, hint="full number shown"))
# marketing-only senders
for i in range(6):
    F.append(finding(f"promo{i}.example", f"Promo Sender {i}", EmailKind.MARKETING, ctx="marketing", subject="20% off today"))
# phone related, exact, partial, transaction, no evidence: the bulk of 100 services
for i in range(85):
    d, name = f"service{i:03d}.example", f"Service {i:03d}" + (" with a considerably longer display name" if i % 7 == 0 else "")
    k = i % 7
    if k == 0:
        F.append(finding(d, name, EmailKind.SECURITY, L.EXACT, "security_2fa", "exact_number_match", "Security", None, hint="full number shown"))
    elif k == 1:
        F.append(finding(d, name, EmailKind.SECURITY, L.PARTIAL, "profile_phone", "partial_number_match", "Profile", '{"suffix_digits": 2}', hint="last 2 digits match"))
    elif k == 2:
        F.append(finding(d, name, EmailKind.SECURITY, L.PHONE_RELATED, "security_2fa", "phone_security_context", "Two-factor"))
    elif k == 3:
        F.append(finding(d, name, EmailKind.ACCOUNT_ACTIVITY, L.EXACT, "transaction", "exact_number_match", "Your reservation", None, hint="full number shown"))
    elif k == 4:
        F.append(finding(d, name, EmailKind.ACCOUNT_ACTIVITY, L.CONFLICTING, "security_2fa", "different_number_shown", "Security", None, hint="ends in 99"))
    else:
        F.append(finding(d, name))
    if i % 5 == 0:  # several emails
        F.append(finding(d, name, EmailKind.VERIFICATION, ctx="security_2fa", subject="Your verification code"))

# v0.4.4: Vinted mail that reached the user through Apple Private Relay. The new analysis files it under Vinted; the row
# "Appleid" is what the previous version stored (technical relay domain, no attribution info). Genuine Apple stays separate.
import json  # noqa: E402

relay_meta = json.dumps({"via": "apple_private_relay", "via_domain": "privaterelay.appleid.com", "display": "Vinted-Team", "origin": "vinted.de",
                         "signals": ["encoded_sender", "display_name"], "sms_security": True})
F.append(Finding(mid(), "vinted.de", "Vinted", EmailKind.ACCOUNT_ACTIVITY, L.PARTIAL, "partial_number_match", "last 2 digits match",
                 '{"suffix_digits": 2, "visible_digits": 2, "ambiguous": true}', "Telefonnummer erfolgreich angegeben und verifiziert",
                 datetime(2026, 7, 31, 12, 27, tzinfo=UTC), "profile_phone", relay_meta))
F.append(finding("appleid.com", "Appleid", EmailKind.ACCOUNT_ACTIVITY, ctx="security_2fa", rule="reanalysed_no_signal",
                 subject="Telefonnummer erfolgreich angegeben und verifiziert", year=2026))
F.append(finding("apple.com", "Apple", EmailKind.SECURITY, ctx="security_2fa", subject="Your Apple ID was used to sign in"))

repo.save_findings(scan, F)
services = {s["domain"]: s for s in repo.list_services()}

# user decisions
for domain, status in [("google.com", "updated"), ("sparkasse.de", "needs_update"), ("whatsapp.com", "not_linked"), ("steampowered.com", "unable_to_verify"),
                       ("github.com", "no_longer_used"), ("paypal.de", "needs_update"), ("service001.example", "updated"), ("service002.example", "needs_update")]:
    repo.update_service(services[domain]["id"], status)
repo.update_service(services["vinted.de"]["id"], "needs_update", notes="mein Vinted-Konto")
repo.update_service(services["amazon.de"]["id"], notes="Check Login & security, then Two-Step Verification. Code goes to the old SIM until Friday.")
repo.update_service(services["service003.example"]["id"], importance_override="critical", confirmed=True)
repo.update_service(services["bere.example"]["id"], importance_override="low")
repo.set_feedback(F[0].message_id, "relevant")
repo.set_feedback(F[2].message_id, "unsure")
print(f"seeded {len(services)} services into {db}")
