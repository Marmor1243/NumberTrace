import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.analysis.classifier import ANALYZER_VERSION
from app.analysis.models import EvidenceLevel, Finding
from app.analysis.relevance import FEEDBACK_VERDICTS, assess
from app.db import connection, utcnow_iso
from app.mail.keys import LEGACY_MAILBOX_KEY, LEGACY_MAILBOX_ROW_ID, LEGACY_PROVIDER, key_belongs_to, valid_part

MIGRATION_STATUSES = ["not_reviewed", "needs_update", "updated", "not_linked", "unable_to_verify", "no_longer_used"]
_PROGRESS_COLUMNS = {"phase", "messages_listed", "messages_examined", "messages_cached", "messages_failed",
                     "full_fetched", "accounts_found", "discovered", "estimate_hits", "mailbox_total", "metadata_only",
                     "skipped_limit", "pending_retry", "full_failed", "new_services", "updated_services", "queries_total", "queries_done"}


@dataclass
class SaveResult:
    domains: list[str] = field(default_factory=list)  # services that received findings
    created: list[str] = field(default_factory=list)  # ...of which did not exist before


def _scan_row(row) -> dict:
    scan = dict(row)
    scan.pop("mailbox_id", None)  # schema 8 column: not part of the scan API contract (yet), so responses stay exactly as before
    try:
        scan["warnings"] = json.loads(scan.get("warnings") or "[]")
    except ValueError:
        scan["warnings"] = []
    return scan


STALE_HEARTBEAT_SECONDS = 30  # a live scan worker beats every few seconds; silence this long means no worker exists


_UNSET = object()


class MailboxNotSupported(Exception):
    """The operation needs a database that knows about mailboxes (schema 8), or a workflow that is not mailbox-aware yet."""


class UnknownMailbox(Exception):
    """No mailbox with that id."""


def _iso(dt) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


