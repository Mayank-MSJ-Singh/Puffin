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
from puffin.domain import InvestigationIntent  # noqa: E402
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
