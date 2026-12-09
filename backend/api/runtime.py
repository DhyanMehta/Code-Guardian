"""Guard capabilities that still require the local execution stack."""

from fastapi import HTTPException, Request


def require_local_execution(request: Request) -> None:
    if getattr(request.app.state, "http_preview", False):
        raise HTTPException(503, "This operation is unavailable in the HTTP preview.")
