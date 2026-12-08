"""Shared pytest configuration (custom markers)."""
from __future__ import annotations


def pytest_configure(config) -> None:
    config.addinivalue_line(
        "markers",
        "pg: tests requiring a real PostgreSQL instance (set DATABASE_URL)",
    )
