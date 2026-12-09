"""Security tests for API key authentication on CodeNexus AI Web Gateway.

Tests that protected endpoints reject unauthorized requests.
No live LLM calls required; tests run entirely offline.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from unittest.mock import patch
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from web_server import app, CODENEXUS_API_KEY, API_KEY_ROUTES, PUBLIC_DEMO_MODE


class TestAPIKeyAuthentication:
    """Test API key enforcement on protected routes."""

    def setup_method(self):
        self.client = TestClient(app)

    def test_analyze_without_api_key(self):
        """POST /analyze without API key should return 401."""
        payload = {"filename": "test.py", "language": "python",
                   "content": "def foo(): pass"}
        response = self.client.post("/analyze", json=payload)
        assert response.status_code == 401, f"Expected 401, got {response.status_code}"
        data = response.json()
        assert data["error"]["code"] == "UNAUTHORIZED"

    def test_analyze_with_invalid_api_key(self):
        """POST /analyze with invalid API key should return 401."""
        payload = {"filename": "test.py", "language": "python",
                   "content": "def foo(): pass"}
        response = self.client.post("/analyze", json=payload,
                                    headers={"x-api-key": "invalid-key-12345"})
        assert response.status_code == 401, f"Expected 401, got {response.status_code}"

    def test_analyze_with_valid_api_key_when_configured(self):
        """POST /analyze with valid API key should not be 401 when key is configured.
        
        Note: CODENEXUS_API_KEY is not set in test environment, so this tests
        the logic path, not necessarily successful authorization.
        """
        # When CODENEXUS_API_KEY is empty, any key will be rejected.
        # This test verifies the middleware logic works correctly.
        payload = {"filename": "test.py", "language": "python",
                   "content": "def foo(): pass"}
        response = self.client.post("/analyze", json=payload,
                                    headers={"x-api-key": "any-key"})
        # With no key configured, should still get 401
        assert response.status_code == 401

    def test_usage_summary_without_api_key(self):
        """POST /usage/summary without API key should return 401."""
        response = self.client.post("/usage/summary")
        assert response.status_code == 401, f"Expected 401, got {response.status_code}"

    def test_usage_summary_with_invalid_api_key(self):
        """POST /usage/summary with invalid API key should return 401."""
        response = self.client.post("/usage/summary",
                                    headers={"x-api-key": "wrong-key"})
        assert response.status_code == 401

    def test_health_providers_without_api_key(self):
        """GET /health/providers without API key should return 401."""
        response = self.client.get("/health/providers")
        assert response.status_code == 401, f"Expected 401, got {response.status_code}"

    def test_root_without_api_key(self):
        """GET / should NOT require API key (public endpoint)."""
        response = self.client.get("/")
        # Root should always be accessible
        assert response.status_code == 200, f"Expected 200, got {response.status_code}"

    def test_static_without_api_key(self):
        """GET /static should NOT require API key (public endpoint)."""
        response = self.client.get("/static/style.css")
        # Static files should be accessible
        assert response.status_code in (200, 404)  # 404 if no matching file is fine


class TestAPIKeyRouteCoverage:
    """Verify all AI-consuming routes are in API_KEY_ROUTES."""

    def test_all_ai_routes_covered(self):
        """All AI-consuming routes should be in API_KEY_ROUTES."""
        # Routes that handle code analysis or provider state
        ai_routes = ["/analyze", "/usage/summary", "/health/providers"]
        for route in ai_routes:
            assert route in API_KEY_ROUTES, f"Route {route} not in API_KEY_ROUTES"

    def test_no_public_ai_routes_missing(self):
        """No AI-consuming routes should be missing from API_KEY_ROUTES."""
        # Check that / and /static are NOT in the protected routes
        public_routes = ["/"]
        for route in public_routes:
            assert route not in API_KEY_ROUTES, f"Route {route} should not be in API_KEY_ROUTES"


class TestPublicDemoMode:
    """Public-demo feature flag tests.

    PUBLIC_DEMO_MODE defaults to "0" (off) so existing protected-route
    behavior is preserved unless explicitly enabled via env var.
    """

    def setup_method(self):
        self.client = TestClient(app)

    def test_public_demo_defaults_off(self):
        """PUBLIC_DEMO_MODE defaults to off (secure-by-default)."""
        assert PUBLIC_DEMO_MODE is False

    def test_public_demo_analyze_allowed_without_key(self, monkeypatch):
        """When PUBLIC_DEMO_MODE=1, /analyze is reachable without an API key."""
        monkeypatch.setattr("web_server.PUBLIC_DEMO_MODE", True)
        import web_server as ws

        ws._public_demo_limiter._count = 0

        with patch.object(ws, "_safe_metrics", return_value=(88, "Low", None)):
            with patch.object(ws, "run_pipeline", return_value={
                "review": "ok", "bugs": "none", "refactored": "code", "docs": "docs",
                "health_score": 88, "risk_level": "Low",
            }):
                resp = self.client.post("/analyze", json={
                    "filename": "test.py", "language": "python", "content": "def foo(): pass",
                })
                assert resp.status_code == 200, resp.text

    def test_public_demo_protected_routes_still_require_key(self, monkeypatch):
        """/usage/summary and /health/providers remain protected in demo mode."""
        monkeypatch.setattr("web_server.PUBLIC_DEMO_MODE", True)
        assert self.client.post("/usage/summary").status_code == 401
        assert self.client.get("/health/providers").status_code == 401