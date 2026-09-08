# api/test_bugs.py
# TDD tests for POST /bugs
# Run: pytest api/test_bugs.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
import jwt as pyjwt

from api.main import app

client = TestClient(app)


def _auth_header(email: str, tier: str = "standard") -> dict:
    token = pyjwt.encode({"email": email, "tier": tier}, os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _mock_supabase(user_id: str, email: str, inserted_row: dict):
    mock = MagicMock()
    mock.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
        {"id": user_id, "email": email}
    ]
    mock.table.return_value.insert.return_value.execute.return_value.data = [inserted_row]
    return mock


def test_bugs_requires_auth():
    resp = client.post("/bugs", json={"description": "crash on save", "category": "crash"})
    assert resp.status_code == 401
    assert "detail" in resp.json()


def test_bugs_inserts_with_user_id():
    inserted_row = {
        "id": "b1",
        "user_id": "u1",
        "description": "crash on save",
        "category": "crash",
        "app_version": "1.2.3",
        "status": "open",
    }
    mock_sb = _mock_supabase("u1", "user@example.com", inserted_row)
    with patch("api.main.supabase", mock_sb):
        resp = client.post(
            "/bugs",
            json={"description": "crash on save", "category": "crash", "app_version": "1.2.3"},
            headers=_auth_header("user@example.com"),
        )
    assert resp.status_code == 200
    assert resp.json()["bug_report"]["user_id"] == "u1"
    insert_call = mock_sb.table.return_value.insert.call_args[0][0]
    assert insert_call["user_id"] == "u1"
    assert insert_call["description"] == "crash on save"


def test_bugs_unknown_user_404():
    mock_sb = MagicMock()
    mock_sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    with patch("api.main.supabase", mock_sb):
        resp = client.post(
            "/bugs",
            json={"description": "x", "category": "crash"},
            headers=_auth_header("ghost@example.com"),
        )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "User not found."
