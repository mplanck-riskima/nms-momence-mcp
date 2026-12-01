"""Shared Momence OAuth helpers used by both server.py and auth_setup.py."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import set_key

PROJECT_DIR = Path(__file__).resolve().parent
# MOMENCE_ENV_FILE lets you run several accounts side by side: each server
# registration points at its own credentials file. Defaults to <project>/.env.
_env_override = os.environ.get("MOMENCE_ENV_FILE", "").strip()
ENV_PATH = Path(_env_override).expanduser().resolve() if _env_override else PROJECT_DIR / ".env"
DEFAULT_BASE_URL = "https://api.momence.com/api/v2"


def base_url() -> str:
    return os.environ.get("MOMENCE_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def token_url() -> str:
    return f"{base_url()}/auth/token"


class MomenceAuthError(RuntimeError):
    """Raised when Momence rejects a token request."""


def describe_error_response(resp: httpx.Response) -> str:
    """Build a readable message from a Momence error response."""
    detail: str
    try:
        body = resp.json()
    except ValueError:
        detail = (resp.text or "").strip()[:500] or "<empty body>"
    else:
        if isinstance(body, dict):
            parts = []
            for key in ("type", "error", "message", "error_description", "errors"):
                if body.get(key):
                    parts.append(f"{key}={body[key]}")
            detail = "; ".join(parts) if parts else str(body)[:500]
        else:
            detail = str(body)[:500]
    return f"HTTP {resp.status_code} {resp.reason_phrase}: {detail}"


def request_token(
    client: httpx.Client | None,
    client_id: str,
    client_secret: str,
    form: dict[str, str],
) -> dict[str, Any]:
    """Synchronous token request (used by the CLI helper)."""
    own_client = client is None
    client = client or httpx.Client(timeout=30)
    try:
        resp = client.post(
            token_url(),
            data=form,
            auth=(client_id, client_secret),
            headers={"Accept": "application/json"},
        )
    finally:
        if own_client:
            client.close()
    if resp.status_code >= 400:
        raise MomenceAuthError(describe_error_response(resp))
    return normalize_token_response(resp.json())


async def arequest_token(
    client: httpx.AsyncClient,
    client_id: str,
    client_secret: str,
    form: dict[str, str],
) -> dict[str, Any]:
    """Async token request (used by the MCP server)."""
    resp = await client.post(
        token_url(),
        data=form,
        auth=(client_id, client_secret),
        headers={"Accept": "application/json"},
    )
    if resp.status_code >= 400:
        raise MomenceAuthError(describe_error_response(resp))
    return normalize_token_response(resp.json())


def normalize_token_response(body: dict[str, Any]) -> dict[str, Any]:
    """Momence returns both camelCase and snake_case keys; normalise them."""
    access = body.get("access_token") or body.get("accessToken")
    refresh = body.get("refresh_token") or body.get("refreshToken")
    if not access:
        raise MomenceAuthError(f"Token response did not contain an access token: {list(body)}")
    return {
        "access_token": access,
        "refresh_token": refresh,
        "access_token_expires_at": body.get("accessTokenExpiresAt"),
        "refresh_token_expires_at": body.get("refreshTokenExpiresAt"),
    }


def parse_expiry(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def persist_tokens(tokens: dict[str, Any], env_path: Path = ENV_PATH) -> None:
    """Write token values into .env (creating it if needed) and os.environ."""
    env_path.touch(exist_ok=True)
    mapping = {
        "MOMENCE_ACCESS_TOKEN": tokens.get("access_token"),
        "MOMENCE_ACCESS_TOKEN_EXPIRES_AT": tokens.get("access_token_expires_at"),
        "MOMENCE_REFRESH_TOKEN": tokens.get("refresh_token"),
    }
    for key, value in mapping.items():
        if value:
            set_key(str(env_path), key, value, quote_mode="never")
            os.environ[key] = value
