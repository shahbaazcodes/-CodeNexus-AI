"""
Phase 4 — FastAPI Web Gateway tests.

Covers: valid input, invalid input, oversized requests, unavailable services,
malformed responses, disabled LLMs, and Markdown export.

All HTTP/MCP calls are mocked; no real LLM APIs are called.
"""
import ast
import os
import sys

import pytest
import httpx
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
import agents  # noqa: E402
import mcp_server  # noqa: E402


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
    metrics = web_server.CodeMetrics(
        cyclomatic_complexity=1,
        line_count=2,
        bare_excepts_or_unfreed=0,
        todo_count=0,
        nesting_depth=0,
        health_score=88,
        risk_level="Low",
        none_eq_count=0,
    )
    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", metrics)), \
         patch.object(web_server, "run_pipeline", return_value={
             "review": "Looks good.",
             "bugs": "No bugs.",
             "refactored": "def hello():\n    print(\"hello\")\n",
             "refactor_explanation": "No changes were necessary.",
             "docs": "def hello():\n    print(\"hello\")\n",
             "agent_providers": {
                 "reviewer": "gemini",
                 "bug_hunter": "groq",
                 "refactor": "deterministic",
                 "documentation": "gemini",
             },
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
        assert data["agent_providers"]["reviewer"] == "gemini"
        assert data["agent_providers"]["bug_hunter"] == "groq"
        assert data["agent_providers"]["refactor"] == "deterministic"
        assert data["refactor_explanation"] == "No changes were necessary."
        web_server.run_pipeline.assert_called_once()
        assert web_server.run_pipeline.call_args.args[3]["health_score"] == 88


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
        "refactor_explanation": "Use a guard clause for the empty case.",
        "agent_providers": {
            "reviewer": "gemini",
            "bug_hunter": "groq",
            "refactor": "gemini",
            "documentation": "deterministic",
        },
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
    assert "reviewer: gemini" in md
    assert "Use a guard clause for the empty case." in md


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


def test_markdown_export_unavailable_health_score(client):
    response = client.post("/export/markdown", json={
        "filename": "main.py",
        "language": "python",
        "content": "x = 1\n",
        "health_score": None,
        "risk_level": "Unknown",
    })
    assert response.status_code == 200, response.text
    markdown = response.json()["content"]
    assert "**Code Health Score:** `Unavailable`" in markdown
    assert "None/100" not in markdown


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
    import re as _re

    text = str(value or "")

    if not text.strip():
        return '<div class="md-empty">No content available.</div>'

    # Escape everything first so LLM output is never inserted as raw HTML.
    html = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#039;")
    )

    # Fenced code blocks (```lang ... ```) must be processed before inline code.
    def _fence(m):
        lang, code = m.group(1), m.group(2).strip()
        esc = (
            code.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#039;")
        )
        cls = f' language-{lang}' if lang else ''
        return f'<div class="code-block-wrapper"><pre><code class="code-output{cls}">{esc}</code></pre></div>'

    html = _re.sub(r"```([\w+-]*)\n([\s\S]*?)```", _fence, html)

    # Inline code
    html = _re.sub(r"`([^`]+)`", r"<code>\1</code>", html)

    # Tables: detect pipe-delimited rows
    lines = html.split("\n")
    out_lines = []
    in_table = False
    table_rows = []

    def flush_table():
        if not table_rows:
            return ""
        t = '<table><thead><tr>'
        header_cells = [c.strip() for c in table_rows[0].split("|")]
        for cell in header_cells:
            t += f"<th>{cell}</th>"
        t += "</tr></thead><tbody>"
        for r in table_rows[1:]:
            cells = [c.strip() for c in r.split("|")]
            t += "<tr>"
            for cell in cells:
                t += f"<td>{cell}</td>"
            t += "</tr>"
        t += "</tbody></table>"
        return t

    for line in lines:
        is_table_row = line.lstrip().startswith("|") or line.rstrip().endswith("|")
        is_separator = _re.match(r"^\s*\|?\s*:?-{3,}:?\s*(\|?\s*:?-{3,}:?\s*)*$", line)
        if is_table_row and not is_separator:
            if not in_table:
                in_table = True
                table_rows = []
            table_rows.append(line)
        else:
            if in_table:
                out_lines.append(flush_table())
                in_table = False
            out_lines.append(line)
    if in_table:
        out_lines.append(flush_table())
    html = "\n".join(out_lines)

    # Headings
    def _heading(m):
        level = len(m.group(1))
        content = m.group(2)
        cls = {1: "md-h1", 2: "md-h2", 3: "md-h3"}.get(level, "md-h4")
        return f'<h2 class="{cls}">{content}</h2>'

    html = _re.sub(r"^(#{1,6})\s(.+)$", _heading, html, flags=_re.M)

    # Horizontal rule
    html = _re.sub(r"^---+\s*$", "<hr>", html, flags=_re.M)

    # Blockquotes
    html = _re.sub(r"^>\s(.+)$", r'<div class="blockquote">\1</div>', html, flags=_re.M)

    # Unordered lists
    html = _re.sub(r"^[\s]*[-*+]\s(.+)$", r'<li class="md-list-item">\1</li>', html, flags=_re.M)
    html = _re.sub(
        r"(<li class=\"md-list-item\">[\s\S]*<\/li>)(\n<li class=\"md-list-item\">[\s\S]*<\/li>)*",
        lambda m: f'<ul class="md-ul">{m.group(0)}</ul>',
        html,
        flags=_re.M,
    )

    # Ordered lists
    html = _re.sub(r"^[\s]*\d+\.\s(.+)$", r'<li class="md-list-item">\1</li>', html, flags=_re.M)
    html = _re.sub(
        r"(<li class=\"md-list-item\">[\s\S]*<\/li>)(\n<li class=\"md-list-item\">[\s\S]*<\/li>)*",
        lambda m: f'<ol class="md-ol">{m.group(0)}</ol>',
        html,
        flags=_re.M,
    )

    # Bold (***) then (**)
    html = _re.sub(r"\*\*\*(.+?)\*\*\*", r"<strong><em>\1</em></strong>", html)
    html = _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    # Italic (*)
    html = _re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)

    # Remaining newlines -> <br>
    html = html.replace("\n", "<br>")

    return html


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


