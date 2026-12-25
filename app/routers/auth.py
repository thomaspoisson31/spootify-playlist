"""Routes d'authentification OAuth 2.0 Spotify."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.services.spotify_service import SpotifyService, SpotifyServiceError

router = APIRouter(prefix="/auth", tags=["Spotify Auth"])


def _spotify_service(request: Request) -> SpotifyService:
    return SpotifyService(request.app.state.db)


@router.get("/status")
async def auth_status(request: Request) -> dict:
    service = _spotify_service(request)
    return service.get_connection_status()


@router.get("/login")
async def auth_login(request: Request, force: bool = False) -> RedirectResponse:
    service = _spotify_service(request)
    authorize_url = service.build_authorize_url(force_dialog=force)
    return RedirectResponse(url=authorize_url, status_code=302)


@router.get("/callback")
async def auth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    if error:
        msg = "Autorisation Spotify annulée par l'utilisateur." if error == "access_denied" else f"Erreur Spotify : {error}"
        return RedirectResponse(url=f"/?{urlencode({'spotify_error': msg})}", status_code=302)

    if not code or not state:
        return RedirectResponse(
            url=f"/?{urlencode({'spotify_error': 'Paramètres OAuth manquants dans le callback Spotify.'})}",
            status_code=302,
        )

    service = _spotify_service(request)
    try:
        await service.exchange_code(code=code, state=state)
    except SpotifyServiceError as exc:
        return RedirectResponse(
            url=f"/?{urlencode({'spotify_error': exc.message})}", status_code=302
        )

    return RedirectResponse(url="/?spotify=connected", status_code=302)


@router.post("/refresh")
async def auth_refresh(request: Request) -> dict:
    service = _spotify_service(request)
    await service.refresh_access_token()
    return service.get_connection_status()


@router.post("/logout")
async def auth_logout(request: Request) -> dict:
    request.app.state.db.clear_spotify_auth()
    return _spotify_service(request).get_connection_status()
