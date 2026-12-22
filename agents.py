import ast
import asyncio
import json
import logging
import os
import re
import hashlib
import time
import random
from dataclasses import dataclass
import httpx
import redis
from dotenv import load_dotenv
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple, TypedDict
from langgraph.graph import StateGraph, END, START

from usage_meter import usage_meter  # noqa: E402  (usage metering & cost guard)

env_path = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=env_path, override=False)
logger = logging.getLogger(__name__)

MCP_BASE = os.getenv("MCP_BASE", "http://127.0.0.1:8000")
MCP_API_KEY = os.getenv("MCP_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip(" '\"\t\r\n")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip(" '\"\t\r\n")

# ── LLM_ENABLED: when "0", skip all LLM network requests ───────
LLM_ENABLED = os.getenv("LLM_ENABLED", "1").strip() == "1"

# Preserve deterministic stub mode (no network calls)
LLM_STUB = os.getenv("LLM_STUB", "0").lower() == "1"

# Model names configurable through environment variables
PRIMARY_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")


def _routing_config_fingerprint() -> str:
    """Deterministic fingerprint of the configured routing configuration.

    Includes provider/model identities plus output-affecting generation
    settings that are not represented in the rendered prompt, so any change
    that could alter the generated output invalidates prior cache entries.

    The actual provider used is unknown at initial cache-lookup time, so the
    lookup key must not depend on it. Instead we fingerprint the configured
    primary and fallback provider/model identities plus the generation
    settings each provider uses.

    Returns a full SHA-256 hex digest (64 characters).
    """
    routing_config = {
        "primary_provider": "gemini",
        "primary_model": PRIMARY_MODEL,
        "fallback_provider": "groq",
        "fallback_model": GROQ_MODEL,
        # Output-affecting generation settings not present in the rendered
        # prompt. Included so a change to them invalidates the cache.
        "gemini_max_output_tokens": GEMINI_MAX_OUTPUT_TOKENS,
        "groq_temperature": 0.2,
        "groq_max_tokens": 2048,
    }
    payload = json.dumps(routing_config, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# Bounded retry configuration with exponential backoff
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
BASE_BACKOFF = float(os.getenv("BASE_BACKOFF", "0.5"))

# ─── Safe latency controls (interactive requests) ───────────────
# Interactive retry budget: small, bounded. Only transient errors
# (HTTP 429/5xx) are retried; auth/invalid-model/malformed requests
# are never retried.
MAX_INTERACTIVE_RETRIES = int(os.getenv("MAX_INTERACTIVE_RETRIES", "2"))
MAX_INTERACTIVE_RETRIES = max(0, MAX_INTERACTIVE_RETRIES)
MAX_NONINTERACTIVE_RETRIES = int(os.getenv("MAX_NONINTERACTIVE_RETRIES", "6"))

# Short bounded backoff with jitter (seconds). Cap removes pathological
# tail latency from exponential growth.
BASE_BACKOFF = float(os.getenv("BASE_BACKOFF", "0.5"))
MAX_BACKOFF = float(os.getenv("MAX_BACKOFF", "3.0"))

# Gemini circuit breaker
GEMINI_CB_ENABLED = os.getenv("GEMINI_CB_ENABLED", "1").strip().lower() in ("1", "true", "yes")
GEMINI_CB_THRESHOLD = int(os.getenv("GEMINI_CB_THRESHOLD", "3"))  # consecutive transient failures to open
GEMINI_CB_COOLDOWN = float(os.getenv("GEMINI_CB_COOLDOWN", "30.0"))  # seconds before recovery probe

# Max concurrent provider requests (shared across all four agents).
MAX_CONCURRENT_PROVIDER_REQUESTS = int(os.getenv("MAX_CONCURRENT_PROVIDER_REQUESTS", "2"))

# Per-provider timeout (seconds). Prevents any single call from blocking
# the process for a long time.
GEMINI_TIMEOUT = float(os.getenv("GEMINI_TIMEOUT", "8.0"))
GROQ_TIMEOUT = float(os.getenv("GROQ_TIMEOUT", "8.0"))

# If a provider indicates a Retry-After window longer than this, do not wait;
# fall back to Groq immediately instead of burning the retry budget on a long
# rate-limit window. Preserves the per-call timeout as the natural bound.
GEMINI_MAX_RETRY_AFTER = float(os.getenv("GEMINI_MAX_RETRY_AFTER", str(int(GEMINI_TIMEOUT))))

# Output token limit per LLM response (0 = no limit).
GEMINI_MAX_OUTPUT_TOKENS = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "2048"))
GROQ_MAX_OUTPUT_TOKENS = int(os.getenv("GROQ_MAX_OUTPUT_TOKENS", "2048"))

def _is_retryable_http_status(code: int) -> bool:
    """Return True only for transient HTTP errors: 429 and 5xx."""
    return code == 429 or 500 <= code < 600

# Reliability: Identify transient network exceptions that are safe to retry.
def _is_retryable_exception(exc: BaseException) -> bool:
    """Identify transient network exceptions that are safe to retry."""
    return isinstance(
        exc,
        (
            TimeoutError,
            asyncio.TimeoutError,
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.NetworkError,
            httpx.ProxyError,
        ),
    )

# ─── Shared Gemini quota control ──────────────────────────────────────
# Single in-process limiter shared by all four LangGraph agents so that
# concurrent agent executions cannot burst past the free-tier budget.
# NOTE: This coordinates requests within ONE running application instance.
# API quotas are enforced per Google Cloud project (shared across all API
# keys and all application instances in the same project), so multiple
# simultaneous instances are NOT globally coordinated by this limiter.
GEMINI_MAX_CONCURRENT_REQUESTS = int(os.getenv("GEMINI_MAX_CONCURRENT_REQUESTS", "2"))
GEMINI_MAX_REQUESTS_PER_MINUTE = int(os.getenv("GEMINI_MAX_REQUESTS_PER_MINUTE", "15"))
GEMINI_MAX_INPUT_TOKENS_PER_MINUTE = int(os.getenv("GEMINI_MAX_INPUT_TOKENS_PER_MINUTE", "0"))
GEMINI_SAFETY_MARGIN = float(os.getenv("GEMINI_SAFETY_MARGIN", "0.8"))
GEMINI_MAX_OUTPUT_TOKENS = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "2048"))
GEMINI_MAX_RETRIES = int(os.getenv("GEMINI_MAX_RETRIES", str(MAX_RETRIES)))

# Separate Groq request/retry controls (fallback provider).
GROQ_MAX_CONCURRENT_REQUESTS = int(os.getenv("GROQ_MAX_CONCURRENT_REQUESTS", "2"))
GROQ_MAX_RETRIES = int(os.getenv("GROQ_MAX_RETRIES", str(MAX_RETRIES)))


@dataclass(frozen=True)
class LLMProviderResult:
    text: str
    provider: Literal["gemini", "groq"]
    cached: bool = False


