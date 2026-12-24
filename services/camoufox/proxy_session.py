"""Exit tokens: the `{session}` value of a proxy URL (exits.py).

Providers that keep an IP per session take an id of about 6 to 10 alphanumerics.
Until 2026-10-03 tokens here were twelve characters, and a gate chose an exit on one
network while the form, seconds later on the same token, left from another. New ones
are 10 characters; any other caller-supplied token (an old pin, or one carrying `_`
or `-` that would be spliced into the credentials as extra options) maps onto a valid
id, always the same one, so "same token, same session" still holds.

The form does not trust the token alone: a gate-chosen exit is verified by IP again
before the form touches the target (form_flow, `expect_ip`).
"""
from __future__ import annotations

import hashlib
import re
import secrets

_VALID_ID = re.compile(r"^[A-Za-z0-9]{6,10}$")


def new_token() -> str:
    """A fresh token, already a valid session id (10 characters)."""
    return secrets.token_hex(5)


def session_id(token: str) -> str:
    """The session id for a token: itself when valid, else a stable 10-character
    digest of it (never the raw token: it may carry option syntax)."""
    token = str(token)
    if _VALID_ID.match(token):
        return token
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:10]
