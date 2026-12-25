"""Configuration applicative chargée depuis le fichier .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _resolve_env_file() -> Path:
    for candidate in (BASE_DIR / ".env", BASE_DIR / "mystuff.env"):
        if candidate.is_file():
            return candidate
    return BASE_DIR / ".env"


load_dotenv(_resolve_env_file())

_PLACEHOLDERS = {
    "",
    "votre_cle_api_gemini_ici",
    "votre_spotify_client_id_ici",
    "votre_spotify_client_secret_ici",
    "your_gemini_api_key",
    "your_spotify_client_id",
    "your_spotify_client_secret",
}


def _clean_env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    spotify_client_id: str
    spotify_client_secret: str
    spotify_redirect_uri: str
    session_secret: str
    app_host: str
    app_port: int
    db_path: Path

    @property
    def is_gemini_configured(self) -> bool:
        return self.gemini_api_key.lower() not in _PLACEHOLDERS

    @property
    def is_spotify_configured(self) -> bool:
        return (
            self.spotify_client_id.lower() not in _PLACEHOLDERS
            and self.spotify_client_secret.lower() not in _PLACEHOLDERS
        )


def get_settings() -> Settings:
    load_dotenv(_resolve_env_file(), override=False)
    data_dir = BASE_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_override = _clean_env("SPOOTIFY_DB_PATH")
    db_path = Path(db_override) if db_override else data_dir / "spootify.db"

    return Settings(
        gemini_api_key=_clean_env("GEMINI_API_KEY"),
        gemini_model=_clean_env("GEMINI_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash",
        spotify_client_id=_clean_env("SPOTIFY_CLIENT_ID"),
        spotify_client_secret=_clean_env("SPOTIFY_CLIENT_SECRET"),
        spotify_redirect_uri=_clean_env(
            "SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback"
        ),
        session_secret=_clean_env("SESSION_SECRET"),
        app_host=_clean_env("APP_HOST", "127.0.0.1"),
        app_port=int(_clean_env("APP_PORT", "8000") or "8000"),
        db_path=db_path,
    )
