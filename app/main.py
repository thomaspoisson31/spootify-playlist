"""Point d'entrée FastAPI de Spootify AI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import Database
from app.routers import auth, library, playlists
from app.services.csv_service import CsvFormatError
from app.services.gemini_service import GeminiServiceError
from app.services.spotify_service import SpotifyService, SpotifyServiceError
from app.session import get_request_user_id

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(db_path: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.db = Database(db_path=db_path)
        yield

    app = FastAPI(
        title="Spootify AI",
        description="Générateur et éditeur conversationnel de playlists Spotify via CSV + Gemini Grounding.",
        version="1.0.0",
        lifespan=lifespan,
    )
    # Initialise immédiatement pour les tests ou appels avant lifespan si besoin
    app.state.db = Database(db_path=db_path)

    # ------------------------------------------------------------------
    # Gestionnaires d'erreurs propres et cohérents
    # ------------------------------------------------------------------
    @app.exception_handler(CsvFormatError)
    async def handle_csv_error(_: Request, exc: CsvFormatError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc), "code": "csv_format_error"},
        )

    @app.exception_handler(GeminiServiceError)
    async def handle_gemini_error(_: Request, exc: GeminiServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.exception_handler(SpotifyServiceError)
    async def handle_spotify_error(_: Request, exc: SpotifyServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    # ------------------------------------------------------------------
    # Routes API & OAuth
    # ------------------------------------------------------------------
    app.include_router(auth.router)
    app.include_router(library.router)
    app.include_router(playlists.router)

    @app.get("/api/config/status", tags=["System"])
    async def config_status(request: Request) -> dict:
        settings = get_settings()
        db: Database = request.app.state.db
        uid = get_request_user_id(request)
        spotify_status = SpotifyService(
            db, settings, user_id=uid or "__anonymous__"
        ).get_connection_status()
        meta = db.get_library_meta(user_id=uid or "")
        return {
            "gemini_configured": settings.is_gemini_configured,
            "gemini_model": settings.gemini_model,
            "spotify_configured": settings.is_spotify_configured,
            "spotify_redirect_uri": settings.spotify_redirect_uri,
            "spotify_connected": spotify_status["connected"],
            "library_tracks_count": meta["total_rows"] if meta else 0,
        }

    # ------------------------------------------------------------------
    # Frontend statique
    # ------------------------------------------------------------------
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
