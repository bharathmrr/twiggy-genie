"""Vercel entry point. Vercel's FastAPI support finds `app` in a root index.py and keeps the request path as is."""
from app.main import app  # noqa: F401
