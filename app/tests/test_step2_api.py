"""Step 2 FastAPI endpoint tests against PostgreSQL."""

from __future__ import annotations

from pathlib import Path
import sys
import time

from fastapi.testclient import TestClient
import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db.seed import seed_snapshot  # noqa: E402
from fixtures.variants import load_flagship_snapshot, make_missing_amendment_variant  # noqa: E402
from puffin.db import get_connection  # noqa: E402
from puffin.main import app  # noqa: E402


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


def _poll_result(client: TestClient, inv_id: str, headers: dict[str, str]) -> dict:
    for _ in range(40):
        resp = client.get(f"/v1/investigations/{inv_id}", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        if body["lifecycle_status"] in {"completed", "failed", "cancelled"}:
            return body
        time.sleep(0.05)
    raise AssertionError("Investigation did not reach terminal state in time")


def test_fastapi_form_investigation_and_document_page() -> None:
    seed_snapshot(load_flagship_snapshot(), activate=True)
    headers = {"X-Puffin-User": "analyst-1"}

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200

        create_resp = client.post(
            "/v1/investigations",
            headers=headers,
            json={
                "vendor_query": "Alpha Components",
                "incident_date": "2026-03-12",
                "threshold_amount": "50000.00",
                "currency": "USD",
            },
        )
        assert create_resp.status_code == 202
        inv_id = create_resp.json()["investigation_id"]

        done = _poll_result(client, inv_id, headers)
        assert done["lifecycle_status"] == "completed"
        assert done["result"]["outcome"] == "answered"
        assert done["result"]["orders"][0]["order_id"] == "SO-101"
        assert done["result"]["contract"]["revision"] == "A2"
        assert "Source: A2, page 2, clause 4.2." in done["rendered_answer"]

        # Ownership check: another user gets 403
        forbidden = client.get(
            f"/v1/investigations/{inv_id}",
            headers={"X-Puffin-User": "analyst-2"},
        )
        assert forbidden.status_code == 403

        # Recorded document page endpoint
        page_resp = client.get("/v1/documents/A2/pages/2")
        assert page_resp.status_code == 200
        assert page_resp.json()["clauses"][0]["clause"] == "4.2"


def test_fastapi_missing_amendment_produces_partial_answer() -> None:
    missing = make_missing_amendment_variant()
    missing.publication_id = "test-api-missing-a2"
    seed_snapshot(missing, activate=False)
    headers = {"X-Puffin-User": "analyst-1"}

    with TestClient(app) as client:
        create_resp = client.post(
            "/v1/investigations",
            headers=headers,
            json={
                "vendor_query": "Alpha Components",
                "incident_date": "2026-03-12",
                "publication_id": "test-api-missing-a2",
            },
        )
        assert create_resp.status_code == 202
        done = _poll_result(client, create_resp.json()["investigation_id"], headers)
        assert done["lifecycle_status"] == "completed"
        assert done["result"]["outcome"] == "partial"
        assert done["result"]["orders"][0]["order_id"] == "SO-101"
        assert done["result"]["contract_status"] == "unresolved"
