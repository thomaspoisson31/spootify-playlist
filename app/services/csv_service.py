"""Parsing flexible de bibliothèques CSV (format Albums ou Morceaux), mapping de colonnes et résumé IA."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import Counter
from typing import Any, Optional


class CsvFormatError(ValueError):
    """Erreur levée lorsqu'un fichier CSV est vide ou mal formaté."""


TEMPLATE_HEADERS = [
    "Artiste / Groupe",
    "Titre Album",
    "Favori",
    "Année de sortie initiale",
    "Genre (Lvl 1)",
    "Genre (Lvl 2)",
]

TEMPLATE_SAMPLE_ROWS = [
    ["Daft Punk", "Random Access Memories", "OUI", "2013", "Electronic", "French Touch"],
    ["Daft Punk", "Discovery", "OUI", "2001", "Electronic", "French Touch"],
    ["Tame Impala", "Currents", "OUI", "2015", "Rock", "Psychedelic Pop"],
    ["Fred again..", "Actual Life 3", "OUI", "2022", "Electronic", "UK Garage"],
    ["Parcels", "Parcels", "NON", "2018", "Pop", "Nu-Disco"],
    ["L'Impératrice", "Tako Tsubo", "OUI", "2021", "Pop", "French Pop"],
    ["Frank Ocean", "Blonde", "OUI", "2016", "R&B", "Alternative R&B"],
    ["Kendrick Lamar", "good kid, m.A.A.d city", "OUI", "2012", "Hip-Hop", "West Coast Rap"],
    ["Orelsan", "Civilisation", "NON", "2021", "Hip-Hop", "Rap Français"],
    ["Justice", "Cross", "OUI", "2007", "Electronic", "Electro House"],
    ["Khruangbin", "Mordechai", "OUI", "2020", "Soul", "Psychedelic Soul"],
    ["Radiohead", "In Rainbows", "OUI", "2007", "Rock", "Alternative Rock"],
    ["Arctic Monkeys", "AM", "NON", "2013", "Rock", "Indie Rock"],
    ["Rosalía", "MOTOMAMI", "NON", "2022", "Pop", "Experimental Pop"],
    ["Jamie xx", "In Colour", "OUI", "2015", "Electronic", "UK Bass"],
    ["Bad Bunny", "Un Verano Sin Ti", "NON", "2022", "Latin", "Reggaeton"],
    ["Billie Eilish", "HIT ME HARD AND SOFT", "OUI", "2024", "Pop", "Alt-Pop"],
    ["Bonobo", "Migration", "NON", "2017", "Electronic", "Downtempo"],
    ["Phoenix", "Wolfgang Amadeus Phoenix", "OUI", "2009", "Rock", "Indie Pop"],
    ["SZA", "SOS", "NON", "2022", "R&B", "Contemporary R&B"],
    ["Stromae", "Racine carrée", "NON", "2013", "Electronic", "Chanson Electro"],
    ["Bicep", "Bicep", "OUI", "2017", "Electronic", "Breakbeat"],
    ["Floating Points", "Cascade", "NON", "2024", "Electronic", "IDM"],
]

