"""Moteur IA Google Gemini avec Google Search Grounding obligatoire et génération/affinage structurés."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.services.csv_service import build_library_context_for_prompt


class GeminiServiceError(Exception):
    """Erreur métier claire pour les appels à l'API Gemini."""

    def __init__(self, message: str, status_code: int = 502, code: str = "gemini_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class _GeneratedTrackSchema(BaseModel):
    artist: str
    title: str
    source: str = Field(default="discovery")
    reason: str = Field(default="")


class _GeneratedPlaylistSchema(BaseModel):
    playlist_name: str
    description: str
    assistant_reply: str = ""
    tracks: list[_GeneratedTrackSchema]


def _extract_json_object(raw_text: str) -> Optional[dict[str, Any]]:
    """Extrait proprement un objet JSON d'une réponse texte Gemini (avec ou sans bloc markdown)."""
    if not raw_text:
        return None
    text = raw_text.strip()

    # 1) Essai direct
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 2) Bloc ```json ... ``` ou ``` ... ```
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    # 3) Premier '{' jusqu'au dernier '}'
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = text[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            # Nettoyage des virgules finales invalides en JSON
            cleaned = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                parsed = json.loads(cleaned)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass

    return None


def _extract_grounding_metadata(response: Any) -> tuple[list[str], list[dict[str, str]]]:
    """Récupère les requêtes de recherche et les sources web utilisées par Google Search Grounding."""
    queries: list[str] = []
    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        meta = getattr(candidate, "grounding_metadata", None)
        if not meta:
            continue

        web_queries = getattr(meta, "web_search_queries", None) or []
        for q in web_queries:
            if isinstance(q, str) and q.strip() and q.strip() not in queries:
                queries.append(q.strip())

        chunks = getattr(meta, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if not web:
                continue
            uri = getattr(web, "uri", None) or ""
            title = getattr(web, "title", None) or uri
            if uri and uri not in seen_urls:
                seen_urls.add(uri)
                sources.append({"title": str(title).strip(), "url": str(uri).strip()})

    return queries, sources


def _normalize_tracks_payload(
    data: dict[str, Any],
    library_lookup: set[tuple[str, str]],
) -> dict[str, Any]:
    """Normalise, déduplique et valide le payload JSON renvoyé par Gemini."""
    playlist_name = str(data.get("playlist_name") or "Ma Playlist IA").strip()[:100]
    description = str(data.get("description") or "Générée par Spootify AI avec Gemini.").strip()[:300]
    assistant_reply = str(data.get("assistant_reply") or "").strip()

    raw_tracks = data.get("tracks")
    if not isinstance(raw_tracks, list) or not raw_tracks:
        raise GeminiServiceError(
            "Gemini n'a renvoyé aucun morceau exploitable. Reformulez votre demande.",
            status_code=502,
            code="gemini_empty_tracks",
        )

    cleaned_tracks: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for item in raw_tracks:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artist") or item.get("artiste") or "").strip()
        title = str(item.get("title") or item.get("titre") or item.get("track") or "").strip()
        if not artist or not title:
            continue

        key = (artist.lower(), title.lower())
        if key in seen:
            continue
        seen.add(key)

        raw_source = str(item.get("source") or "").strip().lower()
        if key in library_lookup:
            source = "library"
        elif raw_source in ("library", "bibliotheque", "bibliothèque", "csv"):
            source = "library"
        else:
            source = "discovery"

        reason = str(item.get("reason") or item.get("raison") or "").strip()[:180]
        cleaned_tracks.append(
            {
                "artist": artist,
                "title": title,
                "source": source,
                "reason": reason,
            }
        )

    if not cleaned_tracks:
        raise GeminiServiceError(
            "Aucun couple Artiste / Titre valide n'a été généré par Gemini.",
            status_code=502,
            code="gemini_invalid_tracks",
        )

    return {
        "playlist_name": playlist_name,
        "description": description,
        "assistant_reply": assistant_reply,
        "tracks": cleaned_tracks,
    }


def _map_gemini_exception(exc: Exception) -> GeminiServiceError:
    msg = str(exc)
    low = msg.lower()
    if "429" in low or "resource_exhausted" in low or "quota" in low or "rate limit" in low:
        return GeminiServiceError(
            "Quota API Gemini dépassé ou limite de requêtes atteinte. Patientez quelques instants avant de réessayer.",
            status_code=429,
            code="gemini_quota_exceeded",
        )
    if "api_key_invalid" in low or "api key not valid" in low or "401" in low or "403" in low or "permission_denied" in low:
        return GeminiServiceError(
            "Clé API Gemini invalide ou non autorisée. Vérifiez GEMINI_API_KEY dans votre fichier .env.",
            status_code=401,
            code="gemini_auth_error",
        )
    if "timeout" in low or "timed out" in low or "connect" in low:
        return GeminiServiceError(
            "Impossible de joindre l'API Gemini (délai expiré ou problème réseau).",
            status_code=504,
            code="gemini_network_error",
        )
    return GeminiServiceError(
        f"Erreur lors de l'appel à Gemini : {msg[:240]}",
        status_code=502,
        code="gemini_error",
    )


def _build_hybrid_instruction(hybrid_mode: str, discovery_ratio: int, has_library: bool) -> str:
    if not has_library:
        return (
            "MODE DE SÉLECTION : Aucune bibliothèque CSV n'est importée. "
            "Propose 100 % de morceaux pertinents (source: \"discovery\") en t'appuyant sur la recherche Google si nécessaire."
        )

    if hybrid_mode == "auto":
        return (
            "MODE HYBRIDE PILOTÉ PAR LE PROMPT (AUTO) :\n"
            "- Analyse l'intention du prompt utilisateur :\n"
            "  • S'il demande explicitement ses propres morceaux / sa bibliothèque (ex. 'uniquement ma bibliothèque', 'mes favoris'), "
            "sélectionne STRICTEMENT des morceaux présents dans la bibliothèque CSV (source: \"library\").\n"
            "  • S'il demande des nouveautés, dernières sorties, découvertes ou critiques récentes, "
            "utilise impérativement la recherche web Google pour trouver de vraies sorties récentes et acclamées (source: \"discovery\"), "
            "en t'inspirant des artistes et goûts de sa bibliothèque.\n"
            "  • Sinon, réalise un mix intelligent et cohérent entre morceaux de sa bibliothèque (\"library\") et découvertes complémentaires (\"discovery\")."
        )

    if discovery_ratio <= 0:
        return (
            "MODE STRICT 100 % BIBLIOTHÈQUE :\n"
            "- Sélectionne UNIQUEMENT des morceaux figurant dans la bibliothèque CSV fournie ci-dessous "
            "(ou, si la bibliothèque liste des albums, UNIQUEMENT des titres issus de ces albums).\n"
            "- N'ajoute aucun artiste/album externe. Marque chaque titre avec source: \"library\"."
        )

    if discovery_ratio >= 100:
        return (
            "MODE STRICT 100 % DÉCOUVERTE :\n"
            "- Propose UNIQUEMENT des morceaux absents de la bibliothèque CSV (source: \"discovery\"), "
            "mais parfaitement alignés avec les goûts de l'utilisateur et le prompt.\n"
            "- Utilise la recherche Google pour vérifier les sorties récentes, albums acclamés et titres exacts."
        )

    lib_pct = 100 - discovery_ratio
    return (
        f"MODE MIX PERSONNALISÉ ({lib_pct} % Bibliothèque / {discovery_ratio} % Découverte) :\n"
        f"- Vise environ {lib_pct} % de morceaux issus de la bibliothèque CSV (source: \"library\") "
        f"et environ {discovery_ratio} % de découvertes externes cohérentes (source: \"discovery\").\n"
        "- Utilise la recherche Google pour les découvertes récentes ou factuelles."
    )


class GeminiService:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def _get_client(self) -> genai.Client:
        if not self.settings.is_gemini_configured:
            raise GeminiServiceError(
                "La clé GEMINI_API_KEY n'est pas configurée dans le fichier .env.",
                status_code=503,
                code="gemini_not_configured",
            )
        return genai.Client(api_key=self.settings.gemini_api_key)

    def _call_grounded_and_parse(
        self,
        *,
        system_instruction: str,
        user_contents: str,
        library_lookup: set[tuple[str, str]],
    ) -> tuple[dict[str, Any], list[str], list[dict[str, str]]]:
        client = self._get_client()

        try:
            response = client.models.generate_content(
                model=self.settings.gemini_model,
                contents=user_contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.7,
                ),
            )
        except Exception as exc:
            raise _map_gemini_exception(exc) from exc

        queries, sources = _extract_grounding_metadata(response)
        raw_text = (getattr(response, "text", None) or "").strip()
        parsed = _extract_json_object(raw_text)

        # Filet de sécurité : si la réponse groundée contient du texte non-JSON,
        # une 2e passe structurée (Pydantic) convertit la réponse sans perdre les sources web.
        if parsed is None:
            try:
                struct_resp = client.models.generate_content(
                    model=self.settings.gemini_model,
                    contents=(
                        "Convertis la réponse musicale ci-dessous en JSON strict correspondant au schéma demandé. "
                        "Ne perds aucun morceau ni aucune explication.\n\n"
                        f"RÉPONSE BRUTE :\n{raw_text}"
                    ),
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=_GeneratedPlaylistSchema,
                        temperature=0.1,
                    ),
                )
                parsed = _extract_json_object(getattr(struct_resp, "text", "") or "")
            except Exception as exc:
                raise _map_gemini_exception(exc) from exc

        if parsed is None:
            raise GeminiServiceError(
                "Impossible d'interpréter la réponse structurée de Gemini. Réessayez avec un prompt plus précis.",
                status_code=502,
                code="gemini_parse_error",
            )

        normalized = _normalize_tracks_payload(parsed, library_lookup)
        return normalized, queries, sources

    def generate_playlist(
        self,
        *,
        prompt: str,
        library_tracks: list[dict[str, Any]],
        hybrid_mode: str = "auto",
        discovery_ratio: int = 50,
        track_count: int = 20,
    ) -> dict[str, Any]:
        """Génère une playlist personnalisée avec Google Search Grounding activé."""
        library_context = build_library_context_for_prompt(library_tracks, prompt)
        hybrid_rule = _build_hybrid_instruction(
            hybrid_mode=hybrid_mode,
            discovery_ratio=discovery_ratio,
            has_library=bool(library_tracks),
        )
        library_lookup = {
            (t["artist"].strip().lower(), t["title"].strip().lower())
            for t in library_tracks
        }

        system_instruction = f"""Tu es un curateur musical d'élite et DJ expert qui crée des playlists Spotify sur mesure.
Tu disposes de l'outil Google Search en temps réel : UTILISE-LE systématiquement pour toute demande liée à l'actualité musicale, aux dernières sorties d'artistes, aux albums acclamés par la critique, aux classements ou aux collaborations récentes afin de garantir des titres réels, exacts et à jour.

{hybrid_rule}

{library_context}

RÈGLES STRICTES DE QUALITÉ :
1. Propose exactement {track_count} morceaux (sauf si l'utilisateur demande explicitement un autre nombre ou si le mode 100 % bibliothèque dispose de moins de morceaux pertinents).
2. Chaque morceau doit être un VRAI morceau existant sur Spotify, avec le nom d'artiste exact et le titre exact (sans inventer de chanson).
3. Évite les doublons et assure une progression musicale fluide.
4. Rédige le nom de la playlist, la description (max 220 caractères) et l'explication en français (ou dans la langue du prompt utilisateur).
5. FORMAT DE SORTIE OBLIGATOIRE : réponds UNIQUEMENT par un objet JSON valide (sans texte avant ni après) respectant exactement cette structure :
{{
  "playlist_name": "Nom accrocheur de la playlist",
  "description": "Courte description Spotify engageante",
  "assistant_reply": "Résumé chaleureux (2-3 phrases) expliquant tes choix musicaux et les recherches éventuelles effectuées.",
  "tracks": [
    {{
      "artist": "Nom exact de l'artiste",
      "title": "Titre exact du morceau",
      "source": "library" ou "discovery",
      "reason": "Courte justification (max 12 mots)"
    }}
  ]
}}"""

        normalized, queries, sources = self._call_grounded_and_parse(
            system_instruction=system_instruction,
            user_contents=f"Demande utilisateur : {prompt}",
            library_lookup=library_lookup,
        )

        if not normalized["assistant_reply"]:
            normalized["assistant_reply"] = (
                f"J'ai composé « {normalized['playlist_name']} » avec {len(normalized['tracks'])} titres adaptés à votre demande."
            )

        return {
            **normalized,
            "grounding_queries": queries,
            "grounding_sources": sources,
        }

    def refine_playlist(
        self,
        *,
        instruction: str,
        current_playlist: dict[str, Any],
        library_tracks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Affine une playlist existante via une interface conversationnelle avec Grounding."""
        library_context = build_library_context_for_prompt(library_tracks, instruction)
        library_lookup = {
            (t["artist"].strip().lower(), t["title"].strip().lower())
            for t in library_tracks
        }

        current_tracks = current_playlist.get("tracks") or []
        tracklist_text = "\n".join(
            f"{idx + 1}. {t.get('spotify_artist') or t['artist']} — {t.get('spotify_name') or t['title']} "
            f"[{t.get('source', 'discovery')}]"
            for idx, t in enumerate(current_tracks)
        )

        # Inclut les derniers échanges conversationnels pour le contexte
        history = current_playlist.get("messages") or []
        history_lines = []
        for msg in history[-8:]:
            role_label = "Utilisateur" if msg["role"] == "user" else "Assistant"
            history_lines.append(f"{role_label} : {msg['content']}")
        history_text = "\n".join(history_lines) if history_lines else "(Premier affinage)"

        system_instruction = f"""Tu es le curateur musical IA de Spootify AI. Tu modifies une playlist Spotify existante en réponse aux instructions conversationnelles de l'utilisateur.
Tu disposes de Google Search en temps réel : utilise-le impérativement si l'utilisateur demande un titre plus récent, une sortie récente, des morceaux similaires à la mode, ou des vérifications factuelles.

PLAYLIST ACTUELLE :
- Nom : {current_playlist['name']}
- Description : {current_playlist['description']}
- Prompt d'origine : {current_playlist.get('prompt', '')}
- Morceaux actuels ({len(current_tracks)}) :
{tracklist_text}

HISTORIQUE RÉCENT DE LA CONVERSATION :
{history_text}

{library_context}

RÈGLES DE MODIFICATION :
1. Applique précisément l'instruction de l'utilisateur (suppression, ajout, remplacement, réordonnancement, changement d'ambiance, renommage si demandé).
2. CONSERVE intacts (avec exactement le même artiste et le même titre) tous les morceaux de la playlist actuelle qui ne sont PAS concernés par la modification.
3. Renvoie la LISTE COMPLÈTE finale des morceaux après modification dans le champ "tracks".
4. Ne mets aucun doublon et ne crée que de vrais morceaux disponibles sur Spotify.
5. FORMAT DE SORTIE OBLIGATOIRE : réponds UNIQUEMENT par un objet JSON valide (sans texte avant ni après) :
{{
  "playlist_name": "Nom conservé ou mis à jour",
  "description": "Description conservée ou mise à jour",
  "assistant_reply": "Explication claire et concise (2-3 phrases) des modifications effectuées.",
  "tracks": [
    {{
      "artist": "Nom exact de l'artiste",
      "title": "Titre exact du morceau",
      "source": "library" ou "discovery",
      "reason": "Courte justification"
    }}
  ]
}}"""

        normalized, queries, sources = self._call_grounded_and_parse(
            system_instruction=system_instruction,
            user_contents=f"Instruction de modification : {instruction}",
            library_lookup=library_lookup,
        )

        if not normalized["assistant_reply"]:
            normalized["assistant_reply"] = (
                f"Playlist mise à jour : {len(normalized['tracks'])} titres au total."
            )

        return {
            **normalized,
            "grounding_queries": queries,
            "grounding_sources": sources,
        }
