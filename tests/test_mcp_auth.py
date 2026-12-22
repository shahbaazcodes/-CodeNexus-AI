import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import mcp_server


MCP_TEST_KEY = "test-mcp-shared-key"
PAYLOAD = {
    "filename": "sample.py",
    "language": "python",
    "content": (
        "def calculate_total(value):\n"
        "    if value == None:\n"
        "        try:\n"
        "            return value\n"
        "        except:\n"
        "            return 0\n"
    ),
}
CODE_ENDPOINTS = [
    ("/code/metrics", "health_score"),
    ("/code/analyze", "metrics"),
    ("/code/find_bugs", "bugs"),
    ("/code/refactor", "refactored_code"),
    ("/code/document", "documented_code"),
]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(mcp_server, "MCP_API_KEY", MCP_TEST_KEY)
    return TestClient(mcp_server.app)


@pytest.mark.parametrize(("path", "_"), CODE_ENDPOINTS)
def test_code_endpoints_reject_missing_bearer_key(client, path, _):
    response = client.post(path, json=PAYLOAD)
    assert response.status_code == 401


@pytest.mark.parametrize(("path", "_"), CODE_ENDPOINTS)
def test_code_endpoints_reject_invalid_bearer_key(client, path, _):
    response = client.post(
        path,
        json=PAYLOAD,
        headers={"Authorization": "Bearer wrong-key"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize(("path", "response_key"), CODE_ENDPOINTS)
def test_code_endpoints_accept_valid_bearer_key(client, path, response_key):
    response = client.post(
        path,
        json=PAYLOAD,
        headers={"Authorization": f"Bearer {MCP_TEST_KEY}"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert response_key in data
    if path == "/code/find_bugs":
        assert any("None" in bug or "except" in bug for bug in data["bugs"])
    elif path == "/code/refactor":
        assert "is None" in data["refactored_code"]
    elif path == "/code/document":
        assert "calculate_total" in data["documented_code"]


def test_code_endpoints_fail_closed_when_key_is_not_configured(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "MCP_API_KEY", "")
    response = client.post(
        "/code/metrics",
        json=PAYLOAD,
        headers={"Authorization": f"Bearer {MCP_TEST_KEY}"},
    )
    assert response.status_code == 503


def test_health_endpoint_remains_available_for_health_checks(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "online"
