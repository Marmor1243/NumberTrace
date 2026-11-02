"""Seeds a small SYNTHETIC database for e2e/migration.e2e.mjs. Refuses to write inside the real data folder (backend/.data)."""
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.analysis.models import EmailKind, EvidenceLevel as L, Finding  # noqa: E402
from app.db import init_db  # noqa: E402
from app.services.repository import Repository  # noqa: E402

target = Path(sys.argv[1]).resolve()
if (ROOT / "backend" / ".data").resolve() in (target, *target.parents):
    raise SystemExit("refusing to seed inside the real data folder")
target.mkdir(parents=True, exist_ok=True)
db = target / "numbertrace.db"
if db.exists():
    db.unlink()
init_db(db, target_version=int(os.environ.get("E2E_SCHEMA", "7")))  # E2E_SCHEMA=8: a disposable schema-8 database (opt-in)
repo = Repository(db)
sid = repo.create_scan("deep", "all", 10, True)
repo.finish_scan(sid, "completed")


def f(mid, domain, name, kind=EmailKind.REGISTRATION, ctx="registration", year=2026):
    return Finding(mid, domain, name, kind, L.DISCOVERED, "account_email", None, None, "synthetic subject", datetime(year, 5, 1, tzinfo=UTC), ctx)


repo.save_findings(sid, [
    f("a0000001", "google.com", "Google"), f("a0000002", "paypal.com", "PayPal"), f("a0000003", "paypal.de", "PayPal"),
    f("a0000004", "sparkasse.de", "Sparkasse"), f("a0000005", "whatsapp.com", "WhatsApp"), f("a0000006", "steampowered.com", "Steam"),
    f("a0000007", "mystery.example", "Mystery Shop"),
    f("a0000008", "promo.example", "Promo Sender", EmailKind.MARKETING, "marketing"),
])
print("seeded", db)
