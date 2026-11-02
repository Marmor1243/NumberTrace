"""M3: mailbox identity, the read-only mailbox registry/API, and compatibility with the credentials that already exist.
Synthetic credentials and temporary directories only: the real tokens, the real phone number and the real database are never read."""

import hashlib
import json
import logging
import time
from pathlib import Path

import httpx
import pytest

from app.gmail.session import GmailSession
from app.gmail.tokens import FilePermissionProtector, StoredCredentials, TokenStore, default_protector
from app.mail.gmail_provider import DEFAULT_MAILBOX, GmailProvider
from app.mail.mailboxes import ConnectionState, MailboxInfo, MailboxRegistry
from app.mail.types import MailboxRef
from app.phone.store import PhoneConfig, PhoneStore
from app.security.legacy import LEGACY_MAILBOX_ID, LEGACY_REF, LegacyGmailSecretReader
from app.security.secret_store import SecretRef, SecretStatus, SecretStoreUnavailable, SecretUnreadable
from tests.conftest import make_app, store_credentials
from tests.test_api import H, fake_google

ACCESS, REFRESH = "ya29.SYNTHETIC-ACCESS-TOKEN", "1//SYNTHETIC-REFRESH-TOKEN"


def creds(**over) -> StoredCredentials:
    base = dict(email="me@example.org", access_token=ACCESS, refresh_token=REFRESH, expires_at=time.time() + 3600,
                scope="https://www.googleapis.com/auth/gmail.readonly", connected_at="2026-01-01T00:00:00+00:00")
    return StoredCredentials(**(base | over))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


PROTECTORS = [pytest.param(FilePermissionProtector, id="file-permissions"), pytest.param(default_protector, id="platform-default")]


@pytest.fixture(params=PROTECTORS)
def tokens(request, tmp_path):
    return TokenStore(tmp_path / "data" / "tokens.bin", request.param())


# --- identity ---------------------------------------------------------------------------------------------------------------
def test_the_legacy_gmail_connection_has_one_stable_opaque_identity_shared_with_the_provider_layer():
    assert LEGACY_REF == SecretRef("gmail", LEGACY_MAILBOX_ID)
    assert DEFAULT_MAILBOX == MailboxRef("gmail", LEGACY_MAILBOX_ID)  # M1's provider reference and M3's credential reference agree
    assert "@" not in LEGACY_MAILBOX_ID


def test_an_email_address_is_only_a_label_never_the_identity(tokens):
    tokens.save(creds(email="someone.else@example.org"))
    (box,) = MailboxRegistry.for_tokens(tokens).list()
    assert box.ref == DEFAULT_MAILBOX and box.display_address == "someone.else@example.org"
    assert box.to_public()["address_is_identity"] is False and box.ref.mailbox_id != box.display_address


# --- compatibility with the existing Gmail credentials ----------------------------------------------------------------------------
def test_existing_credentials_are_readable_through_the_adapter_and_are_never_rewritten(tokens):
    tokens.save(creds())
    before = sha(tokens.path)
    reader = LegacyGmailSecretReader(tokens)
    assert reader.status(LEGACY_REF) is SecretStatus.AVAILABLE
    data = json.loads(reader.get(LEGACY_REF))
    assert data["email"] == "me@example.org" and data["refresh_token"] == REFRESH and data["access_token"] == ACCESS
    MailboxRegistry.for_tokens(tokens).list()
    assert sha(tokens.path) == before  # not touched: same bytes, same place
    assert tokens.load().refresh_token == REFRESH  # and the existing store still reads it exactly as before


def test_the_adapter_cannot_write_or_delete_so_it_cannot_damage_the_connection(tokens):
    tokens.save(creds())
    reader = LegacyGmailSecretReader(tokens)
    assert not hasattr(reader, "put") and not hasattr(reader, "delete")
    assert tokens.path.exists()


def test_the_adapter_only_answers_for_the_gmail_default_reference(tokens):
    tokens.save(creds())
    reader = LegacyGmailSecretReader(tokens)
    for other in (SecretRef("gmail", "second"), SecretRef("outlook", LEGACY_MAILBOX_ID), SecretRef("gmail", LEGACY_MAILBOX_ID, "backup")):
        assert reader.get(other) is None and reader.status(other) is SecretStatus.MISSING


def test_missing_and_undecryptable_credentials_are_told_apart(tokens):
    reader = LegacyGmailSecretReader(tokens)
    assert reader.status(LEGACY_REF) is SecretStatus.MISSING and reader.get(LEGACY_REF) is None
    tokens.path.parent.mkdir(parents=True, exist_ok=True)
    tokens.path.write_bytes(b"this is not a valid token file")
    assert reader.status(LEGACY_REF) is SecretStatus.UNREADABLE
    with pytest.raises(SecretUnreadable):
        reader.get(LEGACY_REF)
    assert tokens.load() is None  # existing behaviour unchanged: the Gmail flow still treats it as "not connected"


