"""Central configuration for the Autopilot YouTuber project.

Single source of truth for every secret and tunable. All secrets are
loaded from the environment (``.env`` via python-dotenv when available,
otherwise plain ``os.environ``) and are never printed raw — see
``summary_for_log()`` and ``src.utils.mask_secret`` / ``redact_secrets``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _repo_root() -> Path:
    """Repo root: ``config/settings.py`` lives one level below it."""
    return Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Load ``.env`` from the repo root if python-dotenv is installed.

    Failure to import dotenv (or a missing/malformed file) is never fatal:
    plain environment variables still work.
    """
    try:
        from dotenv import load_dotenv
    except Exception:
        return
    try:
        load_dotenv(_repo_root() / ".env")
    except Exception:
        return


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name, default)
    return value.strip() if isinstance(value, str) else value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "y", "on")


@dataclass
class Settings:
    """All configuration for one run of the pipeline."""

    # --- LLM / AI keys -------------------------------------------------
    gemini_api_key: str = ""
    groq_api_key: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""

    # --- Stock / data keys ---------------------------------------------
    pexels_api_key: str = ""
    pixabay_api_key: str = ""
    nasa_api_key: str = ""

    # --- YouTube OAuth --------------------------------------------------
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_token_json: str = ""
    youtube_channel_id: str = ""
    youtube_playlist_id: str = ""

    # --- Telegram reporting ---------------------------------------------
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # --- Content / run settings -----------------------------------------
    niche: str = "space"
    language: str = "en-US"
    timezone: str = "America/New_York"
    video_length_min: int = 9
    upload_privacy: str = "public"
    dry_run: bool = False

    # --- Paths (derived from the repo root unless overridden) -----------
    base_dir: Path = field(default_factory=_repo_root)
    config_dir: Path = field(default_factory=lambda: _repo_root() / "config")
    data_dir: Path = field(default_factory=lambda: _repo_root() / "data")
    output_dir: Path = field(default_factory=lambda: _repo_root() / "output")
    assets_dir: Path = field(default_factory=lambda: _repo_root() / "assets")

    def __post_init__(self) -> None:
        # Normalise path fields (callers may pass strings).
        self.base_dir = Path(self.base_dir)
        self.config_dir = Path(self.config_dir)
        self.data_dir = Path(self.data_dir)
        self.output_dir = Path(self.output_dir)
        self.assets_dir = Path(self.assets_dir)
        self.niche = (self.niche or "space").strip().lower()
        self.language = (self.language or "en-US").strip()
        self.timezone = (self.timezone or "America/New_York").strip()
        self.upload_privacy = (self.upload_privacy or "public").strip().lower()
        if self.upload_privacy not in ("public", "unlisted", "private"):
            self.upload_privacy = "public"
        if self.video_length_min <= 0:
            self.video_length_min = 9

    # --- Capability properties ------------------------------------------
    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def has_youtube(self) -> bool:
        oauth = bool(
            self.youtube_client_id
            and self.youtube_client_secret
            and self.youtube_refresh_token
        )
        return bool(oauth or self.youtube_token_json)

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def has_groq(self) -> bool:
        return bool(self.groq_api_key)

    @property
    def has_openai(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def has_any_llm(self) -> bool:
        return bool(self.has_gemini or self.has_groq or self.has_openai)

    @property
    def has_voice(self) -> bool:
        return bool(self.elevenlabs_api_key)

    def summary_for_log(self) -> dict:
        """Safe-to-log summary: secrets are masked, never returned raw."""
        from src.utils import mask_secret

        return {
            "niche": self.niche,
            "language": self.language,
            "timezone": self.timezone,
            "video_length_min": self.video_length_min,
            "upload_privacy": self.upload_privacy,
            "dry_run": self.dry_run,
            "openai_model": self.openai_model,
            "has_telegram": self.has_telegram,
            "has_youtube": self.has_youtube,
            "has_gemini": self.has_gemini,
            "has_groq": self.has_groq,
            "has_openai": self.has_openai,
            "has_voice": self.has_voice,
            "gemini_api_key": mask_secret(self.gemini_api_key),
            "groq_api_key": mask_secret(self.groq_api_key),
            "openai_api_key": mask_secret(self.openai_api_key),
            "elevenlabs_api_key": mask_secret(self.elevenlabs_api_key),
            "pexels_api_key": mask_secret(self.pexels_api_key),
            "pixabay_api_key": mask_secret(self.pixabay_api_key),
            "nasa_api_key": mask_secret(self.nasa_api_key),
            "youtube_client_id": mask_secret(self.youtube_client_id),
            "youtube_client_secret": mask_secret(self.youtube_client_secret),
            "youtube_refresh_token": mask_secret(self.youtube_refresh_token),
            "youtube_token_json": mask_secret(self.youtube_token_json),
            "telegram_bot_token": mask_secret(self.telegram_bot_token),
            "telegram_chat_id": mask_secret(self.telegram_chat_id),
            "base_dir": str(self.base_dir),
            "output_dir": str(self.output_dir),
        }


def load_settings() -> Settings:
    """Load settings from ``.env`` (if present) and the environment.

    ``.env`` values do not override real environment variables already set
    (python-dotenv's default behaviour), so GitHub Secrets / CI env vars
    always win over a local ``.env`` file.
    """
    _load_dotenv()
    root = _repo_root()
    return Settings(
        gemini_api_key=_env("GEMINI_API_KEY"),
        groq_api_key=_env("GROQ_API_KEY"),
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_model=_env("OPENAI_MODEL", "gpt-4o-mini"),
        elevenlabs_api_key=_env("ELEVENLABS_API_KEY"),
        elevenlabs_voice_id=_env("ELEVENLABS_VOICE_ID"),
        pexels_api_key=_env("PEXELS_API_KEY"),
        pixabay_api_key=_env("PIXABAY_API_KEY"),
        nasa_api_key=_env("NASA_API_KEY"),
        youtube_client_id=_env("YOUTUBE_CLIENT_ID"),
        youtube_client_secret=_env("YOUTUBE_CLIENT_SECRET"),
        youtube_refresh_token=_env("YOUTUBE_REFRESH_TOKEN"),
        youtube_token_json=_env("YOUTUBE_TOKEN_JSON"),
        youtube_channel_id=_env("YOUTUBE_CHANNEL_ID"),
        youtube_playlist_id=_env("YOUTUBE_PLAYLIST_ID"),
        telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        niche=_env("NICHE", "space"),
        language=_env("LANGUAGE", "en-US"),
        timezone=_env("TIMEZONE", "America/New_York"),
        video_length_min=_env_int("VIDEO_LENGTH_MIN", 9),
        upload_privacy=_env("UPLOAD_PRIVACY", "public"),
        dry_run=_env_bool("DRY_RUN", False),
        base_dir=root,
        config_dir=root / "config",
        data_dir=root / "data",
        output_dir=root / "output",
        assets_dir=root / "assets",
    )
