"""usage_meter.py — Usage tracking & cost guard (singleton).

Exposes the ``UsageMeter`` singleton with:

    reset(), record_usage(provider, model, input_tokens, output_tokens)
    check_limits(estimated_input_tokens=..., estimated_output_tokens=...)
    estimate_cost(model, input_tokens=..., output_tokens=...)
    get_summary()
    reserve(), commit(), release()  # concurrency reservation helpers

No real API calls are made; all HTTP interactions are mocked in tests.
"""

import os
import asyncio
from dataclasses import dataclass
from typing import Optional, Dict, Tuple


@dataclass
class UsageRecord:
    provider: str
    model: str
    input_tokens: int
    output_tokens: int


@dataclass
class UsageSummary:
    total_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_total_cost_usd: float = 0.0
    limit_reached: bool = False
    limit_reason: str = ""
    est_max_cost_per_session: str = ""


DEFAULT_PRICING: Dict[str, Dict[str, float]] = {
    "gemini-3.6-flash": {"input": 0.75, "output": 3.75},
    "openai/gpt-oss-120b": {"input": 0.33, "output": 0.71},
}


class UsageMeter:
    """Singleton usage meter & cost guard."""

    def __init__(self) -> None:
        self.enabled = os.getenv("AI_USAGE_LIMIT_ENABLED", "1") == "1"
        max_requests = int(os.getenv("AI_MAX_REQUESTS_PER_SESSION", "50"))
        max_cost = float(os.getenv("AI_MAX_ESTIMATED_COST_PER_SESSION", "1.00"))
        max_tokens = int(os.getenv("AI_MAX_TOKENS_PER_REQUEST", "0"))
        self.max_requests_per_session = max_requests if max_requests > 0 else None
        self.max_estimated_cost_per_session = max_cost if max_cost > 0 else None
        self.max_tokens_per_request = max_tokens if max_tokens > 0 else None

        self._records: list = []
        self._total_requests = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._total_tokens = 0
        self._estimated_cost_usd = 0.0
        self._reserved_requests = 0
        self._reservation_costs: Dict[int, list] = {}
        self._last_recorded_provider: Optional[str] = None

    def _load_pricing_from_env(self) -> Dict[str, Dict[str, float]]:
        pricing = {model: rates.copy() for model, rates in DEFAULT_PRICING.items()}
        configured_models = {
            os.getenv("GEMINI_MODEL", "gemini-3.6-flash"),
            os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        }
        for model in set(pricing) | configured_models:
            rates = pricing.setdefault(model, {})
            env_slug = model.replace("-", "_").replace(".", "_").replace("/", "_").upper()
            inp_env = os.getenv(f"AI_PRICE_INPUT_{env_slug}") or os.getenv(
                f"AI_PRICE_{env_slug}_INPUT"
            )
            out_env = os.getenv(f"AI_PRICE_OUTPUT_{env_slug}") or os.getenv(
                f"AI_PRICE_{env_slug}_OUTPUT"
            )
            if inp_env:
                rates["input"] = float(inp_env)
            if out_env:
                rates["output"] = float(out_env)
        return pricing

    def _models_for_limits(self) -> list:
        return [
            os.getenv("GEMINI_MODEL", "gemini-3.6-flash"),
            os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        ]

    def _estimated_max_cost(self, input_tokens: int, output_tokens: int) -> Optional[float]:
        costs = []
        for model in self._models_for_limits():
            rates = self._load_pricing_from_env().get(model)
            if rates is None or "input" not in rates or "output" not in rates:
                return None
            costs.append(
                (input_tokens / 1_000_000) * rates["input"]
                + (output_tokens / 1_000_000) * rates["output"]
            )
        return max(costs, default=0.0)

    def _price_for(self, model: str, is_output: bool) -> float:
        pricing = self._load_pricing_from_env()
        rates = pricing.get(model)
        if not rates:
            return 0.0
        return rates.get("output" if is_output else "input", 0.0)
    def estimate_cost(self, model: str, input_tokens: int = 0, output_tokens: int = 0) -> Tuple[float, float, float]:
        inp_rate = self._price_for(model, False)
        out_rate = self._price_for(model, True)
        input_cost = (input_tokens / 1_000_000) * inp_rate
        output_cost = (output_tokens / 1_000_000) * out_rate
        total_cost = input_cost + output_cost
        return round(input_cost, 6), round(output_cost, 6), round(total_cost, 6)

    def check_limits(self, estimated_input_tokens: int = 0, estimated_output_tokens: int = 0) -> Optional[str]:
        if not self.enabled:
            return None
        if self.max_tokens_per_request is not None and (estimated_input_tokens + estimated_output_tokens) > self.max_tokens_per_request:
            return "max_tokens_per_request"
        if self.max_requests_per_session is not None and (self._total_requests + self._reserved_requests) >= self.max_requests_per_session:
            return "max_requests_per_session"
        if self.max_estimated_cost_per_session is not None:
            next_cost = self._estimated_max_cost(
                estimated_input_tokens, estimated_output_tokens
            )
            if next_cost is None:
                return "pricing_unconfigured"
            reserved_cost = sum(
                cost for costs in self._reservation_costs.values() for cost in costs
            )
            if (
                self._estimated_cost_usd + reserved_cost + next_cost
                > self.max_estimated_cost_per_session
            ):
                return "max_estimated_cost_per_session"
        return None

    def record_usage(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        self._records.append(UsageRecord(provider, model, input_tokens, output_tokens))
        self._total_requests += 1
        self._input_tokens += input_tokens
        self._output_tokens += output_tokens
        self._total_tokens += input_tokens + output_tokens
        self._estimated_cost_usd += (
            (input_tokens / 1_000_000) * self._price_for(model, False) +
            (output_tokens / 1_000_000) * self._price_for(model, True)
        )
        self._last_recorded_provider = provider

    def get_summary(self) -> UsageSummary:
        total_req = self._total_requests + self._reserved_requests
        limit_reached = False
        limit_reason = ""
        if self.max_requests_per_session is not None and total_req >= self.max_requests_per_session:
            limit_reached = True
            limit_reason = "max_requests_per_session"
        elif self.max_estimated_cost_per_session is not None and self._estimated_cost_usd >= self.max_estimated_cost_per_session:
            limit_reached = True
            limit_reason = "max_estimated_cost_per_session"
        summary = UsageSummary(
            total_requests=total_req,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            total_tokens=self._total_tokens,
            estimated_total_cost_usd=round(self._estimated_cost_usd, 6),
            limit_reached=limit_reached,
            limit_reason=limit_reason,
            est_max_cost_per_session="estimate_only_not_actual_billing",
        )
        return summary

    def reset(self) -> None:
        self._records.clear()
        self._total_requests = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._total_tokens = 0
        self._estimated_cost_usd = 0.0
        self._reserved_requests = 0
        self._reservation_costs.clear()
        self._last_recorded_provider = None

    def _can_acquire_slot(self, est_input: int, est_output: int) -> Optional[str]:
        if not self.enabled:
            return None
        if self.max_tokens_per_request is not None and (est_input + est_output) > self.max_tokens_per_request:
            return "max_tokens_per_request"
        if self.max_requests_per_session is not None and (self._total_requests + self._reserved_requests) >= self.max_requests_per_session:
            return "max_requests_per_session"
        if self.max_estimated_cost_per_session is not None:
            next_cost = self._estimated_max_cost(est_input, est_output)
            if next_cost is None:
                return "pricing_unconfigured"
            reserved_cost = sum(
                cost for costs in self._reservation_costs.values() for cost in costs
            )
            if (
                self._estimated_cost_usd + reserved_cost + next_cost
                > self.max_estimated_cost_per_session
            ):
                return "max_estimated_cost_per_session"
        return None

    async def reserve(self, estimated_input_tokens: int = 0, estimated_output_tokens: int = 0) -> bool:
        if self._can_acquire_slot(estimated_input_tokens, estimated_output_tokens) is not None:
            return False
        self._reserved_requests += 1
        task = asyncio.current_task()
        task_key = id(task) if task is not None else 0
        estimated_cost = self._estimated_max_cost(
            estimated_input_tokens, estimated_output_tokens
        )
        self._reservation_costs.setdefault(task_key, []).append(estimated_cost or 0.0)
        return True

    def _finish_reservation(self) -> None:
        task = asyncio.current_task()
        task_key = id(task) if task is not None else 0
        reservation_key = task_key
        if not self._reservation_costs.get(reservation_key):
            reservation_key = next(
                (key for key, costs in self._reservation_costs.items() if costs),
                task_key,
            )
        reservations = self._reservation_costs.get(reservation_key)
        if reservations:
            reservations.pop()
            if not reservations:
                self._reservation_costs.pop(reservation_key, None)

    async def commit(self) -> None:
        """Finalize a reservation after a successful provider call.

        Usage is already recorded via ``record_usage`` (either inside
        ``call_gemini_raw`` or the Groq path in ``call_llm``).  Commit
        simply consumes the reserved slot.
        """
        if self._reserved_requests > 0:
            self._reserved_requests -= 1
            self._finish_reservation()

    async def release(self) -> None:
        """Release a reserved slot without recording usage (provider call failed)."""
        if self._reserved_requests > 0:
            self._reserved_requests -= 1
            self._finish_reservation()

    def __repr__(self) -> str:
        return (f"UsageMeter(enabled={self.enabled}, max_requests={self.max_requests_per_session}, "
                f"max_cost={self.max_estimated_cost_per_session}, max_tokens={self.max_tokens_per_request})")


usage_meter = UsageMeter()


async def reserve_slot_async(est_input: int = 0, est_output: int = 0) -> bool:
    return await usage_meter.reserve(est_input, est_output)


async def commit_slot_async() -> None:
    await usage_meter.commit()


async def release_slot_async() -> None:
    usage_meter.release()


if __name__ == "__main__":
    u = UsageMeter()
    print(u)
    u.record_usage("gemini", "gemini-3.6-flash", 10, 5)
    print(u.get_summary())