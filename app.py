"""Vercel FastAPI entrypoint for the HTTP compatibility preview."""

from backend.main import create_app

app = create_app(http_preview=True)
