"""Routes d'authentification OAuth 2.0 Spotify avec session multi-appareils (cookie signé)."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.services.spotify_service import SpotifyService, SpotifyServiceError
from app.session import (
    clear_session_cookie,
    get_request_user_id,
    set_session_cookie,
)

router = APIRouter(prefix="/auth", tags=["Spotify Auth"])


def _spotify_service(request: Request, *, user_id: str | None = None) -> SpotifyService:
    uid = user_id if user_id is not None else get_request_user_id(request)
    return SpotifyService(request.app.state.db, user_id=uid)


@router.get("/status")
async def auth_status(request: Request) -> dict:
    uid = get_request_user_id(request)
    if not uid:
        service = SpotifyService(request.app.state.db, user_id="__anonymous__")
        return service.get_connection_status()
    return _spotify_service(request, user_id=uid).get_connection_status()


@router.get("/login")
async def auth_login(request: Request, force: bool = False) -> RedirectResponse:
    service = SpotifyService(request.app.state.db)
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

    service = SpotifyService(request.app.state.db)
    try:
        status = await service.exchange_code(code=code, state=state)
    except SpotifyServiceError as exc:
        return RedirectResponse(
            url=f"/?{urlencode({'spotify_error': exc.message})}", status_code=302
        )

    response = RedirectResponse(url="/?spotify=connected", status_code=302)
    connected_uid = (status.get("user") or {}).get("id")
    if connected_uid:
        set_session_cookie(response, connected_uid, request)
    return response


@router.post("/refresh")
async def auth_refresh(request: Request) -> dict:
    uid = get_request_user_id(request)
    service = SpotifyService(request.app.state.db, user_id=uid or "__anonymous__")
    await service.refresh_access_token()
    return service.get_connection_status()


@router.post("/logout")
async def auth_logout(request: Request) -> JSONResponse:
    # Déconnecte uniquement cet appareil (supprime le cookie) tout en conservant
    # les listes et l'historique associés au profil Spotify pour les autres appareils.
    service = SpotifyService(request.app.state.db, user_id="__anonymous__")
    response = JSONResponse(content=service.get_connection_status())
    clear_session_cookie(response)
    return response
