import base64
import hashlib
import json
import os
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.gmail import oauth
from app.gmail.session import GmailSession, ReauthRequired
from app.gmail.tokens import FilePermissionProtector, StoredCredentials, TokenStore, default_protector
from tests.conftest import CLIENT_SECRET

REDIRECT = "http://127.0.0.1:8000/api/gmail/callback"


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(CLIENT_SECRET))
    return oauth.load_client_config(p)


def _creds(**kw):
    base = dict(email="me@gmail.com", access_token="a", refresh_token="r", expires_at=time.time() + 3600,
                scope=oauth.GMAIL_READONLY_SCOPE, connected_at="2026-01-01T00:00:00+00:00")
    return StoredCredentials(**{**base, **kw})


# --- client config ------------------------------------------------------------------
def test_missing_and_wrong_type_client_file(tmp_path):
    with pytest.raises(oauth.OAuthError) as e:
        oauth.load_client_config(tmp_path / "nope.json")
    assert e.value.code == "client_secrets_missing"
    web = tmp_path / "web.json"
    web.write_text(json.dumps({"web": {"client_id": "x", "client_secret": "y"}}))
    with pytest.raises(oauth.OAuthError) as e:
        oauth.load_client_config(web)
    assert e.value.code == "client_secrets_wrong_type"


def test_client_file_with_foreign_endpoint_is_rejected(tmp_path):
    evil = {"installed": {**CLIENT_SECRET["installed"], "token_uri": "https://evil.example/token"}}
    p = tmp_path / "e.json"
    p.write_text(json.dumps(evil))
    with pytest.raises(oauth.OAuthError):
        oauth.load_client_config(p)


# --- authorization URL / state ---------------------------------------------------------
def test_authorization_url_uses_readonly_scope_pkce_and_state(cfg):
    state, verifier = "STATE", "V" * 64
    q = parse_qs(urlparse(oauth.build_authorization_url(cfg, REDIRECT, state, verifier)).query)
    assert q["scope"] == [oauth.GMAIL_READONLY_SCOPE]
    assert q["state"] == [state] and q["redirect_uri"] == [REDIRECT]
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == [expected]
    assert "client_secret" not in q


def test_state_is_single_use_unknown_rejected_and_expires():
    now = [0.0]
    pending = oauth.PendingAuthorizations(ttl_seconds=10, clock=lambda: now[0])
    state, verifier = pending.create()
    assert pending.consume("forged") is None
    assert pending.consume(None) is None
    assert pending.consume(state) == verifier
    assert pending.consume(state) is None  # replay
    state2, _ = pending.create()
    now[0] = 11.0
    assert pending.consume(state2) is None  # expired


# --- token exchange / refresh --------------------------------------------------------------
def _http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_exchange_code_sends_verifier_and_requires_scope_and_refresh_token(cfg):
    seen = {}

    def handler(req):
        seen.update(parse_qs(req.content.decode()))
        return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "expires_in": 3600,
                                         "scope": oauth.GMAIL_READONLY_SCOPE})

    body = oauth.exchange_code(_http(handler), cfg, "CODE", "VERIFIER", REDIRECT)
    assert body["refresh_token"] == "R"
    assert seen["code_verifier"] == ["VERIFIER"] and seen["grant_type"] == ["authorization_code"]

    def no_scope(req):
        return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "scope": "openid"})

    with pytest.raises(oauth.OAuthError) as e:
        oauth.exchange_code(_http(no_scope), cfg, "c", "v", REDIRECT)
    assert e.value.code == "scope_not_granted"

    def no_refresh(req):
        return httpx.Response(200, json={"access_token": "A", "scope": oauth.GMAIL_READONLY_SCOPE})

    with pytest.raises(oauth.OAuthError) as e:
        oauth.exchange_code(_http(no_refresh), cfg, "c", "v", REDIRECT)
    assert e.value.code == "no_refresh_token"


def test_token_endpoint_error_exposes_only_error_code(cfg):
    def handler(req):
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "secret detail"})

    with pytest.raises(oauth.OAuthError) as e:
        oauth.exchange_code(_http(handler), cfg, "c", "v", REDIRECT)
    assert e.value.code == "invalid_grant" and "secret detail" not in str(e.value)


def test_session_refreshes_expired_token_and_persists_it(tmp_path, cfg):
    store = TokenStore(tmp_path / "t.bin", FilePermissionProtector())
    store.save(_creds(access_token="old", expires_at=time.time() - 5))

    def handler(req):
        assert parse_qs(req.content.decode())["refresh_token"] == ["r"]
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    session = GmailSession(store, lambda: cfg, _http(handler))
    assert session.access_token() == "new"
    saved = store.load()
    assert saved.access_token == "new" and saved.refresh_token == "r"  # refresh token retained


def test_session_valid_token_not_refreshed_and_revoked_grant_flags_reauth(tmp_path, cfg):
    store = TokenStore(tmp_path / "t.bin", FilePermissionProtector())
    store.save(_creds())

    def boom(req):
        raise AssertionError("must not call Google")

    assert GmailSession(store, lambda: cfg, _http(boom)).access_token() == "a"

    def revoked(req):
        return httpx.Response(400, json={"error": "invalid_grant"})

    session = GmailSession(store, lambda: cfg, _http(revoked))
    with pytest.raises(ReauthRequired):
        session.access_token(force_refresh=True)
    assert store.load().needs_reauth is True
    with pytest.raises(ReauthRequired):
        session.access_token()


def test_revoke_token_reports_google_result():
    assert oauth.revoke_token(_http(lambda r: httpx.Response(200)), "t") is True
    assert oauth.revoke_token(_http(lambda r: httpx.Response(400)), "t") is False

    def down(req):
        raise httpx.ConnectError("offline")

    assert oauth.revoke_token(_http(down), "t") is False


# --- token store -----------------------------------------------------------------------------
def test_token_store_roundtrip_delete_and_no_plaintext_on_disk(tmp_path):
    store = TokenStore(tmp_path / "d" / "t.bin")  # platform default protector
    assert store.load() is None
    store.save(_creds(refresh_token="SUPER-SECRET-REFRESH"))
    assert store.load().refresh_token == "SUPER-SECRET-REFRESH"
    if default_protector().name == "windows-dpapi":
        assert b"SUPER-SECRET-REFRESH" not in (tmp_path / "d" / "t.bin").read_bytes()
    assert store.delete() is True
    assert store.load() is None and not (tmp_path / "d" / "t.bin").exists()
    assert store.delete() is False


def test_corrupt_token_file_is_treated_as_not_connected(tmp_path):
    p = tmp_path / "t.bin"
    p.write_bytes(os.urandom(64))
    assert TokenStore(p).load() is None