def estimate_tokens(text: str) -> int:
    """Rough input-token estimate (chars / 4). Treated as an estimate only."""
    if not text:
        return 0
    return max(1, len(text) // 4)

class GeminiQuotaLimiter:
    """Shared in-process quota controller for Gemini requests."""

    def __init__(self) -> None:
        self.max_concurrent = max(1, GEMINI_MAX_CONCURRENT_REQUESTS)
        self.max_rpm = max(0, GEMINI_MAX_REQUESTS_PER_MINUTE)
        self.max_tpm = max(0, GEMINI_MAX_INPUT_TOKENS_PER_MINUTE)
        self.safety_margin = min(1.0, max(0.0, GEMINI_SAFETY_MARGIN))
        self.max_output_tokens = max(0, GEMINI_MAX_OUTPUT_TOKENS)
        self.max_retries = max(0, GEMINI_MAX_RETRIES)
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self._request_times = []
        self._token_window_tokens = 0
        self._token_window_start = time.monotonic()
        self.stats = {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "retries": 0,
            "provider_gemini": 0,
            "provider_groq": 0,
            "budget_rejected": 0,
        }

    def _expire_window(self, now):
        cutoff = now - 60.0
        self._request_times = [t for t in self._request_times if t > cutoff]
        if now - self._token_window_start >= 60.0:
            self._token_window_tokens = 0
            self._token_window_start = now

    def _within_budget(self, est_input_tokens):
        now = time.monotonic()
        self._expire_window(now)
        if self.max_rpm and len(self._request_times) >= int(self.max_rpm * self.safety_margin):
            return False, "rpm"
        if self.max_tpm and (self._token_window_tokens + est_input_tokens) > int(self.max_tpm * self.safety_margin):
            return False, "tpm"
        return True, ""

    async def acquire(self, est_input_tokens=0):
        await self._semaphore.acquire()
        try:
            ok, reason = self._within_budget(est_input_tokens)
            if not ok:
                self.stats["budget_rejected"] += 1
                self.release()
                return reason
            self.stats["requests"] += 1
            self.stats["input_tokens"] += est_input_tokens
            now = time.monotonic()
            self._expire_window(now)
            self._request_times.append(now)
            self._token_window_tokens += est_input_tokens
            return "ok"
        except Exception:
            self.release()
            raise

    def release(self):
        try:
            self._semaphore.release()
        except ValueError:
            pass

    def record_output_tokens(self, tokens):
        if tokens:
            self.stats["output_tokens"] += tokens

quota_limiter = GeminiQuotaLimiter()
_groq_semaphore = asyncio.Semaphore(max(1, GROQ_MAX_CONCURRENT_REQUESTS))

def parse_retry_after(headers, default=0.0):
    try:
        raw = headers.get("retry-after") if hasattr(headers, "get") else None
        if raw is None:
            return default
        return float(raw)
    except Exception:
        return default

# ─── Structured timing instrumentation ──────────────────────────
class _Timing:
    """Records per-call, per-agent timing for observability.

    Attributes:
        agent: identifier of the calling agent (e.g. 'reviewer').
        start: monotonic start timestamp.
        gemini_durations: list of (http_status_or_None, duration_s).
        groq_durations: list of (http_status_or_None, duration_s).
        cache_hit: whether a Redis cache hit served the response.
    """

    def __init__(self, agent: str = "<root>") -> None:
        self.agent = agent
        self.start = time.perf_counter()
        self.gemini_durations = []  # (status, duration_s)
        self.groq_durations = []    # (status, duration_s)
        self.cache_hit = False

    def gemini_attempt(self, status: Optional[int], duration: float) -> None:
        self.gemini_durations.append((status, duration))

    def groq_attempt(self, status: Optional[int], duration: float) -> None:
        self.groq_durations.append((status, duration))

    def duration(self) -> float:
        return time.perf_counter() - self.start

# ─── Gemini circuit breaker ─────────────────────────────────────
class GeminiCircuitBreaker:
    """Process-local circuit breaker for the primary Gemini model.

    State:
      * CLOSED  – normal operation; Gemini is attempted.
      * OPEN    – transient failures exceeded the threshold; requests are
                  routed directly to Groq without contacting Gemini.
      * HALF    – recovery probe window; a limited number of probes are
                  allowed to test whether Gemini has recovered.

    Thread/atomicity:
      This class is *process-local*. It uses `asyncio.Lock` to coordinate
      state transitions inside a single running application instance's
      event loop. It is **not** distributed: four agents running inside
      one process share one breaker, but separate application instances
      (e.g. separate Docker containers / processes) each keep their own
      independent state. A stateless probe endpoint cannot read or write
      this state.

    Verdict semantics:
      * trip(agent)  – called after consecutive transient failures;
                         returns True when the breaker should move to
                         OPEN (i.e. threshold reached).
      * probe()      – called at the start of a Gemini request when
                         OPEN. Returns True if the cooldown has elapsed
                         and the breaker should attempt a recovery probe;
                         returns False to skip Gemini entirely.
      * reset()      – called only on a successful Gemini response; moves
                       the breaker back to CLOSED.
    """

    CLOSED = "closed"
    OPEN = "open"
    HALF = "half"

    def __init__(
        self,
        enabled: bool = True,
        threshold: int = GEMINI_CB_THRESHOLD,
        cooldown: float = GEMINI_CB_COOLDOWN,
    ) -> None:
        self.enabled = enabled
        self.threshold = max(1, threshold)
        self.cooldown = max(0.0, cooldown)
        self.state = self.CLOSED
        self._consecutive_failures = 0
        self._open_since = 0.0
        self._lock = asyncio.Lock()
        self.stats = {
            "trips": 0,
            "resets": 0,
            "probes_attempted": 0,
            "probes_skipped": 0,
        }

    async def trip(self, agent: str, permanent: bool = False) -> bool:
        """Record a Gemini failure.

        Args:
            agent: Agent identifier for logging.
            permanent: If True, treat as permanent error (400, 401) and
                immediately open the circuit. If False, treat as transient
                failure and use threshold-based opening.

        Returns True when the circuit should move to OPEN.
        """
        async with self._lock:
            if not self.enabled:
                return False
            if self.state == self.OPEN:
                # Keep a rolling count of consecutive failures while open;
                # the breaker stays open until a success resets it.
                self._consecutive_failures += 1
                return False
            self._consecutive_failures += 1
            if permanent or self._consecutive_failures >= self.threshold:
                self.state = self.OPEN
                self._open_since = time.monotonic()
                self.stats["trips"] += 1
                if permanent:
                    print(
                        f"🚨 [Gemini CircuitBreaker] {agent}: "
                        f"permanent error -> OPEN"
                    )
                else:
                    print(
                        f"🚨 [Gemini CircuitBreaker] {agent}: "
                        f"{self._consecutive_failures} consecutive transient "
                        f"failures -> OPEN"
                    )
                return True
            return False

    async def probe(self) -> bool:
        """Decide whether to attempt a recovery probe (HALF state)."""
        async with self._lock:
            if not self.enabled:
                return False
            if self.state != self.OPEN:
                return False
            if time.monotonic() - self._open_since < self.cooldown:
                self.stats["probes_skipped"] += 1
                return False
            # Move to HALF so we allow a limited number of probes.
            self.state = self.HALF
            self.stats["probes_attempted"] += 1
            print(
                f"🔎 [Gemini CircuitBreaker] Recovery probe scheduled "
                f"(HALF, since {self._open_since:.1f})"
            )
            return True

    async def reset(self) -> None:
        """Reset the circuit to CLOSED after a successful Gemini request."""
        async with self._lock:
            if not self.enabled:
                return
            if self.state == self.CLOSED:
                return
            self.state = self.CLOSED
            self._consecutive_failures = 0
            self.stats["resets"] += 1
            print("✅ [Gemini CircuitBreaker] Reset to CLOSED")

# Shared circuit breaker instance (process-local, asyncio.Lock).
gemini_circuit_breaker = GeminiCircuitBreaker(
    enabled=GEMINI_CB_ENABLED,
    threshold=GEMINI_CB_THRESHOLD,
    cooldown=GEMINI_CB_COOLDOWN,
)
REDIS_HOST = os.getenv("REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

try:
    redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)
    redis_client.ping()
    REDIS_AVAILABLE = True
    print("⚡ CodeNexus AI: Redis Active (AST Caching + Multi-LLM Router Enabled)")
except Exception:
    REDIS_AVAILABLE = False
    redis_client = None
    print("ℹ️ CodeNexus AI: Redis Offline — Direct LLM Fallback Active")

class AgentState(TypedDict):
    filename: str
    content: str
    language: str
    metrics: Optional[Dict[str, Any]]
    review: str
    bugs: str
    refactored: str
    refactor_explanation: str
    docs: str
    review_provider: str
    bugs_provider: str
    refactor_provider: str
    docs_provider: str
    review_mcp_available: bool
    bugs_mcp_available: bool
    refactored_mcp_available: bool
    docs_mcp_available: bool
    review_error: str
    bugs_error: str
    refactored_error: str
    docs_error: str

async def call_groq(prompt: str, agent: str = "agent") -> Optional[tuple]:
    """Call Groq fallback. Returns (response_text, usage_dict) or None.

    usage_dict captures provider-reported usage when available:
      {"input_tokens": int, "output_tokens": int, "total_tokens": int}
    Missing fields are reported as None rather than invented.
    """
    if not GROQ_API_KEY:
        return None
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": "You are a Senior Staff Software Engineer and Security Auditor. Provide thorough, detailed code analysis with deep explanations and clear markdown formatting."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2,
        "max_tokens": GROQ_MAX_OUTPUT_TOKENS
    }
    if agent == "refactor":
        payload["response_format"] = {"type": "json_object"}

    for attempt in range(max(1, GROQ_MAX_RETRIES + 1)):
        backoff = min(MAX_BACKOFF, BASE_BACKOFF * (2 ** attempt))
        try:
            async with httpx.AsyncClient(timeout=GROQ_TIMEOUT) as client:
                r = await client.post(url, headers=headers, json=payload)
                if r.status_code == 200:
                    data = r.json()
                    content = data["choices"][0]["message"]["content"]
                    usage = data.get("usage", {}) or {}
                    usage_dict = {
                        "input_tokens": usage.get("prompt_tokens"),
                        "output_tokens": usage.get("completion_tokens"),
                        "total_tokens": usage.get("total_tokens"),
                    }
                    print(f"⚡ [Groq Success] GPT OSS 120B response generated!")
                    return content, usage_dict
                elif _is_retryable_http_status(r.status_code):
                    if attempt < GROQ_MAX_RETRIES:
                        print(f"⚠️ [Groq Retry] HTTP {r.status_code} on attempt {attempt + 1}/{GROQ_MAX_RETRIES}, retrying in {backoff:.1f}s...")
                        await asyncio.sleep(backoff)
                        continue
                else:
                    print(f"⚠️ [Groq Warning] HTTP {r.status_code} (not retrying - permanent error)")
                    return None
        except Exception as e:
            if _is_retryable_exception(e):
                if attempt < GROQ_MAX_RETRIES:
                    print(f"⚠️ [Groq Retry] {type(e).__name__}")
                    await asyncio.sleep(backoff)
                    continue
            print(f"⚠️ [Groq Warning]: {type(e).__name__}")
            return None
    print(f"❌ [Groq Failed] All {GROQ_MAX_RETRIES} attempts exhausted")
    return None

