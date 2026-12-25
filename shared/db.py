from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any, Generator

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from shared.config import get_settings


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def new_id(prefix: str = "") -> str:
    uid = uuid.uuid4().hex[:16]
    return f"{prefix}_{uid}" if prefix else uid


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"

    id = Column(String(64), primary_key=True, default=lambda: new_id("team"))
    name = Column(String(120), unique=True, nullable=False)
    rpm = Column(Integer, default=60, nullable=False)
    budget_inr = Column(Float, default=500.0, nullable=False)
    budget_tokens = Column(Integer, default=500_000, nullable=False)
    spent_inr = Column(Float, default=0.0, nullable=False)
    spent_tokens = Column(Integer, default=0, nullable=False)
    routing_policy = Column(String(32), default="cheapest", nullable=False)  # cheapest | fastest | best_quality
    blocked_topics_json = Column(Text, default="[]", nullable=False)
    cache_enabled = Column(Boolean, default=True, nullable=False)
    cache_threshold = Column(Float, default=0.88, nullable=False)
    cache_ttl_seconds = Column(Integer, default=3600, nullable=False)
    ab_enabled = Column(Boolean, default=False, nullable=False)
    ab_split_ratio = Column(Float, default=0.5, nullable=False)
    ab_candidate_provider = Column(String(32), default="gemini", nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    @property
    def blocked_topics(self) -> list[str]:
        try:
            return json.loads(self.blocked_topics_json or "[]")
        except json.JSONDecodeError:
            return []


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(String(64), primary_key=True, default=lambda: new_id("key"))
    team_id = Column(String(64), ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    key_hash = Column(String(128), unique=True, nullable=False, index=True)
    key_prefix = Column(String(32), nullable=False)
    label = Column(String(120), default="default", nullable=False)
    rpm = Column(Integer, nullable=True)  # Optional per-key override
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class PromptVersion(Base):
    __tablename__ = "prompts"

    id = Column(String(64), primary_key=True, default=lambda: new_id("prm"))
    name = Column(String(120), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    template = Column(Text, nullable=False)
    variables_json = Column(Text, default="[]", nullable=False)
    description = Column(Text, default="", nullable=False)
    is_active = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class EvalDataset(Base):
    __tablename__ = "eval_datasets"

    id = Column(String(64), primary_key=True, default=lambda: new_id("ds"))
    name = Column(String(120), unique=True, nullable=False)
    description = Column(Text, default="", nullable=False)
    items_json = Column(Text, default="[]", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id = Column(String(64), primary_key=True, default=lambda: new_id("eval"))
    dataset_id = Column(String(64), ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False)
    prompt_name = Column(String(120), nullable=False)
    prompt_v1 = Column(Integer, nullable=False)
    prompt_v2 = Column(Integer, nullable=False)
    models_json = Column(Text, default="[]", nullable=False)
    status = Column(String(32), default="pending", nullable=False)  # pending | running | completed | failed
    results_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class Trace(Base):
    __tablename__ = "traces"

    id = Column(String(64), primary_key=True, default=lambda: new_id("tr"))
    request_id = Column(String(64), nullable=False, index=True)
    team_id = Column(String(64), nullable=False, index=True)
    team_name = Column(String(120), default="", nullable=False)
    api_key_id = Column(String(64), default="", nullable=False)
    requested_model = Column(String(120), default="auto", nullable=False)
    resolved_model = Column(String(120), default="", nullable=False)
    provider = Column(String(64), default="", nullable=False, index=True)
    routing_policy = Column(String(32), default="cheapest", nullable=False)
    fallback_used = Column(Boolean, default=False, nullable=False)
    fallback_from = Column(String(64), nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    cache_hit = Column(Boolean, default=False, nullable=False)
    cache_similarity = Column(Float, default=0.0, nullable=False)
    pii_redacted = Column(Boolean, default=False, nullable=False)
    pii_types_json = Column(Text, default="[]", nullable=False)
    blocked_topic = Column(String(120), nullable=True)
    schema_repaired = Column(Boolean, default=False, nullable=False)
    prompt_name = Column(String(120), nullable=True)
    prompt_version = Column(Integer, nullable=True)
    prompt_tokens = Column(Integer, default=0, nullable=False)
    completion_tokens = Column(Integer, default=0, nullable=False)
    total_tokens = Column(Integer, default=0, nullable=False)
    cost_inr = Column(Float, default=0.0, nullable=False)
    latency_ms = Column(Float, default=0.0, nullable=False)
    gateway_overhead_ms = Column(Float, default=0.0, nullable=False)
    status_code = Column(Integer, default=200, nullable=False)
    error_message = Column(Text, nullable=True)
    is_stream = Column(Boolean, default=False, nullable=False)
    is_shadow = Column(Boolean, default=False, nullable=False)
    ab_variant = Column(String(32), nullable=True)
    request_preview = Column(Text, default="", nullable=False)
    response_preview = Column(Text, default="", nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class SemanticCacheEntry(Base):
    __tablename__ = "semantic_cache_entries"

    id = Column(String(64), primary_key=True, default=lambda: new_id("cache"))
    team_id = Column(String(64), nullable=False, index=True)
    prompt_hash = Column(String(128), nullable=False, index=True)
    normalized_query = Column(Text, nullable=False)
    embedding_json = Column(Text, nullable=False)
    response_json = Column(Text, nullable=False)
    model = Column(String(120), default="", nullable=False)
    provider = Column(String(64), default="", nullable=False)
    ttl_seconds = Column(Integer, default=3600, nullable=False)
    hit_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)


class Order(Base):
    __tablename__ = "orders"

    order_id = Column(String(64), primary_key=True)
    customer_name = Column(String(120), nullable=False)
    item = Column(String(200), nullable=False)
    amount_inr = Column(Float, nullable=False)
    status = Column(String(64), nullable=False)  # delivered | in_transit | cancelled | refunded
    issue_reported = Column(String(200), default="", nullable=False)
    refund_eligible = Column(Boolean, default=True, nullable=False)
    refund_reason = Column(Text, default="", nullable=False)
    refunded = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


_engine = None
_SessionLocal = None


def get_engine():
    global _engine
    if _engine is not None:
        return _engine
    settings = get_settings()
    url = settings.database_url
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    connect_args: dict[str, Any] = {}
    engine_kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 30}
        engine_kwargs["pool_size"] = 50
        engine_kwargs["max_overflow"] = 50
    else:
        engine_kwargs["pool_size"] = 20
        engine_kwargs["max_overflow"] = 40
    _engine = create_engine(url, connect_args=connect_args, **engine_kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()
    return _engine


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autoflush=False, autocommit=False)
    return _SessionLocal


def init_db() -> None:
    engine = get_engine()
    if get_settings().is_postgres:
        with engine.begin() as conn:
            try:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
            except Exception:
                # Non-fatal if extension already missing on restricted DB role
                pass
    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()
