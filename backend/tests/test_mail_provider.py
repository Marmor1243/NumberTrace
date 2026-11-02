"""M1: the provider-independent mail interface (`app.mail`) and its Gmail adapter. Synthetic data only; no network, no real
Gmail. The contract tests run against a `harness` fixture, so a later provider only has to add its own harness to be held to
the same behaviour. Nothing in the application uses `app.mail` yet."""

import dataclasses

import httpx
import pytest

from app.analysis.classifier import analyze_email
from app.analysis.models import EmailRecord
from app.gmail.client import GmailApiError, GmailClient
from app.gmail.messages import parse_message
from app.gmail.oauth import OAuthError
from app.gmail.session import ReauthRequired
from app.mail import (ErrorCode, MailboxRef, MailProvider, MessagePage, MessageRef, NormalizedMessage, ProviderError,
                      iter_pages)
from app.mail.gmail_provider import GmailProvider, map_error
from tests.conftest import gmail_resource
from tests.fakes import FakeGmail, msg

SECRET_TOKEN = "ya29.SECRET-ACCESS-TOKEN"


# --- a synthetic Gmail HTTP service, served to the REAL GmailClient through httpx's mock transport ------------------
class GmailHttpWorld:
    """Speaks the Gmail REST shapes the client uses. Records every request, and can inject failures."""

    def __init__(self, count: int = 7) -> None:
        self.specs = {f"{i:08x}": {"sender": "Acme <no-reply@acme.com>", "subject": f"Welcome to Acme {i}",
                                    "body": f"Thanks for joining number {i}."} for i in range(1, count + 1)}
        self.requests: list[tuple[str, str, dict]] = []
        self.failures: dict[str, list[httpx.Response]] = {}  # "list" | "get:<id>" | "profile" -> queued responses
        self.sleeps: list[float] = []
        self.network_down = False
        self.client = GmailClient(httpx.Client(transport=httpx.MockTransport(self._handle)), lambda force_refresh=False: SECRET_TOKEN,
                                  sleep=self.sleeps.append, rng=lambda: 1.0, max_retries=2)
        self.mailbox = MailboxRef("gmail", "box-1")
        self.provider = GmailProvider(self.client, self.mailbox)

    # -- harness API used by the contract tests (any provider's harness provides the same) --
    @property
    def message_ids(self) -> list[str]:
        return list(self.specs)

    def fail(self, where: str, *responses: httpx.Response) -> None:
        self.failures.setdefault(where, []).extend(responses)

    def remove(self, native_id: str) -> None:
        self.fail(f"get:{native_id}", *[httpx.Response(404, json={"error": {"errors": [{"reason": "notFound"}]}})] * 50)

    def empty(self) -> None:
        self.specs.clear()

    def read_only(self) -> bool:
        return all(method == "GET" for method, _p, _q in self.requests)

    # -- the fake service --
    def _handle(self, req: httpx.Request) -> httpx.Response:
        params = dict(req.url.params)
        self.requests.append((req.method, req.url.path, params))
        assert req.headers["authorization"] == f"Bearer {SECRET_TOKEN}"
        if self.network_down:
            raise httpx.ConnectError("down")
        path = req.url.path.removeprefix("/gmail/v1/users/me/")
        key = "profile" if path == "profile" else "list" if path == "messages" else f"get:{path.split('/')[-1]}"
        if self.failures.get(key):
            return self.failures[key].pop(0)
        if path == "profile":
            return httpx.Response(200, json={"emailAddress": "me@example.org", "messagesTotal": len(self.specs)})
        if path == "messages":
            ids = list(self.specs)
            start, size = int(params.get("pageToken", 0)), int(params["maxResults"])
            chunk = ids[start:start + size]
            if not chunk:
                return httpx.Response(204)  # what Gmail answers for an empty search when a `fields` filter is used
            body = {"messages": [{"id": i} for i in chunk], "resultSizeEstimate": len(ids)}
            if start + size < len(ids):
                body["nextPageToken"] = str(start + size)
            return httpx.Response(200, json=body)
        mid = path.split("/")[-1]
        spec = self.specs[mid]
        res = gmail_resource(mid, spec["sender"], spec["subject"], spec["body"], snippet=spec["body"][:60])
        if params.get("format") == "metadata":
            res["payload"].pop("parts")
            res["payload"]["headers"].append({"name": "List-Unsubscribe", "value": "<mailto:x@acme.com>"})
        return httpx.Response(200, json=res)


