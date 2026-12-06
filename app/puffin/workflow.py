"""Deterministic reference investigation workflow for Puffin Step 1."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psycopg

from puffin.domain import (
    AffectedOrderResult,
    Agreement,
    ContractResult,
    InvestigationIntent,
    InvestigationOutcome,
    InvestigationResult,
    InspectionOutcome,
    Snapshot,
    SupplyEdge,
    Vendor,
)


def resolve_vendor(snapshot: Snapshot, vendor_query: str) -> Vendor | None:
    """Match vendor by exact ID, name, or alias (case-insensitive)."""
    needle = vendor_query.strip().lower()
    for vendor in snapshot.vendors:
        candidates = [vendor.vendor_id, vendor.name, *vendor.aliases]
        if any(c.strip().lower() == needle for c in candidates):
            return vendor
    return None


def find_supply_paths(
    edges: list[SupplyEdge],
    vendor_id: str,
    as_of: date,
) -> dict[str, list[tuple[list[str], list[str]]]]:
    """Return {target_node_id: [(node_path, edge_ids), ...]} for active simple paths."""
    # Step 1: Build an adjacency list using only edges active on the incident date.
    adjacency: dict[str, list[SupplyEdge]] = defaultdict(list)
    for edge in edges:
        if edge.validity.contains(as_of):
            adjacency[edge.source_id].append(edge)

    results: dict[str, list[tuple[list[str], list[str]]]] = defaultdict(list)

    # Step 2: Depth-first search from vendor -> component -> ... -> product.
    def dfs(current: str, node_path: list[str], edge_ids: list[str]) -> None:
        for edge in adjacency.get(current, []):
            if edge.target_id in node_path:
                continue  # Skip already-visited nodes to prevent infinite loops on cycles
            next_nodes = [*node_path, edge.target_id]
            next_edges = [*edge_ids, edge.edge_id]
            results[edge.target_id].append((next_nodes, next_edges))
            dfs(edge.target_id, next_nodes, next_edges)

    dfs(vendor_id, [vendor_id], [])
    return dict(results)


def resolve_governing_agreement(
    agreements: list[Agreement],
    vendor_id: str,
    as_of: date,
) -> Agreement | None:
    """Return the active signed agreement that is not superseded on as_of."""
    # Only signed agreements active on the incident date can govern the incident.
    eligible = [
        ag
        for ag in agreements
        if ag.vendor_id == vendor_id and ag.signed and ag.validity.contains(as_of)
    ]
    if not eligible:
        return None
    # If A2 supersedes A1, exclude A1 so we read the latest controlling revision.
    superseded_revisions = {ag.supersedes for ag in eligible if ag.supersedes}
    active = [ag for ag in eligible if ag.revision not in superseded_revisions]
    candidates = active or eligible
    candidates.sort(key=lambda ag: ag.validity.valid_from, reverse=True)
    return candidates[0]


def run_reference_investigation(
    snapshot: Snapshot,
    intent: InvestigationIntent,
    *,
    order_service_available: bool = True,
) -> InvestigationResult:
    """Execute the deterministic reference workflow against a pinned snapshot."""
    # 1. Resolve the vendor name/alias to a canonical vendor_id (e.g. "Alpha" -> "V-17").
    vendor = resolve_vendor(snapshot, intent.vendor_query)
    if vendor is None:
        return InvestigationResult(
            publication_id=snapshot.publication_id,
            outcome=InvestigationOutcome.NEEDS_CLARIFICATION,
            order_exposure_status="unknown",
            contract_status="unresolved",
            notes=[f"Could not resolve vendor '{intent.vendor_query}'."],
        )

    # 2. Confirm a failed inspection exists for that vendor on the incident date.
    failed_inspections = [
        insp
        for insp in snapshot.inspections
        if insp.vendor_id == vendor.vendor_id
        and insp.inspection_date == intent.incident_date
        and insp.outcome == InspectionOutcome.FAILED
    ]
    if not failed_inspections:
        return InvestigationResult(
            publication_id=snapshot.publication_id,
            outcome=InvestigationOutcome.INSUFFICIENT_EVIDENCE,
            order_exposure_status="unknown",
            contract_status="unresolved",
            notes=[f"No failed inspection found for {vendor.vendor_id} on {intent.incident_date}."],
        )
    incident = failed_inspections[0]

    notes: list[str] = []
    affected_orders: list[AffectedOrderResult] = []
    order_exposure_status: str = "known"

    # 3. Order branch: trace supply paths and sum affected open orders over threshold.
    if not order_service_available:
        # Distinguish "service timed out" (unknown) from "search ran and found 0 orders".
        order_exposure_status = "unknown"
        notes.append("Order service timed out; order exposure is unknown.")
    else:
        paths_by_node = find_supply_paths(snapshot.edges, vendor.vendor_id, intent.incident_date)
        for order in snapshot.orders:
            if not order.status.is_open:
                continue
            if order.currency.upper() != intent.currency.upper():
                continue
            # Strictly greater than (>): an order totaling exactly $50,000 is excluded.
            if order.order_value <= intent.threshold_amount:
                continue

            # Deduplicate matching lines by line_id so multiple paths never double-count value.
            exposed_value = Decimal("0.00")
            seen_lines: set[str] = set()
            order_paths: list[list[str]] = []
            evidence_ids: list[str] = []

            for line in order.lines:
                node_paths = paths_by_node.get(line.product_id)
                if not node_paths:
                    continue
                if line.line_id not in seen_lines:
                    seen_lines.add(line.line_id)
                    exposed_value += line.extended_value
                    evidence_ids.append(line.line_id)
                for node_path, edge_ids in node_paths:
                    if node_path not in order_paths:
                        order_paths.append(node_path)
                    for eid in edge_ids:
                        if eid not in evidence_ids:
                            evidence_ids.append(eid)

            if seen_lines:
                affected_orders.append(
                    AffectedOrderResult(
                        order_id=order.order_id,
                        currency=order.currency,
                        order_value=order.order_value,
                        exposed_line_value=exposed_value,
                        paths=order_paths,
                        evidence_ids=evidence_ids,
                    )
                )

    # 4. Contract branch: find the governing signed agreement/amendment for that date.
    agreement = resolve_governing_agreement(snapshot.agreements, vendor.vendor_id, intent.incident_date)
    contract_result: ContractResult | None = None
    contract_status: str = "unresolved"

    if agreement is not None and agreement.clauses:
        clause = agreement.clauses[0]
        contract_status = "resolved"
        contract_result = ContractResult(
            revision=clause.revision,
            clause=clause.clause,
            page=clause.page,
            finding=clause.finding,
            evidence_ids=[clause.evidence_id],
            credit_due=clause.credit_due,
        )
    else:
        notes.append("No signed governing agreement or amendment found for the incident date.")

    # 5. Combine branches: if either branch failed/missing, return a partial result (never guess).
    if order_exposure_status == "unknown" or contract_status == "unresolved":
        outcome = InvestigationOutcome.PARTIAL
    else:
        outcome = InvestigationOutcome.ANSWERED

    return InvestigationResult(
        publication_id=snapshot.publication_id,
        outcome=outcome,
        incident_id=incident.inspection_id,
        orders=affected_orders,
        order_exposure_status=order_exposure_status,  # type: ignore[arg-type]
        contract=contract_result,
        contract_status=contract_status,  # type: ignore[arg-type]
        notes=notes,
    )


def run_postgres_investigation(
    conn: psycopg.Connection,
    intent: InvestigationIntent,
    *,
    publication_id: str | None = None,
    order_service_available: bool = True,
) -> InvestigationResult:
    """Execute the Step 2 PostgreSQL investigation workflow and verify all evidence."""
    from puffin.tools.contracts import lookup_governing_contract_pg
    from puffin.tools.orders import (
        find_failed_inspection_pg,
        get_active_publication,
        query_affected_orders_pg,
        resolve_vendor_pg,
    )
    from puffin.verify import verify_investigation_result_pg

    if publication_id is None:
        publication_id, _ = get_active_publication(conn)

    vendor = resolve_vendor_pg(conn, publication_id, intent.vendor_query)
    if vendor is None:
        return InvestigationResult(
            publication_id=publication_id,
            outcome=InvestigationOutcome.NEEDS_CLARIFICATION,
            order_exposure_status="unknown",
            contract_status="unresolved",
            notes=[f"Could not resolve vendor '{intent.vendor_query}'."],
        )

    incident = find_failed_inspection_pg(conn, publication_id, vendor.vendor_id, intent.incident_date)
    if incident is None:
        return InvestigationResult(
            publication_id=publication_id,
            outcome=InvestigationOutcome.INSUFFICIENT_EVIDENCE,
            order_exposure_status="unknown",
            contract_status="unresolved",
            notes=[f"No failed inspection found for {vendor.vendor_id} on {intent.incident_date}."],
        )

    notes: list[str] = []
    affected_orders: list[AffectedOrderResult] = []
    order_exposure_status: str = "known"

    if not order_service_available:
        order_exposure_status = "unknown"
        notes.append("Order service timed out; order exposure is unknown.")
    else:
        affected_orders = query_affected_orders_pg(
            conn,
            publication_id,
            vendor.vendor_id,
            intent.incident_date,
            intent.threshold_amount,
            intent.currency,
        )

    contract_result, _ = lookup_governing_contract_pg(
        conn, publication_id, vendor.vendor_id, intent.incident_date
    )
    contract_status = "resolved" if contract_result is not None else "unresolved"
    if contract_result is None:
        notes.append("No signed governing agreement or amendment found for the incident date.")

    outcome = (
        InvestigationOutcome.PARTIAL
        if order_exposure_status == "unknown" or contract_status == "unresolved"
        else InvestigationOutcome.ANSWERED
    )

    result = InvestigationResult(
        publication_id=publication_id,
        outcome=outcome,
        incident_id=incident.inspection_id,
        orders=affected_orders,
        order_exposure_status=order_exposure_status,  # type: ignore[arg-type]
        contract=contract_result,
        contract_status=contract_status,  # type: ignore[arg-type]
        notes=notes,
    )
    return verify_investigation_result_pg(
        conn, result, vendor_id=vendor.vendor_id, as_of_date=intent.incident_date
    )
