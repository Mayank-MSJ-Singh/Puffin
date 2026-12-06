"""Private FastAPI investigation service for Puffin (Step 2)."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
import json
from typing import Any
import uuid

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
import psycopg
from pydantic import BaseModel, model_validator

from puffin.db import get_connection
from puffin.domain import InvestigationIntent, InvestigationResult
from puffin.models import OllamaClient, parse_intent_with_model
from puffin.render import render_text_answer
from puffin.tools.contracts import get_document_page_pg
from puffin.tools.orders import get_active_publication
from puffin.workflow import run_postgres_investigation

app = FastAPI(title="Puffin Investigation API", version="0.2.0")

TERMINAL_STATES = {"completed", "failed", "cancelled"}


class CreateInvestigationRequest(BaseModel):
    """Accepts either free-text question or structured incident form fields."""

    question: str | None = None
    vendor_query: str | None = None
    incident_date: date | None = None
    threshold_amount: Decimal = Decimal("50000.00")
    currency: str = "USD"
    publication_id: str | None = None

    @model_validator(mode="after")
    def _validate_mode(self) -> CreateInvestigationRequest:
        has_text = bool(self.question and self.question.strip())
        has_form = bool(self.vendor_query and self.incident_date is not None)
        if not has_text and not has_form:
            raise ValueError("Provide either 'question' or both 'vendor_query' and 'incident_date'.")
        return self


def _record_event(
    conn: psycopg.Connection,
    investigation_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT INTO investigation_events (investigation_id, event_type, payload)
        VALUES (%s, %s, %s::jsonb)
        """,
        (investigation_id, event_type, json.dumps(payload)),
    )


def _execute_investigation_job(
    investigation_id: str,
    req_data: dict[str, Any],
    publication_id: str,
) -> None:
    """Background worker transitioning queued -> running -> completed/failed/cancelled."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT lifecycle_status FROM investigations WHERE investigation_id = %s",
            (investigation_id,),
        ).fetchone()
        if row is None or row["lifecycle_status"] == "cancelled":
            return

        conn.execute(
            """
            UPDATE investigations
            SET lifecycle_status = 'running', updated_at = now()
            WHERE investigation_id = %s AND lifecycle_status = 'queued'
            """,
            (investigation_id,),
        )
        _record_event(conn, investigation_id, "running", {"publication_id": publication_id})
        conn.commit()

    try:
        req = CreateInvestigationRequest.model_validate(req_data)
        if req.vendor_query and req.incident_date is not None:
            intent = InvestigationIntent(
                vendor_query=req.vendor_query,
                incident_date=req.incident_date,
                threshold_amount=req.threshold_amount,
                currency=req.currency,
            )
            intent_source = "form"
        else:
            intent, _ = parse_intent_with_model(OllamaClient(), req.question or "")
            intent_source = "ollama"

        with get_connection() as conn:
            # Check cancellation before running/saving final result.
            cur_status = conn.execute(
                "SELECT lifecycle_status FROM investigations WHERE investigation_id = %s",
                (investigation_id,),
            ).fetchone()
            if cur_status and cur_status["lifecycle_status"] == "cancelled":
                return

            _record_event(
                conn,
                investigation_id,
                "intent_resolved",
                {"source": intent_source, "intent": intent.model_dump(mode="json")},
            )
            result: InvestigationResult = run_postgres_investigation(
                conn,
                intent,
                publication_id=publication_id,
            )
            rendered = render_text_answer(result)
            payload = {
                "result": result.model_dump(mode="json"),
                "rendered_answer": rendered,
            }

            updated = conn.execute(
                """
                UPDATE investigations
                SET lifecycle_status = 'completed',
                    result_json = %s::jsonb,
                    updated_at = now()
                WHERE investigation_id = %s
                  AND lifecycle_status IN ('queued', 'running')
                RETURNING lifecycle_status
                """,
                (json.dumps(payload), investigation_id),
            ).fetchone()
            if updated is not None:
                _record_event(
                    conn,
                    investigation_id,
                    "completed",
                    {"outcome": result.outcome.value},
                )
            conn.commit()
    except Exception as exc:
        with get_connection() as conn:
            updated = conn.execute(
                """
                UPDATE investigations
                SET lifecycle_status = 'failed',
                    error_message = %s,
                    updated_at = now()
                WHERE investigation_id = %s
                  AND lifecycle_status IN ('queued', 'running')
                RETURNING lifecycle_status
                """,
                (str(exc), investigation_id),
            ).fetchone()
            if updated is not None:
                _record_event(conn, investigation_id, "failed", {"error": str(exc)})
            conn.commit()


@app.get("/healthz")
def healthz() -> dict[str, str]:
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL unavailable: {exc}") from exc


@app.get("/v1/publications")
def list_publications() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT publication_id, as_of_date, status, is_active
            FROM publications
            ORDER BY is_active DESC, created_at DESC
            """
        ).fetchall()
    return [
        {
            "publication_id": r["publication_id"],
            "as_of_date": r["as_of_date"].isoformat(),
            "status": r["status"],
            "is_active": r["is_active"],
        }
        for r in rows
    ]


