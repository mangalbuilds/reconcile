"""Intent-bound operation tokens.

A token is ``<client_key>:<hmac>`` where the HMAC covers the client key and the
canonical intent. Reusing a client key with a different payload produces a
different signature and is rejected as a conflict.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets


class TokenError(ValueError):
    pass


class IntentConflict(TokenError):
    pass


def new_secret() -> str:
    return secrets.token_hex(32)


def _signature(secret: str, client_key: str, canonical_json: str) -> str:
    msg = f"{client_key}|{canonical_json}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def make_token(secret: str, client_key: str, canonical_json: str) -> str:
    if not client_key or ":" in client_key:
        raise TokenError("client_key must be non-empty and must not contain ':'")
    return f"{client_key}:{_signature(secret, client_key, canonical_json)}"


def parse_token(token: str) -> tuple[str, str]:
    if ":" not in token:
        raise TokenError("malformed token")
    client_key, signature = token.split(":", 1)
    if not client_key or not signature:
        raise TokenError("malformed token")
    return client_key, signature


def verify_token(secret: str, token: str, canonical_json: str) -> str:
    client_key, signature = parse_token(token)
    expected = _signature(secret, client_key, canonical_json)
    if not hmac.compare_digest(signature, expected):
        raise IntentConflict(
            "operation token does not match the supplied intent (conflicting payload)"
        )
    return client_key