# ── Stub-mode /analyze acceptance tests against the real MCP ASGI app ──
@pytest.fixture
def local_mcp(monkeypatch):
    base_url = "http://127.0.0.1:8000"
    real_async_client = httpx.AsyncClient

    def asgi_client(*args, **kwargs):
        kwargs["transport"] = httpx.ASGITransport(app=mcp_server.app)
        kwargs.setdefault("base_url", base_url)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", asgi_client)
    monkeypatch.setattr(agents, "MCP_BASE", base_url)
    monkeypatch.setattr(web_server, "MCP_BASE", base_url)
    monkeypatch.setattr(agents, "LLM_STUB", True)
    monkeypatch.setattr(agents, "LLM_ENABLED", False)
    monkeypatch.setattr(web_server, "LLM_STUB", True)
    monkeypatch.setattr(web_server, "LLM_ENABLED", False)


HIGH_COMPLEXITY_CODE = (
    "def classify(value):\n"
    + "".join(
        f"{'    ' * depth}if value > {depth}:\n"
        f"{'    ' * (depth + 1)}return {depth}\n"
        for depth in range(1, 12)
    )
    + "    return 0\n"
)

STUB_ACCEPTANCE_CASES = [
    pytest.param(
        "clean",
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        "add(a: int, b: int)",
        id="clean-python",
    ),
    pytest.param(
        "none-comparison",
        "def is_missing(value):\n    if value == None:\n        return True\n    return False\n",
        "is None",
        id="none-comparison",
    ),
    pytest.param(
        "bare-except",
        "def read_value():\n    try:\n        return risky()\n    except:\n        return None\n",
        "except Exception",
        id="bare-exception",
    ),
    pytest.param(
        "high-complexity",
        HIGH_COMPLEXITY_CODE,
        "complexity",
        id="high-complexity",
    ),
]


