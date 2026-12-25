from __future__ import annotations

import time
from dataclasses import dataclass, field

from shared.config import get_settings
from shared.providers import ProviderModelSpec, get_model_catalog


@dataclass
class ProviderCircuitState:
    state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
    failure_count: int = 0
    last_failure_time: float = 0.0
    total_requests: int = 0
    total_failures: int = 0


class CircuitBreakerRegistry:
    """In-process circuit breaker registry per LLM provider.

    State transitions:
      CLOSED --(failures >= threshold)--> OPEN
      OPEN --(elapsed >= recovery_timeout)--> HALF_OPEN
      HALF_OPEN --(success)--> CLOSED
      HALF_OPEN --(failure)--> OPEN
    """

    def __init__(self, failure_threshold: int = 3, recovery_timeout_s: int = 30) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self._states: dict[str, ProviderCircuitState] = {}

    def _get(self, provider: str) -> ProviderCircuitState:
        if provider not in self._states:
            self._states[provider] = ProviderCircuitState()
        return self._states[provider]

    def can_attempt(self, provider: str) -> bool:
        st = self._get(provider)
        if st.state == "CLOSED":
            return True
        if st.state == "OPEN":
            if (time.monotonic() - st.last_failure_time) >= self.recovery_timeout_s:
                st.state = "HALF_OPEN"
                return True
            return False
        # HALF_OPEN allows probe request
        return True

    def record_success(self, provider: str) -> None:
        st = self._get(provider)
        st.total_requests += 1
        st.failure_count = 0
        st.state = "CLOSED"

    def record_failure(self, provider: str) -> None:
        st = self._get(provider)
        st.total_requests += 1
        st.total_failures += 1
        st.failure_count += 1
        st.last_failure_time = time.monotonic()
        if st.state == "HALF_OPEN" or st.failure_count >= self.failure_threshold:
            st.state = "OPEN"

    def reset(self, provider: str | None = None) -> None:
        if provider:
            self._states.pop(provider, None)
        else:
            self._states.clear()

    def snapshot(self) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for name, st in self._states.items():
            out[name] = {
                "state": st.state,
                "failure_count": st.failure_count,
                "total_requests": st.total_requests,
                "total_failures": st.total_failures,
            }
        return out


_cb_registry: CircuitBreakerRegistry | None = None


def get_circuit_breaker() -> CircuitBreakerRegistry:
    global _cb_registry
    if _cb_registry is None:
        s = get_settings()
        _cb_registry = CircuitBreakerRegistry(
            failure_threshold=s.cb_failure_threshold,
            recovery_timeout_s=s.cb_recovery_timeout_seconds,
        )
    return _cb_registry


def parse_chaos_fail_provider(header_value: str | None) -> str | None:
    """Parse `X-Tomato-Chaos: fail-provider=<name>` header."""
    if not header_value:
        return None
    for part in header_value.split(","):
        part = part.strip()
        if part.startswith("fail-provider="):
            name = part.split("=", 1)[1].strip().lower()
            if name:
                return name
    return None


def select_candidate_specs(
    requested_model: str,
    policy: str = "cheapest",
    available_providers: list[str] | None = None,
    chaos_fail_provider: str | None = None,
) -> list[ProviderModelSpec]:
    """Return ordered list of ProviderModelSpec candidates matching policy and fallback chain."""
    s = get_settings()
    enabled = set(available_providers if available_providers is not None else s.configured_providers())
    catalog = [c for c in get_model_catalog() if c.provider in enabled]
    if not catalog:
        return []

    policy_norm = (policy or "cheapest").lower().replace("-", "_").replace(" ", "_")

    # Exact model match goes first if known
    exact = [c for c in catalog if c.model == requested_model]
    rest = [c for c in catalog if c.model != requested_model]

    def sort_key(spec: ProviderModelSpec):
        if policy_norm == "fastest":
            return (spec.avg_latency_ms, spec.input_usd_per_1k + spec.output_usd_per_1k)
        if policy_norm in ("best_quality", "quality", "best"):
            return (-spec.quality_score, spec.avg_latency_ms)
        # Default: cheapest
        return (spec.input_usd_per_1k + spec.output_usd_per_1k, spec.avg_latency_ms)

    rest_sorted = sorted(rest, key=sort_key)

    # Deduplicate so fallback switches to DIFFERENT providers quickly
    ordered: list[ProviderModelSpec] = []
    seen_providers: set[str] = set()
    for c in exact + rest_sorted:
        if c.provider not in seen_providers:
            ordered.append(c)
            seen_providers.add(c.provider)

    # Keep chaos provider in list so gateway explicitly triggers & records fallback if it was primary
    # (the hot-path caller checks `chaos_fail_provider` and marks fallback_used=True)
    if chaos_fail_provider and ordered:
        chaos_specs = [c for c in ordered if c.provider == chaos_fail_provider]
        healthy_specs = [c for c in ordered if c.provider != chaos_fail_provider]
        if chaos_specs and healthy_specs:
            # Put chaos provider first if exact match or it was already first, else keep normal order
            return ordered

    return ordered
