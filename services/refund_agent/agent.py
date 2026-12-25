from __future__ import annotations

import json
import os
from typing import Any

import httpx

from shared.db import Order, get_session_factory, init_db
from shared.seed import seed_database

REFUND_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Look up a Tomato food order by order_id from the orders database.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string", "description": "Order ID like ORD-1001"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Issue a full refund for an eligible Tomato order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["order_id", "reason"],
            },
        },
    },
]


def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    db = get_session_factory()()
    try:
        order_id = str(args.get("order_id", "")).upper()
        order = db.query(Order).filter(Order.order_id == order_id).first()
        if not order:
            return {"error": f"Order {order_id} not found"}

        if name == "get_order":
            return {
                "order_id": order.order_id,
                "customer_name": order.customer_name,
                "item": order.item,
                "amount_inr": order.amount_inr,
                "status": order.status,
                "issue_reported": order.issue_reported,
                "refund_eligible": order.refund_eligible,
                "refund_reason": order.refund_reason,
                "refunded": order.refunded,
            }

        if name == "issue_refund":
            if not order.refund_eligible:
                return {"refunded": False, "reason": f"Not eligible: {order.refund_reason}"}
            order.refunded = True
            order.status = "refunded"
            db.commit()
            return {
                "refunded": True,
                "order_id": order.order_id,
                "amount_inr": order.amount_inr,
                "reason": args.get("reason", order.refund_reason),
            }

        return {"error": f"Unknown tool: {name}"}
    finally:
        db.close()


async def run_refund_agent(
    user_message: str,
    gateway_url: str,
    api_key: str,
    model: str = "auto",
    chaos_header: str | None = None,
) -> dict[str, Any]:
    """M8 Reference Tomato refund-resolution agent.

    Talks ONLY to LLMs through the Tomato AI Gateway (`POST /v1/chat/completions`).
    """
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Tomato-Prompt-Name": "refund-assistant",
    }
    if chaos_header:
        headers["X-Tomato-Chaos"] = chaos_header

    messages: list[dict[str, Any]] = [{"role": "user", "content": user_message}]
    tool_events: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=30.0) as client:
        for _turn in range(3):
            resp = await client.post(
                f"{gateway_url.rstrip('/')}/v1/chat/completions",
                headers=headers,
                json={"model": model, "messages": messages, "tools": REFUND_TOOLS},
            )
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0]["message"]
            tool_calls = msg.get("tool_calls") or []

            if not tool_calls:
                return {
                    "final_answer": msg.get("content", ""),
                    "tool_events": tool_events,
                    "provider": resp.headers.get("X-Tomato-Provider", ""),
                    "request_id": resp.headers.get("X-Tomato-Request-Id", ""),
                }

            messages.append(msg)
            for tc in tool_calls:
                fn = tc["function"]
                fn_name = fn["name"]
                fn_args = json.loads(fn.get("arguments") or "{}")
                result = execute_tool(fn_name, fn_args)
                tool_events.append({"tool": fn_name, "args": fn_args, "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "content": json.dumps(result),
                    }
                )

    return {"final_answer": "Max tool turns reached.", "tool_events": tool_events}


if __name__ == "__main__":
    import asyncio

    init_db()
    db = get_session_factory()()
    seeded = seed_database(db)
    db.close()

    gw_url = os.getenv("GATEWAY_URL", "http://localhost:8000")
    key = os.getenv("TOMATO_API_KEY") or seeded.get("customer_support_key", "")
    if not key:
        resp = httpx.post(
            f"{gw_url.rstrip('/')}/api/eval/team",
            json={"rpm": 60, "budget_inr": 200.0},
            timeout=10.0,
        )
        resp.raise_for_status()
        key = resp.json()["api_key"]
    query = os.getenv("AGENT_QUERY", "Hi, my garlic naan was missing in order ORD-1001. Please check and refund.")
    output = asyncio.run(run_refund_agent(query, gw_url, key))
    print(json.dumps(output, indent=2))
