"""Step 2 PostgreSQL integration tests (requires running PostgreSQL from deploy/compose.yml)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import sys

import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db.seed import seed_snapshot  # noqa: E402
from fixtures.variants import (  # noqa: E402
    load_flagship_snapshot,
    make_duplicate_path_variant,
    make_missing_amendment_variant,
)
from puffin.db import get_connection  # noqa: E402
from puffin.domain import InvestigationIntent, InvestigationOutcome  # noqa: E402
from puffin.workflow import run_postgres_investigation  # noqa: E402


def _pg_available() -> bool:
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.OperationalError:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL container not reachable from current environment",
)


def test_postgres_flagship_and_variants() -> None:
    # Seed and verify flagship case
    flagship = load_flagship_snapshot()
    seed_snapshot(flagship, activate=True)

    intent = InvestigationIntent(
        vendor_query="Alpha Components",
        incident_date=date(2026, 3, 12),
        threshold_amount=Decimal("50000.00"),
        currency="USD",
    )

    with get_connection() as conn:
        res = run_postgres_investigation(conn, intent)
        assert res.outcome == InvestigationOutcome.ANSWERED
        assert len(res.orders) == 1
        assert res.orders[0].order_id == "SO-101"
        assert res.orders[0].order_value == Decimal("62000.00")
        assert res.orders[0].exposed_line_value == Decimal("12000.00")
        assert res.orders[0].paths == [["V-17", "C-8", "P-3"]]
        assert res.contract is not None
        assert res.contract.revision == "A2"
        assert res.contract.page == 2
        assert res.contract.clause == "4.2"

        # Test duplicate supply path variant under its own publication_id
        dup = make_duplicate_path_variant()
        dup.publication_id = "test-dup-path"
        seed_snapshot(dup, activate=False)
        dup_res = run_postgres_investigation(conn, intent, publication_id="test-dup-path")
        assert len(dup_res.orders) == 1
        assert dup_res.orders[0].exposed_line_value == Decimal("12000.00")
        assert len(dup_res.orders[0].paths) == 2

        # Test missing signed amendment variant -> partial outcome
        missing = make_missing_amendment_variant()
        missing.publication_id = "test-missing-amendment"
        seed_snapshot(missing, activate=False)
        part_res = run_postgres_investigation(conn, intent, publication_id="test-missing-amendment")
        assert part_res.outcome == InvestigationOutcome.PARTIAL
        assert part_res.contract_status == "unresolved"
        assert part_res.contract is None
        assert len(part_res.orders) == 1
        assert part_res.orders[0].order_id == "SO-101"

    # Re-activate flagship at the end
    seed_snapshot(flagship, activate=True)
