"""Evidence verification against the pinned PostgreSQL publication."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg

from puffin.domain import InvestigationResult


class VerificationError(ValueError):
    """Raised when an assembled result disagrees with the authoritative publication."""


def verify_investigation_result_pg(
    conn: psycopg.Connection,
    result: InvestigationResult,
    *,
    vendor_id: str | None,
    as_of_date: date,
) -> InvestigationResult:
    """Verify every returned order total, path edge, and clause citation in PostgreSQL."""
    pub_id = result.publication_id

    for order in result.orders:
        total_row = conn.execute(
            """
            SELECT order_value
            FROM v_open_order_totals
            WHERE publication_id = %s AND order_id = %s
            """,
            (pub_id, order.order_id),
        ).fetchone()
        if total_row is None:
            raise VerificationError(f"Order {order.order_id} is not an open order in {pub_id}.")
        if Decimal(total_row["order_value"]) != order.order_value:
            raise VerificationError(
                f"Order {order.order_id} total mismatch: {order.order_value} != {total_row['order_value']}"
            )

        # Verify every supply path consists of active edges from vendor_id on as_of_date.
        for path in order.paths:
            if len(path) < 2:
                raise VerificationError(f"Invalid path length: {path}")
            if vendor_id is not None and path[0] != vendor_id:
                raise VerificationError(f"Path {path} does not start at {vendor_id}")
            for src, dst in zip(path, path[1:]):
                edge = conn.execute(
                    """
                    SELECT 1 FROM supply_edges
                    WHERE publication_id = %s
                      AND source_id = %s
                      AND target_id = %s
                      AND valid_from <= %s
                      AND (valid_to IS NULL OR %s < valid_to)
                    LIMIT 1
                    """,
                    (pub_id, src, dst, as_of_date, as_of_date),
                ).fetchone()
                if edge is None:
                    raise VerificationError(f"Edge {src} -> {dst} not active on {as_of_date}.")

    if result.contract is not None:
        c = result.contract
        clause_row = conn.execute(
            """
            SELECT 1
            FROM clause_evidence ce
            JOIN agreements a
              ON a.publication_id = ce.publication_id
             AND a.agreement_id = ce.agreement_id
             AND a.revision = ce.revision
            WHERE ce.publication_id = %s
              AND ce.revision = %s
              AND ce.clause = %s
              AND ce.page = %s
              AND a.signed = TRUE
            LIMIT 1
            """,
            (pub_id, c.revision, c.clause, c.page),
        ).fetchone()
        if clause_row is None:
            raise VerificationError(
                f"Contract citation {c.revision} p.{c.page} cl.{c.clause} not verified in {pub_id}."
            )

    return result
