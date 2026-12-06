"""Step 1 fixture loader and edge-case variant builders."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path

from puffin.domain import OrderLine, Snapshot, SupplyEdge, DateInterval

FIXTURES_DIR = Path(__file__).resolve().parent


def load_flagship_snapshot() -> Snapshot:
    raw = json.loads((FIXTURES_DIR / "flagship_snapshot.json").read_text(encoding="utf-8"))
    return Snapshot.model_validate(raw)


def make_exact_threshold_variant() -> Snapshot:
    """Order totals exactly USD 50,000.00 -> must be excluded for 'over 50,000'."""
    snap = load_flagship_snapshot()
    snap.orders[0].lines[1] = OrderLine(
        line_id="order-101-line-2",
        product_id="P-9",
        quantity=5,
        extended_value=Decimal("38000.00"),
    )
    return snap


def make_duplicate_path_variant() -> Snapshot:
    """Second dependency path V-17 -> C-12 -> P-3; exposed line value must stay USD 12,000.00."""
    snap = load_flagship_snapshot()
    snap.edges.extend(
        [
            SupplyEdge(
                edge_id="edge-17-12",
                source_id="V-17",
                target_id="C-12",
                edge_type="supplies",
                validity=DateInterval(valid_from=date(2026, 1, 1)),
                source_ref="bom-2026-q1",
                revision="rev-1",
            ),
            SupplyEdge(
                edge_id="edge-12-3",
                source_id="C-12",
                target_id="P-3",
                edge_type="used_in",
                validity=DateInterval(valid_from=date(2026, 1, 1)),
                source_ref="bom-2026-q1",
                revision="rev-1",
            ),
        ]
    )
    return snap


def make_missing_amendment_variant() -> Snapshot:
    """No signed governing agreement/amendment -> return orders and mark clause unresolved."""
    snap = load_flagship_snapshot()
    snap.agreements = [ag for ag in snap.agreements if ag.revision != "A2"]
    snap.agreements[0].signed = False
    return snap