class Repository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    # --- mailboxes -----------------------------------------------------------
    @staticmethod
    def _is_v8(c) -> bool:
        return c.execute("PRAGMA user_version").fetchone()[0] >= 8

    def _mailbox(self, c, mailbox_id: int) -> tuple[str, str]:
        """(provider, mailbox_key) of a mailbox. A schema-7 database has exactly one: the legacy Gmail."""
        if not self._is_v8(c):
            if mailbox_id != LEGACY_MAILBOX_ROW_ID:
                raise MailboxNotSupported()
            return LEGACY_PROVIDER, LEGACY_MAILBOX_KEY
        row = c.execute("SELECT provider, mailbox_key FROM mailboxes WHERE id=?", (mailbox_id,)).fetchone()
        if row is None:
            raise UnknownMailbox()
        return row["provider"], row["mailbox_key"]

    def _of_mailbox(self, c, keys: set[str], mailbox_id: int) -> set[str]:
        """The message keys that belong to one mailbox (schema 7: all of them, they are all legacy Gmail ids)."""
        if not self._is_v8(c):
            if mailbox_id != LEGACY_MAILBOX_ROW_ID:
                return set()
            return keys
        provider, mailbox_key = self._mailbox(c, mailbox_id)
        return {k for k in keys if key_belongs_to(k, provider, mailbox_key)}

    def schema_version(self) -> int:
        with connection(self.db_path) as c:
            return c.execute("PRAGMA user_version").fetchone()[0]

    def list_mailboxes(self) -> list[dict]:
        with connection(self.db_path) as c:
            if not self._is_v8(c):  # the implicit mailbox every pre-8 database has
                return [{"id": LEGACY_MAILBOX_ROW_ID, "provider": LEGACY_PROVIDER, "mailbox_key": LEGACY_MAILBOX_KEY, "native_account_id": None,
                         "display_address": None, "legacy": 1, "status": "legacy"}]
            return [dict(r) for r in c.execute("SELECT * FROM mailboxes ORDER BY id")]

    def get_mailbox(self, mailbox_id: int) -> dict | None:
        return next((m for m in self.list_mailboxes() if m["id"] == mailbox_id), None)

    def create_mailbox(self, provider: str, mailbox_key: str, display_address: str | None = None) -> int:
        """Records a mailbox (schema 8 only). Identity is provider + an opaque key, never an address. Creating a mailbox connects
        nothing, discovers nothing and copies no decision from any other mailbox."""
        if not valid_part(provider) or not valid_part(mailbox_key):
            raise ValueError("invalid mailbox identity")
        now = utcnow_iso()
        with connection(self.db_path) as c:
            if not self._is_v8(c):
                raise MailboxNotSupported()
            cur = c.execute("INSERT INTO mailboxes (provider, mailbox_key, display_address, created_at, updated_at) VALUES (?,?,?,?,?)",
                            (provider, mailbox_key, display_address, now, now))
            return int(cur.lastrowid)

    # --- scans -------------------------------------------------------------
    def create_scan(self, mode: str, period: str | None, sample_size: int, matching_enabled: bool,
                    comprehensive: bool = False, mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> int:
        with connection(self.db_path) as c:
            v8 = self._is_v8(c)
            self._mailbox(c, mailbox_id)  # refuses an unknown mailbox, or any but the legacy one on a schema-7 database
            columns = "status, started_at, sample_size, mode, period, phase, matching_enabled, comprehensive" + (", mailbox_id" if v8 else "")
            marks = "'running', ?, ?, ?, ?, 'starting', ?, ?" + (", ?" if v8 else "")
            args = (utcnow_iso(), sample_size, mode, period, int(matching_enabled), int(comprehensive)) + ((mailbox_id,) if v8 else ())
            cur = c.execute(f"INSERT INTO scans ({columns}) VALUES ({marks})", args)
            return int(cur.lastrowid)

    def update_progress(self, scan_id: int, **fields) -> None:
        cols = {k: v for k, v in fields.items() if k in _PROGRESS_COLUMNS}
        if not cols:
            return
        # Only a scan that is still running can change: a late write can never undo a final state.
        with connection(self.db_path) as c:
            c.execute(f"UPDATE scans SET {', '.join(f'{k}=?' for k in cols)}, heartbeat_at=? WHERE id=? AND status='running'",
                      (*cols.values(), utcnow_iso(), scan_id))

    def heartbeat(self, scan_id: int) -> None:
        with connection(self.db_path) as c:
            c.execute("UPDATE scans SET heartbeat_at=? WHERE id=? AND status='running'", (utcnow_iso(), scan_id))

    def finish_scan(self, scan_id: int, status: str, error_code: str | None = None, error_message: str | None = None,
                    warnings: list[str] | None = None) -> bool:
        """Writes the final state exactly once. Returns False if the scan was already finished (e.g. it had been
        declared interrupted), in which case nothing is overwritten."""
        with connection(self.db_path) as c:
            total = c.execute("SELECT COUNT(*) FROM services WHERE dismissed = 0").fetchone()[0]
            return c.execute(
                "UPDATE scans SET status=?, phase=NULL, finished_at=?, error_code=?, error_message=?, warnings=?, "
                "services_total=? WHERE id=? AND status='running'",
                (status, utcnow_iso(), error_code, error_message, json.dumps(warnings or []), total, scan_id),
            ).rowcount > 0

    def running_scan_id(self) -> int | None:
        with connection(self.db_path) as c:
            row = c.execute("SELECT id FROM scans WHERE status='running' LIMIT 1").fetchone()
            return row["id"] if row else None

    def fail_interrupted_scans(self, active_ids=frozenset(), now: datetime | None = None,
                               stale_seconds: int = STALE_HEARTBEAT_SECONDS) -> list[int]:
        """A scan marked 'running' with no worker behind it (app closed, crashed, restarted) must not stay 'running'.

        Scans owned by a live worker in this process (`active_ids`) are never touched. Others are failed once their
        heartbeat is older than `stale_seconds` (or missing), so a second process sharing the database does not
        declare a healthy scan dead. Partial results were already saved; the scan is resumable."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(seconds=stale_seconds)).isoformat(timespec="seconds")
        failed = []
        with connection(self.db_path) as c:
            rows = c.execute("SELECT id, heartbeat_at, started_at FROM scans WHERE status='running'").fetchall()
            for r in rows:
                if r["id"] in active_ids or (r["heartbeat_at"] or r["started_at"]) >= cutoff:
                    continue
                c.execute(
                    "UPDATE scans SET status='failed', phase=NULL, finished_at=?, error_code='interrupted', "
                    "error_message='The app stopped while this scan was running. Results found so far were kept; "
                    "run the scan again to continue.', warnings='[]' WHERE id=? AND status='running'",
                    (utcnow_iso(), r["id"]),
                )
                failed.append(r["id"])
        return failed

    def get_scan(self, scan_id: int) -> dict | None:
        with connection(self.db_path) as c:
            row = c.execute("SELECT * FROM scans WHERE id=?", (scan_id,)).fetchone()
            return _scan_row(row) if row else None

    def list_scans(self, limit: int = 50) -> list[dict]:
        with connection(self.db_path) as c:
            return [_scan_row(r) for r in c.execute("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,))]

    # --- incremental cache -------------------------------------------------
    def seen_ids(self, reprocess_metadata_only: bool = False, mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> set[str]:
        """Messages fully dealt with by the current analyzer version (their findings are stored).

        Never included: messages on the failure ledger (they are not fully analysed), and, when
        `reprocess_metadata_only` is set (comprehensive scans), findings made from headers alone."""
        with connection(self.db_path) as c:
            seen = {r[0] for r in c.execute("SELECT message_id FROM seen_messages WHERE version=?", (ANALYZER_VERSION,))}
            extra = " AND rule != 'account_email_metadata'" if reprocess_metadata_only else ""
            seen |= {r[0] for r in c.execute(f"SELECT message_id FROM findings WHERE version=?{extra}", (ANALYZER_VERSION,))}
            seen -= {r[0] for r in c.execute("SELECT message_id FROM message_failures")}
            return self._of_mailbox(c, seen, mailbox_id)

    def cache_stats(self) -> dict:
        """What is stored, for the coverage diagnostics. Every number counts distinct messages."""
        with connection(self.db_path) as c:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
            return {
                "analysed_current": q("SELECT COUNT(*) FROM findings WHERE version=? AND rule != 'account_email_metadata'", ANALYZER_VERSION),
                "metadata_only": q("SELECT COUNT(*) FROM findings WHERE version=? AND rule = 'account_email_metadata'", ANALYZER_VERSION),
                "not_account_related": q("SELECT COUNT(*) FROM seen_messages WHERE version=?", ANALYZER_VERSION),
                "stale_pending_reprocessing": q("SELECT COUNT(*) FROM findings WHERE version != ?", ANALYZER_VERSION)
                + q("SELECT COUNT(*) FROM seen_messages WHERE version != ?", ANALYZER_VERSION),
                "failed_pending_retry": q("SELECT COUNT(*) FROM message_failures"),
            }

    # --- failure ledger ------------------------------------------------------
    def record_failures(self, scan_id: int, failures: list[tuple[str, str, str]]) -> None:
        """(message_id, stage, code). Only safe codes are stored, never content."""
        if failures:
            now = utcnow_iso()
            with connection(self.db_path) as c:
                c.executemany(
                    "INSERT INTO message_failures (message_id, stage, code, attempts, last_scan_id, updated_at) VALUES (?,?,?,1,?,?) "
                    "ON CONFLICT(message_id) DO UPDATE SET stage=excluded.stage, code=excluded.code, "
                    "attempts=attempts+1, last_scan_id=excluded.last_scan_id, updated_at=excluded.updated_at",
                    [(m, stage, code, scan_id, now) for m, stage, code in failures],
                )

    def clear_failures(self, ids: list[str]) -> None:
        if ids:
            with connection(self.db_path) as c:
                c.executemany("DELETE FROM message_failures WHERE message_id=?", [(i,) for i in ids])

    def failure_ids(self, mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> list[str]:
        with connection(self.db_path) as c:
            ids = [r[0] for r in c.execute("SELECT message_id FROM message_failures ORDER BY updated_at")]
            return [i for i in ids if i in self._of_mailbox(c, set(ids), mailbox_id)]

    def failure_count(self) -> int:
        with connection(self.db_path) as c:
            return c.execute("SELECT COUNT(*) FROM message_failures").fetchone()[0]

    def mark_seen(self, ids: list[str]) -> None:
        if ids:
            with connection(self.db_path) as c:
                c.executemany("INSERT OR REPLACE INTO seen_messages (message_id, version) VALUES (?, ?)",
                              [(i, ANALYZER_VERSION) for i in ids])

    def reset_evidence(self) -> None:
        """The configured number changed. Findings that depend on it (exact/partial/different-number matches) are
        no longer valid and are removed. Number-independent evidence (account exists, SMS mentioned) stays visible
        but is marked stale, together with the scan cache, so the next scan re-checks everything against the new
        number. Services, statuses and notes are never touched."""
        with connection(self.db_path) as c:
            c.execute("DELETE FROM findings WHERE level IN ('exact','partial','conflicting') OR rule='number_shown_not_compared'")
            c.execute("UPDATE findings SET version = 0")
            c.execute("DELETE FROM seen_messages")

    # --- findings / services -----------------------------------------------
    def save_findings(self, scan_id: int, findings: list[Finding], mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> SaveResult:
        """Upsert services (never touching status/notes/dismissed) and findings, inside ONE mailbox: a vendor found through another
        mailbox is a different service record."""
        result = SaveResult()
        if not findings:
            return result
        now = utcnow_iso()
        by_domain: dict[str, list[Finding]] = defaultdict(list)
        for f in findings:
            by_domain[f.domain].append(f)
        with connection(self.db_path) as c:
            v8 = self._is_v8(c)
            provider, mailbox_key = self._mailbox(c, mailbox_id)
            if v8 and not all(key_belongs_to(f.message_id, provider, mailbox_key) for f in findings):
                raise ValueError("a message id does not belong to this mailbox")
            where, wargs = (" AND mailbox_id=?", (mailbox_id,)) if v8 else ("", ())
            for domain, items in by_domain.items():
                existed = c.execute(f"SELECT 1 FROM services WHERE domain=?{where}", (domain, *wargs)).fetchone() is not None
                result.domains.append(domain)
                if not existed:
                    result.created.append(domain)
                if v8:
                    c.execute(
                        "INSERT INTO services (mailbox_id, domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(mailbox_id, domain) DO NOTHING",
                        (mailbox_id, domain, items[0].service_name, "scan", now, now),
                    )
                else:
                    c.execute(
                        "INSERT INTO services (domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(domain) DO NOTHING",
                        (domain, items[0].service_name, "scan", now, now),
                    )
                sid = c.execute(f"SELECT id FROM services WHERE domain=?{where}", (domain, *wargs)).fetchone()[0]
                # A header-only guess never replaces an earlier full-text finding for the same message: that would
                # throw away evidence that was read in full. (The older finding stays flagged for re-analysis.)
                full_text = {r[0] for r in c.execute(
                    "SELECT message_id FROM findings WHERE rule != 'account_email_metadata' AND message_id IN "
                    f"({','.join('?' * len(items))})", [f.message_id for f in items])}
                c.executemany(
                    "INSERT OR REPLACE INTO findings (message_id, service_id, scan_id, version, kind, level, rule, hint, detail, subject, sent_at, context, meta"
                    + (", mailbox_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)" if v8 else ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"),
                    [(f.message_id, sid, scan_id, ANALYZER_VERSION, f.kind.value, f.level.value, f.rule, f.hint, f.detail,
                      f.subject, _iso(f.sent_at), f.context, f.meta, *((mailbox_id,) if v8 else ())) for f in items
                     if not (f.rule == "account_email_metadata" and f.message_id in full_text)],
                )
        return result

    def list_services(self, include_dismissed: bool = False, mailbox_id: int | None = None) -> list[dict]:
        """All services, or only those of one mailbox. On a schema-7 database there is exactly one mailbox (the legacy Gmail)."""
        with connection(self.db_path) as c:
            conditions, args = ([] if include_dismissed else ["dismissed = 0"]), []
            if mailbox_id is not None:
                if self._is_v8(c):
                    conditions.append("mailbox_id = ?")
                    args.append(mailbox_id)
                elif mailbox_id != LEGACY_MAILBOX_ROW_ID:
                    return []
            where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
            services = [dict(r) for r in c.execute(f"SELECT * FROM services {where} ORDER BY service_name COLLATE NOCASE", args)]
            ev_by_service: dict[int, list[dict]] = defaultdict(list)
            for r in c.execute("SELECT f.*, fb.verdict AS feedback, ri.code AS issue_code, ri.detail AS issue_detail FROM findings f "
                               "LEFT JOIN finding_feedback fb ON fb.message_id = f.message_id "
                               "LEFT JOIN reanalysis_issues ri ON ri.message_id = f.message_id ORDER BY f.sent_at DESC"):
                ev_by_service[r["service_id"]].append(dict(r))
        return [self._aggregate(s, ev_by_service.get(s["id"], [])) for s in services]

    def get_service(self, service_id: int) -> dict | None:
        with connection(self.db_path) as c:
            row = c.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
            if not row:
                return None
            ev = [dict(r) for r in c.execute(
                "SELECT f.*, fb.verdict AS feedback, ri.code AS issue_code, ri.detail AS issue_detail FROM findings f "
                "LEFT JOIN finding_feedback fb ON fb.message_id = f.message_id "
                "LEFT JOIN reanalysis_issues ri ON ri.message_id = f.message_id "
                "WHERE f.service_id=? ORDER BY f.sent_at DESC", (service_id,))]
        return self._aggregate(dict(row), ev)

    @staticmethod
    def _aggregate(service: dict, evidence: list[dict]) -> dict:
        """Each email is classified on its own (match x context x feedback); the service takes its best finding by
        migration relevance, not by the mere presence of phone words."""
        service["dismissed"] = bool(service["dismissed"])
        service["email_count"] = len(evidence)
        for e in evidence:
            r = assess(e, ANALYZER_VERSION)
            e.update(match=r.match, assoc=r.context, relevance=r.tier, score=r.score, stale=r.stale)
        service["evidence"] = evidence
        top = max(evidence, key=lambda e: (e["score"], e["sent_at"] or "")) if evidence else None
        service["level"] = top["level"] if top else EvidenceLevel.DISCOVERED.value
        service["match"] = top["match"] if top else "none"
        service["context"] = top["assoc"] if top else "unknown"
        service["relevance"] = top["relevance"] if top else "none"
        service["priority"] = top["score"] if top else 0
        service["stale_count"] = sum(1 for e in evidence if e["stale"])
        # Only promotional mail so far: the sender is on a mailing list, which does not prove an account exists.
        service["marketing_only"] = bool(evidence) and all(e["assoc"] == "marketing" and not e["stale"] for e in evidence)
        service["top_stale"] = bool(top and top["stale"])
        service["has_conflict"] = any(e["level"] == "conflicting" for e in evidence)
        dates = [e["sent_at"] for e in evidence if e["sent_at"]]
        service["last_seen"] = max(dates) if dates else None
        service["first_seen"] = min(dates) if dates else None
        service["kinds"] = sorted({e["kind"] for e in evidence})
        return service

    # --- per-service re-analysis ----------------------------------------------------------------
    def stale_findings(self, service_id: int | None = None, mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> list[tuple[int, str]]:
        """(service_id, message_id) of findings classified under older rules (or before contexts existed), for ONE mailbox:
        re-analysis re-reads messages through that mailbox's provider, so it must never be handed another mailbox's findings."""
        sql = "SELECT service_id, message_id FROM findings WHERE (version != ? OR context IS NULL)"
        args: list = [ANALYZER_VERSION]
        if service_id is not None:
            sql += " AND service_id = ?"
            args.append(service_id)
        with connection(self.db_path) as c:
            if self._is_v8(c):
                sql += " AND COALESCE(mailbox_id, ?) = ?"
                args += [LEGACY_MAILBOX_ROW_ID, mailbox_id]
            elif mailbox_id != LEGACY_MAILBOX_ROW_ID:
                return []
            return [(r[0], r[1]) for r in c.execute(sql + " ORDER BY service_id, sent_at DESC", args)]

    def replace_findings(self, updates: list[Finding]) -> int:
        """Re-classify EXISTING findings in place, in one transaction (all or nothing).

        Only the classification columns change. The service, scan, user feedback (a separate table), migration
        status and notes are untouched. Nothing but the sanitized subject is stored, never a message body."""
        if not updates:
            return 0
        with connection(self.db_path) as c:
            changed = 0
            for f in updates:
                c.execute("DELETE FROM reanalysis_issues WHERE message_id=?", (f.message_id,))
                changed += c.execute(
                    "UPDATE findings SET version=?, kind=?, level=?, rule=?, hint=?, detail=?, subject=?, sent_at=?, context=?, meta=? "
                    "WHERE message_id=?",
                    (ANALYZER_VERSION, f.kind.value, f.level.value, f.rule, f.hint, f.detail, f.subject, _iso(f.sent_at),
                     f.context, f.meta, f.message_id),
                ).rowcount
            return changed

    def move_findings(self, source_id: int, moves: list[Finding]) -> dict:
        """Re-attribute existing findings to the service their email really came from, in ONE transaction.

        Per message only the owning service and the classification columns change: the Gmail message id, scan,
        provenance, user feedback (a separate table) are kept. A target service is created if it does not exist; an
        existing target keeps its own status, notes and priority, and nothing is ever copied between services. The
        source is hidden (not deleted, restorable) only when nothing is left on it AND it carries no decision of yours."""
        now = utcnow_iso()
        result = {"moved": 0, "created": [], "source_hidden": False}
        if not moves:
            return result
        with connection(self.db_path) as c:
            targets: dict[str, int] = {}
            v8 = self._is_v8(c)
            # A re-attribution happens INSIDE the source service's mailbox: a target is looked up (or created) there and nowhere else.
            owner = c.execute("SELECT mailbox_id FROM services WHERE id=?", (source_id,)).fetchone() if v8 else None
            mailbox_id = owner["mailbox_id"] if owner else LEGACY_MAILBOX_ROW_ID
            where, wargs = (" AND mailbox_id=?", (mailbox_id,)) if v8 else ("", ())
            for f in moves:
                if f.domain not in targets:
                    row = c.execute(f"SELECT id FROM services WHERE domain=?{where}", (f.domain, *wargs)).fetchone()
                    if row is None:
                        if v8:
                            cur = c.execute("INSERT INTO services (mailbox_id, domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                            (mailbox_id, f.domain, f.service_name, "scan", now, now))
                        else:
                            cur = c.execute("INSERT INTO services (domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?)",
                                            (f.domain, f.service_name, "scan", now, now))
                        targets[f.domain] = int(cur.lastrowid)
                        result["created"].append(f.domain)
                    else:
                        targets[f.domain] = int(row[0])
                c.execute("DELETE FROM reanalysis_issues WHERE message_id=?", (f.message_id,))
                result["moved"] += c.execute(
                    "UPDATE findings SET service_id=?, version=?, kind=?, level=?, rule=?, hint=?, detail=?, subject=?, sent_at=?, "
                    "context=?, meta=? WHERE message_id=? AND service_id=?",
                    (targets[f.domain], ANALYZER_VERSION, f.kind.value, f.level.value, f.rule, f.hint, f.detail, f.subject,
                     _iso(f.sent_at), f.context, f.meta, f.message_id, source_id),
                ).rowcount
            for target_id in set(targets.values()):
                c.execute("UPDATE services SET updated_at=? WHERE id=?", (now, target_id))
            left = c.execute("SELECT COUNT(*) FROM findings WHERE service_id=?", (source_id,)).fetchone()[0]
            src = c.execute("SELECT source, migration_status, notes, importance_override, confirmed, dismissed FROM services WHERE id=?",
                            (source_id,)).fetchone()
            decided = bool(src and (src["source"] == "manual" or src["migration_status"] != "not_reviewed" or src["notes"]
                                    or src["importance_override"] or src["confirmed"]))
            if src and left == 0 and not decided and not src["dismissed"]:
                c.execute("UPDATE services SET dismissed=1, updated_at=? WHERE id=?", (now, source_id))
                result["source_hidden"] = True
        return result

    # --- why a finding is still stale (diagnostics; never message content) -------------------------------
    def save_reanalysis_issues(self, job_id: int, rows: list[tuple[int, str, str, str | None]]) -> None:
        """rows: (service_id, message_id, code, detail). detail is a safe Gmail error code, never content."""
        if rows:
            now = utcnow_iso()
            with connection(self.db_path) as c:
                c.executemany(
                    "INSERT INTO reanalysis_issues (message_id, service_id, code, detail, job_id, updated_at) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(message_id) DO UPDATE SET service_id=excluded.service_id, code=excluded.code, "
                    "detail=excluded.detail, job_id=excluded.job_id, updated_at=excluded.updated_at",
                    [(m, s, code, detail, job_id, now) for s, m, code, detail in rows],
                )

    def reanalysis_issues(self, service_id: int | None = None) -> list[dict]:
        sql, args = "SELECT * FROM reanalysis_issues", []
        if service_id is not None:
            sql, args = sql + " WHERE service_id=?", [service_id]
        with connection(self.db_path) as c:
            return [dict(r) for r in c.execute(sql, args)]

    # --- user feedback on findings (local only, never used for training) --------------------------
    def finding_service_id(self, message_id: str) -> int | None:
        with connection(self.db_path) as c:
            row = c.execute("SELECT service_id FROM findings WHERE message_id=?", (message_id,)).fetchone()
            return row["service_id"] if row else None

    def set_feedback(self, message_id: str, verdict: str) -> None:
        if verdict not in FEEDBACK_VERDICTS:
            raise ValueError("unknown verdict")
        with connection(self.db_path) as c:
            c.execute(
                "INSERT INTO finding_feedback (message_id, verdict, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(message_id) DO UPDATE SET verdict=excluded.verdict, updated_at=excluded.updated_at",
                (message_id, verdict, utcnow_iso()),
            )

    def clear_feedback(self, message_id: str) -> None:
        with connection(self.db_path) as c:
            c.execute("DELETE FROM finding_feedback WHERE message_id=?", (message_id,))

    def update_service(self, service_id: int, migration_status: str | None = None, notes: str | None = None,
                       importance_override: object = _UNSET, confirmed: bool | None = None) -> bool:
        """importance_override: a level to force it, None to go back to automatic, omitted to leave it alone."""
        sets, args = ["updated_at=?"], [utcnow_iso()]
        if importance_override is not _UNSET:
            sets.append("importance_override=?")
            args.append(importance_override)
        if confirmed is not None:
            sets.append("confirmed=?")
            args.append(int(confirmed))
        if migration_status is not None:
            sets.append("migration_status=?")
            args.append(migration_status)
        if notes is not None:
            sets.append("notes=?")
            args.append(notes)
        with connection(self.db_path) as c:
            return c.execute(f"UPDATE services SET {', '.join(sets)} WHERE id=?", (*args, service_id)).rowcount > 0

    def restore_statuses(self, steps: list[tuple[int, str, str]]) -> dict[str, list[int]]:
        """Undo of a quick decision, all-or-nothing in ONE transaction. Each step is (id, expect, restore):
        a row still at `expect` goes back to `restore`; a row already at `restore` is reported as such (so a retry after an
        interrupted attempt is harmless); any other status is a genuine later change and is left untouched (conflict).
        Only the status changes: notes, priority and evidence are never written."""
        out: dict[str, list[int]] = {"restored": [], "already": [], "conflicts": []}
        now = utcnow_iso()
        with connection(self.db_path) as c:
            for sid, expect, restore in steps:
                row = c.execute("SELECT migration_status FROM services WHERE id=?", (sid,)).fetchone()
                if row is None:
                    out["conflicts"].append(sid)
                elif row["migration_status"] == expect:
                    c.execute("UPDATE services SET migration_status=?, updated_at=? WHERE id=?", (restore, now, sid))
                    out["restored"].append(sid)
                elif row["migration_status"] == restore:
                    out["already"].append(sid)
                else:
                    out["conflicts"].append(sid)
        return out

    def add_manual_service(self, domain: str, name: str, mailbox_id: int = LEGACY_MAILBOX_ROW_ID) -> tuple[int, bool]:
        """Returns (id, created). An existing (even dismissed) service of THIS mailbox is revived instead of duplicated."""
        now = utcnow_iso()
        with connection(self.db_path) as c:
            v8 = self._is_v8(c)
            self._mailbox(c, mailbox_id)
            where, wargs = (" AND mailbox_id=?", (mailbox_id,)) if v8 else ("", ())
            row = c.execute(f"SELECT id, dismissed FROM services WHERE domain=?{where}", (domain, *wargs)).fetchone()
            if row:
                if row["dismissed"]:
                    c.execute("UPDATE services SET dismissed=0, updated_at=? WHERE id=?", (now, row["id"]))
                return row["id"], False
            if v8:
                cur = c.execute("INSERT INTO services (mailbox_id, domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                (mailbox_id, domain, name, "manual", now, now))
            else:
                cur = c.execute("INSERT INTO services (domain, service_name, source, created_at, updated_at) VALUES (?,?,?,?,?)",
                                (domain, name, "manual", now, now))
            return int(cur.lastrowid), True

    def remove_service(self, service_id: int) -> str | None:
        """Manual services are deleted; scan-found ones are dismissed so rescans don't resurrect them."""
        with connection(self.db_path) as c:
            row = c.execute("SELECT source FROM services WHERE id=?", (service_id,)).fetchone()
            if not row:
                return None
            if row["source"] == "manual":
                c.execute("DELETE FROM services WHERE id=?", (service_id,))
                return "deleted"
            c.execute("UPDATE services SET dismissed=1, updated_at=? WHERE id=?", (utcnow_iso(), service_id))
            return "dismissed"

    def restore_service(self, service_id: int) -> bool:
        with connection(self.db_path) as c:
            return c.execute("UPDATE services SET dismissed=0, updated_at=? WHERE id=?", (utcnow_iso(), service_id)).rowcount > 0

    # --- housekeeping ------------------------------------------------------
    def delete_scan_results(self, mailbox_id: int | None = None) -> dict:
        """Removes scans, findings and the cache. Services the user has touched (status/notes/manual) are kept.
        With `mailbox_id`, only that mailbox's results are removed (schema 8); without it, everything, as always."""
        if mailbox_id is not None:
            return self._delete_scan_results_of(mailbox_id)
        with connection(self.db_path) as c:
            scans = c.execute("SELECT COUNT(*) FROM scans").fetchone()[0]
            c.execute("DELETE FROM findings")
            c.execute("DELETE FROM seen_messages")
            c.execute("DELETE FROM message_failures")
            c.execute("DELETE FROM scans")
            removed = c.execute(
                "DELETE FROM services WHERE source='scan' AND migration_status='not_reviewed' AND notes='' "
                "AND importance_override IS NULL AND confirmed = 0"
            ).rowcount
            c.execute("DELETE FROM sqlite_sequence WHERE name IN ('scans','accounts','evidence')")
            return {"deleted_scans": scans, "removed_services": removed}

    def _delete_scan_results_of(self, mailbox_id: int) -> dict:
        with connection(self.db_path) as c:
            if not self._is_v8(c):
                if mailbox_id != LEGACY_MAILBOX_ROW_ID:
                    return {"deleted_scans": 0, "removed_services": 0}
                provider, mailbox_key = LEGACY_PROVIDER, LEGACY_MAILBOX_KEY
                scoped = ""
            else:
                provider, mailbox_key = self._mailbox(c, mailbox_id)
                scoped = f" AND mailbox_id = {int(mailbox_id)}"
            if self._is_v8(c):
                scans = c.execute("DELETE FROM scans WHERE mailbox_id = ?", (mailbox_id,)).rowcount
                c.execute("DELETE FROM findings WHERE mailbox_id = ?", (mailbox_id,))
            else:
                scans = c.execute("DELETE FROM scans").rowcount
                c.execute("DELETE FROM findings")
            for table in ("seen_messages", "message_failures"):
                keys = [r[0] for r in c.execute(f"SELECT message_id FROM {table}")]
                c.executemany(f"DELETE FROM {table} WHERE message_id=?", [(k,) for k in keys if key_belongs_to(k, provider, mailbox_key)])
            removed = c.execute(
                "DELETE FROM services WHERE source='scan' AND migration_status='not_reviewed' AND notes='' "
                "AND importance_override IS NULL AND confirmed = 0" + scoped
            ).rowcount
            return {"deleted_scans": scans, "removed_services": removed}

    def delete_everything(self) -> None:
        with connection(self.db_path) as c:
            for table in ("findings", "finding_feedback", "reanalysis_issues", "seen_messages", "message_failures", "services", "evidence", "accounts", "scans", "settings"):
                c.execute(f"DELETE FROM {table}")
            if self._is_v8(c):  # the legacy mailbox row stays (services default to it); every other mailbox goes
                c.execute("DELETE FROM mailboxes WHERE id != ?", (LEGACY_MAILBOX_ROW_ID,))
                c.execute("UPDATE mailboxes SET native_account_id=NULL, display_address=NULL, updated_at=? WHERE id=?",
                          (utcnow_iso(), LEGACY_MAILBOX_ROW_ID))
            c.execute("DELETE FROM sqlite_sequence")
        # Reclaim the file pages that held the deleted rows.
        raw = sqlite3.connect(self.db_path, isolation_level=None)
        try:
            raw.execute("VACUUM")
        finally:
            raw.close()

    def get_setting(self, key: str) -> str | None:
        with connection(self.db_path) as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with connection(self.db_path) as c:
            c.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