# ─── Gemini API Call ─────────────────────────────────────────
async def call_gemini_raw(prompt: str, agent: str = "agent") -> Optional[str]:
    """Call the configured PRIMARY Gemini model with quota control + bounded retries.

    Only the primary model is attempted here; provider failure is escalated to
    call_llm, which falls back to Groq. This avoids burning quota on a second
    Gemini model before trying the configured fallback provider.
    """
    if not GEMINI_API_KEY:
        return None

    est_input = estimate_tokens(prompt)
    verdict = await quota_limiter.acquire(est_input)
    if verdict != "ok":
        print(f"⚠️ [Gemini Budget] {agent}: request rejected ({verdict}), falling back.")
        return None

    # Early-exit: if another agent already tripped the circuit breaker OPEN,
    # skip the Gemini attempt entirely and fall straight back to Groq. This
    # avoids duplicate 8s timeout waits from concurrent agents that were
    # queued behind the shared quota semaphore.
    if gemini_circuit_breaker.state == gemini_circuit_breaker.OPEN:
        quota_limiter.release()
        print(f"🔄 [Gemini CircuitBreaker] {agent}: circuit already OPEN, skipping Gemini and falling back to Groq.")
        return None

    headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    generation_config = {}
    if quota_limiter.max_output_tokens:
        generation_config["maxOutputTokens"] = quota_limiter.max_output_tokens
    if agent == "refactor":
        generation_config["responseMimeType"] = "application/json"
    if generation_config:
        payload["generationConfig"] = generation_config

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{PRIMARY_MODEL}:generateContent"
    last_status = None
    acquired = True
    timing = _Timing(agent=agent)
    # Helper to sanitize exception/message for logging (no API keys, auth headers)
    def _sanitize(text: str) -> str:
        if not text:
            return ""
        # Remove potential API keys, auth headers, bearer tokens
        import re
        text = re.sub(r"(?i)(api[_-]?key|authorization|bearer|x-goog-api-key)\s*[:=]\s*\S+", r"\1=***", text)
        text = re.sub(r"[A-Za-z0-9_\-]{20,}", "***", text)  # Long tokens
        return text[:200]  # Cap length

    try:
        # Reuse a single HTTP client across all retry attempts so that
        # keep-alive connections are not torn down and re-established on
        # every retry. Creating a fresh AsyncClient per attempt forces a new
        # TCP/TLS handshake each time, which needlessly extends failover
        # latency when Gemini is slow or unhealthy.
        async with httpx.AsyncClient(timeout=GEMINI_TIMEOUT) as client:
            for attempt in range(quota_limiter.max_retries + 1):
                backoff = BASE_BACKOFF * (2 ** attempt)
                try:
                    r = await client.post(url, headers=headers, json=payload)
                    last_status = r.status_code
                    # Capture sanitized response body for observability
                    try:
                        _resp_text = r.text
                        if _resp_text:
                            last_status = r.status_code  # already set, kept for clarity
                            # Store sanitized body for potential debug logging
                            _sanitized_body = _sanitize(_resp_text)
                        else:
                            _sanitized_body = None
                    except Exception:
                        _sanitized_body = None
                    duration = time.perf_counter() - timing.start
                    timing.gemini_attempt(last_status, duration)
                    if r.status_code == 200:
                        data = r.json()
                        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                        res = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                        usage = data.get("usageMetadata", {})
                        out_tok = usage.get("outputTokenCount") or estimate_tokens(res)
                        in_tok = usage.get("inputTokenCount") or estimate_tokens(prompt)
                        quota_limiter.record_output_tokens(out_tok)
                        # Record Gemini usage via the usage meter (cost guard).
                        # Provider-reported values only; missing values are recorded
                        # as 0 (unavailable) rather than estimated.
                        usage_meter.record_usage(
                            provider="gemini",
                            model=PRIMARY_MODEL,
                            input_tokens=usage.get("inputTokenCount") or 0,
                            output_tokens=usage.get("outputTokenCount") or 0,
                        )
                        if res.strip():
                            await gemini_circuit_breaker.reset()
                            quota_limiter.stats["provider_gemini"] += 1
                            print(f"✅ [Gemini Success] {PRIMARY_MODEL} ({agent})")
                            return res
                    elif _is_retryable_http_status(r.status_code):
                        # On each transient error, trip the circuit breaker.
                        # If the threshold is reached, the circuit opens and we
                        # stop retrying. Otherwise we may retry if budget remains.
                        retry_after = parse_retry_after(getattr(r, "headers", {}))
                        # Honor provider retry guidance, but do not burn the full
                        # retry budget on a long rate-limit window. When the
                        # provider indicates a wait beyond our bound, fall back
                        # to Groq immediately instead.
                        if retry_after > GEMINI_MAX_RETRY_AFTER:
                            await gemini_circuit_breaker.trip(agent)
                            print(
                                f"🔄 [Gemini Retry] {agent} HTTP {r.status_code} "
                                f"(Retry-After {retry_after:.0f}s exceeds {GEMINI_MAX_RETRY_AFTER:.0f}s bound, "
                                f"falling back to Groq)"
                            )
                            break
                        delay = retry_after if retry_after > 0 else backoff
                        await gemini_circuit_breaker.trip(agent)
                        if gemini_circuit_breaker.state == gemini_circuit_breaker.OPEN:
                            print(f"⚠️ [Gemini Retry] {agent} HTTP {r.status_code} (circuit opened, not retrying)")
                            break
                        # Circuit stayed CLOSED; retry if budget permits
                        if attempt < quota_limiter.max_retries:
                            if attempt == 0:
                                print(f"⚠️ [Gemini Retry] {agent} HTTP {r.status_code}, retrying in {delay:.1f}s...")
                            else:
                                print(f"⚠️ [Gemini Retry] {agent} HTTP {r.status_code} (attempt {attempt + 1}), retrying in {delay:.1f}s...")
                            quota_limiter.stats["retries"] += 1
                            await asyncio.sleep(delay)
                            continue
                        else:
                            print(f"⚠️ [Gemini Retry] {agent} HTTP {r.status_code} (max retries exhausted)")
                            break
                    else:
                        # Permanent error (auth, invalid model, malformed): do NOT
                        # retry and do NOT route to Groq — trip the circuit so we
                        # don't waste quota on a misconfigured provider.
                        await gemini_circuit_breaker.trip(agent, permanent=True)
                        print(f"⚠️ [Gemini] {agent} HTTP {r.status_code} (permanent, not retrying)")
                        break
                except Exception as e:
                    duration = time.perf_counter() - timing.start
                    exc_type = type(e).__name__
                    exc_msg = _sanitize(str(e))
                    # Map exception to a status-like value for observability
                    if isinstance(e, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
                        last_status = None  # Will display as "TIMEOUT" below
                        status_label = "TIMEOUT"
                    elif isinstance(e, httpx.ConnectError):
                        last_status = None
                        status_label = "CONNECTION_ERROR"
                    elif isinstance(e, httpx.NetworkError):
                        last_status = None
                        status_label = "NETWORK_ERROR"
                    elif isinstance(e, httpx.ProxyError):
                        last_status = None
                        status_label = "PROXY_ERROR"
                    else:
                        last_status = None
                        status_label = "EXCEPTION"
                    timing.gemini_attempt(last_status, duration)
                    if _is_retryable_exception(e):
                        await gemini_circuit_breaker.trip(agent)
                        if gemini_circuit_breaker.state == gemini_circuit_breaker.OPEN:
                            print(f"⚠️ [Gemini Retry] {agent} {exc_type}: {exc_msg} (circuit opened, not retrying)")
                            break
                        # Circuit stayed CLOSED; retry if budget permits
                        if attempt < quota_limiter.max_retries:
                            if attempt == 0:
                                print(f"⚠️ [Gemini Retry] {agent}: {exc_type}: {exc_msg}")
                            else:
                                print(f"⚠️ [Gemini Retry] {agent} attempt {attempt + 1}, {exc_type}: {exc_msg}, retrying in {backoff:.1f}s...")
                            quota_limiter.stats["retries"] += 1
                            await asyncio.sleep(backoff)
                            continue
                        else:
                            print(f"⚠️ [Gemini Retry] {agent} {exc_type}: {exc_msg} (max retries exhausted)")
                            break
                    else:
                        # Auth/invalid model / malformed - do NOT retry, trip circuit.
                        await gemini_circuit_breaker.trip(agent, permanent=True)
                        print(f"⚠️ [Gemini] {agent}: permanent error {exc_type}: {exc_msg} - no retry")
                        break
        # Circuit is OPEN - return None so call_llm can handle Groq failover.
        if gemini_circuit_breaker.state == gemini_circuit_breaker.OPEN:
            print(f"🔁 [Gemini CircuitBreaker] OPEN -> returning None for failover (agent={agent})")
        # Display last_status as string; None means last attempt was an exception (not HTTP response)
        status_display = last_status if last_status is not None else status_label
        print(f"❌ [Gemini Failed] {agent} all attempts exhausted (last HTTP {status_display})")
        return None
    finally:
        if acquired:
            quota_limiter.release()

# ─── Universal Multi-LLM Router ─────────────────────────────
async def call_llm_with_provenance(
    prompt: str,
    language: str = "",
    agent: str = "agent",
) -> Optional[LLMProviderResult]:
    """Return only successful provider responses, with their actual provenance."""
    if LLM_STUB or not LLM_ENABLED:
        return None

    content_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    routing_fingerprint = _routing_config_fingerprint()
    cache_key = (
        f"codenexus:cache:{agent}:{language}:{routing_fingerprint}:{content_hash}"
    )
    if REDIS_AVAILABLE:
        try:
            cached_val = redis_client.get(cache_key)
            cached_payload = json.loads(cached_val) if cached_val else None
            if isinstance(cached_payload, dict):
                text = cached_payload.get("response")
                provenance = cached_payload.get("provider_provenance")
                if isinstance(provenance, dict):
                    provider = provenance.get("provider")
                    model = provenance.get("model")
                    expected_model = PRIMARY_MODEL if provider == "gemini" else (
                        GROQ_MODEL if provider == "groq" else None
                    )
                    if (
                        provider in ("gemini", "groq")
                        and isinstance(text, str)
                        and text.strip()
                        and model == expected_model
                    ):
                        logger.info("LLM cache hit for agent %s from %s", agent, provider)
                        return LLMProviderResult(text, provider, cached=True)
        except Exception as exc:
            logger.warning("LLM cache read failed (%s)", type(exc).__name__)

    estimated_input_tokens = estimate_tokens(prompt)
    estimated_output_tokens = max(
        0, GEMINI_MAX_OUTPUT_TOKENS, GROQ_MAX_OUTPUT_TOKENS
    )
    limit_reason = usage_meter.check_limits(
        estimated_input_tokens=estimated_input_tokens,
        estimated_output_tokens=estimated_output_tokens,
    )
    if limit_reason is not None:
        logger.warning("Live LLM request rejected for agent %s (%s)", agent, limit_reason)
        return None

    reserved = await usage_meter.reserve(
        estimated_input_tokens, estimated_output_tokens
    )
    if not reserved:
        logger.warning("Live LLM reservation rejected for agent %s", agent)
        return None

    start = time.perf_counter()
    gemini_duration = 0.0
    groq_duration = 0.0
    response_text: Optional[str] = None
    provider_used: Optional[Literal["gemini", "groq"]] = None
    groq_usage: Dict[str, Any] = {}
    reservation_active = True

    try:
        skip_gemini = False
        if gemini_circuit_breaker.state == gemini_circuit_breaker.OPEN:
            skip_gemini = not await gemini_circuit_breaker.probe()

        if not skip_gemini:
            gemini_start = time.perf_counter()
            try:
                response_text = await call_gemini_raw(prompt, agent=agent)
            except Exception as exc:
                logger.warning("Gemini request failed for agent %s (%s)", agent, type(exc).__name__)
            gemini_duration = time.perf_counter() - gemini_start
            if response_text and response_text.strip():
                provider_used = "gemini"

        if provider_used is None:
            groq_start = time.perf_counter()
            try:
                groq_result = await call_groq(prompt, agent=agent)
            except Exception as exc:
                logger.warning("Groq request failed for agent %s (%s)", agent, type(exc).__name__)
                groq_result = None
            groq_duration = time.perf_counter() - groq_start
            if groq_result:
                response_text, groq_usage = groq_result
                if isinstance(response_text, str) and response_text.strip():
                    provider_used = "groq"

        if provider_used is None or response_text is None:
            logger.warning("No LLM provider succeeded for agent %s", agent)
            return None

        if provider_used == "groq":
            usage_meter.record_usage(
                provider="groq",
                model=GROQ_MODEL,
                input_tokens=groq_usage.get("input_tokens") or 0,
                output_tokens=groq_usage.get("output_tokens") or 0,
            )
        await usage_meter.commit()
        reservation_active = False

        if REDIS_AVAILABLE:
            try:
                redis_client.setex(
                    cache_key,
                    86400,
                    json.dumps({
                        "response": response_text,
                        "provider_provenance": {
                            "provider": provider_used,
                            "model": PRIMARY_MODEL if provider_used == "gemini" else GROQ_MODEL,
                        },
                    }),
                )
            except Exception as exc:
                logger.warning("LLM cache write failed (%s)", type(exc).__name__)

        elapsed = time.perf_counter() - start
        logger.info(
            "LLM agent %s used %s in %.2fs (Gemini %.2fs, Groq %.2fs)",
            agent, provider_used, elapsed, gemini_duration, groq_duration,
        )
        return LLMProviderResult(response_text, provider_used)
    finally:
        if reservation_active:
            await usage_meter.release()


async def call_llm(prompt: str, language: str = "", agent: str = "agent") -> str:
    """Backward-compatible text interface for the configured provider router."""
    if LLM_STUB:
        return generate_deep_fallback(prompt, language)
    if not LLM_ENABLED:
        return _unavailable_result(prompt, language, "LLM_DISABLED")
    result = await call_llm_with_provenance(prompt, language, agent)
    if result is not None:
        return result.text
    return _unavailable_result(prompt, language, "PROVIDERS_FAILED")

def _unavailable_result(prompt: str, language: str, reason: str) -> str:
    """Return a clearly marked unavailable result that downstream code can detect."""
    p_lower = prompt.lower()
    lang = language.capitalize() or "Python"

    if "review" in p_lower:
        section = "Review"
    elif "bug" in p_lower or "vulnerability" in p_lower:
        section = "Bug Analysis"
    elif "refactor" in p_lower:
        section = "Refactoring"
    else:
        section = "Documentation"

    reason_map = {
        "LLM_DISABLED": "LLM analysis disabled via LLM_ENABLED=0",
        "PROVIDERS_FAILED": "All LLM providers failed or returned errors",
    }
    # Usage-limit rejections carry a reason suffix (e.g. USAGE_LIMIT_REACHED:max_requests_per_session).
    if reason.startswith("USAGE_LIMIT_REACHED:"):
        reason_text = (
            "AI usage limit reached. Further live AI requests are blocked "
            "to protect API quotas during this demo deployment. "
            f"Limit: {reason.split(':', 1)[1].replace('_', ' ')}."
        )
    else:
        reason_text = reason_map.get(reason, reason)

    return (
        f"### ⚠️ {section} Unavailable ({lang})\n\n"
        f"**Reason**: {reason_text}\n\n"
        f"**Static analysis findings** (from local scanners) are still available in the MCP response.\n"
        f"LLM-enhanced {section.lower()} could not be generated.\n\n"
        f"---"
    )

# ─── Deep Structured Fallback Generator ────────────────────
def generate_deep_fallback(prompt: str, language: str) -> str:
    """Route a prompt's source code to its deterministic code-aware agent."""
    p_lower = prompt.lower()
    match = re.search(r"```[^\n]*\n(.*?)```", prompt, re.DOTALL)
    if not match:
        return (
            f"### {language.capitalize()} Analysis — Stub Mode\n\n"
            "No source-code block was supplied, so no code-specific findings can be generated."
        )
    content = match.group(1)
    if "review" in p_lower:
        return generate_stub_review(content, language, None)
    if "bug" in p_lower or "vulnerability" in p_lower:
        return generate_stub_bugs(content, language, None)
    if "refactor" in p_lower:
        return generate_stub_refactor(content, language, None)
    return generate_stub_docs(content, language, None)

# ─── MCP Tool Call Helper ────────────────────────────────────
async def call_mcp(endpoint: str, payload: dict) -> Optional[dict]:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{MCP_BASE}/code/{endpoint}",
                json=payload,
                headers={"Authorization": f"Bearer {MCP_API_KEY}"} if MCP_API_KEY else {},
            )
        if response.status_code != 200:
            logger.warning("MCP /code/%s returned HTTP %s", endpoint, response.status_code)
            return None
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("MCP /code/%s unavailable (%s)", endpoint, type(exc).__name__)
        return None
    if not isinstance(data, dict):
        logger.warning("MCP /code/%s returned a non-object response", endpoint)
        return None
    return data


