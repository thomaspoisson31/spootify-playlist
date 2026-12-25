"""Gestion légère de session par cookie signé (HMAC-SHA256) lié à l'identifiant Spotify."""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Optional

from fastapi import Request, Response

from app.config import get_settings

SESSION_COOKIE_NAME = "spootify_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 90  # 90 jours


def _signing_key() -> bytes:
    settings = get_settings()
    secret = (
        getattr(settings, "session_secret", "")
        or settings.spotify_client_secret
        or "spootify-local-dev-secret"
    )
    return hashlib.sha256(f"spootify-session:{secret}".encode("utf-8")).digest()


def sign_user_id(user_id: str) -> str:
    payload = base64.urlsafe_b64encode(user_id.encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_key(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: Optional[str]) -> Optional[str]:
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_signing_key(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = payload + "=" * (-len(payload) % 4)
        user_id = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").strip()
        return user_id or None
    except Exception:
        return None


def get_request_user_id(request: Request) -> Optional[str]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return verify_session_token(token)


def set_session_cookie(response: Response, user_id: str, request: Request) -> None:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").lower()
    is_https = request.url.scheme == "https" or forwarded_proto == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=sign_user_id(user_id),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
