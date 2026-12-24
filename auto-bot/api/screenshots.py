# api/screenshots.py
#
# The optional screenshot on a bug report (POST /bugs), kept in the private
# bucket "bug-screenshots" as <user_id>/<random id>.jpg.
#
# Never log a picture or a storage error message, and never make a link to a
# picture. Log ids and exception types only.

import base64
import uuid
from typing import Any, Optional

BUCKET = "bug-screenshots"
MAX_BYTES = 3 * 1024 * 1024  # the bucket's own limit
_MAX_BASE64 = MAX_BYTES // 3 * 4  # exact: MAX_BYTES divides by 3
_LIST_PAGE = 100

# Start-of-frame markers: every C0-CF except C4, C8 and CC.
_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def _is_jpeg(data: bytes) -> bool:
    """
    Walk the JPEG header: start marker, whole segments, a frame with a size,
    then the scan and an end marker. Does not decode the pixels.
    """
    if data[:2] != b"\xff\xd8":
        return False
    pos, framed = 2, False
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:  # padding
            pos += 1
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        end = pos + 2 + length
        if marker < 0xC0 or 0xD0 <= marker <= 0xD9 or length < 2 or end > len(data):
            return False
        if marker == 0xDA:
            return framed and data.find(b"\xff\xd9", end) != -1
        if marker in _FRAMES:
            # precision (1), height (2), width (2), components (1)
            if length < 8 or not any(data[pos + 5:pos + 7]) or not any(data[pos + 7:pos + 9]):
                return False
            framed = True
        pos = end
    return False


def _decode(encoded: Any) -> Optional[bytes]:
    """The JPEG's bytes, or None if it is not base64, not a JPEG or too big."""
    if not isinstance(encoded, str) or len(encoded) > _MAX_BASE64:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    return data if _is_jpeg(data) else None


def save(supabase, user_id: str, encoded: Any) -> Optional[str]:
    """Store the picture and return its path, or None. Never raises."""
    data = _decode(encoded)
    if data is None:
        print(f"[bugs] screenshot refused for user {user_id}", flush=True)
        return None
    path = f"{user_id}/{uuid.uuid4()}.jpg"
    try:
        supabase.storage.from_(BUCKET).upload(path, data, {"content-type": "image/jpeg"})
    except Exception as e:
        print(f"[bugs] screenshot upload failed for user {user_id}: {type(e).__name__}", flush=True)
        return None
    return path


def discard(supabase, path: str) -> None:
    """Remove a picture whose report was not saved. Never raises."""
    try:
        supabase.storage.from_(BUCKET).remove([path])
    except Exception as e:
        print(f"[bugs] screenshot {path} left behind: {type(e).__name__}", flush=True)


def delete_all(supabase, user_id: str) -> None:
    """Remove every picture of this user, or raise."""
    bucket = supabase.storage.from_(BUCKET)
    while True:
        files = bucket.list(user_id, {"limit": _LIST_PAGE})
        if not files:
            return
        # Storage answers 200 with an empty list when it removed nothing.
        if not bucket.remove([f"{user_id}/{f['name']}" for f in files]):
            raise RuntimeError("nothing removed")