# IMPORTANT : l'ordre compte — "album" est évalué avant "title" et "genre_lvl2" avant "genre"
# afin d'éviter toute confusion entre « Titre Album »/« Titre » et « Genre (Lvl 2) »/« Genre (Lvl 1) ».
_FIELD_SYNONYMS: dict[str, list[str]] = {
    "artist": [
        "artiste / groupe",
        "artiste groupe",
        "artiste",
        "artist / band",
        "artist band",
        "artist",
        "artists",
        "artistes",
        "artist name",
        "artist_name",
        "nom artiste",
        "interprete",
        "groupe",
        "band",
        "auteur",
        "singer",
        "performer",
        "creator",
    ],
    "album": [
        "titre album",
        "titre d album",
        "titre de l album",
        "album title",
        "album name",
        "album_name",
        "nom album",
        "album",
        "disque",
        "record",
        "release",
    ],
    "rating": [
        "favori oui / non",
        "favori oui non",
        "favori",
        "favoris",
        "favorite",
        "favorites",
        "oui / non",
        "oui non",
        "note/favori",
        "note",
        "rating",
        "score",
        "liked",
        "like",
        "coeur",
        "stars",
        "etoiles",
    ],
    "year": [
        "annee de sortie initiale",
        "annee sortie initiale",
        "annee de sortie",
        "initial release year",
        "original release year",
        "annee",
        "year",
        "date",
        "release year",
        "release_year",
        "release date",
        "release_date",
        "sortie",
    ],
    "genre_lvl2": [
        "genre (lvl 2)",
        "genre lvl 2",
        "genre lvl2",
        "genre (level 2)",
        "genre level 2",
        "genre 2",
        "genre2",
        "subgenre",
        "sub genre",
        "sous genre",
        "sous-genre",
        "style secondaire",
    ],
    "genre": [
        "genre (lvl 1)",
        "genre lvl 1",
        "genre lvl1",
        "genre (level 1)",
        "genre level 1",
        "genre 1",
        "genre1",
        "genre",
        "genres",
        "style",
        "styles",
        "category",
        "categorie",
    ],
    "title": [
        "titre morceau",
        "titre du morceau",
        "track name",
        "track_name",
        "song name",
        "song_name",
        "morceau",
        "chanson",
        "track",
        "song",
        "titre",
        "title",
        "name",
        "nom",
    ],
    "tags": [
        "tags/ambiance",
        "tags",
        "tag",
        "ambiance",
        "mood",
        "moods",
        "vibe",
        "vibes",
        "keywords",
        "mots cles",
        "commentaire",
        "comments",
        "notes",
        "playlist",
    ],
}