@pytest.fixture(params=["gmail"])
def harness(request):
    return GmailHttpWorld()


def err(status: int, reason: str | None = None, **headers) -> httpx.Response:
    body = {"error": {"errors": [{"reason": reason}]}} if reason else {}
    return httpx.Response(status, json=body, headers=headers)


# =====================================================================================================================
# Provider contract: what ANY provider must satisfy
# =====================================================================================================================
class TestContract:
    def test_is_a_mail_provider_with_identity_and_capabilities(self, harness):
        p = harness.provider
        assert isinstance(p, MailProvider)
        assert p.mailbox.provider == p.id and p.capabilities.max_page_size > 0
        assert p.identity().ref == p.mailbox

    def test_listing_follows_cursors_to_the_end_without_gaps_or_duplicates(self, harness):
        pages = list(iter_pages(harness.provider, "anything", limit=3))
        assert [len(p.refs) for p in pages] == [3, 3, 1]
        assert [p.next_cursor is None for p in pages] == [False, False, True]
        listed = [r.native_id for p in pages for r in p.refs]
        assert listed == harness.message_ids and len(set(listed)) == len(listed)

    def test_every_listed_reference_carries_provider_and_mailbox(self, harness):
        page = harness.provider.list("", None, 50)
        assert isinstance(page, MessagePage)
        assert all(isinstance(r, MessageRef) and r.mailbox == harness.provider.mailbox for r in page.refs)

    def test_an_empty_mailbox_is_an_empty_page_not_an_error(self, harness):
        harness.empty()
        page = harness.provider.list("anything", None, 50)
        assert page.refs == () and page.next_cursor is None

    def test_the_page_size_is_honoured_and_clamped_to_the_provider_maximum(self, harness):
        assert len(harness.provider.list("", None, 2).refs) == 2
        harness.provider.list("", None, 10_000)
        assert int(harness.requests[-1][2]["maxResults"]) == harness.provider.capabilities.max_page_size

    def test_headers_and_full_fetch_return_normalized_messages_for_the_same_reference(self, harness):
        ref = harness.provider.list("", None, 1).refs[0]
        h, f = harness.provider.fetch_headers(ref), harness.provider.fetch_full(ref)
        assert isinstance(h, NormalizedMessage) and (h.ref, f.ref) == (ref, ref)
        assert (h.level, f.level) == ("headers", "full")
        assert h.record.message_id == f.record.message_id == ref.native_id  # identity round-trips exactly
        assert h.record.text == "" and "Thanks for joining" in f.record.text  # headers only vs the body
        assert h.record.from_header == f.record.from_header and h.record.subject == f.record.subject

    def test_the_normalized_record_is_exactly_what_the_analyzer_consumes(self, harness):
        ref = harness.provider.list("", None, 1).refs[0]
        record = harness.provider.fetch_full(ref).record
        assert isinstance(record, EmailRecord) and dataclasses.is_dataclass(record)
        finding = analyze_email(record, None)  # the unchanged analyzer accepts it as is
        assert finding is not None and finding.domain == "acme.com" and finding.message_id == ref.native_id

    def test_a_deleted_message_is_not_found_and_not_fatal(self, harness):
        ref = harness.provider.list("", None, 1).refs[0]
        harness.remove(ref.native_id)
        with pytest.raises(ProviderError) as e:
            harness.provider.fetch_full(ref)
        assert e.value.code is ErrorCode.NOT_FOUND and not e.value.fatal and not e.value.retryable

    def test_lost_authorization_is_a_fatal_auth_error(self, harness):
        harness.fail("list", *[err(401)] * 5)
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.AUTH_REQUIRED and e.value.fatal and not e.value.retryable

    def test_a_short_rate_limit_is_absorbed_and_a_persistent_one_is_reported_as_retryable(self, harness):
        harness.fail("list", err(429, "rateLimitExceeded", **{"retry-after": "3"}))
        assert len(harness.provider.list("", None, 10).refs) == 7  # the client's own backoff recovered it
        assert harness.sleeps and max(harness.sleeps) >= 3  # Retry-After was honoured
        harness.fail("list", *[err(429, "rateLimitExceeded")] * 10)
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.RATE_LIMITED and e.value.retryable and not e.value.fatal and e.value.status == 429

    def test_temporary_provider_outage_and_network_failure_are_retryable_categories(self, harness):
        harness.fail("list", *[err(503)] * 10)
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.UNAVAILABLE and e.value.retryable
        harness.network_down = True
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.NETWORK and e.value.retryable

    def test_a_bad_request_and_missing_permission_are_distinct_categories(self, harness):
        harness.fail("list", err(400))
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.INVALID_REQUEST and not e.value.fatal
        harness.fail("list", err(403, "insufficientPermissions"))
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        assert e.value.code is ErrorCode.INSUFFICIENT_PERMISSIONS and e.value.fatal

    def test_message_identity_is_stable_across_calls_and_distinct_across_mailboxes(self, harness):
        a = harness.provider.list("", None, 50).refs
        b = harness.provider.list("", None, 50).refs
        assert a == b and hash(a[0]) == hash(b[0])
        other = MessageRef(MailboxRef(harness.provider.id, "box-2"), a[0].native_id)
        assert other != a[0] and other.qualified != a[0].qualified and len({a[0], other}) == 2
        assert a[0].qualified == f"{harness.provider.id}:box-1:{a[0].native_id}"

    def test_a_reference_from_another_mailbox_is_refused_before_any_request(self, harness):
        foreign = MessageRef(MailboxRef(harness.provider.id, "box-2"), harness.message_ids[0])
        before = len(harness.requests)
        for fetch in (harness.provider.fetch_headers, harness.provider.fetch_full):
            with pytest.raises(ValueError):
                fetch(foreign)
        assert len(harness.requests) == before

    def test_the_provider_is_strictly_read_only(self, harness):
        p = harness.provider
        p.identity(); p.stats()
        for ref in p.list("", None, 50).refs:
            p.fetch_headers(ref); p.fetch_full(ref)
        assert harness.requests and harness.read_only()  # every request was a GET
        forbidden = ("send", "delete", "trash", "modify", "move", "label", "archive", "mark", "insert", "import", "expunge", "store")
        assert not [n for n in dir(p) if not n.startswith("_") and any(w in n.lower() for w in forbidden)]

    def test_errors_and_reprs_never_contain_credentials_or_message_content(self, harness):
        harness.fail("list", *[err(500)] * 10)
        with pytest.raises(ProviderError) as e:
            harness.provider.list("", None, 10)
        ref = MessageRef(harness.provider.mailbox, "abc")
        shown = " ".join([str(e.value), repr(e.value), repr(ref), repr(harness.provider.identity()), repr(harness.provider.capabilities)])
        assert SECRET_TOKEN not in shown and "Bearer" not in shown and "Thanks for joining" not in shown