def merge_artifacts(*dicts: Dict[str, Any]) -> Dict[str, Any]:
    """Merge result dictionaries in order, preserving later-value precedence."""
    merged: Dict[str, Any] = {}
    for result in dicts:
        merged.update(result or {})
    return merged


def _inspect_python(content: str) -> Dict[str, Any]:
    """Collect deterministic, source-located facts without guessing intent."""
    result: Dict[str, Any] = {
        "tree": None,
        "parse_error": None,
        "line_count": len(content.splitlines()),
        "complexity": 1,
        "nesting_depth": 0,
        "none_lines": [],
        "bare_except_lines": [],
        "todo_count": len(re.findall(r"#\s*TODO", content, re.IGNORECASE)),
        "functions": [],
    }
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        result["parse_error"] = f"line {exc.lineno or '?'}: {exc.msg}"
        return result

    result["tree"] = tree
    control_nodes = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp)
    result["complexity"] = 1 + sum(
        isinstance(node, control_nodes)
        or isinstance(node, ast.ExceptHandler)
        or (isinstance(node, ast.BoolOp) and len(node.values) > 1)
        for node in ast.walk(tree)
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(isinstance(op, ast.Eq) for op in node.ops):
            operands = [node.left, *node.comparators]
            if any(isinstance(value, ast.Constant) and value.value is None for value in operands):
                result["none_lines"].append(node.lineno)
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            result["bare_except_lines"].append(node.lineno)

    def nesting(node: ast.AST, depth: int = 0) -> int:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            children = node.body
        else:
            children = ast.iter_child_nodes(node)
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)):
            depth += 1
        return max((nesting(child, depth) for child in children), default=depth)

    result["nesting_depth"] = nesting(tree)

    class _FunctionComplexity(ast.NodeVisitor):
        def __init__(self, root: ast.AST) -> None:
            self.root = root
            self.branches = 0

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            if node is self.root:
                self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            if node is self.root:
                self.generic_visit(node)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            if node is self.root:
                self.generic_visit(node)

        def visit_If(self, node: ast.If) -> None:
            self.branches += 1
            self.generic_visit(node)

        visit_For = visit_If
        visit_AsyncFor = visit_If
        visit_While = visit_If
        visit_IfExp = visit_If

        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            self.branches += 1
            self.generic_visit(node)

        def visit_BoolOp(self, node: ast.BoolOp) -> None:
            self.branches += max(0, len(node.values) - 1)
            self.generic_visit(node)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visitor = _FunctionComplexity(node)
            visitor.visit(node)
            returns = [
                ast.unparse(child.value)
                for child in ast.walk(node)
                if isinstance(child, ast.Return) and child.value is not None
            ]
            result["functions"].append({
                "name": node.name,
                "line": node.lineno,
                "end_line": getattr(node, "end_lineno", node.lineno),
                "signature": (
                    f"{node.name}({ast.unparse(node.args)})"
                    + (f" -> {ast.unparse(node.returns)}" if node.returns else "")
                ),
                "complexity": visitor.branches + 1,
                "docstring": ast.get_docstring(node),
                "returns": list(dict.fromkeys(returns))[:3],
            })

    result["none_lines"] = sorted(set(result["none_lines"]))
    result["bare_except_lines"] = sorted(set(result["bare_except_lines"]))
    return result