def generate_template_csv() -> bytes:
    """Génère le modèle CSV délimité par tabulation (TAB, UTF-8 BOM) à 6 colonnes."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(TEMPLATE_HEADERS)
    writer.writerows(TEMPLATE_SAMPLE_ROWS)
    return buf.getvalue().encode("utf-8-sig")


def _normalize_header(text: str) -> str:
    cleaned = unicodedata.normalize("NFKD", text or "")
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    cleaned = cleaned.lower().strip()
    cleaned = re.sub(r"[\s_\-]+", " ", cleaned)
    return cleaned


def decode_csv_bytes(raw: bytes) -> tuple[str, str]:
    """Décode un fichier CSV en testant UTF-8-BOM, UTF-8, Windows-1252 puis Latin-1."""
    if not raw or not raw.strip():
        raise CsvFormatError("Le fichier CSV est vide.")

    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            if "\x00" in text:
                raise CsvFormatError(
                    "Le fichier semble être binaire et non un fichier texte CSV valide."
                )
            return text, enc
        except UnicodeDecodeError:
            continue

    raise CsvFormatError(
        "Impossible de décoder le fichier CSV. Enregistrez-le au format UTF-8."
    )


def detect_delimiter(sample_text: str) -> str:
    """Détecte de façon robuste le séparateur (TAB en priorité si cohérent, puis ; , |)."""
    lines = [line for line in sample_text.splitlines() if line.strip()][:30]
    if not lines:
        return "\t"

    header = lines[0]
    data_lines = lines[1:]

    # Évalue la cohérence du nombre de colonnes par séparateur (priorité à TAB en cas d'égalité,
    # car les titres d'albums contiennent souvent des virgules).
    best_sep: Optional[str] = None
    best_score: tuple[float, int, int] = (-1.0, -1, -1)
    priority = {"\t": 4, ";": 3, ",": 2, "|": 1}

    for sep in ("\t", ";", ",", "|"):
        header_count = header.count(sep)
        if header_count < 1:
            continue
        if data_lines:
            matching = sum(1 for ln in data_lines if ln.count(sep) == header_count)
            consistency = matching / len(data_lines)
        else:
            consistency = 1.0
        score = (round(consistency, 4), priority[sep], header_count)
        if score > best_score:
            best_score = score
            best_sep = sep

    if best_sep and best_score[0] >= 0.6:
        return best_sep

    sample = "\n".join(lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="\t;,|")
        return dialect.delimiter
    except csv.Error:
        return best_sep or "\t"


def suggest_column_mapping(headers: list[str]) -> dict[str, Optional[str]]:
    """Devine automatiquement le mapping des colonnes FR/EN."""
    mapping: dict[str, Optional[str]] = {
        "artist": None,
        "album": None,
        "rating": None,
        "year": None,
        "genre": None,
        "genre_lvl2": None,
        "title": None,
        "tags": None,
    }
    normalized = [(h, _normalize_header(h)) for h in headers]
    used: set[str] = set()

    # Passe 1 : correspondance exacte sur les synonymes
    for field, synonyms in _FIELD_SYNONYMS.items():
        for raw_h, norm_h in normalized:
            if raw_h in used:
                continue
            norm_no_slash = re.sub(r"\s*/\s*", " ", norm_h).strip()
            if norm_h in synonyms or norm_no_slash in synonyms:
                mapping[field] = raw_h
                used.add(raw_h)
                break

    # Passe 2 : correspondance partielle (sous-chaîne)
    for field, synonyms in _FIELD_SYNONYMS.items():
        if mapping[field] is not None:
            continue
        for raw_h, norm_h in normalized:
            if raw_h in used:
                continue
            if any(syn in norm_h for syn in synonyms):
                mapping[field] = raw_h
                used.add(raw_h)
                break

    return mapping


def parse_csv_raw(raw: bytes) -> tuple[str, str, list[str], list[dict[str, str]]]:
    """Parse le CSV en renvoyant (encoding, delimiter, headers, rows)."""
    text, encoding = decode_csv_bytes(raw)
    delimiter = detect_delimiter(text)

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows = [row for row in reader if any(cell.strip() for cell in row)]

    if not raw_rows:
        raise CsvFormatError("Aucune ligne de données détectée dans le fichier CSV.")

    headers = [h.strip() for h in raw_rows[0]]
    seen: dict[str, int] = {}
    clean_headers: list[str] = []
    for idx, h in enumerate(headers):
        base = h if h else f"Colonne_{idx + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        clean_headers.append(base if count == 0 else f"{base}_{count + 1}")

    if len(clean_headers) < 2:
        raise CsvFormatError(
            "Le fichier CSV doit contenir au moins 2 colonnes (ex. Artiste / Groupe et Titre Album). "
            "Vérifiez le séparateur utilisé."
        )

    data_rows: list[dict[str, str]] = []
    for row in raw_rows[1:]:
        padded = row + [""] * max(0, len(clean_headers) - len(row))
        record = {
            clean_headers[i]: padded[i].strip() for i in range(len(clean_headers))
        }
        if any(record.values()):
            data_rows.append(record)

    if not data_rows:
        raise CsvFormatError(
            "Le fichier CSV contient uniquement la ligne d'en-tête et aucune entrée."
        )

    return encoding, delimiter, clean_headers, data_rows


def preview_csv(filename: str, raw: bytes, max_preview: int = 8) -> dict[str, Any]:
    """Renvoie l'aperçu, le séparateur détecté et le mapping suggéré."""
    encoding, delimiter, headers, rows = parse_csv_raw(raw)
    suggested = suggest_column_mapping(headers)
    return {
        "filename": filename,
        "encoding": encoding,
        "delimiter": delimiter,
        "headers": headers,
        "suggested_mapping": suggested,
        "preview_rows": rows[:max_preview],
        "total_rows": len(rows),
    }


def _is_favorite_value(rating_str: str) -> bool:
    """Interprète une colonne Favori OUI / NON (ou notes : 5/5, Favori, Oui, ★, True...)."""
    if not rating_str:
        return False
    val = _normalize_header(rating_str)
    if val in ("non", "no", "false", "faux", "0", "n", "-", "none", "aucun"):
        return False
    if val in ("oui", "yes", "true", "vrai", "1", "o", "y", "x"):
        return True
    if any(tok in val for tok in ("favori", "favorite", "oui", "yes", "true", "liked", "like", "top", "coeur")):
        return True
    if "★" in rating_str or "❤" in rating_str or "♥" in rating_str:
        if rating_str.count("★") >= 4 or "❤" in rating_str or "♥" in rating_str:
            return True

    frac = re.match(r"^(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)$", val)
    if frac:
        num = float(frac.group(1).replace(",", "."))
        den = float(frac.group(2).replace(",", "."))
        return den > 0 and (num / den) >= 0.8

    num_match = re.match(r"^(\d+(?:[.,]\d+)?)$", val)
    if num_match:
        num = float(num_match.group(1).replace(",", "."))
        return num >= 4.0

    return False


