"""Guard capabilities that still require the local execution stack."""

from fastapi import HTTPException, Request

PREVIEW_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PREVIEW_ALLOWED_WRITES = frozenset({
    ("POST", "/auth/github/callback"),
    ("POST", "/auth/installations/refresh"),
    ("POST", "/auth/logout"),
})
PREVIEW_UNAVAILABLE = "This operation is unavailable in the HTTP preview."


def require_local_execution(request: Request) -> None:
    if getattr(request.app.state, "http_preview", False):
        raise HTTPException(503, PREVIEW_UNAVAILABLE)
