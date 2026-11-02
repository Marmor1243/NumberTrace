"""Test double for the Gmail API surface the scan engine uses. Lives in tests only; it serves deterministic
mailbox fixtures shaped like real Gmail API responses (it is never used to fake a connection)."""

from app.gmail.client import GmailApiError, Page
from tests.conftest import gmail_resource


class FakeGmail:
    def __init__(self, messages: list[dict], queries: list[list[int]] | None = None, mailbox_total: int | None = None,
                 estimate=None) -> None:
        """messages: dicts with id, sender, subject, body and optional extra_headers.

        queries: optional per-search result sets (indices into `messages`), in the order the engine issues its
        searches, so tests can model overlapping searches. Default: every search returns every message.
        estimate: callable(query_index, true_count) -> number, to model Gmail's unreliable resultSizeEstimate."""
        self.specs = {m["id"]: m for m in messages}
        self.order = [m["id"] for m in messages]
        self.queries = queries
        self.mailbox_total = mailbox_total if mailbox_total is not None else len(messages)
        self.estimate = estimate or (lambda i, true: true)
        self._query_index: dict[str, int] = {}
        self.metadata_calls: list[str] = []
        self.full_calls: list[str] = []
        self.list_calls = 0
        self.fail_metadata: dict[str, str] = {}
        self.fail_full: dict[str, str] = {}
        self.fail_metadata_times: dict[str, int] = {}  # id -> remaining transient failures
        self.fail_full_times: dict[str, int] = {}
        self.fail_all_metadata: str | None = None
        self.on_metadata = None  # hook(call_number)
        self.gone: set[str] = set()
        self.seen_queries: list[str] = []

    # --- listing ---------------------------------------------------------------------------------------------
    def _ids_for(self, query: str) -> list[str]:
        if query not in self._query_index:
            self._query_index[query] = len(self._query_index)
            self.seen_queries.append(query)
        i = self._query_index[query]
        if self.queries is None:
            return list(self.order)
        return [self.order[j] for j in self.queries[i]] if i < len(self.queries) else []

    def list_page(self, query, page_token=None, max_results=500):
        self.list_calls += 1
        ids_all = self._ids_for(query)
        start = int(page_token or 0)
        ids = ids_all[start : start + max_results]
        nxt = str(start + max_results) if start + max_results < len(ids_all) else None
        return Page(ids, nxt, self.estimate(self._query_index[query], len(ids_all)))

    def list_messages_page(self, query, page_token=None, max_results=500):
        p = self.list_page(query, page_token, max_results)
        return p.ids, p.next_token

    def profile(self):
        return {"emailAddress": "me@example.com", "messagesTotal": self.mailbox_total}

    # --- message fetches -----------------------------------------------------------------------------------------
    def _resource(self, mid: str, with_body: bool) -> dict:
        spec = self.specs[mid]
        res = gmail_resource(mid, spec["sender"], spec["subject"], spec["body"] if with_body else "",
                             snippet=spec["body"][:100])
        res["payload"]["headers"] += spec.get("extra_headers", [])
        if "internal_ms" in spec:
            res["internalDate"] = str(spec["internal_ms"])  # lets tests date messages years apart
        if not with_body:
            res["payload"].pop("parts")
        return res

    def get_message_metadata(self, mid):
        self.metadata_calls.append(mid)
        if self.on_metadata:
            self.on_metadata(len(self.metadata_calls))
        if self.fail_all_metadata:
            raise GmailApiError(self.fail_all_metadata)
        if mid in self.gone:
            raise GmailApiError("not_found")
        if self.fail_metadata_times.get(mid, 0) > 0:
            self.fail_metadata_times[mid] -= 1
            raise GmailApiError("gmail_unavailable", 503)
        if mid in self.fail_metadata:
            raise GmailApiError(self.fail_metadata[mid])
        return self._resource(mid, with_body=False)

    def get_message(self, mid):
        self.full_calls.append(mid)
        if self.fail_full_times.get(mid, 0) > 0:
            self.fail_full_times[mid] -= 1
            raise GmailApiError("rate_limited", 429)
        if mid in self.fail_full:
            raise GmailApiError(self.fail_full[mid])
        return self._resource(mid, with_body=True)


def msg(i, sender="Acme <no-reply@acme.com>", subject="Welcome to Acme", body="Thanks for joining.", **extra):
    return {"id": f"{i:08x}", "sender": sender, "subject": subject, "body": body, **extra}
