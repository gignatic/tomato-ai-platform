from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from services.control_plane.routes import api_router, eval_router
from shared.db import get_session_factory, init_db
from shared.seed import seed_database


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = get_session_factory()()
    try:
        seed_database(db)
    finally:
        db.close()
    yield


app = FastAPI(title="Tomato AI Platform — Control Plane", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(eval_router)
app.include_router(api_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "control-plane"}
