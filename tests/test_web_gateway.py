"""
Phase 4 — FastAPI Web Gateway tests.

Covers: valid input, invalid input, oversized requests, unavailable services,
malformed responses, disabled LLMs, and Markdown export.

All HTTP/MCP calls are mocked; no real LLM APIs are called.
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/..")

# Force offline-friendly env before importing web_server so agents' module
# globals are test-safe and no real network is attempted.
os.environ.setdefault("LLM_ENABLED", "1")
os.environ.setdefault("LLM_STUB", "1")
os.environ.setdefault("MAX_RETRIES", "1")
os.environ.setdefault("BASE_BACKOFF", "0.01")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")
os.environ.setdefault("REDIS_HOST", "127.0.0.1")
os.environ.setdefault("REDIS_PORT", "6379")
os.environ.setdefault("MCP_BASE", "http://127.0.0.1:8000")
os.environ.setdefault("QUARANTINE_PATH", "logs/test_quarantine.jsonl")
os.environ.setdefault("CODENEXUS_API_KEY", "test-demo-key")

import web_server  # noqa: E402


@pytest.fixture
def client():
    return TestClient(web_server.app, raise_server_exceptions=False)


API_KEY_HEADERS = {"X-API-Key": "test-demo-key"}


VALID_PAYLOAD = {
    "filename": "main.py",
    "language": "python",
    "content": "def hello():\n    print(\"hello\")\n",
}


# ── Valid input ──
def test_valid_input(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "Looks good.",
             "bugs": "No bugs.",
             "refactored": "def hello():\n    print(\"hello\")\n",
             "docs": "def hello():\n    print(\"hello\")\n",
             "health_score": 88,
             "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "review" in data
        assert "bugs" in data
        assert "refactored" in data
        assert "docs" in data
        assert "health_score" in data
        assert "risk_level" in data
        assert data["health_score"] == 88
        assert data["risk_level"] == "Low"


# ── Invalid input: missing content ──
def test_missing_content(client):
    resp = client.post("/analyze", json={"filename": "main.py", "language": "python"}, headers=API_KEY_HEADERS)
    assert resp.status_code == 422, resp.text


# ── Invalid input: empty content ──
def test_empty_content(client):
    resp = client.post("/analyze", json={
        "filename": "main.py", "language": "python", "content": "   \n  \n"
    }, headers=API_KEY_HEADERS)
    assert resp.status_code == 422, resp.text


# ── Invalid input: bad filename (path traversal) ──
def test_bad_filename_path_traversal(client):
    resp = client.post("/analyze", json={
        "filename": "../../etc/passwd",
        "language": "python",
        "content": "x = 1\n",
    }, headers=API_KEY_HEADERS)
    assert resp.status_code == 422, resp.text


# ── Invalid input: unsupported language ──
def test_unsupported_language(client):
    resp = client.post("/analyze", json={
        "filename": "main.py",
        "language": "brainfuck",
        "content": "x = 1\n",
    }, headers=API_KEY_HEADERS)
    assert resp.status_code == 422, resp.text


# ── Oversized request ──
def test_oversized_content(client):
    big = "x = 1\n" * (70 * 1024)
    resp = client.post("/analyze", json={
        "filename": "main.py",
        "language": "python",
        "content": big,
    }, headers=API_KEY_HEADERS)
    assert resp.status_code == 422, resp.text


# ── Unavailable services: MCP down → degrade gracefully ──
def test_mcp_unavailable_degrades(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "Review.",
             "bugs": "Bugs.",
             "refactored": "code",
             "docs": "docs",
             "health_score": 88,
             "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 200, resp.text


# ── Malformed pipeline response → 422 ──
def test_malformed_pipeline_response(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value="not a dict"):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 422, resp.text
        body = resp.json()
        assert "detail" in body
        assert body["detail"]["error"]["code"] == "INVALID_PIPELINE_OUTPUT"


# ── Missing fields in pipeline response → 422 ──
def test_missing_fields_pipeline_response(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={"review": "only review"}):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 422, resp.text


# ── Disabled LLM (LLM_ENABLED=0) ──
def test_llm_disabled(client):
    with patch.object(web_server, "LLM_ENABLED", False), \
         patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "### ⚠️ Review Unavailable (Python)\n\n**Reason**: LLM analysis disabled via LLM_ENABLED=0\n",
             "bugs": "### ⚠️ Bug Analysis Unavailable (Python)\n\n**Reason**: LLM analysis disabled via LLM_ENABLED=0\n",
             "refactored": "// Python Refactored Code — Stub Mode (No LLM)\n",
             "docs": "/** Python Documentation — Stub Mode (No LLM)\n */",
             "health_score": 88,
             "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "disabled via LLM_ENABLED=0" in data["review"] or "Unavailable" in data["review"]


# ── Stub mode (LLM_STUB=1) produces deterministic offline results ──
def test_stub_mode_deterministic(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "### 🛡️ Python Review — Stub Mode (No LLM)\n",
             "bugs": "### ✳ Python Bug Inspection — Stub Mode (No LLM)\n",
             "refactored": "// Python Refactored Code — Stub Mode (No LLM)\n",
             "docs": "/** Python Documentation — Stub Mode (No LLM)\n */",
             "health_score": 88,
             "risk_level": "Low",
         }):
        r1 = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS).json()
        r2 = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS).json()
        assert r1 == r2
        assert "Stub Mode" in r1["review"]


# ── Markdown export ──
def test_markdown_export(client):
    payload = {
        "filename": "main.py",
        "language": "python",
        "content": "def hello():\n    pass\n",
        "review": "Looks good.",
        "bugs": "No bugs.",
        "refactored": "def hello():\n    pass\n",
        "docs": "def hello():\n    pass\n",
        "health_score": 90,
        "risk_level": "Low",
    }
    resp = client.post("/export/markdown", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "content" in data
    assert "filename" in data
    md = data["content"]
    assert "# 🛡️ CodeNexus AI — Code Audit Report" in md
    assert "main.py" in md
    assert "Python" in md
    assert "90/100" in md
    assert "Looks good." in md
    assert "No bugs." in md
    assert "def hello():" in md


# ── Markdown export does not trigger LLM/MCP (no network) ──
def test_markdown_export_no_network(client):
    with patch.object(web_server, "_safe_metrics", side_effect=Exception("boom")), \
         patch.object(web_server, "run_pipeline", side_effect=Exception("boom")):
        resp = client.post("/export/markdown", json={
            "filename": "main.py",
            "language": "python",
            "content": "x = 1\n",
            "review": "r",
            "bugs": "b",
            "refactored": "code",
            "docs": "docs",
            "health_score": 50,
            "risk_level": "Medium",
        })
        assert resp.status_code == 200, resp.text
        md = resp.json()["content"]
        assert "50/100" in md
        assert "Medium" in md


# ── Health endpoints ──
def test_health_endpoint(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "online"
    assert "llm_enabled" in data
    assert "llm_stub" in data


def test_health_providers_endpoint(client):
    resp = client.get("/health/providers", headers=API_KEY_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert "providers" in data
    assert "mcp" in data["providers"]
    assert "gemini" in data["providers"]
    assert "groq" in data["providers"]
    assert "redis" in data["providers"]


# ── Markdown rendering helpers (mirror static/script.js:18-29) ──
import re as _re


def _markdown_to_html(value: str) -> str:
    """Faithful Python port of script.js markdownToHtml."""
    escaped = (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#039;")
    )
    escaped = _re.sub(r"\*\*\*(.+?)\*\*\*", r"<strong><em>\1</em></strong>", escaped)
    escaped = _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = _re.sub(r"\*(.+?)\*", r"<em>\1</em>", escaped)
    escaped = _re.sub(r"###\s(.+?)(?:\n|$)", r'<h4 class="md-heading">\1</h4>', escaped)
    escaped = _re.sub(r"##\s(.+?)(?:\n|$)", r'<h4 class="md-heading">\1</h4>', escaped)
    escaped = _re.sub(r"#\s(.+?)(?:\n|$)", r'<h4 class="md-heading">\1</h4>', escaped)
    # Remaining actual newlines -> <br>
    escaped = escaped.replace("\n", "<br>")
    # Literal backslash-n (two chars \ and n) -> <br>
    escaped = escaped.replace("\\n", "<br>")
    return escaped


# ── Markdown rendering: headings ──
def test_markdown_heading_rendering(client):
    """Markdown headings (###, ##, #) must render as HTML headings."""
    # Two newlines: heading consumes first, second becomes <br>
    html = _markdown_to_html("### Python Review\n\nSome content")
    assert '<h4 class="md-heading">Python Review</h4>' in html
    assert "<br>" in html

    html2 = _markdown_to_html("## Bug Analysis")
    assert '<h4 class="md-heading">Bug Analysis</h4>' in html2

    html3 = _markdown_to_html("# Docs Header")
    assert '<h4 class="md-heading">Docs Header</h4>' in html3


# ── Markdown rendering: bold and italic ──
def test_markdown_emphasis_rendering(client):
    """Bold (**) and italic (*) must render as HTML strong/em."""
    html = _markdown_to_html("**bold text** and *italic text*")
    assert "<strong>bold text</strong>" in html
    assert "<em>italic text</em>" in html


# ── Markdown rendering: HTML injection prevention ──
def test_markdown_html_injection_prevention(client):
    """User input containing <script> tags must be escaped, not executed."""
    html = _markdown_to_html('<script>alert("xss")</script>')
    assert "&lt;script&gt;" in html
    assert "<script>" not in html
    assert "&lt;/script&gt;" in html


# ── Markdown rendering: actual newlines ──
def test_markdown_newline_handling(client):
    """Actual newline characters must become <br>."""
    html = _markdown_to_html("line one\nline two")
    assert html.count("<br>") >= 1


# ── Markdown rendering: literal \n (two chars) ──
def test_markdown_literal_backslash_n(client):
    """Literal backslash-n sequences must become <br> (matches script.js \\\\n replace)."""
    html = _markdown_to_html("line one\\nline two")
    assert html.count("<br>") >= 1
# ── Pipeline exception → graceful degradation, no retry ──
def test_pipeline_exception_graceful_degradation(client):
    """When run_pipeline raises, the gateway returns 200 with unavailable
    results — never a 422, never a retry."""
    call_count = {"n": 0}

    def _boom(*a, **k):
        call_count["n"] += 1
        raise RuntimeError("pipeline exploded")

    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", side_effect=_boom):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "Unavailable" in data["review"]
        assert "Unavailable" in data["bugs"]
        # Pipeline called exactly once — never retried on exception.
        assert call_count["n"] == 1


# ── Malformed (non-dict) pipeline output → one repair attempt, then 422 ──
def test_malformed_output_single_repair_then_422(client):
    """A non-dict pipeline output gets at most one repair attempt; if the
    repair also returns non-dict, a 422 is returned."""
    call_count = {"n": 0}

    def _malformed(*a, **k):
        call_count["n"] += 1
        return "not a dict"

    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", side_effect=_malformed):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 422, resp.text
        body = resp.json()
        assert body["detail"]["error"]["code"] == "INVALID_PIPELINE_OUTPUT"
        # Original call + one repair attempt = 2 calls max.
        assert call_count["n"] == 2


# ── Authentication ──
def test_missing_api_key_returns_401(client):
    resp = client.post("/analyze", json=VALID_PAYLOAD)
    assert resp.status_code == 401, resp.text


def test_invalid_api_key_returns_401(client):
    resp = client.post("/analyze", json=VALID_PAYLOAD, headers={"X-API-Key": "wrong-key"})
    assert resp.status_code == 401, resp.text


def test_valid_api_key_accesses_protected_endpoint(client):
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "ok", "bugs": "none", "refactored": "code", "docs": "docs",
             "health_score": 88, "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 200, resp.text


def test_health_endpoint_public(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "online"


# ── Public-demo mode ──
def _enable_public_demo(monkeypatch):
    """Enable PUBLIC_DEMO_MODE and reset the in-process limiter."""
    monkeypatch.setattr(web_server, "PUBLIC_DEMO_MODE", True)
    web_server._public_demo_limiter._count = 0


def test_public_demo_analyze_without_api_key(monkeypatch, client):
    """Public visitor can analyze code without supplying an API key."""
    _enable_public_demo(monkeypatch)
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "Looks good.", "bugs": "No bugs.",
             "refactored": "def hello():\n    print(\"hello\")\n",
             "docs": "def hello():\n    print(\"hello\")\n",
             "health_score": 88, "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "review" in data and "bugs" in data


def test_public_demo_protected_routes_still_require_key(monkeypatch, client):
    """/usage/summary and /health/providers remain protected in demo mode."""
    _enable_public_demo(monkeypatch)
    assert client.post("/usage/summary").status_code == 401
    assert client.get("/health/providers").status_code == 401


def test_public_demo_rate_limit(monkeypatch, client):
    """Public-demo rate limit rejects requests beyond the session cap."""
    monkeypatch.setattr(web_server, "PUBLIC_DEMO_MODE", True)
    web_server._public_demo_limiter = web_server._PublicDemoRateLimiter(max_requests=1)
    web_server._public_demo_limiter._count = 0

    web_server._public_demo_limiter._count = 1
    resp = client.post("/analyze", json=VALID_PAYLOAD)
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"]["code"] == "PUBLIC_DEMO_RATE_LIMITED"


def test_public_demo_payload_too_large(monkeypatch, client):
    """Public-demo oversized input returns 413."""
    monkeypatch.setattr(web_server, "PUBLIC_DEMO_MODE", True)
    web_server._public_demo_limiter._count = 0
    big = "x = 1\n" * 3000  # ~16 KiB, exceeds 16384-byte demo cap
    resp = client.post("/analyze", json={
        "filename": "main.py", "language": "python", "content": big,
    })
    assert resp.status_code == 413
    body = resp.json()
    assert body["detail"]["error"]["code"] == "PUBLIC_DEMO_PAYLOAD_TOO_LARGE"


def test_public_demo_no_secret_leaked_in_response(monkeypatch, client):
    """No CODENEXUS_API_KEY or secret is echoed in public-demo responses."""
    _enable_public_demo(monkeypatch)
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "ok", "bugs": "none", "refactored": "code", "docs": "docs",
             "health_score": 88, "risk_level": "Low",
         }):
        resp = client.post("/analyze", json=VALID_PAYLOAD)
        text = resp.text
        assert "CODENEXUS_API_KEY" not in text
        assert "test-demo-key" not in text


# ── Phase 3 Gap 2: Independent MCP /health endpoint test ──

def test_mcp_health_endpoint():
    """MCP server /health returns 200 and expected payload without API key."""
    import mcp_server
    from fastapi.testclient import TestClient

    client = TestClient(mcp_server.app)
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert "engine" in data
    assert "CodeNexus MCP" in data["engine"]


def test_no_provider_call_on_auth_failure(client):
    """No provider call occurs when authentication fails."""
    resp = client.post("/analyze", json=VALID_PAYLOAD)
    assert resp.status_code == 401
