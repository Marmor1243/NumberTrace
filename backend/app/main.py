import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api import accounts, gmail, mailboxes, phone, reanalysis, scans, system
from app.config import Settings, get_settings
from app.context import AppContext
from app.db import init_db
from app.gmail.oauth import PendingAuthorizations
from app.gmail.session import GmailSession
from app.gmail.tokens import TokenStore
from app.phone.store import PhoneStore
from app.services.repository import Repository

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "x-numbertrace"


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs full request URLs at INFO; keep it quiet so nothing sensitive can end up in logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def create_app(settings: Settings | None = None, http: httpx.Client | None = None) -> FastAPI:
    settings = settings or get_settings()
    _configure_logging()
    http = http or httpx.Client(timeout=20, follow_redirects=False)

    init_db(settings.db_path)
    repo = Repository(settings.db_path)
    tokens = TokenStore(settings.token_path)
    ctx = AppContext(
        settings=settings,
        http=http,
        repo=repo,
        tokens=tokens,
        phone=PhoneStore(settings.phone_path),
        pending=PendingAuthorizations(settings.oauth_state_ttl_seconds),
        session=None,  # type: ignore[arg-type]  # set below (needs ctx.oauth_config)
    )
    ctx.session = GmailSession(tokens, ctx.oauth_config, http)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        ctx.reconcile_scans()
        yield
        http.close()

    app = FastAPI(title="NumberTrace API", version=__version__, lifespan=lifespan)
    app.state.ctx = ctx
    allowed_origins = settings.allowed_origins

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        # FastAPI's default handler echoes the submitted values back; that could leak a phone number.
        errors = [{"loc": [str(x) for x in e["loc"]], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse({"detail": {"code": "validation_error", "message": "Invalid request.", "errors": errors}}, status_code=422)

    @app.middleware("http")
    async def local_only_guard(request: Request, call_next):
        forbidden = JSONResponse({"detail": {"code": "forbidden", "message": "Request blocked."}}, status_code=403)
        # Any request that declares a foreign Origin is refused outright (reads included), so other web pages or
        # local apps can't use this API even where CORS would merely hide the response.
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            return forbidden
        # Browsers label localhost -> 127.0.0.1 calls "cross-site", so the frontend is recognised by its Origin.
        # Cross-site requests with no allowed Origin (e.g. another page's no-cors request) are refused; the only
        # other legitimate cross-site request is Google's top-level redirect to the OAuth callback.
        if (
            request.headers.get("sec-fetch-site") == "cross-site"
            and origin not in allowed_origins
            and request.url.path != "/api/gmail/callback"
        ):
            return forbidden
        # A custom header forces a CORS preflight on writes, which only the allowed origin passes.
        if request.method not in _SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            return forbidden
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        # PATCH is required: migration status, notes and priority are saved with PATCH. Without it the browser rejects the
        # CORS preflight and every save silently fails (a test in test_cors.py sends real preflights for each method).
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-NumberTrace"],
        allow_credentials=False,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    for module in (system, gmail, mailboxes, phone, scans, reanalysis, accounts):
        app.include_router(module.router)
    return app


def app_factory() -> FastAPI:
    return create_app()