# =====================================================================================================================
# Gmail adapter specifics: it adds nothing and loses nothing
# =====================================================================================================================
class TestGmailAdapter:
    def test_the_record_is_identical_to_what_the_existing_parser_produces(self):
        w = GmailHttpWorld(2)
        ref = w.provider.list("", None, 5).refs[0]
        resource = w.client.get_message(ref.native_id)
        assert w.provider.fetch_full(ref).record == parse_message(resource)
        meta = w.client.get_message_metadata(ref.native_id)
        assert w.provider.fetch_headers(ref).record == parse_message(meta)
        assert w.provider.fetch_headers(ref).record.list_unsubscribe is True  # header details survive

    def test_search_text_cursor_and_estimate_pass_through_untouched(self):
        w = GmailHttpWorld(5)
        query = 'subject:("verification code" OR Bestätigungscode) -in:chats after:2025/01/01'
        first = w.provider.list(query, None, 2)
        method, path, params = w.requests[-1]
        assert params["q"] == query and params["maxResults"] == "2" and params["includeSpamTrash"] == "false"  # Gmail semantics
        assert first.next_cursor == "2" and first.estimate == 5
        w.provider.list(query, first.next_cursor, 2)
        assert w.requests[-1][2]["pageToken"] == "2"

    def test_retry_and_backoff_stay_in_the_client_and_are_not_applied_twice(self):
        w = GmailHttpWorld(3)
        w.fail("list", err(503), err(503))
        assert len(w.provider.list("", None, 10).refs) == 3
        assert len([r for r in w.requests if r[1].endswith("/messages")]) == 3  # 2 failures + 1 success, no extra layer

    def test_identity_and_stats_come_from_the_profile(self):
        w = GmailHttpWorld(4)
        assert w.provider.identity().address == "me@example.org" and w.provider.stats().messages_total == 4

    def test_works_over_the_existing_test_double_used_by_the_scan_tests(self):
        fake = FakeGmail([msg(1), msg(2), msg(3)])
        p = GmailProvider(fake)  # duck-typed client: same methods the scan engine already uses
        page = p.list("q", None, 2)
        assert [r.native_id for r in page.refs] == ["00000001", "00000002"] and page.next_cursor == "2"
        assert p.fetch_full(page.refs[0]).record.subject == "Welcome to Acme"
        assert p.stats().messages_total == 3 and p.mailbox == MailboxRef("gmail", "default")

    def test_a_non_gmail_mailbox_reference_is_refused(self):
        with pytest.raises(ValueError):
            GmailProvider(FakeGmail([]), MailboxRef("outlook", "x"))

    def test_an_id_mismatch_is_reported_instead_of_returning_the_wrong_message(self):
        class Wrong(FakeGmail):
            def get_message(self, mid):
                return super().get_message("00000002")

        p = GmailProvider(Wrong([msg(1), msg(2)]))
        with pytest.raises(ProviderError) as e:
            p.fetch_full(MessageRef(p.mailbox, "00000001"))
        assert e.value.provider_code == "id_mismatch"

    @pytest.mark.parametrize("gmail_code, status, reason, neutral, fatal, retryable", [
        ("unauthorized", 401, None, ErrorCode.AUTH_REQUIRED, True, False),
        ("insufficient_permissions", 403, "insufficientPermissions", ErrorCode.INSUFFICIENT_PERMISSIONS, True, False),
        ("forbidden", 403, None, ErrorCode.FORBIDDEN, True, False),
        ("gmail_api_disabled", 403, "accessNotConfigured", ErrorCode.FORBIDDEN, True, False),
        ("rate_limited", 429, "rateLimitExceeded", ErrorCode.RATE_LIMITED, False, True),
        ("gmail_unavailable", 503, None, ErrorCode.UNAVAILABLE, False, True),
        ("network_error", None, None, ErrorCode.NETWORK, False, True),
        ("not_found", 404, None, ErrorCode.NOT_FOUND, False, False),
        ("invalid_request", 400, None, ErrorCode.INVALID_REQUEST, False, False),
        ("gmail_api_error", 418, None, ErrorCode.UNKNOWN, False, False),
    ])
    def test_every_gmail_error_maps_without_losing_its_original_information(self, gmail_code, status, reason, neutral, fatal, retryable):
        mapped = map_error(GmailApiError(gmail_code, status, reason))
        assert (mapped.code, mapped.fatal, mapped.retryable) == (neutral, fatal, retryable)
        assert (mapped.provider_code, mapped.status, mapped.reason) == (gmail_code, status, reason)  # nothing lost

    def test_the_scan_engines_fatal_codes_are_exactly_the_fatal_neutral_codes(self):
        from app.services.scan_service import _FATAL
        gmail_codes = ["unauthorized", "forbidden", "gmail_api_disabled", "insufficient_permissions", "rate_limited",
                       "gmail_unavailable", "network_error", "not_found", "invalid_request", "gmail_api_error"]
        assert {c for c in gmail_codes if map_error(GmailApiError(c)).fatal} == _FATAL  # same stop-the-scan decision

    def test_reauth_maps_to_auth_required_and_unexpected_errors_are_never_disguised(self):
        assert map_error(ReauthRequired()).code is ErrorCode.AUTH_REQUIRED and map_error(ReauthRequired()).provider_code == "reauth_required"
        with pytest.raises(KeyError):
            map_error(KeyError("bug"))
        with pytest.raises(OAuthError):  # a failed token refresh has always surfaced as an internal error: not translated
            map_error(OAuthError("token_request_failed"))

        class Boom(FakeGmail):
            def profile(self):
                raise KeyError("bug")

        with pytest.raises(KeyError):  # a programming error surfaces as itself, not as a provider condition
            GmailProvider(Boom([])).identity()

        class RefreshFails(FakeGmail):
            def profile(self):
                raise OAuthError("token_request_failed")

        with pytest.raises(OAuthError):
            GmailProvider(RefreshFails([])).stats()

    def test_reauth_during_a_request_surfaces_as_a_provider_error(self):
        class NoToken(FakeGmail):
            def list_page(self, *a, **k):
                raise ReauthRequired()

        with pytest.raises(ProviderError) as e:
            GmailProvider(NoToken([])).list("", None, 5)
        assert e.value.code is ErrorCode.AUTH_REQUIRED and e.value.fatal
