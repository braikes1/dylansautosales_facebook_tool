# api/test_screenshots.py
# The optional screenshot on POST /bugs, and its removal with the account.
# Fake database and fake storage; the last tests use the real storage client
# with the network replaced.
# Run from repo root: python -m pytest api/test_screenshots.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import base64
import json
import re
from types import SimpleNamespace

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient
from supabase import create_client

from api import main, screenshots

EMAIL = "pat@test.com"
USER = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
PATH_RE = re.compile(rf"{USER}/[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}\.jpg")
OLD_BODY = {"description": "crash on save", "category": "crash", "app_version": "1.2.3"}
OLD_ROW = {"user_id": USER, **OLD_BODY}

# A real 2x2 gray JPEG.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVlZF9VXVtqeJmBanGQ"
    "c1tdhbWGkJ6jq62rZ4C8ybqmx5moq6T/wAALCAACAAIBAREA/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcI"
    "CQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcY"
    "GRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKj"
    "pKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/9oACAEBAAA/ACv/"
    "2Q==")


def b64(data):
    return base64.b64encode(data).decode()


def jpeg_of(size):
    """JPEG with comment segments added after the start marker, `size` bytes long."""
    extra, fill = size - len(JPEG), b""
    while extra:
        n = min(extra, 65537)
        if 0 < extra - n < 4:
            n -= 4
        fill += b"\xff\xfe" + (n - 2).to_bytes(2, "big") + b"x" * (n - 4)
        extra -= n
    return JPEG[:2] + fill + JPEG[2:]


