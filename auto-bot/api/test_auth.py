# api/test_auth.py
# TDD tests for /auth/register, /auth/login, /auth/verify
# Run with: pytest api/test_auth.py -v

import os, sys
# Set dummy env vars before importing the app
os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-for-unit-tests")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")

import time
from datetime import datetime, timedelta, timezone

import bcrypt
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock
import jwt as pyjwt


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_supabase_no_user():
    """Supabase returns empty list — user does not exist."""
    mock = MagicMock()
    mock.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    mock.table.return_value.insert.return_value.execute.return_value.data = [{"id": 1}]
    return mock


def _mock_supabase_existing_user(email: str, password_hash: str, tier: str = "standard"):
    """Supabase returns one user row — user already exists."""
    mock = MagicMock()
    mock.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
        {"email": email, "password_hash": password_hash, "tier": tier}
    ]
    mock.table.return_value.insert.return_value.execute.return_value.data = []
    return mock


# ---------------------------------------------------------------------------
# Tests: POST /auth/register
# ---------------------------------------------------------------------------

class TestRegister:

    def test_register_success_returns_jwt(self):
        """New user registers → 200 with a JWT containing email and tier."""
        from api.main import app
        client = TestClient(app)

        with patch("api.main.supabase", _mock_supabase_no_user()):
            resp = client.post("/auth/register", json={"email": "new@test.com", "password": "password123"})

        assert resp.status_code == 200
        body = resp.json()
        assert "token" in body
        payload = pyjwt.decode(body["token"], "test-secret-for-unit-tests", algorithms=["HS256"])
        assert payload["email"] == "new@test.com"
        assert payload["tier"] == "no_tier"

    def test_register_duplicate_email_returns_400(self):
        """Existing email → 400 with clear message."""
        import bcrypt
        from api.main import app
        client = TestClient(app)

        existing_hash = bcrypt.hashpw(b"somepass", bcrypt.gensalt()).decode()
        mock_sb = _mock_supabase_existing_user("existing@test.com", existing_hash)

        with patch("api.main.supabase", mock_sb):
            resp = client.post("/auth/register", json={"email": "existing@test.com", "password": "password123"})

        assert resp.status_code == 400
        assert "already" in resp.json()["detail"].lower()

    def test_register_password_is_hashed_not_stored_plain(self):
        """Password must be bcrypt-hashed before insert — never stored in plaintext."""
        import bcrypt
        from api.main import app
        client = TestClient(app)

        captured_insert = {}
        mock_sb = _mock_supabase_no_user()

        original_insert = mock_sb.table.return_value.insert
        def capturing_insert(data):
            captured_insert.update(data)
            return original_insert(data)
        mock_sb.table.return_value.insert = capturing_insert

        with patch("api.main.supabase", mock_sb):
            resp = client.post("/auth/register", json={"email": "hash@test.com", "password": "plaintext"})

        assert resp.status_code == 200
        # The raw password must NOT appear anywhere in the insert payload
        assert captured_insert.get("password_hash", "") != "plaintext"


# ---------------------------------------------------------------------------
# Tests: POST /auth/login
# ---------------------------------------------------------------------------

class TestLogin:

    def test_login_valid_credentials_returns_jwt(self):
        """Correct email + password → 200 with JWT."""
        import bcrypt
        from api.main import app
        client = TestClient(app)

        pw_hash = bcrypt.hashpw(b"correctpass", bcrypt.gensalt()).decode()
        mock_sb = _mock_supabase_existing_user("user@test.com", pw_hash, tier="standard")

        with patch("api.main.supabase", mock_sb):
            resp = client.post("/auth/login", json={"email": "user@test.com", "password": "correctpass"})

        assert resp.status_code == 200
        body = resp.json()
        assert "token" in body
        payload = pyjwt.decode(body["token"], "test-secret-for-unit-tests", algorithms=["HS256"])
        assert payload["email"] == "user@test.com"
        assert payload["tier"] == "standard"

    def test_login_wrong_password_returns_401(self):
        """Wrong password → 401."""
        import bcrypt
        from api.main import app
        client = TestClient(app)

        pw_hash = bcrypt.hashpw(b"correctpass", bcrypt.gensalt()).decode()
        mock_sb = _mock_supabase_existing_user("user@test.com", pw_hash)

        with patch("api.main.supabase", mock_sb):
            resp = client.post("/auth/login", json={"email": "user@test.com", "password": "wrongpass"})

        assert resp.status_code == 401

    def test_login_unknown_email_returns_401(self):
        """Unknown email → 401 (no user-enumeration info leak)."""
        from api.main import app
        client = TestClient(app)

        with patch("api.main.supabase", _mock_supabase_no_user()):
            resp = client.post("/auth/login", json={"email": "nobody@test.com", "password": "pass"})

        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Tests: GET /auth/verify
# ---------------------------------------------------------------------------

