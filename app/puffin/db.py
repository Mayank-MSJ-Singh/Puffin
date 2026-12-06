"""PostgreSQL connection helpers and settings for Puffin."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

DEFAULT_DATABASE_URL = "postgresql://puffin:puffin_dev@localhost:55432/puffin"


def get_database_url() -> str:
    return os.environ.get("PUFFIN_DATABASE_URL", DEFAULT_DATABASE_URL)


@contextmanager
def get_connection(database_url: str | None = None) -> Iterator[psycopg.Connection]:
    """Open a PostgreSQL connection with dict rows enabled."""
    url = database_url or get_database_url()
    with psycopg.connect(url, row_factory=dict_row) as conn:
        yield conn
