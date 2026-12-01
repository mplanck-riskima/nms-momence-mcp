"""One-time Momence login helper.

Prompts for the API client credentials and a staff login, exchanges them for
OAuth tokens via `POST /api/v2/auth/token` (grant_type=password, HTTP Basic
client auth) and writes MOMENCE_CLIENT_ID, MOMENCE_CLIENT_SECRET,
MOMENCE_ACCESS_TOKEN and MOMENCE_REFRESH_TOKEN into .env.

The staff username/password are only used for this one exchange and are never
written to disk.

Usage:
    uv run auth_setup.py
"""

from __future__ import annotations

import getpass
import os
import sys

from dotenv import load_dotenv, set_key

from momence_auth import ENV_PATH, MomenceAuthError, persist_tokens, request_token


def ask(label: str, current: str | None, secret: bool = False) -> str:
    if current:
        shown = "already set" if secret else current
        prompt = f"{label} [{shown} - press Enter to keep]: "
    else:
        prompt = f"{label}: "
    reader = getpass.getpass if secret else input
    value = reader(prompt).strip()
    return value or (current or "")


def main() -> int:
    load_dotenv(ENV_PATH)
    print("Momence MCP - authentication setup")
    print(f"Credentials will be saved to {ENV_PATH}\n")

    client_id = ask("MOMENCE_CLIENT_ID", os.environ.get("MOMENCE_CLIENT_ID"))
    client_secret = ask(
        "MOMENCE_CLIENT_SECRET", os.environ.get("MOMENCE_CLIENT_SECRET"), secret=True
    )
    username = input("Staff username (email): ").strip()
    password = getpass.getpass("Staff password: ")

    missing = [
        name
        for name, val in (
            ("client id", client_id),
            ("client secret", client_secret),
            ("username", username),
            ("password", password),
        )
        if not val
    ]
    if missing:
        print(f"Error: missing {', '.join(missing)}.", file=sys.stderr)
        return 1

    print("\nRequesting tokens from Momence...")
    try:
        tokens = request_token(
            None,
            client_id,
            client_secret,
            {"grant_type": "password", "username": username, "password": password},
        )
    except MomenceAuthError as exc:
        print(f"Authentication failed: {exc}", file=sys.stderr)
        print(
            "Check the client id/secret and the staff login, and that the staff user "
            "has API access in Momence.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # network errors etc.
        print(f"Could not reach Momence: {exc}", file=sys.stderr)
        return 1

    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), "MOMENCE_CLIENT_ID", client_id, quote_mode="never")
    set_key(str(ENV_PATH), "MOMENCE_CLIENT_SECRET", client_secret, quote_mode="never")
    persist_tokens(tokens)
    try:
        os.chmod(ENV_PATH, 0o600)
    except OSError:
        pass

    print("Success! Tokens saved.")
    if tokens.get("refresh_token_expires_at"):
        print(f"Refresh token valid until {tokens['refresh_token_expires_at']}.")
    print("The MCP server will refresh the access token automatically.")
    return 0


if __name__ == "__main__":
    if not sys.stdin.isatty():
        print(
            "auth_setup.py needs an interactive terminal (it prompts for a password).\n"
            "Open a normal terminal window, cd into this folder, and run: uv run auth_setup.py",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print(
            "\nCancelled - no changes were saved.\n"
            "If you didn't cancel, this needs an interactive terminal: open a normal terminal "
            "window, cd into this folder, and run: uv run auth_setup.py",
            file=sys.stderr,
        )
        raise SystemExit(1)
