"""Reference PostgreSQL contract lookup using manually recorded page locators (Step 2)."""

from __future__ import annotations

from datetime import date

import psycopg

from puffin.domain import ClauseEvidence, ContractResult


def lookup_governing_contract_pg(
    conn: psycopg.Connection,
    publication_id: str,
    vendor_id: str,
    as_of_date: date,
) -> tuple[ContractResult | None, ClauseEvidence | None]:
    """Find the active signed agreement/amendment and its recorded clause evidence."""
    row = conn.execute(
        """
        WITH eligible AS (
            SELECT a.agreement_id, a.revision, a.valid_from, a.supersedes
            FROM agreements a
            WHERE a.publication_id = %s
              AND a.vendor_id = %s
              AND a.signed = TRUE
              AND a.valid_from <= %s
              AND (a.valid_to IS NULL OR %s < a.valid_to)
        ),
        active AS (
            SELECT e.*
            FROM eligible e
            WHERE NOT EXISTS (
                SELECT 1 FROM eligible newer
                WHERE newer.supersedes = e.revision
            )
        )
        SELECT
            ce.evidence_id,
            ce.revision,
            ce.clause,
            ce.page,
            ce.quote,
            ce.finding,
            ce.credit_due
        FROM active a
        JOIN clause_evidence ce
          ON ce.publication_id = %s
         AND ce.agreement_id = a.agreement_id
         AND ce.revision = a.revision
        ORDER BY a.valid_from DESC, ce.clause ASC
        LIMIT 1
        """,
        (publication_id, vendor_id, as_of_date, as_of_date, publication_id),
    ).fetchone()

    if row is None:
        return None, None

    clause = ClauseEvidence(
        evidence_id=row["evidence_id"],
        revision=row["revision"],
        clause=row["clause"],
        page=row["page"],
        quote=row["quote"],
        finding=row["finding"],
        credit_due=row["credit_due"],
    )
    contract = ContractResult(
        revision=clause.revision,
        clause=clause.clause,
        page=clause.page,
        finding=clause.finding,
        evidence_ids=[clause.evidence_id],
        credit_due=clause.credit_due,
    )
    return contract, clause


def get_document_page_pg(
    conn: psycopg.Connection,
    publication_id: str,
    revision: str,
    page: int,
) -> dict | None:
    """Return recorded page/clause metadata for a signed revision and page."""
    rows = conn.execute(
        """
        SELECT
            a.agreement_id,
            a.vendor_id,
            a.revision,
            a.signed,
            a.document_hash,
            ce.evidence_id,
            ce.clause,
            ce.page,
            ce.quote,
            ce.finding
        FROM agreements a
        JOIN clause_evidence ce
          ON ce.publication_id = a.publication_id
         AND ce.agreement_id = a.agreement_id
         AND ce.revision = a.revision
        WHERE a.publication_id = %s
          AND a.revision = %s
          AND ce.page = %s
          AND a.signed = TRUE
        ORDER BY ce.clause
        """,
        (publication_id, revision, page),
    ).fetchall()
    if not rows:
        return None
    first = rows[0]
    return {
        "publication_id": publication_id,
        "agreement_id": first["agreement_id"],
        "vendor_id": first["vendor_id"],
        "revision": first["revision"],
        "page": page,
        "document_hash": first["document_hash"],
        "clauses": [
            {
                "evidence_id": r["evidence_id"],
                "clause": r["clause"],
                "quote": r["quote"],
                "finding": r["finding"],
            }
            for r in rows
        ],
    }