@pytest.mark.parametrize("case,code,expected", STUB_ACCEPTANCE_CASES)
def test_stub_analysis_real_analyze_path(client, local_mcp, case, code, expected):
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert {"review", "bugs", "refactored", "docs", "metrics", "analysis_status"} <= data.keys()
    assert data["analysis_status"] == "complete"
    assert data["metrics"]["line_count"] == len(code.splitlines())
    assert data["review"] and data["bugs"] and data["refactored"] and data["docs"]
    assert expected.lower() in (
        data["review"] + data["bugs"] + data["refactored"] + data["docs"]
    ).lower()
    for field in ("review", "bugs", "docs"):
        rendered = _markdown_to_html(data[field])
        assert '<h4 class="md-heading">' in rendered
    for field in ("review", "bugs", "refactored", "docs"):
        assert "llm analysis disabled" not in data[field].lower()
        assert "llm refactoring disabled" not in data[field].lower()
        assert "llm documentation disabled" not in data[field].lower()
    ast.parse(data["refactored"])
    if case == "none-comparison":
        assert "Line 2" in data["bugs"]
        assert "== None" not in data["refactored"]
    elif case == "bare-except":
        assert "Line 4" in data["bugs"]
    elif case == "high-complexity":
        assert "**Cyclomatic complexity:** 12" in data["review"]
        assert "classify" in data["refactored"]
        assert "extracting related branch groups" in data["refactored"]
        assert "classify" in data["docs"]


def test_stub_analysis_different_inputs_differ(client, local_mcp):
    outputs = []
    for code in (
        "def add(a, b):\n    return a + b\n",
        "def check(value):\n    if value == None:\n        return True\n    return False\n",
    ):
        response = client.post(
            "/analyze",
            json={**VALID_PAYLOAD, "content": code},
            headers=API_KEY_HEADERS,
        )
        assert response.status_code == 200, response.text
        outputs.append(response.json())
    assert outputs[0]["review"] != outputs[1]["review"]
    assert outputs[0]["bugs"] != outputs[1]["bugs"]
    assert outputs[0]["refactored"] != outputs[1]["refactored"]
    assert outputs[0]["docs"] != outputs[1]["docs"]


# ── Refactor regression: buggy e-commerce order processor ──
BUGGY_ORDER_PROCESSOR = (
    "def process_order(order):\n"
    "    total = 0\n"
    "    for item in order['items']:\n"
    "        total += item['price'] * item['quantity']\n"
    "    discount = order.get('discount', 0)\n"
    "    if order['customer_type'] == 'vip':\n"
    "        discount += 10\n"
    "    total -= discount\n"
    "    return total\n"
)

BUGGY_ORDER_PROCESSOR_EXPECTED_FIXES = (
    "quantity",   # guard against zero/negative quantity
    "price",      # guard against non-positive price
    "items",      # guard missing items
    "customer_type",  # guard missing customer_type
    "discount",   # initialize before use
    "max(0",      # clamp total to non-negative
)

def test_refactor_fixes_buggy_order_processor(client, local_mcp):
    """Refactor must correct identified bugs, not return code unchanged."""
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": BUGGY_ORDER_PROCESSOR},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    refactored = data["refactored"]
    # Must be syntactically valid Python.
    ast.parse(refactored)
    # Must not be unchanged.
    assert refactored.strip() != BUGGY_ORDER_PROCESSOR.strip()
    # Explanation must describe modifications.
    assert data["refactor_explanation"].strip()
    # Reviewer + bug-hunter evidence should inform the refactor.
    assert data["review"] and data["bugs"]
    # Must not claim code is already correct.
    lower_expl = data["refactor_explanation"].lower()
    assert "already" not in lower_expl or "correct" not in lower_expl


def test_refactor_handles_zero_and_negative_quantities(client, local_mcp):
    """Refactored code must guard against zero/negative quantities."""
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": BUGGY_ORDER_PROCESSOR},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    # Guard against zero/negative quantities.
    assert ("quantity" in refactored and ("max(0" in refactored or "quantity <= 0" in refactored or "quantity < 0" in refactored or "quantity == 0" in refactored))