def _extract_year(raw_year: str) -> str:
    if not raw_year:
        return ""
    match = re.search(r"\b(19\d{2}|20\d{2})\b", raw_year)
    return match.group(1) if match else raw_year[:10]


def apply_mapping_to_csv(
    raw: bytes, mapping: dict[str, Optional[str]]
) -> list[dict[str, Any]]:
    """Convertit les lignes CSV brutes en entrées normalisées (albums ou morceaux) selon le mapping."""
    _, _, headers, rows = parse_csv_raw(raw)
    header_set = set(headers)

    artist_col = mapping.get("artist")
    album_col = mapping.get("album")
    title_col = mapping.get("title")

    if not artist_col or artist_col not in header_set:
        raise CsvFormatError(
            "La colonne mappée pour « Artiste / Groupe » est introuvable dans le CSV."
        )

    has_valid_album = bool(album_col and album_col in header_set)
    has_valid_title = bool(title_col and title_col in header_set)
    if not has_valid_album and not has_valid_title:
        raise CsvFormatError(
            "Associez au moins « Titre Album » (ou une colonne « Titre » de morceau)."
        )

    def _get(row: dict[str, str], field: str) -> str:
        col = mapping.get(field)
        if not col or col not in header_set:
            return ""
        return row.get(col, "").strip()

    entries: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for row in rows:
        artist = _get(row, "artist")
        album = _get(row, "album")
        title = _get(row, "title")
        if not artist or (not album and not title):
            continue

        dedup_key = (artist.lower(), album.lower(), title.lower())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        rating = _get(row, "rating")
        entries.append(
            {
                "artist": artist,
                "title": title,
                "album": album,
                "genre": _get(row, "genre"),
                "genre_lvl2": _get(row, "genre_lvl2"),
                "year": _extract_year(_get(row, "year")),
                "rating": rating,
                "is_favorite": _is_favorite_value(rating),
                "tags": _get(row, "tags"),
            }
        )

    if not entries:
        raise CsvFormatError(
            "Aucune entrée valide (Artiste / Groupe + Titre Album ou Titre) n'a pu être extraite avec ce mapping."
        )

    return entries


def compute_library_stats(tracks: list[dict[str, Any]]) -> dict[str, Any]:
    """Calcule les statistiques globales de la bibliothèque."""
    artist_counter: Counter[str] = Counter()
    genre_counter: Counter[str] = Counter()
    tag_counter: Counter[str] = Counter()
    favorites_count = 0

    for t in tracks:
        if t.get("artist"):
            artist_counter[t["artist"]] += 1
        if t.get("is_favorite"):
            favorites_count += 1
        for genre_field in ("genre", "genre_lvl2"):
            raw_g = t.get(genre_field)
            if raw_g:
                for g in re.split(r"[,;/|]+", raw_g):
                    g_clean = g.strip()
                    if g_clean:
                        genre_counter[g_clean] += 1
        if t.get("tags"):
            for tag in re.split(r"[,;/|#]+", t["tags"]):
                tag_clean = tag.strip().lower()
                if tag_clean:
                    tag_counter[tag_clean] += 1

    return {
        "total_tracks": len(tracks),
        "unique_artists": len(artist_counter),
        "favorites_count": favorites_count,
        "top_artists": [
            {"name": name, "count": count}
            for name, count in artist_counter.most_common(15)
        ],
        "top_genres": [
            {"name": name, "count": count}
            for name, count in genre_counter.most_common(12)
        ],
        "top_tags": [
            {"name": name, "count": count}
            for name, count in tag_counter.most_common(15)
        ],
    }


def _is_album_library(entries: list[dict[str, Any]]) -> bool:
    if not entries:
        return False
    album_only = sum(1 for e in entries if e.get("album") and not e.get("title"))
    return album_only >= len(entries) * 0.5


