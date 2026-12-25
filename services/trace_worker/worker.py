from __future__ import annotations

import asyncio
import logging

from shared.db import get_session_factory, init_db
from shared.redis_client import get_state_backend
from shared.store import write_trace

logging.basicConfig(level=logging.INFO, format="%(asctime)s [trace-worker] %(levelname)s %(message)s")
logger = logging.getLogger("trace-worker")


async def run_trace_worker() -> None:
    """Dedicated async trace worker consuming from Redis Streams -> Postgres/SQLite trace store."""
    init_db()
    backend = get_state_backend()
    await backend.connect()
    logger.info("Started trace worker (using_redis=%s)", backend.using_redis)
    try:
        while True:
            batch = await backend.dequeue_traces(max_items=100, timeout_ms=500)
            if not batch:
                continue
            db = get_session_factory()()
            try:
                for item in batch:
                    write_trace(db, item)
                logger.info("Persisted %d traces", len(batch))
            finally:
                db.close()
    except asyncio.CancelledError:
        logger.info("Shutting down trace worker")
    finally:
        await backend.close()


if __name__ == "__main__":
    asyncio.run(run_trace_worker())