def test_connection_states_match_what_is_stored(tokens):
    registry = MailboxRegistry.for_tokens(tokens)
    assert registry.list() == []  # nothing configured: empty, not an invented mailbox
    tokens.save(creds())
    assert registry.list()[0].state is ConnectionState.CONNECTED
    tokens.mark_needs_reauth()
    assert registry.list()[0].state is ConnectionState.NEEDS_REAUTH
    tokens.path.write_bytes(b"garbage")
    unreadable = registry.list()[0]
    assert unreadable.state is ConnectionState.CREDENTIALS_UNREADABLE and unreadable.display_address is None
    assert registry.get(DEFAULT_MAILBOX).state is ConnectionState.CREDENTIALS_UNREADABLE
    assert registry.get(MailboxRef("gmail", "other")) is None


def test_unavailable_secure_storage_is_reported_not_guessed():
    class NoStorage:
        def status(self, ref):
            raise SecretStoreUnavailable()

        def get(self, ref):
            raise SecretStoreUnavailable()

    (box,) = MailboxRegistry(NoStorage(), {"backend": "unavailable", "encrypted": False, "available": False}).list()
    assert box.state is ConnectionState.STORAGE_UNAVAILABLE


def test_the_registry_describes_how_credentials_are_protected_without_saying_where(tokens):
    tokens.save(creds())
    (box,) = MailboxRegistry.for_tokens(tokens).list()
    storage = box.to_public()["credential_storage"]
    assert storage["backend"] == tokens.protector.name and storage["encrypted"] is tokens.protector.encrypted
    assert "path" not in json.dumps(box.to_public()).lower() and str(tokens.path) not in json.dumps(box.to_public())


def test_public_metadata_is_an_explicit_whitelist(tokens):
    tokens.save(creds())
    (box,) = MailboxRegistry.for_tokens(tokens).list()
    assert isinstance(box, MailboxInfo)
    assert set(box.to_public()) == {"provider", "mailbox_id", "display_address", "address_is_identity", "state", "legacy", "capabilities",
                                    "credential_storage"}
    assert box.to_public()["capabilities"] == {"server_side_search": True, "headers_only_fetch": True, "mailbox_total": True,
                                               "result_estimate": True, "stable_message_ids": True, "max_page_size": 500}
    assert box.capabilities == GmailProvider.capabilities


# --- the read-only API ---------------------------------------------------------------------------------------------------------------
class Wire:
    """A Gmail/Google endpoint that records every request, so tests can prove the API makes none."""

    def __init__(self):
        self.requests = []

    def __call__(self, request):
        self.requests.append(str(request.url))
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.REFRESHED-SYNTHETIC", "expires_in": 3600})
        return fake_google(request)


def test_startup_and_the_endpoint_work_without_any_gmail_credentials(settings):
    wire = Wire()
    app, client = make_app(settings, wire)
    r = client.get("/api/mailboxes")
    assert r.status_code == 200 and r.json()["mailboxes"] == []
    assert set(r.json()["secret_storage"]) == {"backend", "encrypted", "available"}
    assert client.get("/api/gmail/status").json()["connected"] is False  # the existing route is unchanged
    assert not (settings.data_dir / "mailbox-secrets").exists() and not settings.token_path.exists()  # nothing was created
    assert wire.requests == []


def test_the_endpoint_returns_safe_metadata_and_never_secrets_or_locations(settings):
    app, client = make_app(settings, Wire())
    store_credentials(app, email="me@example.org", access_token=ACCESS, refresh_token=REFRESH)
    body = client.get("/api/mailboxes")
    text = body.text
    assert body.status_code == 200
    (box,) = body.json()["mailboxes"]
    assert (box["provider"], box["mailbox_id"], box["display_address"], box["state"], box["legacy"]) == (
        "gmail", "default", "me@example.org", "connected", True)
    for secret in (ACCESS, REFRESH, "access-1", "refresh-1"):
        assert secret not in text
    assert "tokens.bin" not in text and str(settings.data_dir) not in text and "expires_at" not in text and "scope" not in box


def test_listing_mailboxes_makes_no_network_request_and_changes_no_file(settings):
    wire = Wire()
    app, client = make_app(settings, wire)
    store_credentials(app)
    before = sha(settings.token_path)
    for _ in range(3):
        assert client.get("/api/mailboxes").status_code == 200
    assert wire.requests == [] and sha(settings.token_path) == before


