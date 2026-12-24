# api/inhouse.py
#
# In-house accounts (users.in_house = true): what they are entitled to, and the
# contact list only they can read. main.py owns the endpoints and the sign-in.
#
# Rules this file must keep:
#   - users.in_house is set by hand in the database. Nothing here or in main.py
#     writes it.
#   - Never log a contact. Log exception type names only: a JSON or decoding
#     error carries the file's text.
#   - The contacts live in a secret file on the server, never in this repo.

import json
import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

# api/ has no __init__.py (see CLAUDE.md): same two-way import as main.py.
try:  # pragma: no cover - import shim
    from . import usage_config
except ImportError:  # pragma: no cover - import shim
    import usage_config  # type: ignore

# The plan whose allowance an in-house account gets when it pays for none.
IN_HOUSE_PLAN = "standard"

DEFAULT_CONTACTS_FILE = "/etc/secrets/inhouse_contacts.json"
CONTACT_GROUPS = ("insurance", "wholesale")


def is_in_house(user: Dict[str, Any]) -> bool:
    """Only a real true from the users row counts. Missing or null is no."""
    return user.get("in_house") is True


def plan_allowance(user: Dict[str, Any]) -> Optional[int]:
    """
    The paid-plan check: the monthly scrub allowance for a users row that was
    read with `tier` and `in_house`, or None when it has no paid access.

    An in-house account keeps its own plan's allowance if it has one.
    """
    allowance = usage_config.tier_allowance(user.get("tier"))
    if allowance is None and is_in_house(user):
        allowance = usage_config.tier_allowance(IN_HOUSE_PLAN)
    return allowance


def contacts() -> Dict[str, List[Any]]:
    """
    The contact lists from the secret file, read on every call.

    A missing file or a missing group is an empty list. A file that is there
    but broken is a 503, so a typo in it does not look like "no contacts".
    """
    path = os.environ.get("INHOUSE_CONTACTS_FILE", "").strip() or DEFAULT_CONTACTS_FILE
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        groups = {name: data.get(name, []) for name in CONTACT_GROUPS}
        if not all(isinstance(group, list) for group in groups.values()):
            raise TypeError
        # NaN and broken characters load fine but cannot be sent. Fail here.
        json.dumps(groups, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return groups
    except FileNotFoundError:
        return {name: [] for name in CONTACT_GROUPS}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as e:
        print(f"[inhouse] contacts file is not usable: {type(e).__name__}", flush=True)
        raise HTTPException(status_code=503,
                            detail="Contacts are not available right now.") from None
