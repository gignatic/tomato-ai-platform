from __future__ import annotations

from shared.routing import (
    CircuitBreakerRegistry,
    parse_chaos_fail_provider,
    select_candidate_specs,
)


def test_parse_chaos_header():
    assert parse_chaos_fail_provider("fail-provider=groq") == "groq"
    assert parse_chaos_fail_provider("foo=bar, fail-provider=gemini") == "gemini"
    assert parse_chaos_fail_provider(None) is None


def test_routing_policies():
    cheapest = select_candidate_specs("auto", policy="cheapest", available_providers=["groq", "gemini"])
    assert len(cheapest) == 2
    assert cheapest[0].provider == "groq"  # llama-3.1-8b-instant is cheapest

    fastest = select_candidate_specs("auto", policy="fastest", available_providers=["groq", "gemini"])
    assert fastest[0].provider == "groq"

    quality = select_candidate_specs("auto", policy="best_quality", available_providers=["groq", "gemini"])
    assert quality[0].provider == "gemini"  # gemini quality score 95 > 91


def test_circuit_breaker_lifecycle():
    cb = CircuitBreakerRegistry(failure_threshold=2, recovery_timeout_s=0)
    assert cb.can_attempt("groq") is True
    cb.record_failure("groq")
    assert cb.snapshot()["groq"]["state"] == "CLOSED"
    cb.record_failure("groq")
    assert cb.snapshot()["groq"]["state"] == "OPEN"
    # recovery_timeout_s=0 so next check transitions to HALF_OPEN
    assert cb.can_attempt("groq") is True
    assert cb.snapshot()["groq"]["state"] == "HALF_OPEN"
    cb.record_success("groq")
    assert cb.snapshot()["groq"]["state"] == "CLOSED"
