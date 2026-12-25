from __future__ import annotations

"""Bonus: MCP Server over Tomato AI Platform.

Exposes live platform analytics tools (e.g., "which team spent the most yesterday?")
for Claude Desktop, Cursor, or any MCP-compatible AI client.
"""

from sqlalchemy import desc

from shared.db import Trace, get_session_factory, init_db
from shared.routing import get_circuit_breaker
from shared.store import compute_observability_summary, serialize_trace

try:
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("tomato-ai-platform")
except ImportError:
    mcp = None  # type: ignore


def top_spending_team() -> dict:
    db = get_session_factory()()
    try:
        summary = compute_observability_summary(db)
        spend_list = summary.get("spend_by_team", [])
        if not spend_list:
            return {"message": "No spend recorded yet.", "top_team": None}
        return {"top_team": spend_list[0], "all_teams": spend_list}
    finally:
        db.close()


def get_platform_metrics() -> dict:
    db = get_session_factory()()
    try:
        summary = compute_observability_summary(db)
        summary["circuit_breakers"] = get_circuit_breaker().snapshot()
        return summary
    finally:
        db.close()


def get_recent_traces(limit: int = 10) -> list[dict]:
    db = get_session_factory()()
    try:
        rows = db.query(Trace).order_by(desc(Trace.created_at)).limit(min(limit, 50)).all()
        return [serialize_trace(r) for r in rows]
    finally:
        db.close()


if mcp is not None:
    mcp.tool()(top_spending_team)
    mcp.tool()(get_platform_metrics)
    mcp.tool()(get_recent_traces)


if __name__ == "__main__":
    init_db()
    if mcp is None:
        raise SystemExit("Install `mcp` package to run the MCP server: pip install mcp")
    mcp.run()