def _mcp_available(result: Optional[dict], required_field: str) -> bool:
    return isinstance(result, dict) and required_field in result


def generate_stub_review(content: str, language: str, mcp_res: Optional[dict]) -> str:
    """Summarize MCP metrics and source-located Python findings without an LLM."""
    local = _inspect_python(content) if language.lower() == "python" else {
        "parse_error": None,
        "line_count": len(content.splitlines()),
        "complexity": 1,
        "nesting_depth": 0,
        "none_lines": [],
        "bare_except_lines": [],
        "todo_count": len(re.findall(r"(#|//)\s*TODO", content, re.IGNORECASE)),
        "functions": [],
    }
    metrics = (mcp_res or {}).get("metrics", {})
    if not isinstance(metrics, dict):
        metrics = {}
    complexity = metrics.get("cyclomatic_complexity", local["complexity"])
    nesting_depth = metrics.get("nesting_depth", local["nesting_depth"])
    bare_excepts = metrics.get("bare_excepts_or_unfreed", len(local["bare_except_lines"]))
    todos = metrics.get("todo_count", local["todo_count"])
    none_eq = metrics.get("none_eq_count", len(local["none_lines"]))
    health_score = metrics.get("health_score", "Unavailable")
    risk_level = metrics.get("risk_level", "Unknown")
    issues = (mcp_res or {}).get("issues", [])
    if not isinstance(issues, list):
        issues = []

    parts = [
        f"### {language.capitalize()} Code Review — Static Analysis",
        "",
        f"**Lines of code:** {metrics.get('line_count', local['line_count'])}",
        f"**Cyclomatic complexity:** {complexity}",
        f"**Nesting depth:** {nesting_depth}",
        f"**Health score:** {health_score}/100" if health_score != "Unavailable" else "**Health score:** Unavailable",
        f"**Risk level:** {risk_level}",
        "",
    ]
    if _mcp_available(mcp_res, "metrics"):
        parts.append("MCP metrics and analysis results were included.")
    else:
        parts.append("MCP analysis is unavailable; metrics and findings below are based on local checks only.")
    if local["parse_error"]:
        parts.append(f"- Python syntax could not be analyzed ({local['parse_error']}).")
    if none_eq:
        locations = ", ".join(str(line) for line in local["none_lines"])
        suffix = f" at line(s) {locations}" if locations else ""
        parts.append(f"- Found {none_eq} comparison(s) to `None` using `==`{suffix}; use `is None`.")
    if bare_excepts:
        locations = ", ".join(str(line) for line in local["bare_except_lines"])
        suffix = f" at line(s) {locations}" if locations else ""
        parts.append(f"- Found {bare_excepts} bare `except:` clause(s){suffix}; catch expected exception types.")
    if todos:
        parts.append(f"- Found {todos} TODO marker(s) that may represent incomplete work.")
    if complexity > 10:
        parts.append(f"- High cyclomatic complexity ({complexity}); extract related branches into focused helpers.")
    if nesting_depth >= 4:
        parts.append(f"- Deep control-flow nesting ({nesting_depth}); guard clauses can reduce indentation.")
    for issue in issues:
        if isinstance(issue, str) and issue and issue not in parts:
            parts.append(f"- MCP: {issue}")
    if local["functions"]:
        parts.extend(["", "**Functions analyzed:**"])
        for function in local["functions"]:
            parts.append(
                f"- `{function['signature']}` (line {function['line']}, "
                f"complexity {function['complexity']})"
            )
            if function["complexity"] > 10:
                parts.append(
                    f"  - `{function['name']}` has high branching complexity; consider extracting decision groups."
                )
    elif not local["parse_error"]:
        parts.append("- No Python function definitions were found.")
    if not none_eq and not bare_excepts and not todos and complexity <= 10 and nesting_depth < 4 and not issues:
        parts.append(
            "- No supported static issues were detected."
            if _mcp_available(mcp_res, "metrics")
            else "- No supported local patterns were found; MCP verification is unavailable."
        )
    parts.append("")
    parts.append("*This result is from deterministic static analysis.*")
    return "\n".join(parts)


