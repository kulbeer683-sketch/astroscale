#!/usr/bin/env python3
"""Connect a YouTube channel to Autopilot YouTuber.

Generic one-command setup that works for ANY YouTube channel — no channel
name or user-specific data is hardcoded anywhere in this repo. The channel
is identified at runtime only, from the YouTube Data API response after
the user signs in with their own Google account.

Usage:
    python scripts/connect_channel.py            # interactive OAuth connect
    python scripts/connect_channel.py --check    # verify saved credentials

Connect flow:
    1. Reads the OAuth client id/secret from the environment
       (YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET), from a base64
       client_secret.json (YOUTUBE_CLIENT_SECRETS_JSON), or from a
       client_secret.json / credentials.json file you point it at.
    2. Runs the OAuth flow (local server on port 8080, console fallback).
    3. Saves token.json locally (git-ignored — never commit it).
    4. Verifies the connection with channels.list(mine=true) and prints
       the channel name, id and subscriber count returned by the API.
    5. Prints the exact GitHub Secrets to copy-paste, with a warning
       never to share them publicly.

Check flow:
    Builds credentials from YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET /
    YOUTUBE_REFRESH_TOKEN, from YOUTUBE_TOKEN_JSON (base64 of token.json),
    or from a local token.json, then calls channels.list(mine=true).
    Exits 0 on success, 1 on any failure.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# ---------------------------------------------------------------------------
# Shared contracts (used when available; environment fallback otherwise).
# config.settings / src.utils are built by sibling work and may not exist
# yet — every import here is guarded so this script still works standalone.
# ---------------------------------------------------------------------------
try:
    from config.settings import load_settings
except Exception:  # noqa: BLE001 - contract module not present yet
    load_settings = None

try:
    from src.utils import mask_secret as _contract_mask_secret
except Exception:  # noqa: BLE001 - contract module not present yet
    _contract_mask_secret = None

try:
    from dotenv import load_dotenv as _load_dotenv
except Exception:  # noqa: BLE001 - python-dotenv not installed
    _load_dotenv = None

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    _GOOGLE_AVAILABLE = True
except Exception:  # noqa: BLE001 - google libs not installed
    Request = None
    Credentials = None
    InstalledAppFlow = None
    build = None
    HttpError = None
    _GOOGLE_AVAILABLE = False

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
ENV_TO_FIELD = {
    "YOUTUBE_CLIENT_ID": "youtube_client_id",
    "YOUTUBE_CLIENT_SECRET": "youtube_client_secret",
    "YOUTUBE_REFRESH_TOKEN": "youtube_refresh_token",
    "YOUTUBE_TOKEN_JSON": "youtube_token_json",
    "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
    "TELEGRAM_CHAT_ID": "telegram_chat_id",
}

_SETTINGS_CACHE = None


# ---------------------------------------------------------------------------
# Environment / settings helpers
# ---------------------------------------------------------------------------
def _load_env_file() -> None:
    """Load .env from the repo root (dotenv when available, else a parser)."""
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        return
    if _load_dotenv is not None:
        _load_dotenv(env_path, override=False)
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _load_settings_cached():
    global _SETTINGS_CACHE
    if _SETTINGS_CACHE is None and load_settings is not None:
        try:
            _SETTINGS_CACHE = load_settings()
        except Exception:  # noqa: BLE001 - settings may be incomplete
            _SETTINGS_CACHE = False
    return _SETTINGS_CACHE or None


def _get_env(name: str) -> str:
    """Read a value from Settings first, then the process environment."""
    settings = _load_settings_cached()
    if settings is not None:
        field = ENV_TO_FIELD.get(name, name.lower())
        value = getattr(settings, field, None)
        if value:
            return str(value)
    return os.environ.get(name, "").strip()


def _mask(value: str) -> str:
    """Mask a secret for log lines (first 4 + ... + last 4)."""
    if _contract_mask_secret is not None:
        try:
            return str(_contract_mask_secret(value))
        except Exception:  # noqa: BLE001 - fall through to local masking
            pass
    value = str(value or "")
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def _require_google() -> None:
    if not _GOOGLE_AVAILABLE:
        print(
            "ERROR: Google API libraries are not installed.\n"
            "Install them first:\n"
            "    pip install -r requirements.txt\n"
            "  (needs google-api-python-client, google-auth-oauthlib, "
            "google-auth-httplib2)",
            file=sys.stderr,
        )
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# YouTube client helpers
# ---------------------------------------------------------------------------
def _decode_client_secrets_json(raw: str) -> dict:
    """Decode a client_secret.json payload (raw JSON or base64 JSON)."""
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return json.loads(base64.b64decode(raw).decode("utf-8"))


def _client_id_secret_from_payload(payload: dict) -> tuple[str, str]:
    section = payload.get("installed") or payload.get("web") or payload
    client_id = str(section.get("client_id", "")).strip()
    client_secret = str(section.get("client_secret", "")).strip()
    if not client_id or not client_secret:
        raise ValueError(
            "client_secret payload has no client_id / client_secret. "
            "Download a fresh OAuth client JSON (Desktop app) from "
            "Google Cloud Console -> APIs & Services -> Credentials."
        )
    return client_id, client_secret


def build_credentials_from_env():
    """Build OAuth credentials from env vars / YOUTUBE_TOKEN_JSON / token.json.

    Returns a google.oauth2.credentials.Credentials object, or None when
    no usable credential material is present.
    """
    _require_google()
    token_json_b64 = _get_env("YOUTUBE_TOKEN_JSON")
    if token_json_b64:
        info = _decode_client_secrets_json(token_json_b64)
        return Credentials.from_authorized_user_info(info, SCOPES)
    client_id = _get_env("YOUTUBE_CLIENT_ID")
    client_secret = _get_env("YOUTUBE_CLIENT_SECRET")
    refresh_token = _get_env("YOUTUBE_REFRESH_TOKEN")
    if client_id and client_secret and refresh_token:
        return Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=TOKEN_URI,
            client_id=client_id,
            client_secret=client_secret,
            scopes=SCOPES,
        )
    token_path = REPO_ROOT / "token.json"
    if token_path.exists():
        return Credentials.from_authorized_user_file(str(token_path), SCOPES)
    return None


def fetch_channel_info(credentials):
    """Call channels.list(mine=true); return the channel resource dict."""
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    service = build("youtube", "v3", credentials=credentials)
    response = (
        service.channels()
        .list(part="snippet,statistics", mine=True)
        .execute()
    )
    items = response.get("items", [])
    if not items:
        raise RuntimeError(
            "YouTube returned no channel for this account. Make sure the "
            "Google account you signed in with owns a YouTube channel."
        )
    return items[0]


def _print_channel_info(channel: dict) -> None:
    snippet = channel.get("snippet", {})
    stats = channel.get("statistics", {})
    title = snippet.get("title", "(unknown title)")
    channel_id = channel.get("id", "(unknown id)")
    subs = stats.get("subscriberCount")
    subs_text = f"{int(subs):,}" if str(subs or "").isdigit() else "hidden"
    print(f"Channel name : {title}")
    print(f"Channel ID   : {channel_id}")
    print(f"Subscribers  : {subs_text}")


# ---------------------------------------------------------------------------
# --check flow
# ---------------------------------------------------------------------------
def cmd_check() -> int:
    """Verify YouTube credentials. Exit 0 on success, 1 on failure."""
    _load_env_file()
    _require_google()
    try:
        credentials = build_credentials_from_env()
    except Exception as exc:  # noqa: BLE001 - report and exit 1
        print(f"ERROR: could not build YouTube credentials: {exc}", file=sys.stderr)
        return 1
    if credentials is None:
        print(
            "ERROR: no YouTube credentials found.\n"
            "Set YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and "
            "YOUTUBE_REFRESH_TOKEN (or YOUTUBE_TOKEN_JSON), or run:\n"
            "    python scripts/connect_channel.py",
            file=sys.stderr,
        )
        return 1
    try:
        channel = fetch_channel_info(credentials)
    except HttpError as exc:
        print(f"ERROR: YouTube API call failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - report and exit 1
        print(f"ERROR: YouTube connection check failed: {exc}", file=sys.stderr)
        return 1
    print("YouTube connection OK.")
    _print_channel_info(channel)
    return 0


# ---------------------------------------------------------------------------
# Interactive connect flow
# ---------------------------------------------------------------------------
def _resolve_client_id_secret() -> tuple[str, str]:
    """Find the OAuth client id/secret from env, base64 JSON, or a file."""
    client_id = _get_env("YOUTUBE_CLIENT_ID")
    client_secret = _get_env("YOUTUBE_CLIENT_SECRET")
    if client_id and client_secret:
        print("Using YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET from environment.")
        return client_id, client_secret

    secrets_json = _get_env("YOUTUBE_CLIENT_SECRETS_JSON")
    if secrets_json:
        print("Using YOUTUBE_CLIENT_SECRETS_JSON from environment.")
        return _client_id_secret_from_payload(_decode_client_secrets_json(secrets_json))

    for candidate in ("client_secret.json", "credentials.json"):
        path = REPO_ROOT / candidate
        if path.exists():
            print(f"Using OAuth client file: {path}")
            payload = json.loads(path.read_text(encoding="utf-8"))
            return _client_id_secret_from_payload(payload)

    print(
        "\nNo OAuth client credentials found in the environment.\n"
        "Create them first:\n"
        "  1. Go to https://console.cloud.google.com/\n"
        "  2. Enable 'YouTube Data API v3'.\n"
        "  3. APIs & Services -> Credentials -> Create Credentials\n"
        "     -> OAuth client ID -> Desktop app.\n"
        "  4. Download the JSON file.\n"
    )
    try:
        given = input(
            "Path to your downloaded client_secret.json "
            "[client_secret.json]: "
        ).strip()
    except EOFError:
        raise RuntimeError(
            "No input available (non-interactive session). Set "
            "YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET in the environment "
            "or place client_secret.json in the repo root and re-run."
        ) from None
    path = Path(given or "client_secret.json")
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.exists():
        raise FileNotFoundError(f"OAuth client file not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    return _client_id_secret_from_payload(payload)


def _run_oauth_flow(client_id: str, client_secret: str):
    """Run the OAuth flow; local server on 8080, console fallback."""
    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI,
            "redirect_uris": ["http://localhost:8080/", "urn:ietf:wg:oauth:2.0:oob"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    try:
        print("Opening your browser to sign in with Google ...")
        return flow.run_local_server(port=8080)
    except Exception as exc:  # noqa: BLE001 - local server unavailable
        print(
            f"Local-server sign-in failed ({exc}). "
            "Falling back to the console flow: open the printed URL, "
            "sign in, and paste the code back here."
        )
        if hasattr(flow, "run_console"):
            return flow.run_console()
        print("Console flow is unavailable; retrying with an automatic port ...")
        return flow.run_local_server(port=0, open_browser=False)


def _print_github_secrets(
    client_id: str, client_secret: str, refresh_token: str, token_json: str
) -> None:
    token_b64 = base64.b64encode(token_json.encode("utf-8")).decode("utf-8")
    print()
    print("=" * 70)
    print("  COPY THESE INTO GITHUB SECRETS — DO NOT SHARE THEM PUBLICLY")
    print("  Repo -> Settings -> Secrets and variables -> Actions")
    print("  -> New repository secret (one secret per line below).")
    print("  Anyone with these values can upload to your channel.")
    print("=" * 70)
    print()
    print("YOUTUBE_CLIENT_ID")
    print(client_id)
    print()
    print("YOUTUBE_CLIENT_SECRET")
    print(client_secret)
    print()
    print("YOUTUBE_REFRESH_TOKEN")
    print(refresh_token)
    print()
    print("YOUTUBE_TOKEN_JSON   (optional — use instead of the three above)")
    print(token_b64)
    print()
    print("=" * 70)
    print("  Locally, the same values also work in your .env file.")
    print("  Never commit .env or token.json — both are git-ignored.")
    print("=" * 70)


def cmd_connect() -> int:
    """Interactive OAuth connect. Exit 0 on success, 1 on failure."""
    _load_env_file()
    _require_google()
    try:
        client_id, client_secret = _resolve_client_id_secret()
        credentials = _run_oauth_flow(client_id, client_secret)
        token_path = REPO_ROOT / "token.json"
        token_path.write_text(credentials.to_json(), encoding="utf-8")
        print(f"\nSaved credentials to {token_path} (git-ignored, keep it private).")
        channel = fetch_channel_info(credentials)
        print("\nConnected! Verified against the YouTube API:")
        _print_channel_info(channel)
        refresh_token = getattr(credentials, "refresh_token", "") or ""
        print(f"Refresh token (masked): {_mask(refresh_token)}")
        _print_github_secrets(
            client_id, client_secret, refresh_token, credentials.to_json()
        )
        return 0
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except HttpError as exc:
        print(f"ERROR: YouTube API call failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - report and exit 1
        print(f"ERROR: connect failed: {exc}", file=sys.stderr)
        return 1


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Connect any YouTube channel to Autopilot YouTuber via OAuth. "
            "Use --check to verify already-saved credentials."
        )
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify saved YouTube credentials (channels.list mine=true).",
    )
    args = parser.parse_args(argv)
    if args.check:
        return cmd_check()
    return cmd_connect()


if __name__ == "__main__":
    raise SystemExit(main())
