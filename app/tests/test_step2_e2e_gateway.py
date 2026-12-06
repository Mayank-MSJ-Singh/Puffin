"""End-to-end Step 2 test: Browser/Client -> Rust Gateway -> FastAPI -> PostgreSQL."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db.seed import seed_snapshot  # noqa: E402
from fixtures.variants import load_flagship_snapshot, make_missing_amendment_variant  # noqa: E402
from puffin.db import get_connection  # noqa: E402


def _prereqs_available() -> bool:
    gateway_bin = REPO_ROOT / "gateway" / "target" / "debug" / "puffin-gateway"
    if not gateway_bin.exists():
        return False
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.OperationalError:
        return False


pytestmark = pytest.mark.skipif(
    not _prereqs_available(),
    reason="PostgreSQL container or built puffin-gateway binary not available",
)


def _wait_ready(url: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=1.0)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    raise AssertionError(f"Service did not become ready at {url}")


def test_full_rust_python_postgres_flow() -> None:
    seed_snapshot(load_flagship_snapshot(), activate=True)
    missing = make_missing_amendment_variant()
    missing.publication_id = "test-e2e-missing-a2"
    seed_snapshot(missing, activate=False)

    py_port = 18000
    gw_port = 18080
    gateway_bin = REPO_ROOT / "gateway" / "target" / "debug" / "puffin-gateway"

    py_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "puffin.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(py_port),
        ],
        cwd=str(REPO_ROOT / "app"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    gw_env = {
        **os.environ,
        "PUFFIN_GATEWAY_BIND": f"127.0.0.1:{gw_port}",
        "PUFFIN_PYTHON_API_URL": f"http://127.0.0.1:{py_port}",
        "PUFFIN_WEB_DIR": str(REPO_ROOT / "web"),
    }
    gw_proc = subprocess.Popen(
        [str(gateway_bin)],
        cwd=str(REPO_ROOT),
        env=gw_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        base = f"http://127.0.0.1:{gw_port}"
        _wait_ready(f"{base}/healthz")

        with httpx.Client(base_url=base, timeout=15.0) as client:
            # 1. Static UI served at /
            ui = client.get("/")
            assert ui.status_code == 200
            assert "Puffin" in ui.text

            # 2. Auth enforced on /v1/*
            unauth = client.get("/v1/publications")
            assert unauth.status_code == 401

            # 3. Login sets session cookie and returns user identity
            login = client.post("/auth/login", json={"token": "puffin-demo-analyst"})
            assert login.status_code == 200
            assert login.json()["user_id"] == "analyst-demo"

            # 4. Flagship form investigation through Rust -> FastAPI -> Postgres
            created = client.post(
                "/v1/investigations",
                json={
                    "vendor_query": "Alpha Components",
                    "incident_date": "2026-03-12",
                    "threshold_amount": "50000.00",
                    "currency": "USD",
                },
            )
            assert created.status_code == 202
            inv_id = created.json()["investigation_id"]

            # 5. Stream SSE events until completed
            events: list[str] = []
            with client.stream("GET", f"/v1/investigations/{inv_id}/events") as sse:
                assert sse.status_code == 200
                for line in sse.iter_lines():
                    if line.startswith("event: "):
                        events.append(line.removeprefix("event: "))
            assert "completed" in events

            res = client.get(f"/v1/investigations/{inv_id}")
            assert res.status_code == 200
            body = res.json()
            assert body["result"]["outcome"] == "answered"
            assert body["result"]["orders"][0]["order_id"] == "SO-101"
            assert body["result"]["orders"][0]["order_value"] == "62000.00"
            assert body["result"]["orders"][0]["exposed_line_value"] == "12000.00"
            assert body["result"]["contract"]["revision"] == "A2"

            # 6. Document page lookup through Rust
            doc = client.get("/v1/documents/A2/pages/2")
            assert doc.status_code == 200
            assert doc.json()["clauses"][0]["clause"] == "4.2"

            # 7. Missing amendment publication returns partial outcome
            partial_create = client.post(
                "/v1/investigations",
                json={
                    "vendor_query": "Alpha Components",
                    "incident_date": "2026-03-12",
                    "publication_id": "test-e2e-missing-a2",
                },
            )
            assert partial_create.status_code == 202
            p_id = partial_create.json()["investigation_id"]
            with client.stream("GET", f"/v1/investigations/{p_id}/events") as sse:
                for _ in sse.iter_lines():
                    pass
            p_res = client.get(f"/v1/investigations/{p_id}").json()
            assert p_res["result"]["outcome"] == "partial"
            assert p_res["result"]["orders"][0]["order_id"] == "SO-101"
            assert p_res["result"]["contract_status"] == "unresolved"
    finally:
        gw_proc.terminate()
        py_proc.terminate()
        gw_proc.wait(timeout=5)
        py_proc.wait(timeout=5)
