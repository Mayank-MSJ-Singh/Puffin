"""Reference parameterized PostgreSQL queries for supply paths and affected orders."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import psycopg

from puffin.domain import AffectedOrderResult, Inspection, InspectionOutcome, Vendor


def get_active_publication(conn: psycopg.Connection) -> tuple[str, date]:
    """Return (publication_id, as_of_date) for the currently active publication."""
    row = conn.execute(
        """
        SELECT publication_id, as_of_date
        FROM publications
        WHERE is_active = TRUE
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        raise RuntimeError("No active publication found in PostgreSQL.")
    return str(row["publication_id"]), row["as_of_date"]


def resolve_vendor_pg(
    conn: psycopg.Connection,
    publication_id: str,
    vendor_query: str,
) -> Vendor | None:
    """Resolve vendor by ID, name, or alias inside the pinned publication."""
    needle = vendor_query.strip().lower()
    row = conn.execute(
        """
        SELECT vendor_id, name, aliases, organization
        FROM vendors
        WHERE publication_id = %s
          AND (
              LOWER(vendor_id) = %s
              OR LOWER(name) = %s
              OR EXISTS (
                  SELECT 1 FROM unnest(aliases) AS a WHERE LOWER(a) = %s
              )
          )
        LIMIT 1
        """,
        (publication_id, needle, needle, needle),
    ).fetchone()
    if row is None:
        return None
    return Vendor(
        vendor_id=row["vendor_id"],
        name=row["name"],
        aliases=list(row["aliases"] or []),
        organization=row["organization"],
    )


def find_failed_inspection_pg(
    conn: psycopg.Connection,
    publication_id: str,
    vendor_id: str,
    incident_date: date,
) -> Inspection | None:
    """Return the failed inspection for vendor_id on incident_date, if present."""
    row = conn.execute(
        """
        SELECT inspection_id, vendor_id, inspection_date, outcome, source_ref
        FROM inspections
        WHERE publication_id = %s
          AND vendor_id = %s
          AND inspection_date = %s
          AND outcome = 'failed'
        ORDER BY inspection_id
        LIMIT 1
        """,
        (publication_id, vendor_id, incident_date),
    ).fetchone()
    if row is None:
        return None
    return Inspection(
        inspection_id=row["inspection_id"],
        vendor_id=row["vendor_id"],
        inspection_date=row["inspection_date"],
        outcome=InspectionOutcome(row["outcome"]),
        source_ref=row["source_ref"],
    )


def query_affected_orders_pg(
    conn: psycopg.Connection,
    publication_id: str,
    vendor_id: str,
    as_of_date: date,
    threshold_amount: Decimal,
    currency: str = "USD",
) -> list[AffectedOrderResult]:
    """Reference SQL oracle: recursive supply paths + deduplicated open order exposure."""
    # Step 1: Recursive CTE traverses active supply_edges (valid_from <= as_of < valid_to)
    # while checking node_path to stop cycles.
    path_rows = conn.execute(
        """
        WITH RECURSIVE paths AS (
            SELECT
                e.target_id AS current_node,
                ARRAY[e.source_id, e.target_id]::TEXT[] AS node_path,
                ARRAY[e.edge_id]::TEXT[] AS edge_ids
            FROM supply_edges e
            WHERE e.publication_id = %s
              AND e.source_id = %s
              AND e.valid_from <= %s
              AND (e.valid_to IS NULL OR %s < e.valid_to)

            UNION ALL

            SELECT
                e.target_id AS current_node,
                p.node_path || e.target_id,
                p.edge_ids || e.edge_id
            FROM paths p
            JOIN supply_edges e
              ON e.publication_id = %s
             AND e.source_id = p.current_node
             AND e.valid_from <= %s
             AND (e.valid_to IS NULL OR %s < e.valid_to)
            WHERE NOT (e.target_id = ANY(p.node_path))
              AND array_length(p.node_path, 1) < 8
        )
        SELECT current_node AS product_id, node_path, edge_ids
        FROM paths
        ORDER BY node_path
        """,
        (publication_id, vendor_id, as_of_date, as_of_date, publication_id, as_of_date, as_of_date),
    ).fetchall()

    if not path_rows:
        return []

    paths_by_product: dict[str, list[tuple[list[str], list[str]]]] = {}
    for row in path_rows:
        paths_by_product.setdefault(row["product_id"], []).append(
            (list(row["node_path"]), list(row["edge_ids"]))
        )

    affected_product_ids = list(paths_by_product.keys())

    # Step 2: Query qualifying open orders (> threshold) with at least one affected line.
    # Each matching line is returned once from order_lines so multiple paths never double-count.
    order_rows = conn.execute(
        """
        SELECT
            ot.order_id,
            ot.currency,
            ot.order_value,
            ol.line_id,
            ol.product_id,
            ol.extended_value
        FROM v_open_order_totals ot
        JOIN order_lines ol
          ON ol.publication_id = ot.publication_id
         AND ol.order_id = ot.order_id
        WHERE ot.publication_id = %s
          AND UPPER(ot.currency) = UPPER(%s)
          AND ot.order_value > %s
          AND ol.product_id = ANY(%s)
        ORDER BY ot.order_id, ol.line_id
        """,
        (publication_id, currency, threshold_amount, affected_product_ids),
    ).fetchall()

    grouped: dict[str, dict[str, Any]] = {}
    for row in order_rows:
        oid = row["order_id"]
        entry = grouped.setdefault(
            oid,
            {
                "order_id": oid,
                "currency": row["currency"],
                "order_value": Decimal(row["order_value"]),
                "exposed_line_value": Decimal("0.00"),
                "paths": [],
                "evidence_ids": [],
            },
        )
        entry["exposed_line_value"] += Decimal(row["extended_value"])
        if row["line_id"] not in entry["evidence_ids"]:
            entry["evidence_ids"].append(row["line_id"])
        for node_path, edge_ids in paths_by_product.get(row["product_id"], []):
            if node_path not in entry["paths"]:
                entry["paths"].append(node_path)
            for eid in edge_ids:
                if eid not in entry["evidence_ids"]:
                    entry["evidence_ids"].append(eid)

    return [AffectedOrderResult(**item) for item in grouped.values()]
