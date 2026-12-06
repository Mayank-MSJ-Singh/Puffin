"""Step 1 reference tests: verify business rules against hand-authored answers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fixtures.variants import (  # noqa: E402
    load_flagship_snapshot,
    make_duplicate_path_variant,
    make_exact_threshold_variant,
    make_missing_amendment_variant,
)
from puffin.domain import (  # noqa: E402
    DateInterval,
    InvestigationIntent,
    InvestigationOutcome,
    OrderLine,
    OrderStatus,
    SupplyEdge,
)
from puffin.render import render_text_answer  # noqa: E402
from puffin.workflow import run_reference_investigation  # noqa: E402

EXPECTED = json.loads((REPO_ROOT / "evals" / "step1_expected_answers.json").read_text(encoding="utf-8"))
DEFAULT_INTENT = InvestigationIntent(
    vendor_query="Alpha Components",
    incident_date=date(2026, 3, 12),
    threshold_amount=Decimal("50000.00"),
    currency="USD",
)


def test_flagship_case_matches_expected() -> None:
    snap = load_flagship_snapshot()
    result = run_reference_investigation(snap, DEFAULT_INTENT)
    exp = EXPECTED["cases"]["flagship"]

    assert result.publication_id == exp["publication_id"]
    assert result.outcome.value == exp["outcome"]
    assert result.incident_id == exp["incident_id"]
    assert result.order_exposure_status == exp["order_exposure_status"]
    assert result.contract_status == exp["contract_status"]

    assert len(result.orders) == 1
    order = result.orders[0]
    assert order.order_id == "SO-101"
    assert order.order_value == Decimal(exp["orders"][0]["order_value"])
    assert order.exposed_line_value == Decimal(exp["orders"][0]["exposed_line_value"])
    assert order.paths == exp["orders"][0]["paths"]

    assert result.contract is not None
    assert result.contract.revision == exp["contract"]["revision"]
    assert result.contract.clause == exp["contract"]["clause"]
    assert result.contract.page == exp["contract"]["page"]
    assert result.contract.credit_due == exp["contract"]["credit_due"]

    rendered = render_text_answer(result)
    assert "SO-101" in rendered
    assert "USD 62,000.00" in rendered
    assert "USD 12,000.00" in rendered
    assert "Source: A2, page 2, clause 4.2." in rendered


def test_exact_50k_threshold_is_excluded() -> None:
    snap = make_exact_threshold_variant()
    result = run_reference_investigation(snap, DEFAULT_INTENT)
    exp = EXPECTED["cases"]["exact_threshold_50k"]

    assert result.outcome.value == exp["outcome"]
    assert result.orders == []


def test_duplicate_supply_path_counts_line_once() -> None:
    """Step 1 gate: a second dependency path leaves exposed value at USD 12,000."""
    snap = make_duplicate_path_variant()
    result = run_reference_investigation(snap, DEFAULT_INTENT)
    exp = EXPECTED["cases"]["duplicate_supply_path"]

    assert result.outcome.value == exp["outcome"]
    assert len(result.orders) == 1
    order = result.orders[0]
    assert order.exposed_line_value == Decimal("12000.00")
    assert order.paths == exp["orders"][0]["paths"]


def test_missing_signed_amendment_returns_partial() -> None:
    snap = make_missing_amendment_variant()
    result = run_reference_investigation(snap, DEFAULT_INTENT)
    exp = EXPECTED["cases"]["missing_signed_amendment"]

    assert result.outcome.value == exp["outcome"]
    assert result.order_exposure_status == "known"
    assert result.contract_status == "unresolved"
    assert result.contract is None
    assert len(result.orders) == 1
    assert result.orders[0].order_value == Decimal("62000.00")


def test_order_service_timeout_marks_exposure_unknown() -> None:
    snap = load_flagship_snapshot()
    result = run_reference_investigation(snap, DEFAULT_INTENT, order_service_available=False)
    exp = EXPECTED["cases"]["order_service_timeout"]

    assert result.outcome.value == exp["outcome"]
    assert result.order_exposure_status == exp["order_exposure_status"]
    assert result.contract_status == exp["contract_status"]
    assert result.orders == []
    assert result.contract is not None
    assert result.contract.revision == "A2"


def test_three_hop_supply_chain_and_cycle_do_not_loop() -> None:
    """3-hop path V-17 -> C-8 -> SUB-1 -> P-3 with a cycle SUB-1 -> C-8 terminates cleanly."""
    snap = load_flagship_snapshot()
    snap.edges = [
        SupplyEdge(
            edge_id="edge-17-8",
            source_id="V-17",
            target_id="C-8",
            edge_type="supplies",
            validity=DateInterval(valid_from=date(2026, 1, 1)),
            source_ref="bom-2026-q1",
            revision="rev-1",
        ),
        SupplyEdge(
            edge_id="edge-8-sub1",
            source_id="C-8",
            target_id="SUB-1",
            edge_type="used_in",
            validity=DateInterval(valid_from=date(2026, 1, 1)),
            source_ref="bom-2026-q1",
            revision="rev-1",
        ),
        SupplyEdge(
            edge_id="edge-sub1-3",
            source_id="SUB-1",
            target_id="P-3",
            edge_type="used_in",
            validity=DateInterval(valid_from=date(2026, 1, 1)),
            source_ref="bom-2026-q1",
            revision="rev-1",
        ),
        SupplyEdge(
            edge_id="edge-cycle-sub1-8",
            source_id="SUB-1",
            target_id="C-8",
            edge_type="used_in",
            validity=DateInterval(valid_from=date(2026, 1, 1)),
            source_ref="bom-2026-q1",
            revision="rev-1",
        ),
    ]
    result = run_reference_investigation(snap, DEFAULT_INTENT)

    assert result.outcome == InvestigationOutcome.ANSWERED
    assert len(result.orders) == 1
    assert result.orders[0].exposed_line_value == Decimal("12000.00")
    assert result.orders[0].paths == [["V-17", "C-8", "SUB-1", "P-3"]]


def test_half_open_date_interval_boundaries() -> None:
    """valid_to == incident_date is excluded; valid_from == incident_date is included."""
    snap = load_flagship_snapshot()
    # Expire the C-8 -> P-3 edge on the exact incident date (2026-03-12).
    snap.edges[1].validity = DateInterval(
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 3, 12),
    )
    # Set A2 to start on the exact incident date (2026-03-12).
    snap.agreements[1].validity = DateInterval(valid_from=date(2026, 3, 12))

    result = run_reference_investigation(snap, DEFAULT_INTENT)
    assert result.outcome == InvestigationOutcome.ANSWERED
    assert result.orders == []  # Expired edge excluded -> P-3 no longer affected
    assert result.contract is not None
    assert result.contract.revision == "A2"  # valid_from == 2026-03-12 is included


def test_order_status_open_vs_closed_and_cancelled() -> None:
    """Only accepted and partially_fulfilled are open; fulfilled and cancelled are excluded."""
    for status, expect_included in [
        (OrderStatus.PARTIALLY_FULFILLED, True),
        (OrderStatus.FULFILLED, False),
        (OrderStatus.CANCELLED, False),
    ]:
        snap = load_flagship_snapshot()
        snap.orders[0].status = status
        result = run_reference_investigation(snap, DEFAULT_INTENT)
        if expect_included:
            assert len(result.orders) == 1
        else:
            assert result.orders == []


def test_currency_mismatch_excludes_order() -> None:
    """An open EUR order is excluded when the investigation asks for USD."""
    snap = load_flagship_snapshot()
    snap.orders[0].currency = "EUR"
    result = run_reference_investigation(snap, DEFAULT_INTENT)

    assert result.outcome == InvestigationOutcome.ANSWERED
    assert result.orders == []


def test_unsigned_amendment_falls_back_to_signed_base_agreement() -> None:
    """An unsigned A2 draft cannot govern; Puffin falls back to signed A1."""
    snap = load_flagship_snapshot()
    snap.agreements[1].signed = False
    result = run_reference_investigation(snap, DEFAULT_INTENT)

    assert result.outcome == InvestigationOutcome.ANSWERED
    assert result.contract_status == "resolved"
    assert result.contract is not None
    assert result.contract.revision == "A1"
    assert result.contract.clause == "4.1"


def test_multiple_affected_lines_on_same_order_sum_once_each() -> None:
    """Two distinct affected lines (P-3 $12k + P-4 $8k) sum to $20k exposed on a $62k order."""
    snap = load_flagship_snapshot()
    snap.edges.append(
        SupplyEdge(
            edge_id="edge-8-4",
            source_id="C-8",
            target_id="P-4",
            edge_type="used_in",
            validity=DateInterval(valid_from=date(2026, 1, 1)),
            source_ref="bom-2026-q1",
            revision="rev-1",
        )
    )
    snap.orders[0].lines = [
        OrderLine(line_id="order-101-line-1", product_id="P-3", quantity=10, extended_value=Decimal("12000.00")),
        OrderLine(line_id="order-101-line-2", product_id="P-4", quantity=4, extended_value=Decimal("8000.00")),
        OrderLine(line_id="order-101-line-3", product_id="P-9", quantity=5, extended_value=Decimal("42000.00")),
    ]
    result = run_reference_investigation(snap, DEFAULT_INTENT)

    assert len(result.orders) == 1
    assert result.orders[0].order_value == Decimal("62000.00")
    assert result.orders[0].exposed_line_value == Decimal("20000.00")


def test_vendor_alias_unknown_vendor_and_missing_inspection() -> None:
    """Alias resolves to V-17; unknown vendor needs clarification; missing inspection is insufficient."""
    snap = load_flagship_snapshot()

    alias_res = run_reference_investigation(
        snap,
        InvestigationIntent(vendor_query="Alpha", incident_date=date(2026, 3, 12)),
    )
    assert alias_res.outcome == InvestigationOutcome.ANSWERED
    assert alias_res.incident_id == "I-42"

    unknown_res = run_reference_investigation(
        snap,
        InvestigationIntent(vendor_query="Unknown Corp", incident_date=date(2026, 3, 12)),
    )
    assert unknown_res.outcome == InvestigationOutcome.NEEDS_CLARIFICATION

    no_insp_res = run_reference_investigation(
        snap,
        InvestigationIntent(vendor_query="Alpha Components", incident_date=date(2026, 3, 11)),
    )
    assert no_insp_res.outcome == InvestigationOutcome.INSUFFICIENT_EVIDENCE
