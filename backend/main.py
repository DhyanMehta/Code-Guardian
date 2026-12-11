"""CodeGuardian AI — FastAPI application entrypoint.

Run locally (with the backend/venv active):

    uvicorn backend.main:app --reload
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Request
from fastapi.responses import JSONResponse

from backend.api import auth, autofix, health, installations, metrics, reviews, standards, webhooks, profile
from backend.api.runtime import PREVIEW_ALLOWED_WRITES, PREVIEW_UNAVAILABLE, PREVIEW_WRITE_METHODS
from backend.config import get_settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup/shutdown hooks."""
    logger.info("CodeGuardian AI backend starting up.")
    yield
    logger.info("CodeGuardian AI backend shutting down.")


def create_app(*, http_preview: bool = False) -> FastAPI:
    app = FastAPI(
        title="CodeGuardian AI",
        description=(
            "Autonomous multi-agent code review and DevSecOps platform. "
            "Session 8: GitHub App multi-tenant reviews, OAuth, and installations."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )

    app.state.http_preview = http_preview

    # The dashboard is served from a separate dev-server origin, so the browser needs
    # CORS headers to call this API at all. An explicit origin list rather than "*":
    # these endpoints push branches and record human approvals, so an arbitrary page
    # must not be able to drive them.
    _cors_origins = get_settings().cors_origins()
    logger.info("CORS allowed origins: %s", _cors_origins or "(none configured)")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        expose_headers=["Retry-After"],
        allow_headers=["Content-Type", "Authorization", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def protect_browser_mutations(request: Request, call_next):
        if http_preview and not get_settings().cookie_secure and not request.url.path.startswith("/health/"):
            return JSONResponse({"detail": "The HTTP preview requires secure cookies."}, status_code=503)
        if request.method in PREVIEW_WRITE_METHODS and request.url.path != "/webhooks/github":
            origin = request.headers.get("origin")
            if (origin and origin not in _cors_origins) or (
                not origin and request.headers.get("sec-fetch-site") in {"same-site", "cross-site"}
            ):
                return JSONResponse({"detail": "Origin is not allowed."}, status_code=403)
        if http_preview and request.method in PREVIEW_WRITE_METHODS:
            if (request.method, request.url.path) not in PREVIEW_ALLOWED_WRITES:
                return JSONResponse({"detail": PREVIEW_UNAVAILABLE}, status_code=503)
        response = await call_next(request)
        if request.url.path == "/auth/github/callback":
            response.delete_cookie("oauth_state", secure=get_settings().cookie_secure, httponly=True, samesite="lax")
        return response

    app.include_router(health.router)
    app.include_router(webhooks.router)
    app.include_router(reviews.router)
    app.include_router(metrics.router)
    app.include_router(autofix.router)
    app.include_router(auth.router)
    app.include_router(installations.router)
    app.include_router(standards.router)
    app.include_router(profile.router)


    @app.get("/", tags=["meta"])
    def root() -> dict[str, str]:
        """Basic service banner."""
        return {"service": "CodeGuardian AI", "version": app.version, "docs": "/docs"}

    return app


app = create_app()
