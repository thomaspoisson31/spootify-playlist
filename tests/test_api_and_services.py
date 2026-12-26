"""Tests des services Gemini, Spotify et de l'API FastAPI (avec mocks HTTP/IA)."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.csv_service import generate_template_csv
from app.services.gemini_service import (
    GeminiService,
    _extract_grounding_metadata,
    _extract_json_object,
    _normalize_tracks_payload,
)
from app.services.spotify_service import SpotifyService, _score_candidate


def test_gemini_json_extraction_and_grounding_metadata():
    raw = """Voici votre playlist :
```json
{
  "playlist_name": "Nuit Synth",
  "description": "Ambiance nocturne",
  "tracks": [
    {"artist": "Daft Punk", "title": "Instant Crush", "source": "library", "reason": "Favori CSV"},
    {"artist": "Justice", "title": "Neverender", "source": "discovery", "reason": "Sortie récente"}
  ]
}
```
"""
    parsed = _extract_json_object(raw)
    assert parsed is not None
    normalized = _normalize_tracks_payload(parsed, {("daft punk", "instant crush")})
    assert normalized["playlist_name"] == "Nuit Synth"
    assert len(normalized["tracks"]) == 2
    assert normalized["tracks"][0]["source"] == "library"
    assert normalized["tracks"][1]["source"] == "discovery"

    fake_response = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                grounding_metadata=SimpleNamespace(
                    web_search_queries=["Justice latest album 2024"],
                    grounding_chunks=[
                        SimpleNamespace(
                            web=SimpleNamespace(title="Pitchfork", uri="https://pitchfork.com/test")
                        )
                    ],
                )
            )
        ]
    )
    queries, sources = _extract_grounding_metadata(fake_response)
    assert queries == ["Justice latest album 2024"]
    assert sources == [{"title": "Pitchfork", "url": "https://pitchfork.com/test"}]


def test_spotify_track_scoring():
    exact_item = {
        "name": "Instant Crush (feat. Julian Casablancas)",
        "artists": [{"name": "Daft Punk"}, {"name": "Julian Casablancas"}],
        "popularity": 80,
    }
    wrong_item = {
        "name": "Completely Different Song",
        "artists": [{"name": "Unknown Artist"}],
        "popularity": 50,
    }
    assert _score_candidate("Daft Punk", "Instant Crush", exact_item) > 0.85
    assert _score_candidate("Daft Punk", "Instant Crush", wrong_item) < 0.4


def test_end_to_end_api_flow_with_mocked_gemini_and_spotify(tmp_path, monkeypatch):
    app = create_app(db_path=tmp_path / "test.db")
    client = TestClient(app)

    # 1) Téléchargement du modèle CSV (6 colonnes, délimité par TAB)
    tpl_resp = client.get("/api/library/template")
    assert tpl_resp.status_code == 200
    assert "Artiste / Groupe\tTitre Album\tFavori\tAnnée de sortie initiale\tGenre (Lvl 1)\tGenre (Lvl 2)" in tpl_resp.text

    # 2) Preview + Import CSV
    raw_csv = generate_template_csv()
    prev = client.post(
        "/api/library/preview",
        files={"file": ("ma_lib.csv", raw_csv, "text/csv")},
    )
    assert prev.status_code == 200
    mapping = prev.json()["suggested_mapping"]

    imp = client.post(
        "/api/library/import",
        files={"file": ("ma_lib.csv", raw_csv, "text/csv")},
        data={"mapping": json.dumps(mapping)},
    )
    assert imp.status_code == 200
    assert imp.json()["has_library"] is True
    assert imp.json()["stats"]["total_tracks"] >= 20

    # 3) Simule un compte Spotify connecté en base + cookie de session
    from app.session import SESSION_COOKIE_NAME, sign_user_id

    app.state.db.save_spotify_auth(
        access_token="fake_access_token",
        refresh_token="fake_refresh_token",
        expires_at=time.time() + 3600,
        scope="playlist-modify-private playlist-modify-public",
        user_id="user_123",
        display_name="Thomas Test",
    )
    app.state.db.claim_unowned_data("user_123")
    client.cookies.set(SESSION_COOKIE_NAME, sign_user_id("user_123"))

    # 4) Mock Gemini generate + refine et Spotify resolve/create/sync
    def fake_generate(self, **kwargs):
        return {
            "playlist_name": "Électro Nocturne 2026",
            "description": "Mix bibliothèque et sorties récentes",
            "assistant_reply": "Voici votre mix nocturne !",
            "tracks": [
                {"artist": "Daft Punk", "title": "Instant Crush", "source": "library", "reason": "Favori CSV"},
                {"artist": "Artist Inconnu", "title": "Titre Introuvable", "source": "discovery", "reason": "Test"},
            ],
            "grounding_queries": ["best electronic tracks 2026"],
            "grounding_sources": [{"title": "Resident Advisor", "url": "https://ra.co"}],
        }

    def fake_refine(self, **kwargs):
        return {
            "playlist_name": "Électro Nocturne 2026",
            "description": "Version plus dynamique",
            "assistant_reply": "J'ai ajouté un titre plus rythmé.",
            "tracks": [
                {"artist": "Daft Punk", "title": "Instant Crush", "source": "library", "reason": "Conservé"},
                {"artist": "Justice", "title": "D.A.N.C.E.", "source": "library", "reason": "Ajout énergique"},
            ],
            "grounding_queries": [],
            "grounding_sources": [],
        }

    async def fake_resolve(self, requested_tracks, existing_cache=None):
        matched = []
        not_found = []
        for idx, t in enumerate(requested_tracks):
            if "Introuvable" in t["title"]:
                not_found.append({**t, "found": False})
            else:
                matched.append(
                    {
                        **t,
                        "found": True,
                        "spotify_uri": f"spotify:track:fake{idx}_{t['title'][:4]}",
                        "spotify_id": f"fake{idx}",
                        "spotify_url": f"https://open.spotify.com/track/fake{idx}",
                        "spotify_name": t["title"],
                        "spotify_artist": t["artist"],
                        "album_name": "Album Test",
                        "album_image": None,
                        "duration_ms": 210000,
                        "preview_url": None,
                    }
                )
        return matched, not_found

    async def fake_create_pl(self, **kwargs):
        return {"id": "sp_pl_001", "url": "https://open.spotify.com/playlist/sp_pl_001"}

    synced_calls = []

    async def fake_sync_pl(self, **kwargs):
        synced_calls.append(kwargs)

    monkeypatch.setattr(GeminiService, "generate_playlist", fake_generate)
    monkeypatch.setattr(GeminiService, "refine_playlist", fake_refine)
    monkeypatch.setattr(SpotifyService, "resolve_tracks", fake_resolve)
    monkeypatch.setattr(SpotifyService, "create_playlist_with_tracks", fake_create_pl)
    monkeypatch.setattr(SpotifyService, "sync_existing_playlist", fake_sync_pl)

    # 5) Génération + création directe Spotify
    gen = client.post(
        "/api/playlists/generate",
        json={
            "prompt": "Une playlist électro nocturne",
            "hybrid_mode": "custom",
            "discovery_ratio": 50,
            "track_count": 15,
            "is_public": False,
        },
    )
    assert gen.status_code == 200
    pl = gen.json()
    assert pl["spotify_url"] == "https://open.spotify.com/playlist/sp_pl_001"
    assert len(pl["tracks"]) == 1
    assert len(pl["not_found"]) == 1
    assert pl["grounding_queries"] == ["best electronic tracks 2026"]

    # 6) Affinage en place via chat
    ref = client.post(
        f"/api/playlists/{pl['id']}/refine",
        json={"message": "Ajoute Justice - D.A.N.C.E.", "mode": "update"},
    )
    assert ref.status_code == 200
    updated = ref.json()
    assert len(updated["tracks"]) == 2
    assert len(synced_calls) == 1
    assert len(updated["messages"]) == 4  # 2 initiaux + 2 affinage

    # 7) Affinage en nouvelle version
    ref_v2 = client.post(
        f"/api/playlists/{pl['id']}/refine",
        json={"message": "Crée une v2", "mode": "new_version"},
    )
    assert ref_v2.status_code == 200
    v2 = ref_v2.json()
    assert v2["id"] != pl["id"]
    assert "(v2)" in v2["name"]

    # 8) Liste de l'historique + pages statiques
    lst = client.get("/api/playlists")
    assert lst.status_code == 200
    assert len(lst.json()) == 2

    assert client.get("/").status_code == 200
    assert client.get("/static/css/styles.css").status_code == 200
    assert client.get("/static/js/main.js").status_code == 200
    assert client.get("/api/config/status").status_code == 200


def test_spotify_auto_refresh_on_expired_token(tmp_path, monkeypatch):
    import asyncio
    from app.database import Database

    db = Database(tmp_path / "refresh.db")
    db.save_spotify_auth(
        access_token="expired_token",
        refresh_token="valid_refresh_token",
        expires_at=time.time() - 120,  # expiré
        user_id="u1",
        display_name="User 1",
    )

    service = SpotifyService(db)
    called = {"refreshed": False}

    async def fake_refresh(self):
        called["refreshed"] = True
        self.db.save_spotify_auth(
            access_token="fresh_token",
            refresh_token="valid_refresh_token",
            expires_at=time.time() + 3600,
        )
        return "fresh_token"

    monkeypatch.setattr(SpotifyService, "refresh_access_token", fake_refresh)
    token = asyncio.run(service.get_valid_access_token())
    assert called["refreshed"] is True
    assert token == "fresh_token"


def test_multi_lists_toggle_and_spotify_playlist_import_for_ai(tmp_path, monkeypatch):
    from app.services.csv_service import build_library_context_for_prompt
    from app.session import SESSION_COOKIE_NAME, sign_user_id

    app = create_app(db_path=tmp_path / "multi.db")
    client = TestClient(app)

    app.state.db.save_spotify_auth(
        access_token="tok",
        refresh_token="ref",
        expires_at=time.time() + 3600,
        scope="playlist-modify-private playlist-modify-public playlist-read-private playlist-read-collaborative",
        user_id="u1",
        display_name="Thomas",
    )
    client.cookies.set(SESSION_COOKIE_NAME, sign_user_id("u1"))

    # 1) Import 2 listes CSV distinctes
    csv_rock = (
        "Artiste / Groupe\tTitre Album\tFavori OUI / NON\n"
        "Radiohead\tIn Rainbows\tOUI\n"
        "Arctic Monkeys\tAM\tNON\n"
    ).encode("utf-8")
    csv_electro = (
        "Artiste / Groupe\tTitre Album\tFavori OUI / NON\n"
        "Daft Punk\tDiscovery\tOUI\n"
        "Justice\tCross\tOUI\n"
    ).encode("utf-8")

    mapping = json.dumps(
        {"artist": "Artiste / Groupe", "album": "Titre Album", "rating": "Favori OUI / NON"}
    )
    r1 = client.post(
        "/api/library/import",
        files={"file": ("rock.csv", csv_rock, "text/csv")},
        data={"mapping": mapping, "name": "Albums Rock"},
    )
    assert r1.status_code == 200
    rock_id = r1.json()["selected_list_id"]

    r2 = client.post(
        "/api/library/import",
        files={"file": ("electro.csv", csv_electro, "text/csv")},
        data={"mapping": mapping, "name": "Albums Électro"},
    )
    assert r2.status_code == 200
    electro_id = r2.json()["selected_list_id"]
    assert len(r2.json()["lists"]) == 2

    # 2) Import d'une playlist Spotify du profil
    async def fake_list_user_pl(self, max_playlists=200):
        return [
            {
                "id": "sp_src_1",
                "name": "Roadtrip Soleil",
                "description": "Mes classiques été",
                "public": False,
                "collaborative": False,
                "owner_name": "Thomas",
                "track_count": 2,
                "spotify_url": "https://open.spotify.com/playlist/sp_src_1",
                "image_url": "",
            }
        ]

    async def fake_fetch_items(self, playlist_id, max_items=1000):
        return {
            "playlist": {
                "id": playlist_id,
                "name": "Roadtrip Soleil",
                "description": "Mes classiques été",
                "spotify_url": f"https://open.spotify.com/playlist/{playlist_id}",
                "image_url": "",
            },
            "tracks": [
                {
                    "artist": "Parcels",
                    "title": "Tieduprightnow",
                    "album": "Parcels",
                    "genre": "",
                    "year": "2018",
                    "rating": "",
                    "is_favorite": False,
                    "tags": "",
                },
                {
                    "artist": "Khruangbin",
                    "title": "Time (You and I)",
                    "album": "Mordechai",
                    "genre": "",
                    "year": "2020",
                    "rating": "",
                    "is_favorite": False,
                    "tags": "",
                },
            ],
        }

    monkeypatch.setattr(SpotifyService, "list_user_playlists", fake_list_user_pl)
    monkeypatch.setattr(SpotifyService, "fetch_playlist_items", fake_fetch_items)

    sp_list = client.get("/api/library/spotify-playlists")
    assert sp_list.status_code == 200
    assert sp_list.json()[0]["already_imported"] is False

    imp_sp = client.post(
        "/api/library/import-spotify",
        json={"spotify_playlist_id": "sp_src_1"},
    )
    assert imp_sp.status_code == 200
    assert len(imp_sp.json()["lists"]) == 3
    assert imp_sp.json()["active_lists_count"] == 3

    # 3) Décoche la liste "Albums Rock" -> seuls "Albums Électro" + "Roadtrip Soleil" doivent être transmis à l'IA
    toggle_resp = client.patch(
        f"/api/library/lists/{rock_id}",
        json={"enabled": False},
    )
    assert toggle_resp.status_code == 200
    assert toggle_resp.json()["active_lists_count"] == 2

    enabled_tracks = app.state.db.get_enabled_library_tracks()
    enabled_artists = {t["artist"] for t in enabled_tracks}
    assert "Radiohead" not in enabled_artists
    assert "Daft Punk" in enabled_artists
    assert "Parcels" in enabled_artists

    # 4) Vérifie que le prompt Gemini interprète les 2 sources (CSV Albums + Playlist Spotify)
    ctx = build_library_context_for_prompt(enabled_tracks, "Ambiance électro groove")
    assert "Albums Électro" in ctx
    assert "Roadtrip Soleil" in ctx
    assert "Playlist Spotify" in ctx
    assert "NOTE ALBUMS CSV" in ctx
    assert "NOTE PLAYLISTS SPOTIFY DE RÉFÉRENCE" in ctx
    assert "Radiohead" not in ctx
    assert "Tieduprightnow" in ctx

    # 5) Vérifie aussi que /api/playlists/generate ne passe que les listes cochées à Gemini
    captured = {}

    def fake_gen(self, **kwargs):
        captured["library_tracks"] = kwargs["library_tracks"]
        return {
            "playlist_name": "Mix Actif",
            "description": "Test",
            "assistant_reply": "OK",
            "tracks": [{"artist": "Parcels", "title": "Tieduprightnow", "source": "library", "reason": "Playlist Spotify"}],
            "grounding_queries": [],
            "grounding_sources": [],
        }

    async def fake_resolve(self, requested_tracks, existing_cache=None):
        return (
            [
                {
                    **requested_tracks[0],
                    "found": True,
                    "spotify_uri": "spotify:track:parcels1",
                    "spotify_id": "parcels1",
                    "spotify_url": "https://open.spotify.com/track/parcels1",
                    "spotify_name": "Tieduprightnow",
                    "spotify_artist": "Parcels",
                    "album_name": "Parcels",
                    "album_image": None,
                    "duration_ms": 200000,
                    "preview_url": None,
                }
            ],
            [],
        )

    async def fake_create(self, **kwargs):
        return {"id": "pl_out", "url": "https://open.spotify.com/playlist/pl_out"}

    monkeypatch.setattr(GeminiService, "generate_playlist", fake_gen)
    monkeypatch.setattr(SpotifyService, "resolve_tracks", fake_resolve)
    monkeypatch.setattr(SpotifyService, "create_playlist_with_tracks", fake_create)

    gen_resp = client.post("/api/playlists/generate", json={"prompt": "Fais un mix"})
    assert gen_resp.status_code == 200
    passed_artists = {t["artist"] for t in captured["library_tracks"]}
    assert "Radiohead" not in passed_artists
    assert {"Daft Punk", "Justice", "Parcels", "Khruangbin"} <= passed_artists
    assert electro_id is not None


def test_multi_device_same_profile_and_user_isolation(tmp_path):
    """Deux appareils connectés au même profil Spotify partagent listes et playlists, isolées d'un autre profil."""
    from app.session import SESSION_COOKIE_NAME, sign_user_id

    app = create_app(db_path=tmp_path / "shared.db")

    # Prépare deux comptes Spotify distincts
    app.state.db.save_spotify_auth(
        access_token="tok_thomas",
        refresh_token="ref_thomas",
        expires_at=time.time() + 3600,
        scope="playlist-modify-private playlist-modify-public playlist-read-private",
        user_id="thomas",
        display_name="Thomas",
    )
    app.state.db.save_spotify_auth(
        access_token="tok_alice",
        refresh_token="ref_alice",
        expires_at=time.time() + 3600,
        scope="playlist-modify-private playlist-modify-public playlist-read-private",
        user_id="alice",
        display_name="Alice",
    )

    # Appareil 1 (PC de Thomas) importe une liste CSV et crée une playlist
    pc_thomas = TestClient(app)
    pc_thomas.cookies.set(SESSION_COOKIE_NAME, sign_user_id("thomas"))

    csv_bytes = (
        "Artiste / Groupe\tTitre Album\tFavori OUI / NON\n"
        "Daft Punk\tDiscovery\tOUI\n"
    ).encode("utf-8")
    mapping = json.dumps(
        {"artist": "Artiste / Groupe", "album": "Titre Album", "rating": "Favori OUI / NON"}
    )
    imp = pc_thomas.post(
        "/api/library/import",
        files={"file": ("thomas.csv", csv_bytes, "text/csv")},
        data={"mapping": mapping, "name": "Favoris Thomas"},
    )
    assert imp.status_code == 200

    app.state.db.create_playlist_record(
        spotify_playlist_id="sp_t1",
        spotify_url="https://open.spotify.com/playlist/sp_t1",
        name="Mix Thomas",
        description="Test",
        is_public=False,
        prompt="test",
        hybrid_mode="auto",
        discovery_ratio=50,
        tracks=[],
        not_found=[],
        grounding_queries=[],
        grounding_sources=[],
        user_id="thomas",
    )

    # Appareil 2 (Téléphone de Thomas) : nouveau client cookie connecté au même profil
    phone_thomas = TestClient(app)
    phone_thomas.cookies.set(SESSION_COOKIE_NAME, sign_user_id("thomas"))

    assert phone_thomas.get("/auth/status").json()["connected"] is True
    assert len(phone_thomas.get("/api/library").json()["lists"]) == 1
    assert phone_thomas.get("/api/library").json()["lists"][0]["name"] == "Favoris Thomas"
    assert len(phone_thomas.get("/api/playlists").json()) == 1
    assert phone_thomas.get("/api/playlists").json()[0]["name"] == "Mix Thomas"

    # Déconnexion sur le téléphone : ne supprime PAS les données de Thomas ni la session PC
    phone_thomas.post("/auth/logout")
    assert len(pc_thomas.get("/api/library").json()["lists"]) == 1
    assert pc_thomas.get("/auth/status").json()["connected"] is True

    # Appareil 3 (Alice) : profil complètement isolé
    pc_alice = TestClient(app)
    pc_alice.cookies.set(SESSION_COOKIE_NAME, sign_user_id("alice"))
    assert pc_alice.get("/auth/status").json()["connected"] is True
    assert pc_alice.get("/api/library").json()["lists"] == []
    assert pc_alice.get("/api/playlists").json() == []


