import base64
import json
import time
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.analysis.models import EmailRecord
from app.config import Settings
from app.gmail.tokens import StoredCredentials
from app.main import create_app

CLIENT_SECRET = {
    "installed": {
        "client_id": "test-client.apps.googleusercontent.com",
        "client_secret": "test-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
}


@pytest.fixture
def settings(tmp_path) -> Settings:
    secrets_file = tmp_path / "client_secret.json"
    secrets_file.write_text(json.dumps(CLIENT_SECRET))
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        google_client_secrets_file=secrets_file,
        frontend_url="http://localhost:5173",
    )


def make_app(settings: Settings, handler):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    app = create_app(settings, http=http)
    client = TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False)
    return app, client


def store_credentials(app, **overrides) -> StoredCredentials:
    creds = StoredCredentials(
        email="me@gmail.com",
        access_token="access-1",
        refresh_token="refresh-1",
        expires_at=time.time() + 3600,
        scope="https://www.googleapis.com/auth/gmail.readonly",
        connected_at="2026-01-01T00:00:00+00:00",
    )
    for k, v in overrides.items():
        setattr(creds, k, v)
    app.state.ctx.tokens.save(creds)
    return creds


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_resource(mid: str, sender: str, subject: str, body: str = "", snippet: str = "") -> dict:
    """Shaped like a real Gmail API `users.messages.get?format=full` response."""
    return {
        "id": mid,
        "snippet": snippet or body[:100],
        "internalDate": str(int(datetime(2025, 5, 1, tzinfo=UTC).timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "parts": [{"mimeType": "text/plain", "body": {"size": len(body), "data": b64(body)}}],
        },
    }


def record(sender: str, subject: str, body: str = "", snippet: str = "") -> EmailRecord:
    return EmailRecord("m1", sender, subject, datetime(2025, 5, 1, tzinfo=UTC), snippet or body[:100], body)