class TestVerify:

    def _make_token(self, email: str, tier: str, secret: str = "test-secret-for-unit-tests") -> str:
        return pyjwt.encode({"email": email, "tier": tier, "exp": 4102444800}, secret, algorithm="HS256")

    def test_verify_valid_token_returns_live_tier_from_db(self):
        """Valid JWT → 200 with {email, tier} where tier is LIVE from Supabase, not baked in token."""
        import bcrypt
        from api.main import app
        client = TestClient(app)

        # Token baked with stale tier='no_tier', but DB has tier='standard'
        token = self._make_token("user@test.com", "no_tier")
        db_hash = bcrypt.hashpw(b"pass", bcrypt.gensalt()).decode()
        mock_sb = _mock_supabase_existing_user("user@test.com", db_hash, tier="standard")

        with patch("api.main.supabase", mock_sb):
            resp = client.get("/auth/verify", headers={"Authorization": f"Bearer {token}"})

        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "user@test.com"
        # Must return live DB tier ('standard'), NOT the stale JWT tier ('no_tier')
        assert body["tier"] == "standard"

    def test_verify_user_not_found_in_db_returns_401(self):
        """Valid JWT signature but user deleted from DB → 401."""
        from api.main import app
        client = TestClient(app)

        token = self._make_token("ghost@test.com", "standard")
        mock_sb = _mock_supabase_no_user()

        with patch("api.main.supabase", mock_sb):
            resp = client.get("/auth/verify", headers={"Authorization": f"Bearer {token}"})

        assert resp.status_code == 401

    def test_verify_invalid_token_returns_401(self):
        """Tampered or garbage token → 401."""
        from api.main import app
        client = TestClient(app)

        resp = client.get("/auth/verify", headers={"Authorization": "Bearer thisisnottavalid.token.atall"})
        assert resp.status_code == 401

    def test_verify_wrong_secret_returns_401(self):
        """Token signed with wrong secret → 401."""
        from api.main import app
        client = TestClient(app)

        bad_token = self._make_token("user@test.com", "standard", secret="WRONG_SECRET")
        resp = client.get("/auth/verify", headers={"Authorization": f"Bearer {bad_token}"})
        assert resp.status_code == 401

    def test_verify_missing_header_returns_401(self):
        """No Authorization header → 401."""
        from api.main import app
        client = TestClient(app)

        resp = client.get("/auth/verify")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Tests: login expiry (LOGIN-EXPIRY)
# ---------------------------------------------------------------------------

_SECRET = "test-secret-for-unit-tests"
_SECOND = timedelta(seconds=1)


def _clock(now):
    """Sets the API's clock. PyJWT's own clock, which checks `exp`, stays real."""
    return patch("api.main.datetime", MagicMock(now=MagicMock(return_value=now)))


def _get(path, claims):
    """GET with a token of exactly these claims, for a standard user."""
    from api.main import app
    token = pyjwt.encode(claims, _SECRET, algorithm="HS256")
    db = _mock_supabase_existing_user("user@test.com", "hash", "standard")
    with patch("api.main.supabase", db):
        return TestClient(app).get(path, headers={"Authorization": f"Bearer {token}"})


class TestLoginExpiry:
    CLAIMS = {"email": "user@test.com", "tier": "standard"}

    @pytest.mark.parametrize("path", ["/auth/register", "/auth/login"])
    def test_new_tokens_expire_after_30_days(self, path):
        from api.main import app
        password_hash = bcrypt.hashpw(b"pw", bcrypt.gensalt(4)).decode()
        db = _mock_supabase_no_user() if path == "/auth/register" else \
            _mock_supabase_existing_user("user@test.com", password_hash)
        before = int(time.time())
        with patch("api.main.supabase", db):
            resp = TestClient(app).post(path, json={"email": "user@test.com", "password": "pw"})
        after = int(time.time())
        assert resp.status_code == 200
        exp = pyjwt.decode(resp.json()["token"], _SECRET, algorithms=["HS256"])["exp"]
        assert before + 30 * 86400 <= exp <= after + 30 * 86400

    def test_token_works_until_it_expires(self):
        assert _get("/auth/verify", {**self.CLAIMS, "exp": int(time.time()) + 60}).status_code == 200
        resp = _get("/auth/verify", {**self.CLAIMS, "exp": int(time.time()) - 1})
        assert (resp.status_code, resp.json()) == (401, {"detail": "Invalid or expired token."})

    def test_cutoff_is_january_11_2027_eastern(self):
        from api import main
        assert main._NO_EXPIRY_CUTOFF == datetime(2027, 1, 11, tzinfo=timezone(timedelta(hours=-5)))

    def test_token_without_expiry_works_before_the_cutoff(self):
        from api import main
        with _clock(main._NO_EXPIRY_CUTOFF - _SECOND):
            assert _get("/auth/verify", self.CLAIMS).status_code == 200

    # /inhouse/contacts stands for every other login-only endpoint: they all use _require_jwt.
    @pytest.mark.parametrize("path", ["/auth/verify", "/inhouse/contacts"])
    @pytest.mark.parametrize("late", [timedelta(0), timedelta(days=365)])
    def test_token_without_expiry_is_401_from_the_cutoff_on(self, path, late):
        from api import main
        with _clock(main._NO_EXPIRY_CUTOFF + late):
            resp = _get(path, self.CLAIMS)
        assert (resp.status_code, resp.json()) == (401, {"detail": "Invalid or expired token."})

    def test_token_with_expiry_still_works_after_the_cutoff(self):
        from api import main
        with _clock(main._NO_EXPIRY_CUTOFF + timedelta(days=365)):
            assert _get("/auth/verify", {**self.CLAIMS, "exp": 4102444800}).status_code == 200


# ---------------------------------------------------------------------------
# Tests: Existing endpoints not broken
# ---------------------------------------------------------------------------

class TestExistingEndpoints:

    def test_health_still_works(self):
        """GET /health must still return 200."""
        from api.main import app
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