class FakeBucket:
    """Keeps files by path. Lists at most `limit`, like the real one."""

    def __init__(self):
        self.files, self.fail, self.calls = {}, set(), []

    def _call(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise RuntimeError(f"storage is down for {EMAIL}")

    def upload(self, path, data, options):
        self._call("upload")
        assert path not in self.files
        self.files[path] = (data, dict(options))

    def list(self, folder, options):
        self._call("list")
        names = [p.split("/", 1)[1] for p in self.files if p.startswith(folder + "/")]
        return [{"name": n} for n in names[:options["limit"]]]

    def remove(self, paths):
        self._call("remove")
        return [{"name": p} for p in paths if self.files.pop(p, None)]


class FakeDB:
    def __init__(self):
        self.bucket = FakeBucket()
        self.rows, self.fail_insert = [], False
        self.storage = SimpleNamespace(from_=self._from)

    def _from(self, name):
        assert name == "bug-screenshots"
        return self.bucket

    def table(self, name):
        db = self

        class Query:
            def select(self, _cols):
                return self

            def eq(self, _col, _value):
                return self

            def insert(self, row):
                self.row = row
                return self

            def execute(self):
                if name == "users":
                    return SimpleNamespace(data=[{"id": USER}])
                assert name == "bug_reports"
                if db.fail_insert:
                    raise RuntimeError("insert failed")
                db.rows.append(self.row)
                return SimpleNamespace(data=[{"id": "b1", "status": "open", **self.row}])

        return Query()


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(main, "supabase", fake)
    return fake


def _post(body, headers=None):
    if headers is None:
        token = pyjwt.encode({"email": EMAIL, "tier": "no_tier", "exp": 4102444800}, main._JWT_SECRET, algorithm="HS256")
        headers = {"Authorization": f"Bearer {token}"}
    return TestClient(main.app, raise_server_exceptions=False).post("/bugs", json=body, headers=headers)


# ── a good picture ───────────────────────────────────────────────────────────

def test_good_screenshot_is_stored_and_its_path_saved(db):
    resp = _post({**OLD_BODY, "screenshot": b64(JPEG)})
    assert resp.status_code == 200
    [(path, (data, options))] = db.bucket.files.items()
    assert PATH_RE.fullmatch(path)
    assert data == JPEG
    assert options == {"content-type": "image/jpeg"}
    assert db.rows == [{**OLD_ROW, "screenshot_path": path}]
    assert resp.json() == {"bug_report": {"id": "b1", "status": "open", **db.rows[0]},
                           "screenshot_saved": True}


def test_each_picture_gets_its_own_name(db):
    for _ in range(3):
        assert _post({**OLD_BODY, "screenshot": b64(JPEG)}).json()["screenshot_saved"] is True
    assert len(db.bucket.files) == 3


def test_the_body_cannot_choose_the_folder_or_the_path(db):
    _post({**OLD_BODY, "screenshot": b64(JPEG), "user_id": OTHER, "screenshot_path": f"{OTHER}/x.jpg"})
    [path] = db.bucket.files
    assert PATH_RE.fullmatch(path)
    assert db.rows[0]["screenshot_path"] == path


def test_exactly_3_mb_is_allowed(db):
    picture = jpeg_of(3 * 1024 * 1024)
    assert len(picture) == 3145728
    assert _post({**OLD_BODY, "screenshot": b64(picture)}).json()["screenshot_saved"] is True


def test_a_progressive_jpeg_is_allowed(db):
    picture = JPEG.replace(b"\xff\xc0", b"\xff\xc2")
    assert _post({**OLD_BODY, "screenshot": b64(picture)}).json()["screenshot_saved"] is True


# ── no picture: exactly as before ────────────────────────────────────────────

@pytest.mark.parametrize("extra", [{}, {"screenshot": None}], ids=["absent", "null"])
def test_no_screenshot_is_unchanged(db, extra):
    resp = _post({**OLD_BODY, **extra})
    assert resp.status_code == 200
    assert resp.json() == {"bug_report": {"id": "b1", "status": "open", **OLD_ROW}}
    assert db.rows == [OLD_ROW]
    assert db.bucket.calls == []


# ── bad pictures: the report is still saved ──────────────────────────────────

SOI, EOI = b"\xff\xd8", b"\xff\xd9"
_frame = JPEG.index(b"\xff\xc0")
_scan = JPEG.index(b"\xff\xda")
BAD = {
    "empty": "",
    "not base64": "not base64!",
    "bad padding": b64(JPEG)[:-1],
    "data uri": "data:image/jpeg;base64," + b64(JPEG),
    "not ascii": "\u00e9" * 8,
    "number": 5,
    "true": True,
    "list": [b64(JPEG)],
    "object": {"data": b64(JPEG)},
    "png": b64(b"\x89PNG\r\n\x1a\n" + b"\0" * 64),
    "html": b64(b"<html><script>alert(1)</script></html>"),
    "jpeg start only": b64(b"\xff\xd8\xff\xe0" + b"<script>" * 20),
    "start and end only": b64(SOI + EOI),
    "no start": b64(JPEG[2:]),
    "cut in the header": b64(JPEG[:_frame + 6]),
    "cut before the end marker": b64(JPEG[:-2]),
    "cut, with a whole thumbnail inside": b64(
        SOI + b"\xff\xe1" + (len(JPEG) + 2).to_bytes(2, "big") + JPEG + JPEG[2:-2]),
    "line breaks": base64.encodebytes(JPEG).decode(),
    "no frame": b64(SOI + JPEG[_scan:]),
    "zero width": b64(JPEG[:_frame + 7] + b"\0\0" + JPEG[_frame + 9:]),
    "zero height": b64(JPEG[:_frame + 5] + b"\0\0" + JPEG[_frame + 7:]),
    "one byte too big": b64(jpeg_of(3 * 1024 * 1024 + 1)),
}


@pytest.mark.parametrize("name", BAD)
def test_bad_screenshot_still_saves_the_report(db, name):
    resp = _post({**OLD_BODY, "screenshot": BAD[name]})
    assert resp.status_code == 200
    assert resp.json() == {"bug_report": {"id": "b1", "status": "open", **OLD_ROW},
                           "screenshot_saved": False}
    assert db.rows == [OLD_ROW]
    assert db.bucket.calls == []


def test_too_big_is_refused_before_decoding(db, monkeypatch):
    calls = []
    monkeypatch.setattr(screenshots, "base64", SimpleNamespace(b64decode=lambda *a, **k: calls.append(1)))
    resp = _post({**OLD_BODY, "screenshot": "A" * (4 * 1024 * 1024 + 4)})
    assert resp.json()["screenshot_saved"] is False
    assert calls == []


def test_failed_upload_still_saves_the_report(db):
    db.bucket.fail.add("upload")
    resp = _post({**OLD_BODY, "screenshot": b64(JPEG)})
    assert resp.status_code == 200
    assert resp.json()["screenshot_saved"] is False
    assert db.rows == [OLD_ROW]


# ── no report, no picture ────────────────────────────────────────────────────

def test_not_signed_in_stores_nothing(db):
    assert _post({**OLD_BODY, "screenshot": b64(JPEG)}, headers={}).status_code == 401
    assert (db.rows, db.bucket.calls) == ([], [])


@pytest.mark.parametrize("fail", [set(), {"remove"}], ids=["removed", "remove fails"])
def test_a_report_that_is_not_saved_leaves_no_picture(db, fail):
    db.fail_insert, db.bucket.fail = True, fail
    assert _post({**OLD_BODY, "screenshot": b64(JPEG)}).status_code == 500
    assert db.bucket.calls == ["upload", "remove"]
    assert bool(db.bucket.files) == bool(fail)


# ── privacy ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("case", ["saved", "refused", "upload fails", "insert fails"])
def test_never_logs_the_picture_and_never_returns_a_link(db, case, capfd, caplog):
    caplog.set_level("DEBUG")
    sent = b64(JPEG)
    if case == "refused":
        sent = b64(JPEG[:-2])
    if case == "upload fails":
        db.bucket.fail.add("upload")
    if case == "insert fails":
        db.fail_insert = True
        db.bucket.fail.add("remove")
    resp = _post({**OLD_BODY, "screenshot": sent})
    logs = "".join(capfd.readouterr()) + caplog.text
    for text in (logs, resp.text):
        assert sent[:40] not in text
        assert "signed" not in text and "/object/" not in text
    assert "http" not in resp.text
    assert EMAIL not in logs
    if case != "saved":
        assert "[bugs]" in logs
    assert sent[:40] not in repr(main.BugReportBody(**OLD_BODY, screenshot=sent))


# ── deleting every picture of a user ─────────────────────────────────────────

def test_delete_all_takes_every_page_and_only_this_user(db):
    db.bucket.files = {f"{USER}/{i}.jpg": 1 for i in range(250)}
    db.bucket.files[f"{OTHER}/a.jpg"] = 1
    screenshots.delete_all(db, USER)
    assert list(db.bucket.files) == [f"{OTHER}/a.jpg"]


def test_delete_all_with_no_pictures(db):
    screenshots.delete_all(db, USER)
    assert db.bucket.calls == ["list"]


def test_delete_all_raises_instead_of_looping_when_nothing_is_removed(db, monkeypatch):
    db.bucket.files = {f"{USER}/a.jpg": 1}
    monkeypatch.setattr(db.bucket, "remove", lambda paths: [])
    with pytest.raises(RuntimeError):
        screenshots.delete_all(db, USER)


# ── the real storage client, no network ──────────────────────────────────────

@pytest.fixture
def wire(monkeypatch):
    sent, answers = [], []

    def send(self, request, **kwargs):
        sent.append((request.method, str(request.url), request.headers, request.read()))
        status, body = answers.pop(0)
        return httpx.Response(status, json=body, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    real = create_client("https://fake.supabase.co", "fake-service-key")
    return SimpleNamespace(client=real, sent=sent, answers=answers)


BASE = "https://fake.supabase.co/storage/v1/object"


def test_real_client_upload(wire):
    wire.answers.append((200, {"Key": "k", "Id": "i"}))
    path = screenshots.save(wire.client, USER, b64(JPEG))
    [(method, url, headers, body)] = wire.sent
    assert (method, url) == ("POST", f"{BASE}/bug-screenshots/{path}")
    assert headers["x-upsert"] == "false"
    assert b"Content-Type: image/jpeg" in body and JPEG in body


def test_real_client_refusal_is_not_saved(wire):
    wire.answers.append((400, {"statusCode": "413", "error": "Payload too large", "message": "too big"}))
    assert screenshots.save(wire.client, USER, b64(JPEG)) is None


def test_real_client_delete_all(wire):
    wire.answers += [(200, [{"name": "a.jpg"}, {"name": "b.jpg"}]), (200, [{"name": "x"}]), (200, [])]
    screenshots.delete_all(wire.client, USER)
    calls = [(m, u, json.loads(b)) for m, u, _, b in wire.sent]
    assert [c[:2] for c in calls] == [("POST", f"{BASE}/list/bug-screenshots"),
                                      ("DELETE", f"{BASE}/bug-screenshots"),
                                      ("POST", f"{BASE}/list/bug-screenshots")]
    assert calls[0][2]["prefix"] == USER and calls[0][2]["limit"] == 100
    assert calls[1][2] == {"prefixes": [f"{USER}/a.jpg", f"{USER}/b.jpg"]}