def test_the_endpoint_is_strictly_read_only_and_keeps_the_local_protections(settings):
    app, client = make_app(settings, Wire())
    store_credentials(app)
    before = sha(settings.token_path)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/api/mailboxes", headers=H).status_code == 405  # no mutation exists
    assert client.post("/api/mailboxes").status_code == 403  # the local-only header guard still applies to writes
    assert client.get("/api/mailboxes", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/mailboxes", headers={"Origin": "http://localhost:5173"}).status_code == 200
    assert sha(settings.token_path) == before


def test_the_existing_gmail_routes_are_unchanged_next_to_the_new_endpoint(settings):
    app, client = make_app(settings, Wire())
    store_credentials(app)
    status = client.get("/api/gmail/status").json()
    assert status["connected"] is True and status["email"] == "me@gmail.com" and "token_protection" in status
    paths = set(app.openapi()["paths"])
    assert {"/api/gmail/status", "/api/gmail/authorize", "/api/gmail/verify", "/api/gmail/disconnect", "/api/mailboxes"} <= paths
    assert app.openapi()["paths"]["/api/mailboxes"].keys() == {"get"}  # the only method the new route offers


def test_needs_reauth_and_unreadable_files_show_up_in_the_api(settings):
    app, client = make_app(settings, Wire())
    store_credentials(app)
    app.state.ctx.tokens.mark_needs_reauth()
    assert client.get("/api/mailboxes").json()["mailboxes"][0]["state"] == "needs_reauth"
    settings.token_path.write_bytes(b"garbage")
    assert client.get("/api/mailboxes").json()["mailboxes"][0]["state"] == "credentials_unreadable"
    assert client.get("/api/gmail/status").json()["connected"] is False  # the old route's behaviour is unchanged


def test_nothing_secret_is_logged_while_using_the_endpoint(settings, caplog):
    caplog.set_level(logging.DEBUG)
    app, client = make_app(settings, Wire())
    store_credentials(app, access_token=ACCESS, refresh_token=REFRESH)
    client.get("/api/mailboxes")
    client.get("/api/gmail/status")
    assert ACCESS not in caplog.text and REFRESH not in caplog.text and "SYNTHETIC" not in caplog.text


# --- Gmail login and refresh still work with the same credentials ----------------------------------------------------------------------
def test_an_expired_token_is_still_refreshed_and_persisted_and_the_registry_follows(settings):
    wire = Wire()
    app, client = make_app(settings, wire)
    store_credentials(app, access_token="expired", expires_at=time.time() - 10)
    assert app.state.ctx.session.access_token() == "ya29.REFRESHED-SYNTHETIC"  # the untouched refresh path
    saved = app.state.ctx.tokens.load()
    assert saved.access_token == "ya29.REFRESHED-SYNTHETIC" and saved.refresh_token == "refresh-1"  # refresh token kept
    box = client.get("/api/mailboxes").json()["mailboxes"][0]
    assert box["state"] == "connected" and "REFRESHED" not in json.dumps(box)
    assert isinstance(app.state.ctx.session, GmailSession)


def test_a_revoked_grant_flags_reauth_exactly_as_before(settings):
    def revoked(request):
        return httpx.Response(400, json={"error": "invalid_grant"}) if request.url.host == "oauth2.googleapis.com" else fake_google(request)

    app, client = make_app(settings, revoked)
    store_credentials(app, expires_at=time.time() - 10)
    from app.gmail.session import ReauthRequired
    with pytest.raises(ReauthRequired):
        app.state.ctx.session.access_token()
    assert client.get("/api/mailboxes").json()["mailboxes"][0]["state"] == "needs_reauth"


# --- the old phone number is stored exactly as before -----------------------------------------------------------------------------------
def test_the_phone_number_keeps_its_file_encryption_and_location_and_is_not_touched(settings):
    app, client = make_app(settings, Wire())
    assert settings.phone_path == settings.data_dir / "phone.bin" and settings.token_path == settings.data_dir / "tokens.bin"
    store = PhoneStore(settings.phone_path)
    store.save(PhoneConfig("+4917612345678", "+4917600000000", "DE"))
    before = sha(settings.phone_path)
    store_credentials(app)
    client.get("/api/mailboxes")
    client.get("/api/phone")
    assert sha(settings.phone_path) == before
    assert PhoneStore(settings.phone_path).load().old_e164 == "+4917612345678"
    if default_protector().name == "windows-dpapi":
        assert b"+4917612345678" not in settings.phone_path.read_bytes()  # still encrypted on disk
    assert "4917612345678" not in client.get("/api/mailboxes").text  # and the registry never mentions it
