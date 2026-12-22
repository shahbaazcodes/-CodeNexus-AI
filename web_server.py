"""
CodeNexus AI — Web Gateway (FastAPI)

Pydantic v2 request/response schemas, validated input, consistent error
formats, safe provider timeouts, single bounded repair, resilient quarantine,
and health endpoints that separate application health from optional provider
availability.

LLM provider routing retains bounded retries, Groq fallback, and cache safety.
With LLM_ENABLED=0 or LLM_STUB=1, agents use deterministic MCP/AST analysis
without provider calls.
"""
import os
import json
import logging
import re
import secrets
import time
import httpx
from pathlib import Path
from typing import Any, Dict, Literal, Optional
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from agents import run_pipeline, LLM_ENABLED, LLM_STUB
from usage_meter import usage_meter  # usage metering & cost guard

app = FastAPI(title="CodeNexus AI — Web Gateway", version="2.1.0")
logger = logging.getLogger(__name__)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# ─── Configuration ──────────────────────────────────────────────────────
MCP_BASE = os.getenv("MCP_BASE", "http://127.0.0.1:8000").rstrip("/")
MCP_API_KEY = os.getenv("MCP_API_KEY", "").strip()
QUARANTINE_PATH = Path(os.getenv("QUARANTINE_PATH", "logs/quarantine.jsonl"))

SUPPORTED_LANGUAGES = {
    "python", "java", "cpp", "c++", "javascript", "js", "typescript", "ts",
}

MAX_FILENAME_LEN = 120
MAX_CONTENT_LEN = 64 * 1024  # 64 KiB
MCP_TIMEOUT = float(os.getenv("MCP_TIMEOUT", "5.0"))

# ─── API key authentication (demo) ───────────────────────────────────────
# Expected API key read from environment (supplied via deployment env/SSM,
# never hardcoded, never read from .env). Protects AI-consuming endpoints.
CODENEXUS_API_KEY = os.getenv("CODENEXUS_API_KEY", "").strip()

# Public-demo feature flag. When enabled, public visitors can analyze code
# without supplying an API key. Never disables auth globally; only /analyze
# is exempted. /usage/summary and /health/providers remain protected.
PUBLIC_DEMO_MODE = os.getenv("PUBLIC_DEMO_MODE", "0").strip() == "1"

# Public-demo abuse protection (per-process, in-memory, resets on restart).
PUBLIC_DEMO_MAX_REQUESTS_PER_SESSION = int(os.getenv("PUBLIC_DEMO_MAX_REQUESTS_PER_SESSION", "50"))
PUBLIC_DEMO_MAX_CONTENT_LEN = int(os.getenv("PUBLIC_DEMO_MAX_CONTENT_LEN", "16384"))  # 16 KiB


class _PublicDemoRateLimiter:
    """In-process rate limiter for the public-demo path.

    Tracks request counts only (no source code, no secrets). Not shared
    across application instances; intended as a single-instance guard.
    """

    def __init__(self, max_requests: int) -> None:
        self.max_requests = max(0, max_requests)
        self._count = 0

    def allow(self) -> bool:
        if self.max_requests == 0:
            return True  # unlimited
        if self._count >= self.max_requests:
            return False
        self._count += 1
        return True

    @property
    def count(self) -> int:
        return self._count


_public_demo_limiter = _PublicDemoRateLimiter(PUBLIC_DEMO_MAX_REQUESTS_PER_SESSION)


def _require_api_key(request: Request) -> Optional[JSONResponse]:
    """Reject requests missing or presenting an invalid API key.

    Uses constant-time comparison. Returns a 401 JSONResponse on failure,
    None on success. The configured key is never logged or returned in
    responses. Returning the response directly (instead of raising
    HTTPException) avoids interception by the app's catch-all exception
    handler.
    """
    # Public-demo path: /analyze is open to everyone when demo mode is on.
    if PUBLIC_DEMO_MODE and request.url.path == "/analyze":
        if not _public_demo_limiter.allow():
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "PUBLIC_DEMO_RATE_LIMITED",
                        "message": "Public demo rate limit reached. Try again later.",
                    }
                },
            )
        return None
    provided = request.headers.get("x-api-key", "")
    if not CODENEXUS_API_KEY or not secrets.compare_digest(provided, CODENEXUS_API_KEY):
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "UNAUTHORIZED", "message": "Invalid or missing API key"}},
        )
    return None