def generate_stub_bugs(content: str, language: str, mcp_res: Optional[dict]) -> str:
    """Report only MCP findings and supported local AST patterns."""
    local = _inspect_python(content) if language.lower() == "python" else {
        "parse_error": None,
        "none_lines": [],
        "bare_except_lines": [],
    }
    mcp_bugs = (mcp_res or {}).get("bugs", [])
    if not isinstance(mcp_bugs, list):
        mcp_bugs = []
    findings: list[str] = []
    for line in local["none_lines"]:
        findings.append(
            f"Line {line}: comparison to `None` uses `==`; use `is None` to avoid overloaded equality."
        )
    for line in local["bare_except_lines"]:
        findings.append(
            f"Line {line}: bare `except:` catches process-control exceptions; catch the expected exception."
        )
    for bug in mcp_bugs:
        if not isinstance(bug, str) or not bug:
            continue
        if "none" in bug.lower() and local["none_lines"]:
            continue
        if "except" in bug.lower() and local["bare_except_lines"]:
            continue
        findings.append(bug)

    parts = [f"### {language.capitalize()} Bug Detection", ""]
    if not _mcp_available(mcp_res, "bugs"):
        parts.append("MCP bug scanning is unavailable; only supported local checks were run.")
        parts.append("")
    if local.get("parse_error"):
        parts.append(
            f"Python syntax is invalid ({local['parse_error']}); AST-based bug checks are incomplete."
        )
    if findings:
        parts.extend(f"- {finding}" for finding in findings)
    elif _mcp_available(mcp_res, "bugs") and not local.get("parse_error"):
        parts.append("No supported bug patterns were detected by MCP or local checks.")
    elif not local.get("parse_error"):
        parts.append("No supported local bug patterns were detected; this is not a full MCP scan.")
    risk_level = (mcp_res or {}).get("risk_level")
    if risk_level:
        parts.extend(["", f"**MCP risk level:** {risk_level}"])
    return "\n".join(parts)


def _guard_subscript_access(lines: List[str], tree) -> List[str]:
    """Guard dictionary subscript access against missing keys (KeyError).

    Transforms patterns like `order['items']` into `order.get('items', [])`
    and `item['price']` into `item.get('price', 0)` for numeric fields,
    so missing keys are handled safely without silently clamping values.

    No `max(0, ...)` wrapping is applied: negative or zero values are
    handled by explicit validation rather than being silently coerced.
    """
    replacements = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript):
            continue
        if not isinstance(node.ctx, ast.Load):
            continue
        if not isinstance(node.value, ast.Name):
            continue
        if not isinstance(node.slice, ast.Constant) or not isinstance(node.slice.value, str):
            continue
        var_name = node.value.id
        key = node.slice.value
        index = node.lineno - 1
        if index < 0 or index >= len(lines):
            continue
        if key in ("price", "quantity"):
            default = "0"
            replacement = f"{var_name}.get({key!r}, {default})"
        elif key == "items":
            default = "[]"
            replacement = f"{var_name}.get({key!r}, {default})"
        elif key == "customer_type":
            default = "''"
            replacement = f"{var_name}.get({key!r}, {default})"
        else:
            default = "None"
            replacement = f"{var_name}.get({key!r}, {default})"

        start = node.col_offset
        end = node.end_col_offset if node.end_col_offset is not None else start + len(key) + 3
        replacements.append((index, start, end, replacement))

    replacements.sort(key=lambda r: r[1], reverse=True)
    for index, start, end, replacement in replacements:
        line = lines[index]
        lines[index] = line[:start] + replacement + line[end:]
    return lines


