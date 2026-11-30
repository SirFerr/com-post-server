"""ASGI entry point for the standalone ML console."""

from .main import create_app

app = create_app(role="ml")