# Routes that require authentication: any endpoint that can trigger AI
# processing or reveal provider/usage state. /analyze is conditionally
# exempted by PUBLIC_DEMO_MODE in the middleware above.
API_KEY_ROUTES = {
    "/analyze",
    "/usage/summary",
    "/health/providers",
}


@app.middleware("http")
async def _api_key_middleware(request: Request, call_next):
    """Enforce API key on AI-consuming / sensitive routes before any
    provider call or expensive processing. /health stays public for ECS
    health checks; / and /static stay public so the demo UI loads."""
    if request.url.path in API_KEY_ROUTES:
        denial = _require_api_key(request)
        if denial is not None:
            return denial
    response = await call_next(request)
    return response


SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
UNKNOWN_AGENT_PROVIDERS = {
    "reviewer": "unknown",
    "bug_hunter": "unknown",
    "refactor": "unknown",
    "documentation": "unknown",
}

# ─── Quarantine (resilient, minimal metadata) ───────────────────────────
class QuarantineStore:
    """Append-only JSONL quarantine that never crashes the app.

    Only minimal, safe metadata is persisted: no source code, no secrets,
    no stack traces. Directory/permission/malformed-file problems are
    swallowed and logged to stderr instead of raising.
    """

    def __init__(self, path: Path):
        self.path = path

    def record(self, code: str, message: str,
               meta: Optional[Dict[str, Any]] = None) -> None:
        entry: Dict[str, Any] = {
            "error_code": code,
            "message": message,
        }
        if meta:
            entry.update(meta)
        line = json.dumps(entry, ensure_ascii=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception as exc:  # pragma: no cover - defensive
            import sys
            print(f"[quarantine] unable to write record: {exc}", file=sys.stderr)


quarantine = QuarantineStore(QUARANTINE_PATH)

# ─── Pydantic v2 schemas ────────────────────────────────────────────────
class CodeMetrics(BaseModel):
    cyclomatic_complexity: int
    line_count: int
    bare_excepts_or_unfreed: int
    todo_count: int
    nesting_depth: int
    health_score: int
    risk_level: str
    parse_error: Optional[str] = None
    none_eq_count: Optional[int] = None
    ml_classifier: Optional[str] = None


class CodeInput(BaseModel):
    filename: str = Field(default="main.py", max_length=MAX_FILENAME_LEN)
    language: str = Field(default="python", max_length=32)
    content: str = Field(max_length=MAX_CONTENT_LEN)

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("filename must not be empty")
        name = v.strip()
        if len(name) > MAX_FILENAME_LEN:
            raise ValueError(f"filename exceeds {MAX_FILENAME_LEN} characters")
        if not SAFE_FILENAME_RE.match(name):
            raise ValueError(
                "filename may only contain letters, digits, dots, dashes "
                "and underscores"
            )
        if name in {".", ".."} or name.startswith("."):
            raise ValueError(
                "filename must not be '.' , '..' or a hidden file"
            )
        return name

    @field_validator("language")
    @classmethod
    def _validate_language(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("language must not be empty")
        lang = v.strip().lower()
        if lang not in SUPPORTED_LANGUAGES:
            raise ValueError(
                f"unsupported language '{v}'. Supported: "
                f"{sorted(SUPPORTED_LANGUAGES)}"
            )
        alias = {"c++": "cpp", "js": "javascript", "ts": "typescript"}
        return alias.get(lang, lang)

    @field_validator("content")
    @classmethod
    def _validate_content(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError(
                "content must not be empty or whitespace-only"
            )
        if len(v) > MAX_CONTENT_LEN:
            raise ValueError(f"content exceeds {MAX_CONTENT_LEN} bytes")
        return v

class AgentAnalysisResponse(BaseModel):
    review: str
    bugs: str
    refactored: str
    docs: str
    health_score: Optional[int]
    risk_level: str
    metrics: Optional[CodeMetrics] = None
    analysis_status: str = "complete"
    agent_providers: Dict[
        str, Literal["gemini", "groq", "deterministic", "unknown"]
    ] = Field(default_factory=lambda: dict(UNKNOWN_AGENT_PROVIDERS))
    refactor_explanation: str = "No refactoring explanation was returned."

    @field_validator("agent_providers")
    @classmethod
    def _validate_agent_providers(cls, value: Dict[str, str]) -> Dict[str, str]:
        required = {"reviewer", "bug_hunter", "refactor", "documentation"}
        if set(value) != required:
            raise ValueError("agent_providers must identify all four analysis agents")
        return value

    @model_validator(mode="after")
    def _check_fields(self) -> "AgentAnalysisResponse":
        for field in ("review", "bugs", "refactored", "docs"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"field '{field}' must be a non-empty string")
        if self.analysis_status not in {"complete", "degraded"}:
            raise ValueError("field 'analysis_status' must be 'complete' or 'degraded'")
        if self.health_score is None:
            if self.analysis_status != "degraded" or self.metrics is not None:
                raise ValueError(
                    "field 'health_score' may be unavailable only for degraded analysis"
                )
        elif not isinstance(self.health_score, int) or not (0 <= self.health_score <= 100):
            raise ValueError("field 'health_score' must be an integer 0-100")
        if not isinstance(self.risk_level, str) or not self.risk_level.strip():
            raise ValueError("field 'risk_level' must be a non-empty string")
        return self


class ErrorResponse(BaseModel):
    error: Dict[str, Any]


class ExportRequest(BaseModel):
    filename: str = Field(max_length=MAX_FILENAME_LEN)
    language: str = Field(max_length=32)
    content: str = Field(max_length=MAX_CONTENT_LEN)
    review: str = ""
    bugs: str = ""
    refactored: str = ""
    docs: str = ""
    health_score: Optional[int] = Field(default=85, ge=0, le=100)
    risk_level: str = Field(default="Low")
    agent_providers: Dict[
        str, Literal["gemini", "groq", "deterministic", "unknown"]
    ] = Field(default_factory=dict)
    refactor_explanation: str = ""

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("filename must not be empty")
        name = v.strip()
        if len(name) > MAX_FILENAME_LEN:
            raise ValueError(f"filename exceeds {MAX_FILENAME_LEN} characters")
        if not SAFE_FILENAME_RE.match(name):
            raise ValueError(
                "filename may only contain letters, digits, dots, dashes "
                "and underscores"
            )
        if name in {".", ".."} or name.startswith("."):
            raise ValueError(
                "filename must not be '.' , '..' or a hidden file"
            )
        return name

    @field_validator("language")
    @classmethod
    def _validate_language(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("language must not be empty")
        lang = v.strip().lower()
        if lang not in SUPPORTED_LANGUAGES:
            raise ValueError(
                f"unsupported language '{v}'. Supported: "
                f"{sorted(SUPPORTED_LANGUAGES)}"
            )
        alias = {"c++": "cpp", "js": "javascript", "ts": "typescript"}
        return alias.get(lang, lang)

    @field_validator("content")
    @classmethod
    def _validate_content(cls, v: str) -> str:
        if len(v) > MAX_CONTENT_LEN:
            raise ValueError(f"content exceeds {MAX_CONTENT_LEN} bytes")
        return v

quarantine = QuarantineStore(QUARANTINE_PATH)


# ─── Helper: consistent error responses ─────────────────────────────────
def _error_response(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message}},
    )


async def _safe_metrics(mcp_payload: Dict[str, Any]) -> tuple:
    """Call MCP /code/metrics with a bounded timeout and honest failure values."""
    try:
        async with httpx.AsyncClient(timeout=MCP_TIMEOUT) as client:
            resp = await client.post(
                f"{MCP_BASE}/code/metrics",
                json=mcp_payload,
                headers={"Authorization": f"Bearer {MCP_API_KEY}"} if MCP_API_KEY else {},
            )
        if resp.status_code != 200:
            logger.warning("MCP /code/metrics returned HTTP %s", resp.status_code)
            return None, "Unknown", None
        metrics = CodeMetrics.model_validate(resp.json())
        return metrics.health_score, metrics.risk_level, metrics
    except Exception as exc:
        logger.warning("MCP /code/metrics unavailable (%s)", type(exc).__name__)
        return None, "Unknown", None


def _validate_pipeline_output(raw: Any) -> AgentAnalysisResponse:
    """Validate pipeline output and report schema locations without input data."""
    if not isinstance(raw, dict):
        raise ValueError("pipeline output is not an object")
    try:
        return AgentAnalysisResponse.model_validate(raw)
    except ValidationError as exc:
        # Log only field locations and error types, never model output or source code.
        issues = [
            {
                "field": ".".join(str(part) for part in item.get("loc", ())),
                "type": item.get("type", "validation_error"),
            }
            for item in exc.errors(include_input=False)
        ]
        raise ValueError(f"pipeline schema validation failed: {issues}") from exc

# ─── Routes ─────────────────────────────────────────────────────────────
@app.get("/")
def read_root(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/health")
def health() -> Dict[str, Any]:
    """Application health. Always reachable; does not depend on Redis/MCP/LLM."""
    return {
        "status": "online",
        "service": "CodeNexus Web Gateway",
        "version": "2.1.0",
        "llm_enabled": LLM_ENABLED,
        "llm_stub": LLM_STUB,
    }


@app.get("/usage/summary")
def usage_summary() -> Dict[str, Any]:
    """Usage summary for the AI Usage Tracking & Token Cost Guard.

    Counters are in-memory, reset on process restart, and are scoped to this
    single application instance (not shared across ECS Fargate tasks). No API
    keys or provider credentials are ever returned.
    """
    summary = usage_meter.get_summary()
    return {
        "enabled": usage_meter.enabled,
        "limit_reached": summary.limit_reached,
        "limit_reason": summary.limit_reason,
        "total_requests": summary.total_requests,
        "input_tokens": summary.input_tokens,
        "output_tokens": summary.output_tokens,
        "total_tokens": summary.total_tokens,
        "estimated_total_cost_usd": round(summary.estimated_total_cost_usd, 6),
        "estimated_cost_label": "estimate_only_not_actual_billing",
        "storage": "in_memory_resets_on_restart",
        "scope": "single_application_instance",
    }


@app.get("/health/providers")
def health_providers() -> Dict[str, Any]:
    """Optional provider availability. Does not gate application health."""
    providers: Dict[str, Any] = {
        "mcp": {"configured": bool(MCP_BASE), "reachable": None},
        "gemini": {"configured": False, "reachable": None},
        "groq": {"configured": False, "reachable": None},
        "redis": {"configured": False, "reachable": None},
    }
    try:
        import socket
        host = MCP_BASE.replace("http://", "").replace("https://", "").split(":")[0]
        port = 8000
        with socket.create_connection((host, port), timeout=1.5):
            providers["mcp"]["reachable"] = True
    except Exception:
        providers["mcp"]["reachable"] = False

    from agents import GEMINI_API_KEY, GROQ_API_KEY  # type: ignore
    providers["gemini"]["configured"] = bool(GEMINI_API_KEY)
    providers["groq"]["configured"] = bool(GROQ_API_KEY)

    providers["redis"]["configured"] = True
    return {"providers": providers}


@app.post("/analyze", response_model=AgentAnalysisResponse)
async def analyze_code(payload: CodeInput) -> AgentAnalysisResponse:
    """Analyze code via MCP metrics + LangGraph agent pipeline.

    MCP metrics are fetched once with a bounded timeout; on failure the
    gateway degrades to safe defaults. The LangGraph pipeline is invoked
    exactly once and is never retried merely because it raised. If the
    pipeline returns malformed structured output (not a dict), at most one
    bounded repair attempt is made. If output remains invalid, a 422 is
    returned with only minimal metadata quarantined (no source, no keys,
    no paths).
    """
    # Public-demo input-size cap (smaller than the global 64 KiB MAX_CONTENT_LEN).
    if PUBLIC_DEMO_MODE and len(payload.content) > PUBLIC_DEMO_MAX_CONTENT_LEN:
        raise HTTPException(
            status_code=413,
            detail={
                "error": {
                    "code": "PUBLIC_DEMO_PAYLOAD_TOO_LARGE",
                    "message": "Code input exceeds the public-demo size limit.",
                }
            },
        )

    mcp_payload = {
        "filename": payload.filename,
        "content": payload.content,
        "language": payload.language,
    }

    # ── Performance instrumentation ──────────────────────────────
    analyze_start = time.perf_counter()

    # MCP metrics / AST extraction: one bounded call, degrade gracefully on failure.
    mcp_start = time.perf_counter()
    health_score, risk_level, metrics = await _safe_metrics(mcp_payload)
    mcp_ms = (time.perf_counter() - mcp_start) * 1000
    print(f"[Performance] AST/MCP extraction: {mcp_ms:.0f} ms")

    # LangGraph pipeline: invoke exactly once; never retry on exception.
    raw: Any = None
    try:
        raw = await run_pipeline(
            payload.filename,
            payload.language,
            payload.content,
            metrics.model_dump(exclude_none=True) if metrics is not None else None,
        )
    except Exception as exc:
        logger.error("LangGraph pipeline failed (%s)", type(exc).__name__)
        quarantine.record(
            code="PIPELINE_ERROR",
            message=f"LangGraph pipeline failed ({type(exc).__name__})",
        )
        raise HTTPException(
            status_code=502,
            detail={
                "error": {
                    "code": "PIPELINE_EXECUTION_FAILED",
                    "message": "Analysis did not complete. Please retry.",
                }
            },
        ) from exc

    # Pipeline returned — now validate output type.
    # At most one repair attempt for malformed (non-dict) output.
    repair_attempted = False
    if not isinstance(raw, dict):
        # First attempt: repair by requesting complete structured output.
        try:
            repair_content = (
                payload.content
                + "\n\n# REPAIR: Ensure review, bugs, refactored, docs, "
                  "health_score, risk_level are all present and non-empty."
            )
            repaired = await run_pipeline(
                payload.filename, payload.language, repair_content
            )
            if isinstance(repaired, dict):
                raw = repaired
                repair_attempted = True
            # else: fall through to 422 below
        except Exception as exc:
            logger.warning("LangGraph output repair failed (%s)", type(exc).__name__)

    # If after repair attempt, raw is still not a dict, return 422.
    if not isinstance(raw, dict):
        quarantine.record(
            code="INVALID_PIPELINE_OUTPUT",
            message="LangGraph pipeline returned invalid or missing structured output "
            "(repair_attempted=%s)" % repair_attempted,
        )
        raise HTTPException(
            status_code=422,
            detail={"error": {"code": "INVALID_PIPELINE_OUTPUT",
                              "message": "Analysis pipeline returned invalid structured output. "
                                      "Please retry with a simpler code sample."}},
        )

    if raw.get("agent_errors"):
        errors = raw["agent_errors"]
        failed_agents = (
                                      ",".join(sorted(errors))
                                      if isinstance(errors, dict)
                                      else "unknown"
        )
        quarantine.record(
                                      code="AGENT_EXECUTION_FAILED",
                                      message=f"One or more analysis agents failed ({failed_agents})",
        )
        raise HTTPException(
                                      status_code=502,
                                      detail={
                                          "error": {
                                              "code": "AGENT_EXECUTION_FAILED",
                                              "message": "One or more analysis agents failed; results are incomplete.",
                                          }
                                      },
        )

    # Check for missing required fields in dict output — return 422 if any are missing.
    required_fields = ["review", "bugs", "refactored", "docs"]
    if any(not raw.get(f) for f in required_fields):
        quarantine.record(
            code="INVALID_PIPELINE_OUTPUT",
            message="LangGraph pipeline returned dict with missing required fields",
        )
        raise HTTPException(
            status_code=422,
            detail={"error": {"code": "INVALID_PIPELINE_OUTPUT",
                              "message": "Analysis pipeline returned incomplete output. "
                                      "Missing required fields."}},
        )

    # At most one repair attempt for malformed structured output only
    # (a non-dict return), never for exceptions.
    repair_attempted = False

    # Build the result from pipeline output, adding health metrics.
    # The pipeline returns review, bugs, refactored, docs; we add health_score
    # and risk_level from the MCP metrics call.
    if metrics is not None:
        analysis_status = raw.get("analysis_status", "complete")
        result = AgentAnalysisResponse(
            review=raw.get("review"),
            bugs=raw.get("bugs"),
            refactored=raw.get("refactored", payload.content),
            docs=raw.get("docs", payload.content),
            health_score=metrics.health_score,
            risk_level=metrics.risk_level,
            metrics=metrics,
            analysis_status=analysis_status,
            agent_providers=raw.get("agent_providers") or dict(UNKNOWN_AGENT_PROVIDERS),
            refactor_explanation=raw.get(
                "refactor_explanation", "No refactoring explanation was returned."
            ),
        )
    else:
        result = AgentAnalysisResponse(
            review=raw.get("review"),
            bugs=raw.get("bugs"),
            refactored=raw.get("refactored", payload.content),
            docs=raw.get("docs", payload.content),
            health_score=health_score,
            risk_level=risk_level,
            analysis_status="degraded",
            agent_providers=raw.get("agent_providers") or dict(UNKNOWN_AGENT_PROVIDERS),
            refactor_explanation=raw.get(
                "refactor_explanation", "No refactoring explanation was returned."
            ),
        )

    # Validate the complete structured output at the API boundary.
    # FastAPI validates the response against response_model when returning,
    # so an explicit roundtrip model_validate is unnecessary and can drop
    # fields (e.g. analysis_status, agent_providers) from the serialized
    # response due to serialization behavior differences.
    try:
        # Perform a validation check only (does not replace the result).
        AgentAnalysisResponse.model_validate(result.model_dump())
    except ValidationError as exc:
        # Log only field locations and error types, never model output or source code.
        issues = [
            {
                "field": ".".join(str(part) for part in item.get("loc", ())),
                "type": item.get("type", "validation_error"),
            }
            for item in exc.errors(include_input=False)
        ]
        raise ValueError(f"pipeline schema validation failed: {issues}") from exc

    total_ms = (time.perf_counter() - analyze_start) * 1000
    print(f"[Performance] Total analysis: {total_ms:.0f} ms")

    return result


@app.post("/export/markdown")
async def export_markdown(payload: ExportRequest) -> Dict[str, str]:
    """Export the *actual* analysis result as Markdown.

    No LLM or MCP calls are made — the supplied analysis payload is rendered
    directly, so export is safe even when providers are unavailable.
    """
    language_display = payload.language.capitalize()
    fence_lang = payload.language
    if fence_lang == "c++":
        fence_lang = "cpp"
    health_score_display = (
        f"{payload.health_score}/100"
        if payload.health_score is not None
        else "Unavailable"
    )

    md = (
        f"# 🛡️ CodeNexus AI — Code Audit Report\n\n"
        f"**Filename:** `{payload.filename}`\n"
        f"**Language:** `{language_display}`\n"
        f"**Code Health Score:** `{health_score_display}`\n"
        f"**ML Risk Level:** `{payload.risk_level}`\n\n"
        + (
            "**Agent providers:** "
            + ", ".join(
                f"{agent}: {provider}"
                for agent, provider in sorted(payload.agent_providers.items())
            )
            + "\n\n"
        )
        + f"---\n\n"
        f"## 🔍 Architecture & Performance Review\n\n"
        f"{payload.review or 'No issues identified.'}\n\n"
        f"---\n\n"
        f"## ✳ Bug & Vulnerability Inspection\n\n"
        f"{payload.bugs or 'No bugs detected.'}\n\n"
        f"---\n\n"
        f"## ⚡ Production Refactored Code\n\n"
        f"{payload.refactor_explanation}\n\n"
        f"```{fence_lang}\n{payload.refactored or payload.content}\n```\n\n"
        f"---\n\n"
        f"## 📄 Documented Implementation\n\n"
        f"```{fence_lang}\n{payload.docs or payload.content}\n```"
    )
    return {"content": md, "filename": "CodeNexus_Audit_Report.md"}


@app.exception_handler(ValueError)
async def _value_error_handler(request: Request, exc: ValueError):
    quarantine.record(
        code="VALUE_ERROR",
        message=str(exc)[:200],
    )
    return JSONResponse(
        status_code=400,
        content={"error": {"code": "INVALID_REQUEST", "message": "Invalid request payload."}},
    )


@app.exception_handler(Exception)
async def _unexpected_handler(request: Request, exc: Exception):
    quarantine.record(
        code="UNEXPECTED_ERROR",
        message=type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "An unexpected error occurred."}},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=9000)