@app.post("/v1/investigations", status_code=status.HTTP_202_ACCEPTED)
def create_investigation(
    body: CreateInvestigationRequest,
    background_tasks: BackgroundTasks,
    x_puffin_user: str = Header(default="analyst-demo"),
    idempotency_key: str | None = Header(default=None),
) -> dict[str, Any]:
    with get_connection() as conn:
        if idempotency_key:
            existing = conn.execute(
                """
                SELECT investigation_id, owner_id, lifecycle_status
                FROM investigations
                WHERE idempotency_key = %s
                """,
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if existing["owner_id"] != x_puffin_user:
                    raise HTTPException(status_code=403, detail="Forbidden")
                inv_id = existing["investigation_id"]
                return {
                    "investigation_id": inv_id,
                    "lifecycle_status": existing["lifecycle_status"],
                    "status_url": f"/v1/investigations/{inv_id}",
                    "events_url": f"/v1/investigations/{inv_id}/events",
                }

        if body.publication_id:
            pub_row = conn.execute(
                "SELECT publication_id FROM publications WHERE publication_id = %s",
                (body.publication_id,),
            ).fetchone()
            if pub_row is None:
                raise HTTPException(status_code=422, detail=f"Unknown publication_id: {body.publication_id}")
            pub_id = body.publication_id
        else:
            pub_id, _ = get_active_publication(conn)

        inv_id = f"inv-{uuid.uuid4().hex[:12]}"
        req_json = body.model_dump(mode="json")
        conn.execute(
            """
            INSERT INTO investigations (
                investigation_id, idempotency_key, publication_id, owner_id,
                request_json, lifecycle_status
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, 'queued')
            """,
            (inv_id, idempotency_key, pub_id, x_puffin_user, json.dumps(req_json)),
        )
        _record_event(conn, inv_id, "queued", {"publication_id": pub_id})
        conn.commit()

    background_tasks.add_task(_execute_investigation_job, inv_id, req_json, pub_id)
    return {
        "investigation_id": inv_id,
        "lifecycle_status": "queued",
        "status_url": f"/v1/investigations/{inv_id}",
        "events_url": f"/v1/investigations/{inv_id}/events",
    }


@app.get("/v1/investigations/{investigation_id}")
def get_investigation(
    investigation_id: str,
    x_puffin_user: str = Header(default="analyst-demo"),
) -> dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT investigation_id, publication_id, owner_id, lifecycle_status,
                   result_json, error_message, created_at, updated_at
            FROM investigations
            WHERE investigation_id = %s
            """,
            (investigation_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    if row["owner_id"] != x_puffin_user:
        raise HTTPException(status_code=403, detail="Forbidden")

    result_json = row["result_json"] or {}
    return {
        "investigation_id": row["investigation_id"],
        "publication_id": row["publication_id"],
        "lifecycle_status": row["lifecycle_status"],
        "result": result_json.get("result"),
        "rendered_answer": result_json.get("rendered_answer"),
        "error_message": row["error_message"],
    }


@app.delete("/v1/investigations/{investigation_id}")
def cancel_investigation(
    investigation_id: str,
    x_puffin_user: str = Header(default="analyst-demo"),
) -> dict[str, str]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT owner_id, lifecycle_status FROM investigations WHERE investigation_id = %s",
            (investigation_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Investigation not found")
        if row["owner_id"] != x_puffin_user:
            raise HTTPException(status_code=403, detail="Forbidden")

        if row["lifecycle_status"] in {"queued", "running"}:
            conn.execute(
                """
                UPDATE investigations
                SET lifecycle_status = 'cancelled', updated_at = now()
                WHERE investigation_id = %s AND lifecycle_status IN ('queued', 'running')
                """,
                (investigation_id,),
            )
            _record_event(conn, investigation_id, "cancelled", {})
            conn.commit()
            return {"investigation_id": investigation_id, "lifecycle_status": "cancelled"}

        return {"investigation_id": investigation_id, "lifecycle_status": row["lifecycle_status"]}


@app.get("/v1/investigations/{investigation_id}/events")
async def stream_investigation_events(
    investigation_id: str,
    request: Request,
    x_puffin_user: str = Header(default="analyst-demo"),
    last_event_id: int = Header(default=0),
) -> StreamingResponse:
    with get_connection() as conn:
        owner_row = conn.execute(
            "SELECT owner_id FROM investigations WHERE investigation_id = %s",
            (investigation_id,),
        ).fetchone()
    if owner_row is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    if owner_row["owner_id"] != x_puffin_user:
        raise HTTPException(status_code=403, detail="Forbidden")

    async def event_stream():
        cursor_id = last_event_id
        for _ in range(120):  # bounded ~30s stream window
            if await request.is_disconnected():
                break
            with get_connection() as conn:
                events = conn.execute(
                    """
                    SELECT event_id, event_type, payload
                    FROM investigation_events
                    WHERE investigation_id = %s AND event_id > %s
                    ORDER BY event_id ASC
                    """,
                    (investigation_id, cursor_id),
                ).fetchall()
                status_row = conn.execute(
                    "SELECT lifecycle_status FROM investigations WHERE investigation_id = %s",
                    (investigation_id,),
                ).fetchone()

            for ev in events:
                cursor_id = ev["event_id"]
                data = json.dumps(ev["payload"])
                yield f"id: {cursor_id}\nevent: {ev['event_type']}\ndata: {data}\n\n"

            if status_row and status_row["lifecycle_status"] in TERMINAL_STATES and not events:
                break
            if events and events[-1]["event_type"] in TERMINAL_STATES:
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/v1/documents/{revision}/pages/{page}")
def get_document_page(
    revision: str,
    page: int,
    publication_id: str | None = None,
) -> dict[str, Any]:
    with get_connection() as conn:
        pub_id = publication_id or get_active_publication(conn)[0]
        doc = get_document_page_pg(conn, pub_id, revision, page)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document revision/page not found or unsigned")
    return doc
