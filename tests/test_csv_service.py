"""Tests du service CSV (format Albums 3 colonnes, format Morceaux, encodage/séparateur et résumé IA)."""

import pytest

from app.services.csv_service import (
    CsvFormatError,
    apply_mapping_to_csv,
    build_library_context_for_prompt,
    compute_library_stats,
    generate_template_csv,
    preview_csv,
)


def test_template_csv_has_exact_six_columns_and_auto_maps():
    raw = generate_template_csv()
    preview = preview_csv("modele.csv", raw)

    assert preview["delimiter"] == "\t"
    assert preview["headers"] == [
        "Artiste / Groupe",
        "Titre Album",
        "Favori",
        "Année de sortie initiale",
        "Genre (Lvl 1)",
        "Genre (Lvl 2)",
    ]
    assert preview["total_rows"] >= 20
    assert preview["suggested_mapping"]["artist"] == "Artiste / Groupe"
    assert preview["suggested_mapping"]["album"] == "Titre Album"
    assert preview["suggested_mapping"]["rating"] == "Favori"
    assert preview["suggested_mapping"]["year"] == "Année de sortie initiale"
    assert preview["suggested_mapping"]["genre"] == "Genre (Lvl 1)"
    assert preview["suggested_mapping"]["genre_lvl2"] == "Genre (Lvl 2)"
    assert preview["suggested_mapping"]["title"] is None

    entries = apply_mapping_to_csv(raw, preview["suggested_mapping"])
    assert len(entries) == preview["total_rows"]
    assert entries[0]["artist"] == "Daft Punk"
    assert entries[0]["album"] == "Random Access Memories"
    assert entries[0]["is_favorite"] is True
    assert entries[0]["year"] == "2013"
    assert entries[0]["genre"] == "Electronic"
    assert entries[0]["genre_lvl2"] == "French Touch"
    assert any(e["album"] == "good kid, m.A.A.d city" for e in entries)
    assert any(e["is_favorite"] is False for e in entries)

    context = build_library_context_for_prompt(entries, "Meilleurs morceaux de mes albums favoris")
    assert "ALBUMS" in context
    assert "Random Access Memories" in context
    assert "Electronic / French Touch" in context
    assert "2013" in context
    assert "★Favori (OUI)" in context
    assert "NOTE ÉCONOMIE DE RECHERCHE" in context


def test_minimal_two_column_csv_works_without_optional_columns():
    tsv = (
        "Artiste / Groupe\tTitre Album\n"
        "Radiohead\tIn Rainbows\n"
        "Daft Punk\tDiscovery\n"
    ).encode("utf-8")

    preview = preview_csv("minimal.csv", tsv)
    assert preview["suggested_mapping"]["artist"] == "Artiste / Groupe"
    assert preview["suggested_mapping"]["album"] == "Titre Album"
    assert preview["suggested_mapping"]["rating"] is None
    assert preview["suggested_mapping"]["year"] is None
    assert preview["suggested_mapping"]["genre"] is None
    assert preview["suggested_mapping"]["genre_lvl2"] is None

    entries = apply_mapping_to_csv(tsv, preview["suggested_mapping"])
    assert len(entries) == 2
    assert entries[0]["is_favorite"] is False
    assert entries[0]["genre"] == ""
    assert entries[0]["genre_lvl2"] == ""
    assert entries[0]["year"] == ""


def test_tab_delimiter_wins_even_when_album_titles_contain_many_commas():
    tsv = (
        "Artiste / Groupe\tTitre Album\tFavori OUI / NON\n"
        "Kendrick Lamar\tgood kid, m.A.A.d city\tOUI\n"
        "Tyler, The Creator\tCall Me If You Get Lost, The Estate Sale\tOUI\n"
        "Earth, Wind & Fire\tI Am, Greatest Hits, Vol. 1\tNON\n"
    ).encode("utf-8")

    preview = preview_csv("albums_tab.csv", tsv)
    assert preview["delimiter"] == "\t"
    entries = apply_mapping_to_csv(tsv, preview["suggested_mapping"])
    assert len(entries) == 3
    assert entries[1]["artist"] == "Tyler, The Creator"
    assert entries[1]["album"] == "Call Me If You Get Lost, The Estate Sale"


def test_french_excel_semicolon_cp1252_album_csv():
    csv_text = (
        "Artiste / Groupe;Titre Album;Favori OUI / NON\r\n"
        "L'Impératrice;Tako Tsubo;OUI\r\n"
        "Stromae;Racine carrée;NON\r\n"
        "L'Impératrice;Tako Tsubo;OUI\r\n"
    ).encode("cp1252")

    preview = preview_csv("excel_albums.csv", csv_text)
    assert preview["delimiter"] == ";"
    assert preview["suggested_mapping"]["artist"] == "Artiste / Groupe"
    assert preview["suggested_mapping"]["album"] == "Titre Album"
    assert preview["suggested_mapping"]["rating"] == "Favori OUI / NON"

    entries = apply_mapping_to_csv(csv_text, preview["suggested_mapping"])
    assert len(entries) == 2
    assert entries[0]["is_favorite"] is True
    assert entries[1]["is_favorite"] is False


def test_legacy_track_csv_still_supported():
    csv_text = (
        "Interprète;Chanson;Disque;Style;Sortie;Score;Ambiance\r\n"
        "L'Impératrice;Agitations tropicales;Odyssée;French Pop;2015-05-01;5/5;été, groovy\r\n"
        "Stromae;Formidable;Racine carrée;Électro;2013;3/5;mélancolique\r\n"
    ).encode("cp1252")

    preview = preview_csv("excel_fr.csv", csv_text)
    assert preview["suggested_mapping"]["artist"] == "Interprète"
    assert preview["suggested_mapping"]["title"] == "Chanson"
    assert preview["suggested_mapping"]["album"] == "Disque"

    tracks = apply_mapping_to_csv(csv_text, preview["suggested_mapping"])
    assert len(tracks) == 2
    assert tracks[0]["year"] == "2015"
    assert tracks[0]["is_favorite"] is True
    assert tracks[1]["is_favorite"] is False


def test_malformed_csv_raises_clear_error():
    with pytest.raises(CsvFormatError):
        preview_csv("empty.csv", b"")

    with pytest.raises(CsvFormatError):
        preview_csv("single_col.csv", b"OnlyOneColumn\nValue1\n")

    with pytest.raises(CsvFormatError):
        preview_csv("headers_only.csv", b"Artiste / Groupe,Titre Album,Favori OUI / NON\n")


def test_large_album_library_summarization_stays_compact():
    entries = [
        {
            "id": i,
            "artist": f"Artist {i % 45}",
            "title": "",
            "album": f"Album {i}",
            "genre": "",
            "year": "",
            "rating": "OUI" if i % 5 == 0 else "NON",
            "is_favorite": (i % 5 == 0),
            "tags": "",
        }
        for i in range(400)
    ]
    stats = compute_library_stats(entries)
    assert stats["total_tracks"] == 400
    assert stats["unique_artists"] == 45

    context = build_library_context_for_prompt(entries, "Soirée avec mes albums favoris")
    assert "400 albums" in context
    assert "EXTRAIT REPRÉSENTATIF" in context
    assert len(context) < 16000
