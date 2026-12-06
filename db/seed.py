"""Idempotent PostgreSQL seed script loading fixtures into a publication."""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fixtures.variants import load_flagship_snapshot  # noqa: E402
from puffin.db import get_connection  # noqa: E402
from puffin.domain import Snapshot  # noqa: E402


def seed_snapshot(
    snapshot: Snapshot,
    *,
    activate: bool = True,
    database_url: str | None = None,
) -> str:
    """Insert or replace a complete snapshot under its publication_id."""
    pub_id = snapshot.publication_id
    with get_connection(database_url) as conn:
        with conn.cursor() as cur:
            if activate:
                cur.execute("UPDATE publications SET is_active = FALSE WHERE is_active = TRUE")

            cur.execute(
                """
                INSERT INTO publications (publication_id, as_of_date, status, is_active)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (publication_id) DO UPDATE
                SET as_of_date = EXCLUDED.as_of_date,
                    status = EXCLUDED.status,
                    is_active = EXCLUDED.is_active
                """,
                (pub_id, snapshot.as_of_date, "active" if activate else "staging", activate),
            )

            # Clear existing snapshot rows for idempotent re-seeding (preserve investigation history).
            for table in (
                "clause_evidence",
                "agreements",
                "order_lines",
                "orders",
                "supply_edges",
                "inspections",
                "vendors",
            ):
                cur.execute(f"DELETE FROM {table} WHERE publication_id = %s", (pub_id,))

            for v in snapshot.vendors:
                cur.execute(
                    """
                    INSERT INTO vendors (publication_id, vendor_id, name, aliases, organization)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (pub_id, v.vendor_id, v.name, v.aliases, v.organization),
                )

            for insp in snapshot.inspections:
                cur.execute(
                    """
                    INSERT INTO inspections (
                        publication_id, inspection_id, vendor_id, inspection_date, outcome, source_ref
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        pub_id,
                        insp.inspection_id,
                        insp.vendor_id,
                        insp.inspection_date,
                        insp.outcome.value,
                        insp.source_ref,
                    ),
                )

            for edge in snapshot.edges:
                cur.execute(
                    """
                    INSERT INTO supply_edges (
                        publication_id, edge_id, source_id, target_id, edge_type,
                        valid_from, valid_to, organization, source_ref, revision
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        pub_id,
                        edge.edge_id,
                        edge.source_id,
                        edge.target_id,
                        edge.edge_type,
                        edge.validity.valid_from,
                        edge.validity.valid_to,
                        edge.organization,
                        edge.source_ref,
                        edge.revision,
                    ),
                )

            for order in snapshot.orders:
                cur.execute(
                    """
                    INSERT INTO orders (publication_id, order_id, snapshot_id, status, currency)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (pub_id, order.order_id, order.snapshot_id, order.status.value, order.currency),
                )
                for line in order.lines:
                    cur.execute(
                        """
                        INSERT INTO order_lines (
                            publication_id, order_id, line_id, product_id, quantity, extended_value
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            pub_id,
                            order.order_id,
                            line.line_id,
                            line.product_id,
                            line.quantity,
                            line.extended_value,
                        ),
                    )

            for ag in snapshot.agreements:
                cur.execute(
                    """
                    INSERT INTO agreements (
                        publication_id, agreement_id, revision, vendor_id, signed,
                        valid_from, valid_to, supersedes, document_hash
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        pub_id,
                        ag.agreement_id,
                        ag.revision,
                        ag.vendor_id,
                        ag.signed,
                        ag.validity.valid_from,
                        ag.validity.valid_to,
                        ag.supersedes,
                        ag.document_hash,
                    ),
                )
                for cl in ag.clauses:
                    cur.execute(
                        """
                        INSERT INTO clause_evidence (
                            publication_id, evidence_id, agreement_id, revision,
                            clause, page, quote, finding, credit_due
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            pub_id,
                            cl.evidence_id,
                            ag.agreement_id,
                            cl.revision,
                            cl.clause,
                            cl.page,
                            cl.quote,
                            cl.finding,
                            cl.credit_due,
                        ),
                    )
        conn.commit()
    return pub_id


if __name__ == "__main__":
    snap = load_flagship_snapshot()
    seeded_pub = seed_snapshot(snap, activate=True)
    print(f"Seeded active publication: {seeded_pub}")
