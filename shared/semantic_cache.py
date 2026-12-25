from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from shared.db import SemanticCacheEntry, utcnow

EMBED_DIM = 128


def _normalize_query(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"\s+", " ", t)
    return t


def compute_embedding(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Fast, deterministic, zero-dependency semantic embedding using word + char n-gram hashing.

    Handles exact matches, minor phrasing changes, and typos with <1ms CPU overhead on the hot path.
    In Postgres deployments, this vector can also be stored/queried via pgvector.
    """
    norm = _normalize_query(text)
    vec = np.zeros(dim, dtype=np.float32)
    if not norm:
        return vec.tolist()

    tokens = re.findall(r"[\w\u0900-\u097f]+", norm)
    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 2.0))
        if len(tok) >= 3:
            for i in range(len(tok) - 2):
                features.append((f"c:{tok[i:i+3]}", 0.5))

    for feat, weight in features:
        h = int(hashlib.blake2b(feat.encode("utf-8"), digest_size=8).hexdigest(), 16)
        idx = h % dim
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += sign * weight

    nrm = float(np.linalg.norm(vec))
    if nrm > 0:
        vec /= nrm
    return vec.tolist()


def cosine_similarity(a: list[float], b: list[float]) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return 0.0
    return float(np.dot(va, vb) / denom)


def extract_cache_key_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if isinstance(content, str) and content.strip():
            parts.append(f"{role}: {content.strip()}")
    return "\n".join(parts)


def lookup_semantic_cache(
    db: Session,
    team_id: str,
    query_text: str,
    threshold: float = 0.88,
) -> tuple[dict[str, Any] | None, float, str | None]:
    """Strictly team-isolated semantic cache lookup.

    Returns: (cached_response_json_dict | None, best_similarity, entry_id | None)
    """
    if not query_text.strip():
        return None, 0.0, None

    now = utcnow()
    query_vec = compute_embedding(query_text)
    entries = (
        db.query(SemanticCacheEntry)
        .filter(SemanticCacheEntry.team_id == team_id)
        .all()
    )

    best_score = 0.0
    best_entry: SemanticCacheEntry | None = None
    expired_ids: list[str] = []

    for entry in entries:
        exp = entry.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=dt.timezone.utc)
        if exp <= now:
            expired_ids.append(entry.id)
            continue
        try:
            emb = json.loads(entry.embedding_json)
        except json.JSONDecodeError:
            continue
        score = cosine_similarity(query_vec, emb)
        if score > best_score:
            best_score = score
            best_entry = entry

    if expired_ids:
        db.query(SemanticCacheEntry).filter(SemanticCacheEntry.id.in_(expired_ids)).delete(synchronize_session=False)
        db.commit()

    if best_entry is not None and best_score >= threshold:
        best_entry.hit_count += 1
        db.commit()
        return json.loads(best_entry.response_json), round(best_score, 4), best_entry.id

    return None, round(best_score, 4), None


def store_semantic_cache(
    db: Session,
    team_id: str,
    query_text: str,
    response_payload: dict[str, Any],
    model: str,
    provider: str,
    ttl_seconds: int = 3600,
) -> None:
    if not query_text.strip():
        return
    norm = _normalize_query(query_text)
    prompt_hash = hashlib.sha256(f"{team_id}:{norm}".encode("utf-8")).hexdigest()
    emb = compute_embedding(query_text)
    now = utcnow()
    expires_at = now + dt.timedelta(seconds=max(1, ttl_seconds))

    entry = SemanticCacheEntry(
        team_id=team_id,
        prompt_hash=prompt_hash,
        normalized_query=norm[:500],
        embedding_json=json.dumps(emb),
        response_json=json.dumps(response_payload),
        model=model,
        provider=provider,
        ttl_seconds=ttl_seconds,
        created_at=now,
        expires_at=expires_at,
    )
    db.add(entry)
    db.commit()