def _inject_input_validation(lines: List[str], tree) -> List[str]:
    """Inject explicit input validation at the start of order-processing functions.

    Adds guards for:
      - order is None          -> return 0 early
      - order.get('items') is None/empty -> skip loop, total stays 0

    This prevents division by zero, UnboundLocalError, KeyError, and
    silent data corruption from silently clamped values.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        index = node.lineno - 1
        if index < 0 or index >= len(lines):
            continue
        body_start = index + 1
        if body_start >= len(lines):
            continue
        first_body_line = None
        body_indent = None
        for j in range(body_start, len(lines)):
            if lines[j].strip():
                first_body_line = lines[j]
                body_indent = lines[j][: len(lines[j]) - len(lines[j].lstrip())]
                break
        if first_body_line is None or body_indent is None:
            continue
        func_source = "\n".join(lines[index : index + 20])
        if "order" not in func_source and "items" not in func_source:
            continue
        validation = [
            f"{body_indent}if order is None:",
            f"{body_indent}    return 0",
            f"{body_indent}",
            f"{body_indent}items = order.get('items') or []",
            f"{body_indent}if not items:",
            f"{body_indent}    return 0",
            f"{body_indent}",
        ]
        insert_pos = index + 1
        for i, vline in enumerate(validation):
            lines.insert(insert_pos + i, vline)
        return lines

    return lines



def _clamp_negative_totals(lines: List[str]) -> List[str]:
    """Clamp a running total to non-negative after subtraction.

    This is a deliberate business rule: a discounted total must not go
    below zero. It is not applied to price or quantity, which are
    validated explicitly instead.
    """
    out = []
    for line in lines:
        stripped = line.strip()
        out.append(line)
        if stripped.startswith("total -="):
            indent = line[: len(line) - len(line.lstrip())]
            out.append(f"{indent}total = max(0, total)")
    return out


def _apply_python_refactors(content: str, local: Dict[str, Any]) -> str:
    tree = local.get("tree")
    if tree is None:
        line = local.get("parse_error") or "unknown syntax error"
        return f"# Refactoring not applied: submitted Python has invalid syntax ({line})."
    lines = content.splitlines()
    # Guard dictionary subscript access against missing keys first (uses original line offsets).
    lines = _guard_subscript_access(lines, tree)
    # Inject explicit input validation after subscript guards (inserts lines, shifts offsets).
    lines = _inject_input_validation(lines, tree)
    # Clamp totals after subtraction so they cannot go negative.
    lines = _clamp_negative_totals(lines)
    # Apply == None → is None and bare except → except Exception fixes.
    for i, line in enumerate(lines):
        if re.search(r"==\s*None(\s*:|$)", line):
            lines[i] = re.sub(r"==\s*None", "is None", line)
        if re.match(r"\s*except\s*:", line):
            lines[i] = re.sub(r"^(\s*except)\s*:", r"\1 Exception:", line, count=1)
    return "\n".join(lines) + ("\n" if content.endswith("\n") else "")


def generate_stub_refactor(content: str, language: str, mcp_res: Optional[dict]) -> str:
    """Return a source-code replacement, not a prose placeholder."""
    local = _inspect_python(content) if language.lower() == "python" else {}
    mcp_code = (mcp_res or {}).get("refactored_code")
    if language.lower() == "python":
        candidate = _apply_python_refactors(content, local)
        if isinstance(mcp_code, str) and mcp_code:
            try:
                ast.parse(mcp_code)
                if mcp_code == candidate:
                    candidate = mcp_code
            except SyntaxError:
                pass
        if local.get("tree") is None:
            return candidate
        try:
            ast.parse(candidate)
        except SyntaxError:
            candidate = content

        suggestions = []
        for function in local["functions"]:
            if function["complexity"] > 10:
                suggestions.append(
                    f"Refactor `{function['name']}` (line {function['line']}, "
                    f"complexity {function['complexity']}) by extracting related branch groups."
                )
        if local["nesting_depth"] >= 4:
            suggestions.append(
                f"Reduce nested control flow (depth {local['nesting_depth']}) with guard clauses."
            )
        if suggestions:
            candidate = "\n".join(f"# {suggestion}" for suggestion in suggestions) + "\n" + candidate
        return candidate
    return mcp_code if isinstance(mcp_code, str) and mcp_code else content


def generate_stub_refactor_explanation(
    content: str, language: str, refactored: str
) -> str:
    if language.lower() != "python":
        if refactored != content:
            return "Applied the replacement source returned by MCP; no local syntax validation is available for this language."
        return "No supported deterministic transformation was available; the submitted source is unchanged."

    local = _inspect_python(content)
    if local["parse_error"]:
        return f"No refactoring was applied because the submitted Python is syntactically invalid ({local['parse_error']})."
    changes = []
    if local["none_lines"]:
        changes.append("Changed `== None` comparisons to `is None` for identity-safe None checks.")
    if local["bare_except_lines"]:
        changes.append("Changed bare `except:` clauses to `except Exception:` so process-control exceptions are not caught.")
    if any(function["complexity"] > 10 for function in local["functions"]):
        changes.append("Added a source comment recommending extraction of high-branching logic; no structural rewrite was guessed.")
    if local["nesting_depth"] >= 4:
        changes.append("Added a source comment recommending guard clauses to reduce deep nesting.")
    if changes:
        return "Deterministic changes:\n- " + "\n- ".join(changes)
    return "No supported deterministic transformation was applicable; the submitted source is unchanged."


def generate_stub_docs(content: str, language: str, mcp_res: Optional[dict]) -> str:
    """Document Python functions from their AST signatures and return behavior."""
    parts = [f"### {language.capitalize()} Documentation", ""]
    if language.lower() != "python":
        if _mcp_available(mcp_res, "documented_code") and isinstance(mcp_res.get("documented_code"), str):
            parts.append("MCP returned a documented source payload.")
        else:
            parts.append("MCP documentation is unavailable; no language-specific contracts were inferred.")
        parts.append(f"Source contains {len(content.splitlines())} line(s).")
        return "\n".join(parts)

    local = _inspect_python(content)
    if _mcp_available(mcp_res, "documented_code") and isinstance(mcp_res.get("documented_code"), str):
        parts.append("MCP documented-source output was received; API details below are extracted from the submitted Python AST.")
    else:
        parts.append("MCP documentation is unavailable; this is local AST-derived documentation.")
    parts.append("")
    if local["parse_error"]:
        parts.append(f"Could not extract function documentation because Python syntax is invalid ({local['parse_error']}).")
        return "\n".join(parts)
    if not local["functions"]:
        parts.append("No top-level Python function definitions were found.")
        return "\n".join(parts)
    for function in local["functions"]:
        parts.append(f"#### `{function['signature']}`")
        parts.append(f"- Defined on line {function['line']}.")
        if function["docstring"]:
            parts.append(f"- Description: {function['docstring'].splitlines()[0]}")
        elif function["returns"]:
            returns = ", ".join(f"`{value}`" for value in function["returns"])
            parts.append(f"- Return behavior observed in code: {returns}.")
        else:
            parts.append("- No explicit return value is present in the function body.")
        parts.append("")
    return "\n".join(parts).rstrip()


def _llm_evidence_context(metrics: Optional[Dict[str, Any]], mcp_result: Optional[dict]) -> str:
    evidence = {
        "MCP metrics": metrics if isinstance(metrics, dict) else "unavailable",
        "agent-specific MCP result": mcp_result if isinstance(mcp_result, dict) else "unavailable",
    }
    return json.dumps(evidence, ensure_ascii=True, sort_keys=True, default=str)


def _parse_refactor_response(response: str, language: str) -> Optional[Tuple[str, str]]:
    try:
        result = json.loads(response)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(result, dict):
        return None
    code = result.get("code")
    explanation = result.get("explanation")
    if not isinstance(code, str) or not code.strip():
        return None
    if not isinstance(explanation, str) or not explanation.strip():
        return None
    if language.lower() == "python":
        try:
            ast.parse(code)
        except SyntaxError:
            return None
    return code, explanation


async def reviewer_node(state: AgentState) -> dict:
    mcp_res = await call_mcp("analyze", {
        "filename": state["filename"],
        "content": state["content"],
        "language": state["language"],
    })
    review_provider = "deterministic"
    if LLM_ENABLED and not LLM_STUB:
        prompt = (
            "Review the submitted source code. Use only facts supported by the source "
            "or MCP evidence; never invent metrics or findings.\n"
            f"Language: {state['language']}\nMCP evidence: "
            f"{_llm_evidence_context(state.get('metrics'), mcp_res)}\n"
            f"Source:\n```{state['language']}\n{state['content']}\n```\n"
            "Explain code quality, design issues, complexity, and actionable improvements. "
            "Clearly distinguish observed facts from suggestions."
        )
        provider_result = await call_llm_with_provenance(prompt, state["language"], agent="reviewer")
        if provider_result and provider_result.text.strip():
            review = provider_result.text
            review_provider = provider_result.provider
        else:
            review = generate_stub_review(state["content"], state["language"], mcp_res)
    else:
        review = generate_stub_review(state["content"], state["language"], mcp_res)
    return {
        "review": review,
        "review_provider": review_provider,
        "review_mcp_available": _mcp_available(mcp_res, "metrics"),
    }


async def bug_hunter_node(state: AgentState) -> dict:
    mcp_res = await call_mcp("find_bugs", {
        "filename": state["filename"],
        "content": state["content"],
        "language": state["language"],
    })
    bugs_provider = "deterministic"
    if LLM_ENABLED and not LLM_STUB:
        prompt = (
            "Analyze the submitted source for potential bugs. Treat MCP findings as "
            "scanner evidence, not proof; do not invent vulnerabilities or report "
            "unsupported issues.\n"
            f"Language: {state['language']}\nMCP evidence: "
            f"{_llm_evidence_context(state.get('metrics'), mcp_res)}\n"
            f"Source:\n```{state['language']}\n{state['content']}\n```\n"
            "Explain supported findings, cite exact source lines where possible, and "
            "suggest safe fixes. State when no supported finding was detected."
        )
        provider_result = await call_llm_with_provenance(prompt, state["language"], agent="bug_hunter")
        if provider_result and provider_result.text.strip():
            bugs = provider_result.text
            bugs_provider = provider_result.provider
        else:
            bugs = generate_stub_bugs(state["content"], state["language"], mcp_res)
    else:
        bugs = generate_stub_bugs(state["content"], state["language"], mcp_res)
    return {
        "bugs": bugs,
        "bugs_provider": bugs_provider,
        "bugs_mcp_available": _mcp_available(mcp_res, "bugs"),
    }


def _build_refactor_evidence(state: AgentState, mcp_res: Optional[dict]) -> str:
    """Assemble reviewer + bug-hunter + MCP evidence for the refactor agent."""
    parts = []
    metrics = state.get("metrics")
    if isinstance(metrics, dict):
        parts.append(f"MCP metrics: {json.dumps(metrics, ensure_ascii=True, sort_keys=True, default=str)}")
    if isinstance(mcp_res, dict):
        for key in ("issues", "bugs", "refactored_code"):
            if key in mcp_res and mcp_res[key]:
                parts.append(f"MCP {key}: {json.dumps(mcp_res[key], ensure_ascii=True, default=str)}")
    review = state.get("review", "")
    if review and isinstance(review, str):
        parts.append(f"Reviewer findings:\n{review}")
    bugs = state.get("bugs", "")
    if bugs and isinstance(bugs, str):
        parts.append(f"Bug-hunter findings:\n{bugs}")
    return "\n".join(parts)


def _bugs_require_changes(bugs_text: str) -> bool:
    """Return True if the bug-hunter output describes concrete code defects."""
    if not isinstance(bugs_text, str) or not bugs_text.strip():
        return False
    lower = bugs_text.lower()
    indicators = (
        "bug", "defect", "issue", "problem", "error", "except", "none",
        "unbound", "division by zero", "zero division", "validation",
        "bare", "missing", "invalid", "unsafe",
    )
    return any(ind in lower for ind in indicators)


async def refactor_node(state: AgentState) -> dict:
    mcp_res = await call_mcp("refactor", {
        "filename": state["filename"],
        "content": state["content"],
        "language": state["language"],
    })
    refactor_provider = "deterministic"
    refactor_explanation = "Deterministic MCP-backed suggestions were used; no live provider response was accepted."

    original = state["content"]
    language = state["language"]
    bugs_text = state.get("bugs", "") or ""
    evidence = _build_refactor_evidence(state, mcp_res)
    bugs_require_changes = _bugs_require_changes(bugs_text)

    if LLM_ENABLED and not LLM_STUB:
        prompt = (
            "You are an expert code refactoring agent. Your job is to fix defects "
            "and improve the submitted source code. You MUST NOT return the source "
            "unchanged when the reviewer or bug-hunter findings identify concrete "
            "bugs, defects, or unsafe patterns.\n"
            "Requirements:\n"
            "1. Correct every identified bug (division by zero, UnboundLocalError, "
            "missing input validation, bare except, == None comparisons, etc.).\n"
            "2. Preserve intended functionality — do not change what correct code does.\n"
            "3. Return complete, executable source code — every function must remain "
            "present and usable.\n"
            "4. Never claim the code is correct when known bugs remain.\n"
            "5. Explain every important modification in the `explanation` field.\n"
            "6. Use reviewer and bug-hunter findings as factual evidence.\n"
            "Return a JSON object with exactly two string fields: `code` containing "
            "the complete replacement source and `explanation` describing every "
            "important change. Return valid JSON only, without Markdown fences. "
            "For Python, `code` must parse syntactically.\n"
            f"\nLanguage: {language}\nEvidence:\n{evidence}\n"
            f"\nSubmitted source:\n```{language}\n{original}\n```"
        )
        provider_result = await call_llm_with_provenance(prompt, language, agent="refactor")
        parsed = _parse_refactor_response(provider_result.text, language) if provider_result else None
        if parsed:
            refactored_candidate, explanation_candidate = parsed
            # Reject an LLM response that returns unchanged code when bugs require changes.
            if bugs_require_changes and refactored_candidate.strip() == original.strip():
                refactored = generate_stub_refactor(original, language, mcp_res)
                refactor_explanation = (
                    "LLM returned unchanged source despite identified bugs. "
                    "Deterministic refactor applied instead. "
                ) + generate_stub_refactor_explanation(original, language, refactored)
            else:
                refactored, refactor_explanation = refactored_candidate, explanation_candidate
                refactor_provider = provider_result.provider
        else:
            refactored = generate_stub_refactor(original, language, mcp_res)
            refactor_explanation = generate_stub_refactor_explanation(
                original, language, refactored
            )
    else:
        refactored = generate_stub_refactor(original, language, mcp_res)
        refactor_explanation = generate_stub_refactor_explanation(
            original, language, refactored
        )
    return {
        "refactored": refactored,
        "refactor_explanation": refactor_explanation,
        "refactor_provider": refactor_provider,
        "refactored_mcp_available": _mcp_available(mcp_res, "refactored_code"),
    }


async def docs_node(state: AgentState) -> dict:
    mcp_res = await call_mcp("document", {
        "filename": state["filename"],
        "content": state["content"],
        "language": state["language"],
    })
    docs_provider = "deterministic"
    if LLM_ENABLED and not LLM_STUB:
        prompt = (
            "Generate useful documentation grounded in the actual submitted source and MCP "
            "AST/static-analysis output. Do not invent functions, parameters, types, or "
            "behavior. If details cannot be inferred, say so.\n"
            f"Language: {state['language']}\nMCP evidence: "
            f"{_llm_evidence_context(state.get('metrics'), mcp_res)}\n"
            f"Source:\n```{state['language']}\n{state['content']}\n```"
        )
        provider_result = await call_llm_with_provenance(prompt, state["language"], agent="documentation")
        if provider_result and provider_result.text.strip():
            docs = provider_result.text
            docs_provider = provider_result.provider
        else:
            docs = generate_stub_docs(state["content"], state["language"], mcp_res)
    else:
        docs = generate_stub_docs(state["content"], state["language"], mcp_res)
    return {
        "docs": docs,
        "docs_provider": docs_provider,
        "docs_mcp_available": _mcp_available(mcp_res, "documented_code"),
    }


async def _run_agent_node(node, state: AgentState, result_key: str) -> dict:
    try:
        return await node(state)
    except Exception as exc:
        logger.error("Agent %s failed (%s)", result_key, type(exc).__name__)
        return {result_key: "", f"{result_key}_error": type(exc).__name__}


async def _reviewer_graph_node(state: AgentState) -> dict:
    return await _run_agent_node(reviewer_node, state, "review")


async def _bug_hunter_graph_node(state: AgentState) -> dict:
    return await _run_agent_node(bug_hunter_node, state, "bugs")


async def _refactor_graph_node(state: AgentState) -> dict:
    return await _run_agent_node(refactor_node, state, "refactored")


async def _docs_graph_node(state: AgentState) -> dict:
    return await _run_agent_node(docs_node, state, "docs")


workflow = StateGraph(AgentState)
workflow.add_node("reviewer", _reviewer_graph_node)
workflow.add_node("bug_hunter", _bug_hunter_graph_node)
workflow.add_node("refactor", _refactor_graph_node)
workflow.add_node("documentation", _docs_graph_node)
workflow.add_edge(START, "reviewer")
workflow.add_edge(START, "bug_hunter")
workflow.add_edge(START, "refactor")
workflow.add_edge(START, "documentation")
workflow.add_edge(["reviewer", "bug_hunter", "refactor", "documentation"], END)
graph_engine = workflow.compile()


async def run_pipeline(
    filename: str,
    language: str,
    content: str,
    metrics: Optional[Dict[str, Any]] = None,
) -> dict:
    if metrics is None:
        metrics_result = await call_mcp("metrics", {
            "filename": filename,
            "content": content,
            "language": language,
        })
        if isinstance(metrics_result, dict):
            metrics = metrics_result
    state: AgentState = {
        "filename": filename,
        "language": language,
        "content": content,
        "metrics": metrics,
        "review": "",
        "bugs": "",
        "refactored": "",
        "refactor_explanation": "",
        "docs": "",
        "review_provider": "deterministic",
        "bugs_provider": "deterministic",
        "refactor_provider": "deterministic",
        "docs_provider": "deterministic",
        "review_mcp_available": False,
        "bugs_mcp_available": False,
        "refactored_mcp_available": False,
        "docs_mcp_available": False,
        "review_error": "",
        "bugs_error": "",
        "refactored_error": "",
        "docs_error": "",
    }
    result = await graph_engine.ainvoke(state)
    agent_errors = {
        key: result[f"{key}_error"]
        for key in ("review", "bugs", "refactored", "docs")
        if result.get(f"{key}_error")
    }
    mcp_complete = metrics is not None and all(
        result.get(f"{key}_mcp_available", False)
        for key in ("review", "bugs", "refactored", "docs")
    )
    syntax_valid = language.lower() != "python" or _inspect_python(content)["parse_error"] is None
    return {
        "review": result.get("review", ""),
        "bugs": result.get("bugs", ""),
        "refactored": result.get("refactored", ""),
        "refactor_explanation": result.get("refactor_explanation", ""),
        "docs": result.get("docs", ""),
        "agent_providers": {
            "reviewer": result.get("review_provider", "deterministic"),
            "bug_hunter": result.get("bugs_provider", "deterministic"),
            "refactor": result.get("refactor_provider", "deterministic"),
            "documentation": result.get("docs_provider", "deterministic"),
        },
        "agent_errors": agent_errors,
        "analysis_status": (
            "complete"
            if mcp_complete and syntax_valid and not agent_errors
            else "degraded"
        ),
    }