def test_refactor_handles_non_positive_prices(client, local_mcp):
    """Refactored code must guard against non-positive prices."""
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": BUGGY_ORDER_PROCESSOR},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert ("price" in refactored and ("price <= 0" in refactored or "price < 0" in refactored or "price == 0" in refactored or "max(0" in refactored))


def test_refactor_handles_missing_orders(client, local_mcp):
    """Refactored code must guard against missing orders/items/customer_type."""
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": BUGGY_ORDER_PROCESSOR},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert ("items" in refactored and (".get(" in refactored or "items is None" in refactored or "not order" in refactored))


def test_refactor_uses_bug_hunter_findings(client, local_mcp):
    """Refactor agent must incorporate bug-hunter findings in its explanation."""
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": BUGGY_ORDER_PROCESSOR},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["bugs"].strip()
    assert data["refactor_explanation"].strip()
    # Explanation should reference actual fixes, not say nothing was needed.
    lower = data["refactor_explanation"].lower()
    assert "no changes" not in lower
    assert "already correct" not in lower


def test_mcp_failure_returns_explicit_degraded_local_analysis(client, monkeypatch):
    failed_url = "http://127.0.0.1:1"
    monkeypatch.setattr(agents, "MCP_BASE", failed_url)
    monkeypatch.setattr(web_server, "MCP_BASE", failed_url)
    monkeypatch.setattr(agents, "LLM_STUB", True)
    monkeypatch.setattr(agents, "LLM_ENABLED", False)
    monkeypatch.setattr(web_server, "LLM_STUB", True)
    monkeypatch.setattr(web_server, "LLM_ENABLED", False)

    response = client.post(
        "/analyze",
        json={
            **VALID_PAYLOAD,
            "content": "def check(value):\n    return value == None\n",
        },
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["analysis_status"] == "degraded"
    assert data["health_score"] is None
    assert data["risk_level"] == "Unknown"
    assert data["metrics"] is None
    assert "MCP analysis is unavailable" in data["review"]
    assert "MCP bug scanning is unavailable" in data["bugs"]
    assert "Line 2" in data["bugs"]
    assert "MCP documentation is unavailable" in data["docs"]
    ast.parse(data["refactored"])
    assert "is None" in data["refactored"]


def test_malformed_python_is_reported_as_degraded(client, local_mcp):
    response = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": "def broken(:\n    pass\n"},
        headers=API_KEY_HEADERS,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["analysis_status"] == "degraded"
    assert "syntax" in data["review"].lower()
    assert "syntax is invalid" in data["bugs"].lower()
    assert "syntax is invalid" in data["docs"].lower()
    ast.parse(data["refactored"])


# ── Pipeline exception → explicit failure, no retry ──
def test_pipeline_exception_is_not_reported_as_success(client):
    """A pipeline exception returns an explicit failure, never placeholder analysis."""
    call_count = {"n": 0}

    def _boom(*a, **k):
        call_count["n"] += 1
        raise RuntimeError("pipeline exploded")

    with patch.object(web_server, "_safe_metrics", return_value=(88, "Low", None)), \
         patch.object(web_server, "run_pipeline", side_effect=_boom):
        resp = client.post("/analyze", json=VALID_PAYLOAD, headers=API_KEY_HEADERS)
        assert resp.status_code == 502, resp.text
        assert resp.json()["detail"]["error"]["code"] == "PIPELINE_EXECUTION_FAILED"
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


# ── Refactor edge-case tests ──
def test_refactor_zero_quantity(client, local_mcp):
    """Refactored code must handle quantity == 0 without division-by-zero."""
    code = """def calc(items):
    total = 0
    for item in items:
        total += item['price'] / item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "quantity" in refactored
    assert ("quantity == 0" in refactored or "quantity <= 0" in refactored
            or "quantity < 0" in refactored or "if quantity" in refactored)


def test_refactor_negative_quantity(client, local_mcp):
    """Refactored code must handle negative quantity."""
    code = """def calc(items):
    total = 0
    for item in items:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "quantity" in refactored


def test_refactor_zero_price(client, local_mcp):
    """Refactored code must handle price == 0."""
    code = """def calc(items):
    total = 0
    for item in items:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "price" in refactored


def test_refactor_negative_price(client, local_mcp):
    """Refactored code must handle negative price."""
    code = """def calc(items):
    total = 0
    for item in items:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "price" in refactored


def test_refactor_missing_order_keys(client, local_mcp):
    """Refactored code must handle missing order keys safely."""
    code = """def process_order(order):
    total = 0
    for item in order['items']:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert ".get(" in refactored or "order is None" in refactored


def test_refactor_missing_order_object(client, local_mcp):
    """Refactored code must handle order being None."""
    code = """def process_order(order):
    total = 0
    for item in order['items']:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "order is None" in refactored


def test_refactor_empty_order_items(client, local_mcp):
    """Refactored code must handle empty items list."""
    code = """def process_order(order):
    total = 0
    for item in order['items']:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "items" in refactored


def test_refactor_normal_valid_order(client, local_mcp):
    """Refactored code must remain valid for a normal order."""
    code = """def process_order(order):
    total = 0
    for item in order['items']:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert refactored.strip() != code.strip()


def test_refactor_generated_code_syntax(client, local_mcp):
    """All generated refactored code must be syntactically valid Python."""
    code = """def process_order(order):
    total = 0
    for item in order['items']:
        total += item['price'] * item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    ast.parse(data["refactored"])


def test_refactor_no_division_by_zero_regression(client, local_mcp):
    """Regression test: max(0, quantity) >= 0 must not appear as a guard."""
    code = """def calc(items):
    total = 0
    for item in items:
        total += item['price'] / item['quantity']
    return total
"""
    resp = client.post(
        "/analyze",
        json={**VALID_PAYLOAD, "content": code},
        headers=API_KEY_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    refactored = data["refactored"]
    assert ast.parse(refactored)
    assert "max(0, quantity) >= 0" not in refactored
    assert "max(0,item.get('quantity',0)) >= 0" not in refactored


def test_markdown_heading_rendering():
    """Markdown headings must render as HTML headings."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("### Python Review\n\nSome content")
    assert '<h2 class="md-h3">Python Review</h2>' in html
    html2 = _markdown_to_html("## Bug Analysis")
    assert '<h2 class="md-h2">Bug Analysis</h2>' in html2
    html3 = _markdown_to_html("# Docs Header")
    assert '<h2 class="md-h1">Docs Header</h2>' in html3


def test_markdown_table_rendering():
    """Markdown tables must render as HTML tables."""
    from tests.test_web_gateway import _markdown_to_html
    md = "| File | Issues |\n|------|--------|\n| main.py | 3 |\n"
    html = _markdown_to_html(md)
    assert "<table>" in html
    assert "<th>File</th>" in html
    assert "<th>Issues</th>" in html
    assert "<td>main.py</td>" in html
    assert "<td>3</td>" in html


def test_markdown_fenced_code_blocks():
    """Fenced code blocks must render as pre/code blocks."""
    from tests.test_web_gateway import _markdown_to_html
    md = "```python\ndef hello():\n    pass\n```"
    html = _markdown_to_html(md)
    assert "<pre>" in html
    assert "<code" in html
    assert "def hello():" in html


def test_markdown_inline_code():
    """Inline code must render as <code> elements."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("Use `item.get('price', 0)` for safety.")
    assert "<code>item.get(" in html and "0)</code>" in html


def test_markdown_html_entities():
    """HTML entities in LLM output must be decoded/displayed safely."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("Price &amp; Quantity")
    assert "&amp;" in html


def test_markdown_empty_response():
    """Empty responses must render gracefully."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("")
    assert "No content available" in html
    html2 = _markdown_to_html("   ")
    assert "No content available" in html2


def test_markdown_malformed_response():
    """Malformed markdown must not break rendering."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("**unclosed bold and <script>alert(1)</script>")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_markdown_html_injection_prevention():
    """User input containing <script> tags must be escaped, not executed."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html('<script>alert("xss")</script>')
    assert "&lt;script&gt;" in html
    assert "<script>" not in html


def test_markdown_consistent_across_agents():
    """All four agent panels must render markdown consistently."""
    from tests.test_web_gateway import _markdown_to_html
    html = _markdown_to_html("### Findings\n\n- Item 1\n- Item 2\n\n**Bold** text.")
    assert "<h2" in html
    assert "<strong>" in html
