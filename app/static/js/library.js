/**
 * Gestion multi-listes musicales (CSV & Playlists Spotify) :
 * - Plusieurs listes avec cases à cocher pour activer/désactiver leur prise en compte par l'IA
 * - Upload CSV avec aperçu, nom de liste et mapping flexible
 * - Sélection & synchronisation de playlists du profil Spotify connecté
 */

import { api } from "./api.js";

const MAPPING_FIELDS = [
  { key: "artist", label: "Artiste / Groupe", required: true },
  { key: "album", label: "Titre Album", required: false },
  { key: "rating", label: "Favori (optionnel)", required: false },
  { key: "year", label: "Année de sortie initiale (optionnel)", required: false },
  { key: "genre", label: "Genre (Lvl 1) (optionnel)", required: false },
  { key: "genre_lvl2", label: "Genre (Lvl 2) (optionnel)", required: false },
  { key: "title", label: "Titre morceau (optionnel)", required: false },
  { key: "tags", label: "Tags / Ambiance (optionnel)", required: false },
];

export function initLibraryModule({
  showToast,
  switchView,
  onLibraryChanged,
  getAuthStatus,
}) {
  const fileInput = document.getElementById("csv-file-input");
  const dropzone = document.getElementById("csv-dropzone");
  const spotifySourceCard = document.getElementById("spotify-source-card");
  const openSpotifyPickerBtn = document.getElementById("btn-open-spotify-picker");
  const clearBtn = document.getElementById("btn-clear-library");
  const listsManagerSection = document.getElementById("lists-manager-section");
  const listsGrid = document.getElementById("library-lists-grid");
  const filterAllActiveBtn = document.getElementById("btn-filter-all-active");
  const loadedSection = document.getElementById("library-loaded-section");
  const searchInput = document.getElementById("library-search-input");

  // Studio quick-toggle elements
  const studioListsChips = document.getElementById("studio-lists-chips");
  const studioManageListsBtn = document.getElementById("btn-studio-manage-lists");

  // CSV mapping modal elements
  const dialog = document.getElementById("csv-mapping-dialog");
  const mappingForm = document.getElementById("csv-mapping-form");
  const listNameInput = document.getElementById("csv-list-name-input");
  const mappingMeta = document.getElementById("mapping-file-meta");
  const mappingGrid = document.getElementById("mapping-fields-grid");
  const previewTable = document.getElementById("csv-preview-table");
  const closeMappingBtn = document.getElementById("btn-close-mapping");
  const cancelMappingBtn = document.getElementById("btn-cancel-mapping");
  const confirmImportBtn = document.getElementById("btn-confirm-import");

  // Spotify playlist picker modal elements
  const spDialog = document.getElementById("spotify-picker-dialog");
  const spCloseBtn = document.getElementById("btn-close-spotify-picker");
  const spCancelBtn = document.getElementById("btn-cancel-spotify-picker");
  const spAuthAlert = document.getElementById("spotify-picker-auth-alert");
  const spAuthText = document.getElementById("spotify-picker-auth-text");
  const spSearchInput = document.getElementById("spotify-picker-search");
  const spListContainer = document.getElementById("spotify-picker-list");

  let pendingFile = null;
  let searchDebounce = null;
  let selectedListId = null;
  let cachedSpotifyPlaylists = [];

  function setButtonLoading(btn, loading) {
    btn.disabled = loading;
    btn.querySelector(".spinner")?.classList.toggle("hidden", !loading);
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text ?? "";
    return div.innerHTML;
  }

  function stripExtension(filename) {
    return (filename || "").replace(/\.(csv|tsv|txt)$/i, "").trim() || "Ma liste CSV";
  }

  async function toggleListEnabled(listId, enabled) {
    try {
      const data = await api.updateLibraryList(listId, { enabled }, selectedListId);
      renderLibraryData(data);
      if (onLibraryChanged) onLibraryChanged(data);
    } catch (err) {
      showToast(err.message, "error");
      await refreshLibrary(searchInput.value.trim());
    }
  }

  function renderStudioQuickLists(lists) {
    if (!studioListsChips) return;
    if (!lists.length) {
      studioListsChips.innerHTML =
        '<span class="muted-count">Aucune liste enregistrée — ajoutez un fichier CSV ou une playlist Spotify.</span>';
      return;
    }

    studioListsChips.innerHTML = lists
      .map((l) => {
        const icon = l.source_type === "spotify_playlist" ? "🎧" : "📄";
        const unit = l.is_album_list ? "albums" : "titres";
        return `
          <label class="studio-list-chip" title="${escapeHtml(l.name)} (${l.item_count} ${unit})">
            <input type="checkbox" data-studio-toggle-id="${l.id}" ${l.enabled ? "checked" : ""} />
            <span>${icon} ${escapeHtml(l.name)}</span>
            <span class="muted-count">(${l.item_count})</span>
          </label>
        `;
      })
      .join("");

    studioListsChips.querySelectorAll("input[data-studio-toggle-id]").forEach((cb) => {
      cb.addEventListener("change", () => {
        toggleListEnabled(Number(cb.dataset.studioToggleId), cb.checked);
      });
    });
  }

  function renderListsGrid(lists) {
    listsManagerSection.classList.toggle("hidden", !lists.length);
    filterAllActiveBtn?.classList.toggle("is-active", selectedListId === null);

    listsGrid.innerHTML = lists
      .map((l) => {
        const isSpotify = l.source_type === "spotify_playlist";
        const isSelected = selectedListId === l.id;
        const unit = l.is_album_list ? "albums" : "morceaux";
        const thumb = l.image_url
          ? `<img src="${escapeHtml(l.image_url)}" alt="" loading="lazy" />`
          : isSpotify
            ? "🎧"
            : "📄";
        const srcBadge = isSpotify
          ? '<span class="src-badge src-badge-spotify">Spotify</span>'
          : '<span class="src-badge src-badge-csv">CSV</span>';
        const favInfo = l.favorites_count > 0 ? ` • ★ ${l.favorites_count}` : "";

        return `
          <div class="list-card ${isSelected ? "is-selected" : ""} ${!l.enabled ? "is-disabled" : ""}" data-list-id="${l.id}">
            <input
              type="checkbox"
              class="list-checkbox"
              data-toggle-id="${l.id}"
              ${l.enabled ? "checked" : ""}
              aria-label="Prendre en compte ${escapeHtml(l.name)} pour l'IA"
              title="${l.enabled ? "Prise en compte par l'IA" : "Ignorée par l'IA"}"
            />
            <div class="list-thumb">${thumb}</div>
            <div class="list-card-body">
              <div class="list-card-title">${escapeHtml(l.name)}</div>
              <div class="list-card-meta">
                ${srcBadge}
                <span>${l.item_count} ${unit}${favInfo}</span>
              </div>
            </div>
            <div class="list-card-actions">
              ${
                isSpotify
                  ? `<button type="button" class="icon-btn btn-sync-list" data-sync-id="${l.id}" title="Resynchroniser depuis Spotify" aria-label="Resynchroniser ${escapeHtml(l.name)}">↻</button>`
                  : ""
              }
              <button type="button" class="icon-btn btn-delete-list" data-delete-id="${l.id}" title="Supprimer cette liste" aria-label="Supprimer ${escapeHtml(l.name)}">✕</button>
            </div>
          </div>
        `;
      })
      .join("");

    // Cocher / décocher une liste
    listsGrid.querySelectorAll(".list-checkbox").forEach((cb) => {
      cb.addEventListener("click", (e) => e.stopPropagation());
      cb.addEventListener("change", () => {
        toggleListEnabled(Number(cb.dataset.toggleId), cb.checked);
      });
    });

    // Sélection d'une liste pour inspecter son contenu
    listsGrid.querySelectorAll(".list-card").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("input, button")) return;
        const id = Number(card.dataset.listId);
        selectedListId = selectedListId === id ? null : id;
        refreshLibrary(searchInput.value.trim());
      });
    });

    // Synchroniser une playlist Spotify
    listsGrid.querySelectorAll(".btn-sync-list").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const id = Number(btn.dataset.syncId);
        btn.disabled = true;
        try {
          const data = await api.syncSpotifyList(id);
          selectedListId = id;
          renderLibraryData(data);
          if (onLibraryChanged) onLibraryChanged(data);
          showToast("Playlist Spotify synchronisée avec succès !");
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          btn.disabled = false;
        }
      });
    });

    // Supprimer une liste
    listsGrid.querySelectorAll(".btn-delete-list").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const id = Number(btn.dataset.deleteId);
        if (!confirm("Supprimer cette liste de votre bibliothèque locale ?")) return;
        try {
          if (selectedListId === id) selectedListId = null;
          const data = await api.deleteLibraryList(id);
          renderLibraryData(data);
          if (onLibraryChanged) onLibraryChanged(data);
          showToast("Liste supprimée.", "warning");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  function renderLibraryData(data) {
    const lists = data.lists || [];
    const activeLists = lists.filter((l) => l.enabled);
    const activeEntriesTotal = activeLists.reduce((acc, l) => acc + (l.item_count || 0), 0);
    selectedListId = data.selected_list_id ?? null;

    const count = data.stats?.total_tracks || 0;
    const tracks = data.tracks || [];
    const hasTitles = tracks.some((t) => Boolean(t.title));
    const hasGenres = tracks.some((t) => Boolean(t.genre));
    const hasGenresLvl2 = tracks.some((t) => Boolean(t.genre_lvl2));
    const hasYears = tracks.some((t) => Boolean(t.year));
    const hasTags = tracks.some((t) => Boolean(t.tags));
    const hasFavorites = tracks.some((t) => Boolean(t.rating || t.is_favorite));
    const showListColumn = selectedListId === null && lists.length > 1;
    const isAlbumMode = !hasTitles;
    const unitPlural = isAlbumMode ? "albums" : "entrées";

    // Sidebar badge = nombre de listes actives
    document.getElementById("sidebar-library-count").textContent = String(activeLists.length);

    // Studio hero badge
    const studioBadge = document.getElementById("studio-library-badge");
    if (activeLists.length > 0) {
      studioBadge.textContent = `📚 ${activeLists.length} liste${activeLists.length > 1 ? "s" : ""} active${activeLists.length > 1 ? "s" : ""} (${activeEntriesTotal} entrées)`;
    } else if (lists.length > 0) {
      studioBadge.textContent = "Aucune liste cochée (mode Découverte)";
    } else {
      studioBadge.textContent = "Aucune liste importée";
    }

    renderStudioQuickLists(lists);
    renderListsGrid(lists);

    clearBtn.classList.toggle("hidden", !lists.length);
    loadedSection.classList.toggle("hidden", !lists.length);
    dropzone.classList.toggle("compact", lists.length > 0);
    spotifySourceCard?.classList.toggle("compact", lists.length > 0);

    if (!lists.length) {
      return;
    }

    const selectedMeta = lists.find((l) => l.id === selectedListId) || null;
    const totalLabelEl = document.getElementById("stat-total-label");
    if (totalLabelEl) {
      totalLabelEl.textContent = selectedMeta
        ? `Entrées dans « ${selectedMeta.name} »`
        : "Entrées actives pour l'IA";
    }

    const tableTitleEl = document.getElementById("library-table-title");
    if (tableTitleEl) {
      tableTitleEl.textContent = selectedMeta
        ? `Contenu de « ${selectedMeta.name} »`
        : `Aperçu combiné (${activeLists.length} liste${activeLists.length > 1 ? "s" : ""} cochée${activeLists.length > 1 ? "s" : ""})`;
    }

    document.getElementById("stat-total-tracks").textContent = String(count);
    document.getElementById("stat-filename").textContent = selectedMeta
      ? selectedMeta.source_type === "spotify_playlist"
        ? "Playlist Spotify"
        : selectedMeta.source_ref
      : `${activeLists.length} / ${lists.length} liste(s) cochée(s)`;
    document.getElementById("stat-unique-artists").textContent = String(data.stats.unique_artists || 0);
    document.getElementById("stat-favorites").textContent = String(data.stats.favorites_count || 0);

    const topArtistsEl = document.getElementById("top-artists-list");
    topArtistsEl.innerHTML =
      (data.stats.top_artists || [])
        .slice(0, 12)
        .map((a) => `<span class="meta-pill">${escapeHtml(a.name)}<span>${a.count}</span></span>`)
        .join("") || '<span class="muted-count">Cochez au moins une liste pour alimenter le profil IA.</span>';

    const topGenresEl = document.getElementById("top-genres-list");
    const genrePills = (data.stats.top_genres || [])
      .slice(0, 8)
      .map((g) => `<span class="meta-pill">${escapeHtml(g.name)}<span>${g.count}</span></span>`);
    const tagPills = (data.stats.top_tags || [])
      .slice(0, 6)
      .map((t) => `<span class="meta-pill">#${escapeHtml(t.name)}<span>${t.count}</span></span>`);
    topGenresEl.innerHTML =
      [...genrePills, ...tagPills].join("") ||
      '<span class="muted-count">Gemini interprète automatiquement les artistes, albums et morceaux de vos listes actives.</span>';

    // Colonnes dynamiques
    const columns = [{ key: "artist", label: "Artiste / Groupe" }];
    if (hasTitles) columns.push({ key: "title", label: "Titre" });
    columns.push({ key: "album", label: "Titre Album" });
    if (hasFavorites) columns.push({ key: "favorite", label: "Favori" });
    if (hasYears) columns.push({ key: "year", label: "Année" });
    if (hasGenres) columns.push({ key: "genre", label: "Genre (Lvl 1)" });
    if (hasGenresLvl2) columns.push({ key: "genre_lvl2", label: "Genre (Lvl 2)" });
    if (hasTags) columns.push({ key: "tags", label: "Tags" });
    if (showListColumn) columns.push({ key: "list_name", label: "Liste" });

    const thead = document.getElementById("library-table-head");
    if (thead) {
      thead.innerHTML = `<tr>${columns.map((c) => `<th>${escapeHtml(c.label)}</th>`).join("")}</tr>`;
    }

    const tbody = document.getElementById("library-table-body");
    tbody.innerHTML = tracks
      .map((t) => {
        const cells = columns.map((c) => {
          if (c.key === "artist") return `<td><strong>${escapeHtml(t.artist)}</strong></td>`;
          if (c.key === "title") return `<td>${escapeHtml(t.title || "—")}</td>`;
          if (c.key === "album") return `<td>${escapeHtml(t.album || "—")}</td>`;
          if (c.key === "favorite") {
            if (!t.rating && !t.is_favorite && t.list_source_type === "spotify_playlist") {
              return '<td><span class="muted-count">—</span></td>';
            }
            const label = t.is_favorite ? `★ ${escapeHtml(t.rating || "OUI")}` : escapeHtml(t.rating || "NON");
            return `<td>${t.is_favorite ? `<span class="fav-star">${label}</span>` : `<span class="muted-count">${label}</span>`}</td>`;
          }
          if (c.key === "list_name") {
            const cls = t.list_source_type === "spotify_playlist" ? "src-badge-spotify" : "src-badge-csv";
            return `<td><span class="src-badge ${cls}">${escapeHtml(t.list_name)}</span></td>`;
          }
          return `<td>${escapeHtml(t[c.key] || "—")}</td>`;
        });
        return `<tr>${cells.join("")}</tr>`;
      })
      .join("");

    const shown = tracks.length;
    document.getElementById("library-table-footer").textContent =
      data.total_filtered > shown
        ? `Affichage de ${shown} ${unitPlural} sur ${data.total_filtered} correspondants.`
        : `${data.total_filtered} entrée(s) affichée(s).`;
  }

  async function refreshLibrary(query = "") {
    try {
      const data = await api.getLibrary(query, 100, 0, selectedListId);
      renderLibraryData(data);
      if (onLibraryChanged) onLibraryChanged(data);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ==================== CSV UPLOAD & MAPPING ====================

  function openMappingDialog(preview) {
    const delimLabel = preview.delimiter === "\t" ? "Tabulation" : `« ${preview.delimiter} »`;
    mappingMeta.textContent = `${preview.filename} • ${preview.total_rows} lignes • Séparateur ${delimLabel} • Encodage ${preview.encoding}`;
    listNameInput.value = stripExtension(preview.filename);

    mappingGrid.innerHTML = MAPPING_FIELDS.map((field) => {
      const suggested = preview.suggested_mapping?.[field.key] || "";
      const optionsHtml = [
        `<option value="">${field.required ? "— Sélectionner —" : "— Ignorer —"}</option>`,
        ...preview.headers.map(
          (h) =>
            `<option value="${escapeHtml(h)}" ${h === suggested ? "selected" : ""}>${escapeHtml(h)}</option>`
        ),
      ].join("");

      return `
        <div class="mapping-field">
          <label for="map-${field.key}">
            ${field.label} ${field.required ? '<span class="req">*</span>' : ""}
          </label>
          <select id="map-${field.key}" name="${field.key}" class="select-input" ${field.required ? "required" : ""}>
            ${optionsHtml}
          </select>
        </div>
      `;
    }).join("");

    const headHtml = `<thead><tr>${preview.headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>`;
    const bodyHtml = `<tbody>${preview.preview_rows
      .map(
        (row) =>
          `<tr>${preview.headers.map((h) => `<td>${escapeHtml(row[h] || "")}</td>`).join("")}</tr>`
      )
      .join("")}</tbody>`;
    previewTable.innerHTML = headHtml + bodyHtml;

    dialog.showModal();
  }

  async function handleFileSelected(file) {
    if (!file) return;
    pendingFile = file;
    try {
      const preview = await api.previewCsv(file);
      openMappingDialog(preview);
    } catch (err) {
      pendingFile = null;
      showToast(err.message, "error");
    } finally {
      fileInput.value = "";
    }
  }

  fileInput.addEventListener("change", (e) => {
    handleFileSelected(e.target.files?.[0]);
  });

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("drag-over");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-over"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("drag-over");
    handleFileSelected(e.dataTransfer?.files?.[0]);
  });

  closeMappingBtn.addEventListener("click", () => dialog.close());
  cancelMappingBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) dialog.close();
  });

  mappingForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!pendingFile) return;

    const formData = new FormData(mappingForm);
    const mapping = {};
    for (const f of MAPPING_FIELDS) {
      const val = String(formData.get(f.key) || "").trim();
      mapping[f.key] = val || null;
    }

    if (!mapping.artist || (!mapping.album && !mapping.title)) {
      showToast(
        "Veuillez associer au minimum « Artiste / Groupe » et « Titre Album » (ou « Titre morceau »).",
        "error"
      );
      return;
    }

    const listName = listNameInput.value.trim() || stripExtension(pendingFile.name);
    setButtonLoading(confirmImportBtn, true);
    try {
      const data = await api.importCsv(pendingFile, mapping, listName);
      dialog.close();
      pendingFile = null;
      selectedListId = data.selected_list_id;
      renderLibraryData(data);
      if (onLibraryChanged) onLibraryChanged(data);
      showToast(`Liste « ${listName} » ajoutée et activée pour l'IA !`);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setButtonLoading(confirmImportBtn, false);
    }
  });

  // ==================== SPOTIFY PLAYLIST PICKER ====================

  function renderSpotifyPickerList(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const filtered = cachedSpotifyPlaylists.filter(
      (p) =>
        !q ||
        p.name.toLowerCase().includes(q) ||
        (p.owner_name || "").toLowerCase().includes(q)
    );

    if (!filtered.length) {
      spListContainer.innerHTML =
        '<div class="empty-history">Aucune playlist Spotify correspondante.</div>';
      return;
    }

    spListContainer.innerHTML = filtered
      .map((pl) => {
        const thumb = pl.image_url
          ? `<img src="${escapeHtml(pl.image_url)}" alt="" loading="lazy" />`
          : "♫";
        const vis = pl.public === false ? "Privée" : pl.public === true ? "Publique" : "";
        const metaParts = [
          `${pl.track_count} titre${pl.track_count > 1 ? "s" : ""}`,
          vis,
          pl.owner_name ? `par ${pl.owner_name}` : "",
        ].filter(Boolean);
        const btnText = pl.already_imported ? "Mettre à jour" : "Importer";
        const btnCls = pl.already_imported ? "btn-secondary" : "btn-spotify";

        return `
          <div class="sp-playlist-row">
            <div class="list-thumb">${thumb}</div>
            <div class="sp-playlist-info">
              <div class="sp-playlist-name">${escapeHtml(pl.name)}</div>
              <div class="sp-playlist-meta">${escapeHtml(metaParts.join(" • "))}</div>
            </div>
            <button type="button" class="btn ${btnCls} btn-import-sp" data-sp-id="${escapeHtml(pl.id)}" data-sp-name="${escapeHtml(pl.name)}">
              ${btnText}
            </button>
          </div>
        `;
      })
      .join("");

    spListContainer.querySelectorAll(".btn-import-sp").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const spId = btn.dataset.spId;
        const spName = btn.dataset.spName;
        btn.disabled = true;
        btn.textContent = "Import...";
        try {
          const data = await api.importSpotifyPlaylist(spId, spName);
          selectedListId = data.selected_list_id;
          renderLibraryData(data);
          if (onLibraryChanged) onLibraryChanged(data);
          spDialog.close();
          showToast(`Playlist Spotify « ${spName} » importée et activée pour l'IA !`);
        } catch (err) {
          showToast(err.message, "error");
          btn.disabled = false;
          btn.textContent = "Importer";
        }
      });
    });
  }

  async function openSpotifyPicker() {
    spSearchInput.value = "";
    spAuthAlert.classList.add("hidden");
    spListContainer.innerHTML = '<div class="empty-history">Chargement de vos playlists Spotify...</div>';
    spDialog.showModal();

    const auth = getAuthStatus ? getAuthStatus() : null;
    if (!auth || !auth.connected) {
      spAuthAlert.classList.remove("hidden");
      spAuthText.innerHTML =
        'Connectez d\'abord votre compte Spotify pour choisir parmi vos playlists. <a href="/auth/login" class="btn btn-spotify" style="margin-left:8px;padding:4px 12px;font-size:12px;">Connecter Spotify</a>';
      spListContainer.innerHTML = "";
      return;
    }

    if (auth.can_read_playlists === false) {
      spAuthAlert.classList.remove("hidden");
      spAuthText.innerHTML =
        'Votre session Spotify actuelle n\'inclut pas encore l\'autorisation de lecture de vos playlists privées. <a href="/auth/login?force=true" class="btn btn-spotify" style="margin-left:8px;padding:4px 12px;font-size:12px;">Autoriser la lecture Spotify</a>';
      spListContainer.innerHTML = "";
      return;
    }

    try {
      cachedSpotifyPlaylists = await api.getSpotifyUserPlaylists();
      renderSpotifyPickerList("");
    } catch (err) {
      if (err.code === "spotify_missing_read_scope") {
        spAuthAlert.classList.remove("hidden");
        spAuthText.innerHTML =
          'Autorisation de lecture Spotify requise. <a href="/auth/login?force=true" class="btn btn-spotify" style="margin-left:8px;padding:4px 12px;font-size:12px;">Reconnecter Spotify</a>';
        spListContainer.innerHTML = "";
      } else {
        spListContainer.innerHTML = `<div class="empty-history">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  openSpotifyPickerBtn?.addEventListener("click", openSpotifyPicker);
  spotifySourceCard?.addEventListener("click", openSpotifyPicker);
  spotifySourceCard?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      openSpotifyPicker();
    }
  });
  spCloseBtn?.addEventListener("click", () => spDialog.close());
  spCancelBtn?.addEventListener("click", () => spDialog.close());
  spDialog?.addEventListener("click", (e) => {
    if (e.target === spDialog) spDialog.close();
  });
  spSearchInput?.addEventListener("input", () => {
    renderSpotifyPickerList(spSearchInput.value);
  });

  // Filtre "Toutes les listes actives"
  filterAllActiveBtn?.addEventListener("click", () => {
    selectedListId = null;
    refreshLibrary(searchInput.value.trim());
  });

  // Raccourci depuis le Studio
  studioManageListsBtn?.addEventListener("click", () => {
    if (switchView) switchView("library");
  });

  // Recherche dans le tableau
  searchInput.addEventListener("input", () => {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      refreshLibrary(searchInput.value.trim());
    }, 220);
  });

  // Vider toutes les listes
  clearBtn.addEventListener("click", async () => {
    if (!confirm("Supprimer toutes les listes musicales sauvegardées localement ?")) return;
    try {
      selectedListId = null;
      await api.clearLibrary();
      await refreshLibrary("");
      showToast("Toutes les listes locales ont été supprimées.", "warning");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  return { refreshLibrary };
}
