"""Core domain types and v1 business rules for Puffin."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class OrderStatus(str, Enum):
    """Order lifecycle statuses; open means accepted or partially fulfilled."""

    ACCEPTED = "accepted"
    PARTIALLY_FULFILLED = "partially_fulfilled"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"

    @property
    def is_open(self) -> bool:
        return self in {OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FULFILLED}


class InspectionOutcome(str, Enum):
    """Supplier inspection outcome."""

    PASSED = "passed"
    FAILED = "failed"
    PENDING = "pending"


class InvestigationOutcome(str, Enum):
    """Answer outcome separated from job lifecycle."""

    ANSWERED = "answered"
    PARTIAL = "partial"
    NEEDS_CLARIFICATION = "needs_clarification"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class DateInterval(BaseModel):
    """Half-open effective date interval: valid_from <= as_of < valid_to.

    Using half-open intervals prevents boundary overlap when an amendment
    takes effect on the exact day a previous version expires.
    """

    valid_from: date
    valid_to: date | None = None  # None means still active (open-ended)

    def contains(self, as_of: date) -> bool:
        if as_of < self.valid_from:
            return False
        if self.valid_to is not None and as_of >= self.valid_to:
            return False
        return True


class Vendor(BaseModel):
    vendor_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    organization: str = "default"


class Inspection(BaseModel):
    inspection_id: str
    vendor_id: str
    inspection_date: date
    outcome: InspectionOutcome
    source_ref: str


class SupplyEdge(BaseModel):
    edge_id: str
    source_id: str
    target_id: str
    edge_type: Literal["supplies", "used_in"]
    validity: DateInterval
    organization: str = "default"
    source_ref: str
    revision: str


class OrderLine(BaseModel):
    line_id: str
    product_id: str
    quantity: int = Field(gt=0)
    # Always use Decimal for money so cents never suffer floating-point rounding drift.
    extended_value: Decimal


class Order(BaseModel):
    order_id: str
    snapshot_id: str
    status: OrderStatus
    currency: str = "USD"
    lines: list[OrderLine]

    @property
    def order_value(self) -> Decimal:
        # Whole-order merchandise value before tax/freight, used for threshold checks.
        return sum((line.extended_value for line in self.lines), start=Decimal("0.00"))


class ClauseEvidence(BaseModel):
    evidence_id: str
    revision: str
    clause: str
    page: int = Field(ge=1)
    quote: str
    finding: str
    credit_due: Literal["yes", "no", "undetermined"] = "undetermined"


class Agreement(BaseModel):
    agreement_id: str
    vendor_id: str
    revision: str
    signed: bool
    validity: DateInterval
    supersedes: str | None = None
    document_hash: str
    clauses: list[ClauseEvidence] = Field(default_factory=list)


class Snapshot(BaseModel):
    """A consistent publication snapshot of orders, edges, and agreements."""

    publication_id: str
    as_of_date: date
    vendors: list[Vendor] = Field(default_factory=list)
    inspections: list[Inspection] = Field(default_factory=list)
    edges: list[SupplyEdge] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)
    agreements: list[Agreement] = Field(default_factory=list)


class InvestigationIntent(BaseModel):
    """Structured query parsed from natural language or typed form."""

    vendor_query: str
    incident_date: date
    threshold_amount: Decimal = Decimal("50000.00")
    currency: str = "USD"


class AffectedOrderResult(BaseModel):
    order_id: str
    currency: str
    order_value: Decimal
    exposed_line_value: Decimal
    paths: list[list[str]]
    evidence_ids: list[str]


class ContractResult(BaseModel):
    revision: str
    clause: str
    page: int
    finding: str
    evidence_ids: list[str]
    credit_due: Literal["yes", "no", "undetermined"] = "undetermined"


class InvestigationResult(BaseModel):
    publication_id: str
    outcome: InvestigationOutcome
    incident_id: str | None = None
    orders: list[AffectedOrderResult] = Field(default_factory=list)
    order_exposure_status: Literal["known", "unknown"] = "known"
    contract: ContractResult | None = None
    contract_status: Literal["resolved", "unresolved"] = "resolved"
    notes: list[str] = Field(default_factory=list)
