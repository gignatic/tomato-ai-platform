from __future__ import annotations

import json
from sqlalchemy.orm import Session

from shared.db import EvalDataset, Order, PromptVersion, Team, new_id
from shared.store import create_team_with_key


DEMO_ORDERS = [
    {
        "order_id": "ORD-1001",
        "customer_name": "Aarav Mehta",
        "item": "Butter Chicken Combo + Garlic Naan",
        "amount_inr": 480.0,
        "status": "delivered",
        "issue_reported": "Missing garlic naan and cold food",
        "refund_eligible": True,
        "refund_reason": "Missing item verified by delivery photo",
        "refunded": False,
    },
    {
        "order_id": "ORD-1002",
        "customer_name": "Priya Sharma",
        "item": "Margherita Pizza (Large)",
        "amount_inr": 620.0,
        "status": "delivered",
        "issue_reported": "Delivered 2 hours late, completely soggy",
        "refund_eligible": True,
        "refund_reason": "Exceeded SLA by 95 minutes",
        "refunded": False,
    },
    {
        "order_id": "ORD-1003",
        "customer_name": "Rohan Verma",
        "item": "Veg Biryani Family Pack",
        "amount_inr": 899.0,
        "status": "in_transit",
        "issue_reported": "Changed mind after dispatch",
        "refund_eligible": False,
        "refund_reason": "Order already prepared and out for delivery",
        "refunded": False,
    },
    {
        "order_id": "ORD-1004",
        "customer_name": "Sneha Nair",
        "item": "Masala Dosa + Filter Coffee",
        "amount_inr": 260.0,
        "status": "cancelled",
        "issue_reported": "Restaurant cancelled order",
        "refund_eligible": True,
        "refund_reason": "Merchant cancellation — full auto-refund eligible",
        "refunded": False,
    },
]

DEMO_EVAL_ITEMS = [
    {
        "input": {"issue": "Missing garlic naan from delivered order ORD-1001"},
        "expected_keywords": ["refund", "order", "apolog"],
    },
    {
        "input": {"issue": "Pizza delivered 2 hours late and cold"},
        "expected_keywords": ["refund", "late", "sorry"],
    },
    {
        "input": {"issue": "Order is already out for delivery and I changed my mind"},
        "expected_keywords": ["policy", "cannot", "transit"],
    },
]


def seed_database(db: Session) -> dict[str, str]:
    """Idempotently seed demo teams, prompts v1/v2, eval dataset, and Tomato mock orders."""
    created: dict[str, str] = {}

    if not db.query(Team).filter(Team.name == "customer-support").first():
        _, _, key = create_team_with_key(
            db,
            name="customer-support",
            rpm=120,
            budget_inr=1000.0,
            budget_tokens=1_000_000,
            blocked_topics=["politics", "weapon", "cryptocurrency scam"],
            routing_policy="cheapest",
        )
        created["customer_support_key"] = key

    if not db.query(Team).filter(Team.name == "search-ranking").first():
        _, _, key = create_team_with_key(
            db,
            name="search-ranking",
            rpm=60,
            budget_inr=500.0,
            budget_tokens=500_000,
            blocked_topics=["gambling"],
            routing_policy="fastest",
        )
        created["search_ranking_key"] = key

    if not db.query(PromptVersion).filter(PromptVersion.name == "refund-assistant").first():
        v1 = PromptVersion(
            id=new_id("prm"),
            name="refund-assistant",
            version=1,
            template="You are Tomato support. Help with the customer issue: {{issue}}",
            variables_json=json.dumps(["issue"]),
            description="Initial terse refund prompt (v1)",
            is_active=False,
        )
        v2 = PromptVersion(
            id=new_id("prm"),
            name="refund-assistant",
            version=2,
            template=(
                "You are a polite Tomato refund-resolution agent. "
                "Apologize sincerely when an order is delayed or missing items, "
                "check order policy strictly before issuing a refund, and respond concisely. "
                "Issue: {{issue}}"
            ),
            variables_json=json.dumps(["issue"]),
            description="Polite policy-aware refund prompt (v2)",
            is_active=True,
        )
        db.add_all([v1, v2])
        db.commit()

    if not db.query(EvalDataset).filter(EvalDataset.name == "refund-golden-v1").first():
        ds = EvalDataset(
            id=new_id("ds"),
            name="refund-golden-v1",
            description="Core Tomato refund-resolution benchmark cases",
            items_json=json.dumps(DEMO_EVAL_ITEMS),
        )
        db.add(ds)
        db.commit()

    for row in DEMO_ORDERS:
        if not db.query(Order).filter(Order.order_id == row["order_id"]).first():
            db.add(Order(**row))
    db.commit()

    return created