def _format_entry_line(t: dict[str, Any], include_list_label: bool = False) -> str:
    if t.get("title"):
        parts = [f"{t['artist']} — {t['title']}"]
        meta = []
        if t.get("album"):
            meta.append(f"Album: {t['album']}")
    else:
        parts = [f"{t['artist']} — Album « {t['album']} »"]
        meta = []

    g1 = (t.get("genre") or "").strip()
    g2 = (t.get("genre_lvl2") or "").strip()
    if g1 and g2:
        meta.append(f"{g1} / {g2}")
    elif g1:
        meta.append(g1)
    elif g2:
        meta.append(g2)
    if t.get("year"):
        meta.append(t["year"])
    if t.get("is_favorite"):
        meta.append("★Favori (OUI)")
    elif t.get("rating"):
        meta.append(f"Favori: {t['rating']}")
    if t.get("tags"):
        meta.append(f"tags:{t['tags']}")
    if include_list_label and t.get("list_name"):
        src_prefix = "Playlist Spotify" if t.get("list_source_type") == "spotify_playlist" else "Liste"
        meta.append(f"{src_prefix}: {t['list_name']}")
    if meta:
        parts.append(f"({', '.join(meta)})")
    return " ".join(parts)


def build_library_context_for_prompt(
    tracks: list[dict[str, Any]], user_prompt: str = ""
) -> str:
    """
    Construit un contexte structuré à partir des listes actives cochées (listes CSV d'albums et/ou playlists Spotify)
    pour le prompt système Gemini.
    """
    if not tracks:
        return (
            "BIBLIOTHÈQUE UTILISATEUR : Aucune liste musicale active n'est cochée pour le moment. "
            "Suggère librement des morceaux adaptés au prompt en mode découverte."
        )

    # Recense les listes actives présentes dans les entrées
    list_buckets: dict[str, dict[str, Any]] = {}
    for t in tracks:
        lname = t.get("list_name") or "Bibliothèque principale"
        ltype = t.get("list_source_type") or "csv"
        bucket = list_buckets.setdefault(
            lname, {"name": lname, "source_type": ltype, "count": 0, "album_only": 0}
        )
        bucket["count"] += 1
        if t.get("album") and not t.get("title"):
            bucket["album_only"] += 1

    has_album_entries = any(t.get("album") and not t.get("title") for t in tracks)
    has_spotify_playlists = any(
        b["source_type"] == "spotify_playlist" for b in list_buckets.values()
    )
    multiple_lists = len(list_buckets) > 1
    is_albums = _is_album_library(tracks)
    unit_label = "albums" if is_albums else "entrées"
    unit_singular = "album" if is_albums else "titre"

    stats = compute_library_stats(tracks)
    artist_counts = Counter(t["artist"] for t in tracks if t.get("artist"))
    fav_artist_counts = Counter(
        t["artist"] for t in tracks if t.get("artist") and t.get("is_favorite")
    )

    scored_artists = sorted(
        artist_counts.keys(),
        key=lambda a: (artist_counts[a] + fav_artist_counts[a] * 2, artist_counts[a]),
        reverse=True,
    )
    top_artists_str = ", ".join(
        f"{a} ({artist_counts[a]} {unit_singular}{'s' if artist_counts[a] > 1 else ''}"
        f"{', ★' if fav_artist_counts[a] else ''})"
        for a in scored_artists[:35]
    )

    lines = [
        f"BIBLIOTHÈQUE MUSICALE ACTIVE DE L'UTILISATEUR ({stats['total_tracks']} {unit_label}, "
        f"{stats['unique_artists']} artistes/groupes distincts, {stats['favorites_count']} favoris) :",
    ]

    if list_buckets:
        sources_desc = []
        for b in list_buckets.values():
            kind = (
                "Playlist Spotify"
                if b["source_type"] == "spotify_playlist"
                else ("Liste CSV d'albums" if b["album_only"] >= b["count"] * 0.5 else "Liste CSV")
            )
            sources_desc.append(f"« {b['name']} » ({kind}, {b['count']} entrées)")
        lines.append(f"- Sources cochées par l'utilisateur : {'; '.join(sources_desc)}")

    lines.append(f"- Artistes / groupes favoris et récurrents : {top_artists_str}")

    if has_album_entries:
        lines.append(
            "- NOTE ALBUMS CSV : pour les entrées de type ALBUM (colonnes optionnelles Favori, Année de sortie initiale, "
            "Genre Lvl 1 / Lvl 2), lorsque tu sélectionnes un morceau issu de la bibliothèque (source: \"library\"), choisis "
            "un VRAI morceau emblématique ou adapté au prompt figurant sur l'un des albums listés (en privilégiant ceux marqués ★Favori), "
            "avec le nom exact de l'artiste et du morceau."
        )
        lines.append(
            "- NOTE ÉCONOMIE DE RECHERCHE : lorsque l'année de sortie initiale et les genres (Lvl 1 / Lvl 2) sont déjà fournis "
            "dans la liste CSV, appuie-toi directement dessus pour filtrer et affiner la sélection sans lancer de recherche web inutile."
        )

    if has_spotify_playlists:
        lines.append(
            "- NOTE PLAYLISTS SPOTIFY DE RÉFÉRENCE : l'utilisateur a inclus une ou plusieurs de ses playlists Spotify. "
            "Analyse leurs titres, artistes, albums et ambiances musicales pour comprendre ses goûts ; tu peux réutiliser "
            "directement des titres de ces playlists (source: \"library\") ou t'en inspirer pour des découvertes cohérentes (source: \"discovery\")."
        )

    if stats["top_genres"]:
        lines.append(
            "- Genres principaux : "
            + ", ".join(f"{g['name']} ({g['count']})" for g in stats["top_genres"])
        )
    if stats["top_tags"]:
        lines.append(
            "- Tags / ambiances fréquentes : "
            + ", ".join(f"{tg['name']} ({tg['count']})" for tg in stats["top_tags"])
        )

    if len(tracks) <= 140:
        lines.append(f"\nLISTE COMPLÈTE DES {unit_label.upper()} ACTIFS :")
        for t in tracks:
            lines.append(f"- {_format_entry_line(t, include_list_label=multiple_lists)}")
    else:
        tokens = [
            tok
            for tok in re.findall(r"[a-zA-ZÀ-ÿ0-9]{3,}", user_prompt.lower())
            if tok
            not in {
                "les", "des", "une", "pour", "avec", "dans", "mes", "mon", "sur",
                "plus", "très", "tres", "playlist", "morceaux", "titres", "musique",
                "chansons", "artistes", "albums", "faire", "cree", "crée", "génère",
                "genere", "the", "and", "for", "with", "from", "songs", "tracks",
            }
        ]

        scored_entries: list[tuple[int, dict[str, Any]]] = []
        for t in tracks:
            haystack = " ".join(
                [
                    t.get("artist", ""),
                    t.get("title", ""),
                    t.get("album", ""),
                    t.get("genre", ""),
                    t.get("genre_lvl2", ""),
                    t.get("year", ""),
                    t.get("tags", ""),
                    t.get("list_name", ""),
                ]
            ).lower()
            score = sum(3 for tok in tokens if tok in haystack)
            if t.get("is_favorite"):
                score += 2
            scored_entries.append((score, t))

        scored_entries.sort(key=lambda pair: pair[0], reverse=True)

        selected: list[dict[str, Any]] = []
        selected_ids: set[Any] = set()
        per_artist_cap: Counter[str] = Counter()

        for score, t in scored_entries:
            if len(selected) >= 70:
                break
            tid = t.get("id", id(t))
            if score >= 3 and per_artist_cap[t["artist"]] < 4:
                selected.append(t)
                selected_ids.add(tid)
                per_artist_cap[t["artist"]] += 1

        for _, t in scored_entries:
            if len(selected) >= 130:
                break
            tid = t.get("id", id(t))
            if tid in selected_ids:
                continue
            if per_artist_cap[t["artist"]] < 3:
                selected.append(t)
                selected_ids.add(tid)
                per_artist_cap[t["artist"]] += 1

        lines.append(
            f"\nEXTRAIT REPRÉSENTATIF ET PERTINENT DE LA BIBLIOTHÈQUE ACTIVE "
            f"({len(selected)} {unit_label} sélectionnés sur {len(tracks)}) :"
        )
        for t in selected:
            lines.append(f"- {_format_entry_line(t, include_list_label=multiple_lists)}")

    return "\n".join(lines)
