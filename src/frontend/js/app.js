/**
 * Contrôleur principal du portail web SatViewer (orchestration des 5 zones UI).
 */

import { ApiClient } from "./api.js";
import { decodeGeoArrowIpcToFeatures } from "./directArco.js";
import { MapEngine } from "./mapEngine.js";
import { TelemetryCollector, formatBytes, formatDuration } from "./telemetry.js";

const CUSTOM_CATALOGS_KEY = "satviewer_custom_catalogs";

const BAND_ALIASES = {
  blue: ["blue", "B02", "b02"],
  green: ["green", "B03", "b03"],
  red: ["red", "B04", "b04"],
  nir: ["nir", "B08", "b08"],
  swir16: ["swir16", "B11", "b11"],
  swir22: ["swir22", "B12", "b12"],
  visual: ["visual", "TCI", "tci"],
};

function resolveStacAssetHref(assetsMap, requestedKey) {
  if (!assetsMap) return null;
  if (assetsMap[requestedKey]?.href) return assetsMap[requestedKey].href;
  const aliases = BAND_ALIASES[requestedKey.toLowerCase()] || [];
  for (const alias of aliases) {
    if (assetsMap[alias]?.href) return assetsMap[alias].href;
  }
  return null;
}

/**
 * Déduplique les items Sentinel-2 par tuile MGRS afin de couvrir toute une chaîne de montagnes
 * (en priorisant les emprises les plus complètes et les moins nuageuses, maxPerTile par tuile MGRS).
 */
function selectBestItemsPerMgrsTile(items, maxPerTile = 1, maxTotal = 16, targetBbox = null) {
  const byTile = new Map();
  for (const it of items) {
    if (!it.bbox || it.bbox.length !== 4) continue;
    // Filtre les tuiles périphériques qui effleurent à peine la zone cible
    if (targetBbox) {
      const cx = (it.bbox[0] + it.bbox[2]) / 2;
      const cy = (it.bbox[1] + it.bbox[3]) / 2;
      if (
        cx < targetBbox[0] - 0.9 ||
        cx > targetBbox[2] + 0.9 ||
        cy < targetBbox[1] - 0.6 ||
        cy > targetBbox[3] + 0.6
      ) {
        continue;
      }
    }
    const p = it.properties || {};
    const mgrs =
      (p["mgrs:utm_zone"] && p["mgrs:latitude_band"] && p["mgrs:grid_square"]
        ? `${p["mgrs:utm_zone"]}${p["mgrs:latitude_band"]}${p["mgrs:grid_square"]}`
        : it.id.split("_")[1] || it.id);
    if (!byTile.has(mgrs)) byTile.set(mgrs, []);
    byTile.get(mgrs).push(it);
  }

  const bboxArea = (b) => Math.abs((b[2] - b[0]) * (b[3] - b[1]));
  const selected = [];
  // Premier passage : meilleure scène (emprise la plus large + faible couverture nuageuse) par tuile MGRS
  for (const list of byTile.values()) {
    list.sort((a, b) => {
      const areaDiff = bboxArea(b.bbox) - bboxArea(a.bbox);
      if (Math.abs(areaDiff) > 0.25) return areaDiff;
      return (a.cloud_cover ?? 100) - (b.cloud_cover ?? 100);
    });
    if (list[0]) selected.push(list[0]);
  }
  // Deuxième passage : ajoute une seconde orbite si nécessaire pour combler les bords de fauchée
  if (maxPerTile > 1) {
    for (const list of byTile.values()) {
      for (let i = 1; i < Math.min(maxPerTile, list.length); i += 1) {
        if (selected.length < maxTotal) selected.push(list[i]);
      }
    }
  }
  return selected.slice(0, maxTotal);
}

class SatViewerApp {
  constructor() {
    this.telemetry = new TelemetryCollector();
    this.api = new ApiClient(this.telemetry);
    this.presets = null;
    this.catalogs = [];
    this.stacItems = [];
    this.stacPages = [];
    this.stacPageIndex = -1;
    this.stacNextToken = null;
    this.stacNextLink = null;
    this.lastSearchQuery = null;
    this.selectedStacItems = new Map();
    this.selectedStacIds = new Set();
    this.highlightedStacId = null;
    this.layers = [];
    this.selectedLayerId = null;
    this.inspectorActive = false;
    this.currentZoom = 5.2;
    this._notifiedTileErrors = new Set();

    this.mapEngine = new MapEngine("map", {
      apiClient: this.api,
      telemetry: this.telemetry,
      onMapClick: (info) => this.handleMapClick(info),
      onFootprintClick: (itemId) => this.highlightStacItem(itemId, true),
      onCursorMove: ({ lat, lon, zoom }) => {
        this.currentZoom = zoom;
        document.getElementById("stat-coords").textContent = `Lat ${lat.toFixed(4)}, Lon ${lon.toFixed(4)}`;
        document.getElementById("stat-zoom").textContent = `z ${zoom.toFixed(1)}`;
        this.renderLayersList();
      },
      onDirectFallback: (layerId, reason) => this.fallbackLayerToBackend(layerId, reason),
      onTileError: (layerId, status, message) => {
        const key = `${layerId}:${status}`;
        if (this._notifiedTileErrors.has(key)) return;
        this._notifiedTileErrors.add(key);
        this.toast(`Tuile bloquée/erreur (${status}) : ${message}`, true);
      },
    });

    this.bindUiEvents();
    this.bindTelemetryUi();
    this.init();
  }

  async init() {
    try {
      const [presets, serverCatalogs] = await Promise.all([
        this.api.getPresets(),
        this.api.getCatalogs(),
      ]);
      this.presets = presets;
      this.catalogs = [...serverCatalogs, ...this.loadCustomCatalogs()];

      this.populateBasemaps(presets.basemaps);
      this.populateExamples(presets.examples);
      this.populateCatalogSelect();
      await this.loadCollectionsForSelectedCatalog();
      await this.refreshAuthStatus();
    } catch (err) {
      this.toast(`Erreur d'initialisation : ${err.message}`, true);
    }
  }

  loadCustomCatalogs() {
    try {
      const saved = JSON.parse(localStorage.getItem(CUSTOM_CATALOGS_KEY) || "[]");
      return Array.isArray(saved) ? saved : [];
    } catch {
      return [];
    }
  }

  saveCustomCatalogs(customList) {
    localStorage.setItem(CUSTOM_CATALOGS_KEY, JSON.stringify(customList));
  }

  toast(message, isError = false) {
    const container = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast${isError ? " error" : ""}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), isError ? 5000 : 3200);
  }

  bindUiEvents() {
    // Bascules panneaux latéraux
    document.getElementById("btn-toggle-left").addEventListener("click", (e) => {
      const panel = document.getElementById("left-panel");
      panel.classList.toggle("collapsed");
      e.currentTarget.classList.toggle("active", !panel.classList.contains("collapsed"));
    });

    document.getElementById("btn-toggle-right").addEventListener("click", (e) => {
      const panel = document.getElementById("right-panel");
      panel.classList.toggle("collapsed");
      e.currentTarget.classList.toggle("active", !panel.classList.contains("collapsed"));
    });

    // Onglets panneau gauche
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      });
    });

    // Fonds cartographiques
    document.getElementById("basemap-select").addEventListener("change", (e) => {
      this.mapEngine.setBasemap(e.target.value);
    });

    // Mode 3D & Globe
    const btn3d = document.getElementById("btn-toggle-3d");
    const chkTerrain = document.getElementById("chk-terrain-enabled");
    const toggle3D = (enabled) => {
      btn3d.classList.toggle("active", enabled);
      chkTerrain.checked = enabled;
      this.mapEngine.setTerrain({ enabled });
      this.mapEngine.set3DView(enabled);
    };
    btn3d.addEventListener("click", () => toggle3D(!btn3d.classList.contains("active")));
    chkTerrain.addEventListener("change", (e) => toggle3D(e.target.checked));

    document.getElementById("rng-exaggeration").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      document.getElementById("lbl-exaggeration").textContent = `${val.toFixed(1)}x`;
      this.mapEngine.setTerrain({ exaggeration: val });
    });

    document.getElementById("chk-hillshade").addEventListener("change", (e) => {
      this.mapEngine.setTerrain({ hillshade: e.target.checked });
    });

    document.getElementById("btn-toggle-globe").addEventListener("click", (e) => {
      const next = !e.currentTarget.classList.contains("active");
      e.currentTarget.classList.toggle("active", next);
      this.mapEngine.toggleGlobe(next);
    });

    // Afficher / masquer les emprises des images STAC sur la carte
    document.getElementById("btn-toggle-footprints").addEventListener("click", (e) => {
      const next = !e.currentTarget.classList.contains("active");
      e.currentTarget.classList.toggle("active", next);
      this.mapEngine.setFootprintsVisible(next);
      this.toast(next ? "Emprises des images affichées." : "Emprises des images masquées.");
    });

    // Inspecteur au clic
    const btnInsp = document.getElementById("btn-toggle-inspector");
    btnInsp.addEventListener("click", () => {
      this.inspectorActive = !this.inspectorActive;
      btnInsp.classList.toggle("active", this.inspectorActive);
      document.getElementById("inspector-card").classList.toggle("hidden", !this.inspectorActive);
    });
    document.getElementById("btn-close-inspector").addEventListener("click", () => {
      this.inspectorActive = false;
      btnInsp.classList.remove("active");
      document.getElementById("inspector-card").classList.add("hidden");
    });

    // Dessin emprise BBOX
    document.getElementById("btn-draw-bbox").addEventListener("click", (e) => {
      const next = !e.currentTarget.classList.contains("active");
      e.currentTarget.classList.toggle("active", next);
      this.mapEngine.setBboxDrawMode(next);
      if (next) this.toast("Cliquez deux coins opposés sur la carte pour définir l'emprise STAC.");
    });

    // Recherche STAC & pagination
    document.getElementById("stac-catalog-select").addEventListener("change", () => {
      this.loadCollectionsForSelectedCatalog();
    });
    document.getElementById("stac-search-form").addEventListener("submit", (e) => {
      e.preventDefault();
      this.executeStacSearch(false);
    });
    document.getElementById("btn-stac-prev").addEventListener("click", () => {
      this.goToPreviousStacPage();
    });
    document.getElementById("btn-stac-next").addEventListener("click", () => {
      this.executeStacSearch(true);
    });
    document.getElementById("btn-stac-select-all").addEventListener("click", () => {
      this.selectAllCurrentPageItems();
    });
    document.getElementById("btn-stac-clear-selection").addEventListener("click", () => {
      this.clearStacSelection();
    });
    document.getElementById("btn-stac-clear-footprints").addEventListener("click", () => {
      this.clearStacFootprints();
    });
    document.getElementById("btn-create-mosaic").addEventListener("click", () => {
      const sortStrategy = document.getElementById("stac-mosaic-sort")?.value || "cloud_asc";
      this.createMosaicFromSelectedItems(null, { sort_strategy: sortStrategy });
    });

    // Remise à zéro des couches affichées
    document.getElementById("btn-clear-layers").addEventListener("click", () => {
      this.clearAllLayers();
    });

    // Onglet Bâtiments OSM (GeoParquet 1.1 Overture Maps -> GeoArrow)
    document.getElementById("osm-buildings-form").addEventListener("submit", (e) => {
      e.preventDefault();
      this.loadOsmBuildings();
    });
    document.querySelectorAll(".btn-osm-city").forEach((btn) => {
      btn.addEventListener("click", () => {
        const bbox = btn.dataset.bbox.split(",").map(Number);
        const city = btn.dataset.city;
        this.mapEngine.fitBounds(bbox);
        this.loadOsmBuildings({ explicitBbox: bbox, cityLabel: city });
      });
    });

    // Chargement direct par URL
    document.getElementById("direct-url-form").addEventListener("submit", (e) => {
      e.preventDefault();
      this.loadDirectUrl();
    });

    // Export / Import état JSON (EX-F-25)
    document.getElementById("btn-export-state").addEventListener("click", () => this.exportViewState());
    document.getElementById("btn-import-state").addEventListener("click", () => {
      document.getElementById("input-import-file").click();
    });
    document.getElementById("input-import-file").addEventListener("change", (e) => {
      if (e.target.files?.[0]) this.importViewState(e.target.files[0]);
    });

    // Modale Paramètres (Catalogues personnalisés + Credentials session)
    const modal = document.getElementById("settings-modal");
    document.getElementById("btn-open-settings").addEventListener("click", () => {
      modal.classList.remove("hidden");
      this.refreshAuthStatus();
    });
    document.getElementById("btn-close-settings").addEventListener("click", () => modal.classList.add("hidden"));
    document.getElementById("custom-catalog-form").addEventListener("submit", (e) => {
      e.preventDefault();
      this.addCustomCatalog();
    });
    document.getElementById("credentials-form").addEventListener("submit", (e) => {
      e.preventDefault();
      this.saveCredentials();
    });
    document.getElementById("btn-clear-creds").addEventListener("click", () => this.clearCredentials());
  }

  bindTelemetryUi() {
    const drawer = document.getElementById("telemetry-drawer");
    const toggleBtn = document.getElementById("btn-telemetry-toggle");
    const toggleDrawer = (open) => {
      drawer.classList.toggle("hidden", !open);
      toggleBtn.innerHTML = open ? "Détails &#9662;" : "Détails &#9652;";
    };
    toggleBtn.addEventListener("click", () => toggleDrawer(drawer.classList.contains("hidden")));
    document.getElementById("btn-telemetry-collapse").addEventListener("click", () => toggleDrawer(false));

    const resetAll = () => this.telemetry.reset();
    document.getElementById("btn-telemetry-reset").addEventListener("click", resetAll);
    document.getElementById("btn-telemetry-reset-inline").addEventListener("click", resetAll);

    this.telemetry.subscribe((snap) => {
      document.getElementById("stat-stac").textContent =
        snap.lastStacMs !== null
          ? `${formatDuration(snap.lastStacMs)} (moy ${formatDuration(snap.avgStacMs)})`
          : "—";

      document.getElementById("stat-tiles").textContent =
        snap.avgTilesMs !== null
          ? `${formatDuration(snap.avgTilesMs)} / P95 ${formatDuration(snap.p95TilesMs)}`
          : "—";

      document.getElementById("stat-view").textContent = formatDuration(snap.lastViewLoadMs);
      document.getElementById("stat-cache").textContent =
        snap.cacheHitPct !== null ? `${snap.cacheHitPct}%` : "N/A";
      document.getElementById("stat-direct").textContent =
        snap.directPct !== null ? `${snap.directPct}%` : "—";
      document.getElementById("stat-bytes").textContent = formatBytes(snap.totalBytes);
      document.getElementById("stat-inflight").textContent = String(snap.inFlight);

      const errEl = document.getElementById("stat-errors");
      const errPill = document.getElementById("stat-errors-pill");
      errEl.textContent = String(snap.errorCount);
      errPill.classList.toggle("has-error", snap.errorCount > 0);

      const lastErrText = document.getElementById("telemetry-last-error");
      lastErrText.textContent = snap.lastError
        ? `Dernière erreur [${snap.lastError.time}] ${snap.lastError.source}: ${snap.lastError.message}`
        : "";

      const tbody = document.getElementById("telemetry-table-body");
      if (!snap.layers.length) {
        tbody.innerHTML = '<tr><td colspan="10" class="muted-cell">Aucune activité réseau enregistrée.</td></tr>';
        return;
      }
      tbody.innerHTML = snap.layers
        .map(
          (row) => `
          <tr>
            <td>${escapeHtml(row.label)}</td>
            <td>${escapeHtml(row.format)}</td>
            <td><span class="badge ${row.mode === "direct" ? "badge-direct" : "badge-backend"}">${row.mode === "direct" ? "Direct JS" : "Backend"}</span></td>
            <td>${row.count}</td>
            <td>${formatDuration(row.avgMs)}</td>
            <td>${formatDuration(row.p95Ms)}</td>
            <td>${row.backendAvgMs !== null ? formatDuration(row.backendAvgMs) : "N/A"}</td>
            <td>${row.cacheHitPct !== null ? `${row.cacheHitPct}%` : "N/A"}</td>
            <td>${escapeHtml(row.overviewLevel || "—")}</td>
            <td>${row.errors}</td>
          </tr>`
        )
        .join("");
    });
  }

  populateBasemaps(basemaps) {
    const select = document.getElementById("basemap-select");
    select.innerHTML = basemaps
      .map((b) => `<option value="${b.id}">${escapeHtml(b.name)}</option>`)
      .concat('<option value="none">Aucun fond</option>')
      .join("");
    select.value = "osm";
    this.mapEngine.setBasemaps(basemaps, "osm");
  }

  populateExamples(examples) {
    const container = document.getElementById("examples-list");
    container.innerHTML = "";
    for (const ex of examples) {
      const card = document.createElement("div");
      card.className = "example-card";
      card.innerHTML = `
        <div class="item-top-row">
          <div class="item-title">${escapeHtml(ex.title)}</div>
          <span class="badge">${escapeHtml(ex.layer_kind.toUpperCase())}</span>
        </div>
        <div class="item-meta">${escapeHtml(ex.description)}</div>
        <button class="primary-btn">Charger cet exemple</button>
      `;
      card.querySelector("button").addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const originalText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Chargement en cours...";
        try {
          await this.runExamplePreset(ex);
        } finally {
          btn.disabled = false;
          btn.textContent = originalText;
        }
      });
      container.appendChild(card);
    }
  }

  populateCatalogSelect() {
    const select = document.getElementById("stac-catalog-select");
    select.innerHTML = this.catalogs
      .map((c) => `<option value="${c.id}">${escapeHtml(c.title)}</option>`)
      .join("");
  }

  getSelectedCatalog() {
    const id = document.getElementById("stac-catalog-select").value;
    return this.catalogs.find((c) => c.id === id) || this.catalogs[0];
  }

  async loadCollectionsForSelectedCatalog() {
    const catalog = this.getSelectedCatalog();
    const sel = document.getElementById("stac-collection-select");
    if (!catalog) return;
    sel.innerHTML = '<option value="">Chargement des collections...</option>';
    try {
      const cols = await this.api.getCollections(catalog);
      sel.innerHTML =
        '<option value="">(Toutes les collections)</option>' +
        cols.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.id)} — ${escapeHtml(c.title)}</option>`).join("");
      // Pré-sélectionne une collection ARCO publique par défaut (évite sentinel-2-l1c requester-pays)
      const preferred = ["sentinel-2-l2a-zarr3", "sentinel-2-l2a", "cop-dem-glo-30"];
      const match = preferred.find((pid) => cols.some((c) => c.id === pid));
      if (match) sel.value = match;
    } catch (err) {
      sel.innerHTML = '<option value="">(Collections indisponibles)</option>';
      this.toast(`Impossible de lister les collections de ${catalog.title} : ${err.message}`, true);
    }
  }

  async executeStacSearch(isNextPage = false) {
    const catalog = this.getSelectedCatalog();
    if (!catalog) return;

    const col = document.getElementById("stac-collection-select").value;
    const dStart = document.getElementById("stac-date-start").value;
    const dEnd = document.getElementById("stac-date-end").value;
    const cloudMax = document.getElementById("stac-cloud-max").value;
    const limit = Number(document.getElementById("stac-limit").value || 15);
    const useViewport = document.getElementById("stac-use-viewport").checked;
    const cql2Raw = document.getElementById("stac-cql2").value.trim();

    let cql2Filter = null;
    if (cql2Raw) {
      try {
        cql2Filter = JSON.parse(cql2Raw);
      } catch {
        this.toast("Filtre CQL2 JSON invalide.", true);
        return;
      }
    }

    let datetimeRange = null;
    if (dStart && dEnd) datetimeRange = `${dStart}T00:00:00Z/${dEnd}T23:59:59Z`;
    else if (dStart) datetimeRange = `${dStart}T00:00:00Z/..`;
    else if (dEnd) datetimeRange = `../${dEnd}T23:59:59Z`;

    // Si on avance vers une page déjà chargée dans l'historique, on la réaffiche instantanément
    if (isNextPage && this.stacPageIndex >= 0 && this.stacPageIndex < this.stacPages.length - 1) {
      this.stacPageIndex += 1;
      this._applyStacPage(this.stacPages[this.stacPageIndex]);
      return;
    }

    const query = isNextPage && this.lastSearchQuery
      ? {
          ...this.lastSearchQuery,
          next_token: this.stacNextToken,
          next_link: this.stacNextLink,
        }
      : {
          catalog_id: catalog.id,
          catalog_url: catalog.id.startsWith("custom-") ? catalog.url : null,
          collections: col ? [col] : [],
          bbox: useViewport ? this.mapEngine.getActiveSearchBbox() : null,
          datetime_range: datetimeRange,
          max_cloud_cover: cloudMax !== "" ? Number(cloudMax) : null,
          cql2_filter: cql2Filter,
          limit,
          next_token: null,
          next_link: null,
        };

    this.lastSearchQuery = query;
    const metaEl = document.getElementById("stac-results-meta");
    metaEl.textContent = isNextPage
      ? `Chargement page ${this.stacPageIndex + 2}...`
      : "Recherche STAC en cours...";

    try {
      const result = await this.api.searchStac(query, catalog);
      if (!isNextPage) {
        this.stacPages = [result];
        this.stacPageIndex = 0;
        this.selectedStacItems.clear();
        this.selectedStacIds.clear();
      } else {
        this.stacPages.push(result);
        this.stacPageIndex = this.stacPages.length - 1;
      }
      this._applyStacPage(result);
    } catch (err) {
      if (err?.name === "AbortError") return;
      metaEl.textContent = "";
      this.toast(`Erreur recherche STAC : ${err.message}`, true);
    }
  }

  _applyStacPage(result) {
    this.stacItems = result.items || [];
    this.stacNextToken = result.next_token || null;
    this.stacNextLink = result.next_link || null;
    this.updateMosaicButton();
    this.renderStacResults(result);
    this.mapEngine.setFootprints(result.feature_collection, {
      highlightedId: null,
      selectedIds: this.selectedStacIds,
    });
  }

  goToPreviousStacPage() {
    if (this.stacPageIndex <= 0) return;
    this.stacPageIndex -= 1;
    this._applyStacPage(this.stacPages[this.stacPageIndex]);
  }

  selectAllCurrentPageItems() {
    for (const item of this.stacItems) {
      if ((item.available_formats || []).length > 0) {
        this.selectedStacIds.add(item.id);
        this.selectedStacItems.set(item.id, item);
      }
    }
    this.updateMosaicButton();
    if (this.stacPages[this.stacPageIndex]) {
      this.renderStacResults(this.stacPages[this.stacPageIndex]);
    }
    this.mapEngine.setFootprints(this._currentFootprints(), {
      highlightedId: this.highlightedStacId,
      selectedIds: this.selectedStacIds,
    });
  }

  clearStacSelection() {
    this.selectedStacIds.clear();
    this.selectedStacItems.clear();
    this.updateMosaicButton();
    if (this.stacPages[this.stacPageIndex]) {
      this.renderStacResults(this.stacPages[this.stacPageIndex]);
    }
    this.mapEngine.setFootprints(this._currentFootprints(), {
      highlightedId: this.highlightedStacId,
      selectedIds: this.selectedStacIds,
    });
  }

  clearStacFootprints() {
    this.mapEngine.setFootprints({ type: "FeatureCollection", features: [] });
    this.toast("Emprises STAC masquées.");
  }

  renderStacResults(result) {
    const metaEl = document.getElementById("stac-results-meta");
    const pageNum = Math.max(1, this.stacPageIndex + 1);
    metaEl.textContent = `Page ${pageNum} · ${result.number_returned} item(s)${result.number_matched ? ` sur ${result.number_matched}` : ""}`;
    document.getElementById("stac-selection-bar").classList.toggle("hidden", !this.stacItems.length);

    const listEl = document.getElementById("stac-results-list");
    listEl.innerHTML = "";

    for (const item of this.stacItems) {
      const card = document.createElement("div");
      card.className = "stac-item-card";
      card.dataset.itemId = item.id;
      const dtShort = item.datetime ? item.datetime.slice(0, 10) : "date ?";
      const cloudTxt = item.cloud_cover !== null ? `Nuages ${item.cloud_cover.toFixed(1)}%` : "";
      const fmts = (item.available_formats || []).length
        ? item.available_formats.map((f) => `<span class="badge">${f.toUpperCase()}</span>`).join(" ")
        : '<span class="badge badge-warn">Non-ARCO (ex. JP2)</span>';
      const hasArco = (item.available_formats || []).length > 0;
      const isChecked = this.selectedStacIds.has(item.id);

      card.innerHTML = `
        <div class="item-top-row">
          <label class="checkbox-row" style="flex:1">
            <input type="checkbox" class="chk-mosaic-item" ${hasArco ? "" : "disabled"} ${isChecked ? "checked" : ""} />
            <div>
              <div class="item-title">${escapeHtml(item.id)}</div>
              <div class="item-meta">${escapeHtml(item.collection || "")} · ${dtShort} ${cloudTxt}</div>
              <div>${fmts}</div>
            </div>
          </label>
          ${item.thumbnail_url ? `<img class="item-thumb" src="${escapeHtml(item.thumbnail_url)}" alt="aperçu" loading="lazy" />` : ""}
        </div>
        <div class="layer-controls">
          <button class="mini-btn btn-add-default" ${hasArco ? "" : "disabled title='Aucun asset ARCO public (COG/Zarr/GeoParquet)'"}>Afficher</button>
          <button class="mini-btn btn-zoom-item">Zoom</button>
          <button class="mini-btn btn-inspect-assets">Assets (${Object.keys(item.assets || {}).length})</button>
        </div>
        <div class="assets-drawer hidden"></div>
      `;

      card.addEventListener("mouseenter", () => this.highlightStacItem(item.id, false));
      card.querySelector(".chk-mosaic-item").addEventListener("change", (e) => {
        if (e.target.checked) {
          this.selectedStacIds.add(item.id);
          this.selectedStacItems.set(item.id, item);
        } else {
          this.selectedStacIds.delete(item.id);
          this.selectedStacItems.delete(item.id);
        }
        this.updateMosaicButton();
        this.mapEngine.setFootprints(this._currentFootprints(), {
          highlightedId: this.highlightedStacId,
          selectedIds: this.selectedStacIds,
        });
      });

      card.querySelector(".btn-zoom-item").addEventListener("click", () => {
        if (item.bbox) this.mapEngine.fitBounds(item.bbox);
      });

      card.querySelector(".btn-add-default").addEventListener("click", () => this.addStacItemDefaultLayer(item));

      card.querySelector(".btn-inspect-assets").addEventListener("click", () => {
        const drawer = card.querySelector(".assets-drawer");
        drawer.classList.toggle("hidden");
        if (!drawer.innerHTML) {
          drawer.innerHTML = Object.values(item.assets || {})
            .filter((a) => ["cog", "zarr", "geozarr", "geoparquet"].includes(a.arco_format))
            .map(
              (a) => `
              <div class="item-top-row" style="margin-top:4px; align-items:center">
                <span class="item-meta">${escapeHtml(a.key)} (${a.arco_format.toUpperCase()})</span>
                <button class="mini-btn" data-asset-key="${escapeHtml(a.key)}">+ Couche</button>
              </div>`
            )
            .join("") || '<div class="item-meta">Aucun asset ARCO détecté.</div>';

          drawer.querySelectorAll("button[data-asset-key]").forEach((btn) => {
            btn.addEventListener("click", () => {
              const asset = item.assets[btn.dataset.assetKey];
              this.addAssetAsLayer(item, asset);
            });
          });
        }
      });

      listEl.appendChild(card);
    }

    const hasPrev = this.stacPageIndex > 0;
    const hasNext = Boolean(
      this.stacNextLink?.href ||
      this.stacNextToken ||
      this.stacPageIndex < this.stacPages.length - 1
    );
    const pagBar = document.getElementById("stac-pagination");
    pagBar.classList.toggle("hidden", !this.stacItems.length && !hasPrev);
    document.getElementById("btn-stac-prev").disabled = !hasPrev;
    document.getElementById("btn-stac-next").disabled = !hasNext;
    document.getElementById("stac-page-indicator").textContent =
      `Page ${pageNum}${hasNext ? "+" : ""}`;
  }

  _currentFootprints() {
    return {
      type: "FeatureCollection",
      features: this.stacItems
        .filter((it) => it.geometry)
        .map((it) => ({
          type: "Feature",
          id: it.id,
          bbox: it.bbox,
          geometry: it.geometry,
          properties: { id: it.id, collection: it.collection },
        })),
    };
  }

  highlightStacItem(itemId, scrollIntoView = false) {
    this.highlightedStacId = itemId;
    document.querySelectorAll(".stac-item-card").forEach((el) => {
      const match = el.dataset.itemId === itemId;
      el.classList.toggle("highlighted", match);
      if (match && scrollIntoView) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    this.mapEngine.setFootprints(this._currentFootprints(), {
      highlightedId: itemId,
      selectedIds: this.selectedStacIds,
    });
  }

  updateMosaicButton() {
    const btn = document.getElementById("btn-create-mosaic");
    const count = this.selectedStacItems.size;
    btn.textContent = `Afficher mosaïque (${count})`;
    btn.disabled = count < 2;
  }

  async addStacItemDefaultLayer(item) {
    const assets = Object.values(item.assets || {});
    // Préfère l'asset racine `product` pour les stores EOPF Zarr afin d'accéder à toute la pyramide multi-résolutions
    const zarrAsset =
      (item.assets?.product && ["zarr", "geozarr"].includes(item.assets.product.arco_format)
        ? item.assets.product
        : null) ||
      assets.find((a) => a.arco_format === "zarr" || a.arco_format === "geozarr");
    if (zarrAsset) {
      await this.addZarrLayer(zarrAsset.href, `${item.id} (Zarr)`, item.catalog_id, item.bbox);
      return;
    }
    const gpqAsset = assets.find((a) => a.arco_format === "geoparquet");
    if (gpqAsset) {
      await this.addGeoParquetLayer(gpqAsset.href, `${item.id} (GeoParquet)`, item.catalog_id);
      return;
    }
    const visual =
      (item.assets?.visual?.arco_format === "cog" ? item.assets.visual : null) ||
      (item.assets?.data?.arco_format === "cog" ? item.assets.data : null) ||
      assets.find((a) => a.arco_format === "cog");
    if (!visual) {
      this.toast(
        "Aucun asset ARCO public (COG/Zarr/GeoParquet) sur cet item (ex. Sentinel-2 L1C est en JP2 requester-pays). Choisissez sentinel-2-l2a.",
        true
      );
      return;
    }
    const isDem = (item.collection || "").toLowerCase().includes("dem");
    await this.addCogLayer({
      url: visual.href,
      name: `${item.id} (${visual.key})`,
      catalogId: item.catalog_id,
      bounds: item.bbox,
      stacItem: item,
      preferDirect: visual.direct_capable && !isDem,
      isDem,
    });
  }

  async addAssetAsLayer(item, asset) {
    if (asset.arco_format === "zarr" || asset.arco_format === "geozarr") {
      await this.addZarrLayer(asset.href, `${item.id} · ${asset.key}`, item.catalog_id, item.bbox);
    } else if (asset.arco_format === "geoparquet") {
      await this.addGeoParquetLayer(asset.href, `${item.id} · ${asset.key}`, item.catalog_id);
    } else {
      await this.addCogLayer({
        url: asset.href,
        name: `${item.id} · ${asset.key}`,
        catalogId: item.catalog_id,
        bounds: item.bbox,
        stacItem: item,
        preferDirect: asset.direct_capable,
      });
    }
  }

  async addCogLayer({ url, name, catalogId = null, bounds = null, stacItem = null, preferDirect = true, isDem = false, colormap = "", rescale = null }) {
    const id = `cog-${Date.now().toString(36)}`;
    let signedUrl = url;
    try {
      if (catalogId === "planetary-computer" || url.includes(".blob.core.windows.net") || url.startsWith("s3://")) {
        const res = await this.api.signAssetHref(url, catalogId);
        signedUrl = res.signed_href;
      }
    } catch {
      signedUrl = url;
    }

    let info = null;
    try {
      info = await this.api.getCogInfo(url, catalogId);
    } catch (err) {
      this.toast(`Impossible d'ouvrir le COG : ${err.message}`, true);
      return;
    }

    const useDirect = Boolean(
      preferDirect &&
      signedUrl.startsWith("https://") &&
      (info.crs === "EPSG:4326" || info.crs === "EPSG:3857")
    );
    const defaultRescale =
      rescale ||
      (info.dtype !== "uint8" && info.recommended_rescale ? [info.recommended_rescale] : null);

    const layer = {
      id,
      name,
      kind: isDem ? "dem" : "cog",
      visible: true,
      opacity: 0.92,
      mode: useDirect ? "direct" : "backend",
      bounds: info.bounds_wgs84 || bounds || [-180, -85, 180, 85],
      minzoom: info.minzoom ?? 0,
      maxzoom: info.maxzoom ?? 18,
      overviews: info.overviews || [],
      sourceConfig: { url, signedUrl, catalogId, stacItem },
      renderConfig: {
        preset: "visual",
        assets: null,
        expression: "",
        colormap: colormap || (isDem ? "terrain" : ""),
        rescale: defaultRescale,
      },
      tileUrl: "",
    };

    layer.tileUrl = this.buildTileUrl(layer);
    this.layers.push(layer);
    this.selectedLayerId = layer.id;
    this.mapEngine.syncLayers(this.layers);
    this.renderLayersList();
    this.renderSymbologyPanel();

    if (isDem) {
      this.activateLayerAsTerrain(layer);
    }
    if (layer.bounds) this.mapEngine.fitBounds(layer.bounds);
    this.toast(`Couche ${layer.name} ajoutée (${layer.mode === "direct" ? "Direct JS" : "Backend"}).`);
  }

  async addZarrLayer(url, name, catalogId = null, fallbackBounds = null) {
    try {
      const tree = await this.api.getZarrTree(url, catalogId);
      const firstVar =
        tree.flat_variables?.find((v) => v.group.includes("reflectance") && v.name === "b04") ||
        tree.flat_variables?.[0];
      if (!firstVar) {
        this.toast("Aucune variable spatiale affichable détectée dans ce store Zarr.", true);
        return;
      }
      // Si b04, b03, b02 existent dans le même groupe (Sentinel-2 EOPF), affiche directement en RGB vraies couleurs
      const siblingNames = new Set(
        tree.flat_variables.filter((v) => v.group === firstVar.group).map((v) => v.name)
      );
      const isS2Rgb = siblingNames.has("b04") && siblingNames.has("b03") && siblingNames.has("b02");
      const id = `zarr-${Date.now().toString(36)}`;
      const layer = {
        id,
        name,
        kind: "zarr",
        visible: true,
        opacity: 0.92,
        mode: "backend",
        bounds: tree.bounds_wgs84 || fallbackBounds || [-180, -85, 180, 85],
        minzoom: tree.minzoom ?? 0,
        maxzoom: tree.maxzoom ?? 16,
        overviews: tree.multiscale_levels || [],
        sourceConfig: { url, catalogId, tree },
        renderConfig: {
          group: firstVar.group,
          variables: isS2Rgb ? ["b04", "b03", "b02"] : [firstVar.name],
          expression: "",
          colormap: isS2Rgb ? "" : "viridis",
          rescale: isS2Rgb ? [[0, 0.3], [0, 0.3], [0, 0.3]] : null,
          dimSelection: {},
        },
        tileUrl: "",
      };
      layer.tileUrl = this.buildTileUrl(layer);
      this.layers.push(layer);
      this.selectedLayerId = layer.id;
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();
      if (layer.bounds) this.mapEngine.fitBounds(layer.bounds);
      this.toast(`Store Zarr chargé (${tree.flat_variables.length} variables, niveaux : ${tree.multiscale_levels.join(", ") || "natif"}).`);
    } catch (err) {
      this.toast(`Erreur chargement Zarr : ${err.message}`, true);
    }
  }

  async addGeoParquetLayer(url, name, catalogId = null) {
    try {
      const info = await this.api.getGeoParquetInfo(url, catalogId);
      const id = `gpq-${Date.now().toString(36)}`;
      const arrowBuf = await this.api.fetchGeoParquetArrow(url, {
        catalogId,
        layerId: id,
        layerName: name,
      });
      const features = decodeGeoArrowIpcToFeatures(arrowBuf);

      const firstNum = info.columns.find((c) => c.is_numeric);
      const layer = {
        id,
        name,
        kind: "geoparquet",
        visible: true,
        opacity: 0.85,
        mode: "direct",
        bounds: info.bounds_wgs84 || [-180, -85, 180, 85],
        minzoom: 0,
        maxzoom: 22,
        overviews: [`${features.length} entités GeoArrow`],
        sourceConfig: { url, catalogId, info },
        renderConfig: {
          colorField: firstNum?.name || "",
          colorMin: firstNum?.sample_min ?? 0,
          colorMax: firstNum?.sample_max ?? 100,
          extrudeField: "",
        },
        tileUrl: "",
      };

      this.layers.push(layer);
      this.selectedLayerId = layer.id;
      this.mapEngine.setVectorFeatures(layer.id, features);
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();
      if (layer.bounds) this.mapEngine.fitBounds(layer.bounds);
      this.toast(`GeoParquet chargé via GeoArrow (${features.length} entités).`);
    } catch (err) {
      this.toast(`Erreur GeoParquet : ${err.message}`, true);
    }
  }

  async loadOsmBuildings({ explicitBbox = null, cityLabel = null, limitOverride = null } = {}) {
    const bbox = explicitBbox || this.mapEngine.getActiveSearchBbox();
    const limit = limitOverride || Number(document.getElementById("osm-limit")?.value || 100000);
    const minHeightRaw = document.getElementById("osm-min-height")?.value ?? "";
    const minHeight = minHeightRaw !== "" ? Number(minHeightRaw) : null;
    const colorField = document.getElementById("osm-color-field")?.value ?? "height";
    const extrude3d = Boolean(document.getElementById("osm-extrude-3d")?.checked);
    const statusEl = document.getElementById("osm-buildings-status");
    const btn = document.getElementById("btn-load-osm-buildings");

    const id = `osm-bld-${Date.now().toString(36)}`;
    const name = cityLabel
      ? `Bâtiments OSM · ${cityLabel}`
      : `Bâtiments OSM (${bbox[1].toFixed(2)}, ${bbox[0].toFixed(2)})`;

    if (btn) btn.disabled = true;
    statusEl.textContent = "Résolution de la partition GeoParquet Overture/OSM et lecture des bâtiments...";

    try {
      const info = await this.api.getOsmBuildingsInfo(bbox);
      const arrowBuf = await this.api.fetchOsmBuildingsArrow({
        bbox,
        limit,
        minHeight,
        layerId: id,
        layerName: name,
      });
      const features = decodeGeoArrowIpcToFeatures(arrowBuf);
      if (!features.length) {
        statusEl.textContent = `Aucun bâtiment trouvé dans cette zone (release Overture ${info.release}).`;
        this.toast("Aucun bâtiment OSM trouvé dans la zone sélectionnée.", true);
        return;
      }

      const layer = {
        id,
        name: `${name} (${features.length})`,
        kind: "geoparquet",
        visible: true,
        opacity: 0.9,
        mode: "direct",
        bounds: bbox,
        minzoom: 10,
        maxzoom: 22,
        overviews: [`Overture ${info.release}`, `${features.length} bât. GeoArrow`],
        sourceConfig: {
          url: info.partitions?.[0]?.parquet_url || "",
          info: {
            columns: [
              { name: "height", arrow_type: "double", is_numeric: true, sample_min: 3, sample_max: 45 },
              { name: "num_floors", arrow_type: "int32", is_numeric: true, sample_min: 1, sample_max: 15 },
              { name: "class", arrow_type: "string", is_numeric: false },
              { name: "subtype", arrow_type: "string", is_numeric: false },
            ],
          },
        },
        renderConfig: {
          colorField,
          colorMin: 3,
          colorMax: 45,
          extrudeField: extrude3d ? "height" : "",
          elevationScale: 1,
        },
        tileUrl: "",
      };

      this.layers.push(layer);
      this.selectedLayerId = layer.id;
      this.mapEngine.setVectorFeatures(layer.id, features);
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();

      if (extrude3d) {
        this.mapEngine.set3DView(true, { pitch: 55, bearing: -18 });
        document.getElementById("btn-toggle-3d").classList.add("active");
      }

      const partUrl = info.partitions?.[0]?.parquet_url || "";
      statusEl.innerHTML =
        `<strong>${features.length} bâtiments</strong> chargés (Overture <code>${escapeHtml(info.release)}</code>).` +
        (partUrl ? `<br/><span title="${escapeHtml(partUrl)}">Source : <code>${escapeHtml(partUrl.split("/").pop())}</code></span>` : "");
      this.toast(`${features.length} bâtiments OSM chargés en GeoArrow${extrude3d ? " (3D)" : ""}.`);
    } catch (err) {
      if (err?.name === "AbortError") return;
      statusEl.textContent = `Erreur : ${err.message}`;
      this.toast(`Bâtiments OSM : ${err.message}`, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async createMosaicFromSelectedItems(explicitItems = null, options = {}) {
    const chosen = explicitItems || Array.from(this.selectedStacItems.values());
    if (chosen.length < 2) {
      this.toast("Sélectionnez au moins 2 items STAC pour afficher une mosaïque.", true);
      return;
    }

    // Détecte automatiquement l'asset COG commun aux items sélectionnés (visual -> data -> premier COG commun)
    let defaultAssets = options.assets || null;
    if (!defaultAssets) {
      const cogKeySets = chosen.map((it) =>
        new Set(
          Object.values(it.assets || {})
            .filter((a) => a.arco_format === "cog")
            .map((a) => a.key)
        )
      );
      const commonKeys = [...cogKeySets[0]].filter((k) => cogKeySets.every((s) => s.has(k)));
      if (commonKeys.includes("visual")) defaultAssets = ["visual"];
      else if (commonKeys.includes("data")) defaultAssets = ["data"];
      else if (commonKeys.includes("red") && commonKeys.includes("green") && commonKeys.includes("blue")) {
        defaultAssets = ["red", "green", "blue"];
      } else if (commonKeys.length) {
        defaultAssets = [commonKeys[0]];
      } else {
        this.toast("Les items sélectionnés ne partagent aucun asset COG commun pour la mosaïque.", true);
        return;
      }
    }

    const payload = {
      name: options.name || `Mosaïque (${chosen.length} produits)`,
      sort_strategy: options.sort_strategy || "cloud_asc",
      default_assets: defaultAssets,
      items: chosen
        .filter((it) => it.bbox && it.bbox.length === 4)
        .map((it) => ({
          id: it.id,
          catalog_id: it.catalog_id,
          bbox: it.bbox,
          datetime: it.datetime,
          cloud_cover: it.cloud_cover,
          assets: Object.fromEntries(
            Object.entries(it.assets || {})
              .filter(([, v]) => v.arco_format === "cog")
              .map(([k, v]) => [k, v.href])
          ),
        })),
    };

    try {
      const def = await this.api.createMosaic(payload);
      const id = `mos-${def.mosaic_id}`;
      const layer = {
        id,
        name: def.name,
        kind: "mosaic",
        visible: true,
        opacity: 0.95,
        mode: "backend",
        bounds: def.bounds_wgs84,
        minzoom: def.minzoom,
        maxzoom: def.maxzoom,
        overviews: [`${def.item_count} items`],
        sourceConfig: { mosaicId: def.mosaic_id, definition: def },
        renderConfig: {
          preset: options.preset || "",
          assets: def.default_assets,
          sortStrategy: def.sort_strategy,
          expression: options.expression || "",
          colormap: options.colormap || "",
          rescale: options.rescale || null,
        },
        tileUrl: "",
      };
      layer.tileUrl = this.buildTileUrl(layer);
      this.layers.push(layer);
      this.selectedLayerId = layer.id;
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();
      if (!options.skipFitBounds) {
        this.mapEngine.fitBounds(layer.bounds);
      }
      this.toast(`Mosaïque virtuelle créée (${def.item_count} produits).`);
    } catch (err) {
      this.toast(`Erreur création mosaïque : ${err.message}`, true);
    }
  }

  buildTileUrl(layer) {
    const rc = layer.renderConfig || {};
    const sc = layer.sourceConfig || {};

    if (layer.kind === "cog" || layer.kind === "dem") {
      if (layer.mode === "direct" && !rc.expression && !rc.assets?.length) {
        const qs = new URLSearchParams({
          url: sc.signedUrl || sc.url,
          lid: layer.id,
          lname: layer.name,
        });
        if (rc.colormap) qs.set("colormap", rc.colormap);
        if (rc.rescale?.[0]) qs.set("rescale", rc.rescale[0].join(","));
        return `cog-direct://tile?${qs}&z={z}&x={x}&y={y}`;
      }

      const qs = new URLSearchParams({
        _lid: layer.id,
        _lname: layer.name,
        _lfmt: layer.kind.toUpperCase(),
      });
      if (sc.catalogId) qs.set("catalog_id", sc.catalogId);
      if (rc.assets?.length && sc.stacItem?.assets) {
        for (const aKey of rc.assets) {
          const href = resolveStacAssetHref(sc.stacItem.assets, aKey);
          if (href) qs.append("asset_url", `${aKey}=${href}`);
        }
      } else {
        qs.set("url", sc.url);
      }
      if (rc.expression) qs.set("expression", rc.expression);
      if (rc.colormap) qs.set("colormap", rc.colormap);
      if (rc.rescale?.length) {
        for (const pair of rc.rescale) qs.append("rescale", pair.join(","));
      }
      qs.set("tile_size", "512");
      return `sat-tile:///api/v1/cog/tiles/{z}/{x}/{y}.webp?${qs}`;
    }

    if (layer.kind === "zarr") {
      const qs = new URLSearchParams({
        url: sc.url,
        group: rc.group || "",
        variables: (rc.variables || []).join(","),
        tile_size: "512",
        _lid: layer.id,
        _lname: layer.name,
        _lfmt: "ZARR",
      });
      if (sc.catalogId) qs.set("catalog_id", sc.catalogId);
      if (rc.expression) qs.set("expression", rc.expression);
      if (rc.colormap) qs.set("colormap", rc.colormap);
      if (rc.rescale?.length) {
        for (const pair of rc.rescale) qs.append("rescale", pair.join(","));
      }
      for (const [k, v] of Object.entries(rc.dimSelection || {})) {
        qs.append("sel", `${k}:${v}`);
      }
      return `sat-tile:///api/v1/zarr/tiles/{z}/{x}/{y}.webp?${qs}`;
    }

    if (layer.kind === "mosaic") {
      const qs = new URLSearchParams({
        assets: (rc.assets || ["visual"]).join(","),
        sort_strategy: rc.sortStrategy || "cloud_asc",
        tile_size: "512",
        _lid: layer.id,
        _lname: layer.name,
        _lfmt: "MOSAIC",
      });
      if (rc.expression) qs.set("expression", rc.expression);
      if (rc.colormap) qs.set("colormap", rc.colormap);
      if (rc.rescale?.length) {
        for (const pair of rc.rescale) qs.append("rescale", pair.join(","));
      }
      return `sat-tile:///api/v1/mosaics/${sc.mosaicId}/tiles/{z}/{x}/{y}.webp?${qs}`;
    }

    return "";
  }

  activateLayerAsTerrain(layer) {
    const sc = layer.sourceConfig || {};
    const qs = new URLSearchParams({
      url: sc.url,
      _lid: `${layer.id}-3d`,
      _lname: `${layer.name} (Relief 3D)`,
      _lfmt: "DEM",
    });
    if (sc.catalogId) qs.set("catalog_id", sc.catalogId);
    const demTileUrl = `sat-tile:///api/v1/dem/tiles/{z}/{x}/{y}.png?${qs}`;

    document.getElementById("chk-terrain-enabled").checked = true;
    document.getElementById("btn-toggle-3d").classList.add("active");
    this.mapEngine.setTerrain({ enabled: true, sourceUrl: demTileUrl });
    this.mapEngine.set3DView(true, { pitch: 62, bearing: 35 });
  }

  fallbackLayerToBackend(layerId, reason) {
    const layer = this.layers.find((l) => l.id === layerId);
    if (!layer || layer.mode === "backend") return;
    layer.mode = "backend";
    layer.tileUrl = this.buildTileUrl(layer);
    this.mapEngine.syncLayers(this.layers);
    this.renderLayersList();
    this.renderSymbologyPanel();
    this.toast(`${layer.name} : ${reason}`);
  }

  async runExamplePreset(example) {
    this.toast(`Chargement ${example.title}...`);
    this.mapEngine.flyTo({
      center: example.center,
      zoom: example.zoom,
      pitch: example.pitch || 0,
      bearing: example.bearing || 0,
    });

    if (example.layer_kind === "geoparquet") {
      if (example.config.source === "osm-buildings") {
        await this.loadOsmBuildings({
          explicitBbox: example.config.bbox,
          cityLabel: example.config.city || "Toulouse",
          limitOverride: example.config.limit || 100000,
        });
      } else {
        await this.addGeoParquetLayer(example.config.sample_url, example.title);
      }
      return;
    }

    if (example.enable_3d) {
      document.getElementById("chk-terrain-enabled").checked = true;
      document.getElementById("btn-toggle-3d").classList.add("active");
      document.getElementById("rng-exaggeration").value = String(example.exaggeration || 1.5);
      document.getElementById("lbl-exaggeration").textContent = `${(example.exaggeration || 1.5).toFixed(1)}x`;
      this.mapEngine.setTerrain({
        enabled: true,
        sourceUrl: example.config.direct_global_dem || undefined,
        exaggeration: example.exaggeration || 1.5,
      });
    }

    const catalog = this.catalogs.find((c) => c.id === example.catalog_id);
    if (!catalog) return;

    try {
      const searchRes = await this.api.searchStac(
        {
          catalog_id: catalog.id,
          collections: example.collection_id ? [example.collection_id] : [],
          bbox: example.config.bbox || null,
          max_cloud_cover: example.config.max_cloud_cover ?? null,
          limit: example.config.limit || 5,
        },
        catalog
      );

      this.stacItems = searchRes.items || [];
      this.mapEngine.setFootprints(searchRes.feature_collection);
      if (!this.stacItems.length) {
        this.toast(`Aucun item retourné pour ${example.title}.`, true);
        return;
      }

      if (example.layer_kind === "mosaic") {
        let mosaicItems = this.stacItems;
        if (example.config.deduplicate_mgrs) {
          mosaicItems = selectBestItemsPerMgrsTile(
            this.stacItems,
            example.config.max_per_mgrs || 1,
            example.config.max_mosaic_items || 16,
            example.config.bbox || null
          );
        } else {
          mosaicItems = this.stacItems.slice(0, example.config.limit || 4);
        }
        await this.createMosaicFromSelectedItems(mosaicItems, {
          name: example.title,
          sort_strategy: example.config.sort_strategy || "cloud_asc",
          preset: example.config.preset || "",
          assets: example.config.assets || ["visual"],
          expression: example.config.expression || "",
          colormap: example.config.colormap || "",
          rescale: example.config.rescale || null,
          skipFitBounds: true,
        });
        return;
      }

      const sortedByCloud = [...this.stacItems].sort(
        (a, b) => (a.cloud_cover ?? 100) - (b.cloud_cover ?? 100)
      );
      const first = example.layer_kind === "zarr" ? sortedByCloud[0] : this.stacItems[0];
      if (example.layer_kind === "zarr") {
        await this.addStacItemDefaultLayer(first);
      } else if (example.layer_kind === "dem") {
        const demAsset = first.assets?.data || Object.values(first.assets || {}).find((a) => a.arco_format === "cog");
        if (demAsset) {
          await this.addCogLayer({
            url: demAsset.href,
            name: `${example.title} (${first.id})`,
            catalogId: first.catalog_id,
            bounds: first.bbox,
            stacItem: first,
            preferDirect: false,
            isDem: true,
            colormap: example.config.colormap || "terrain",
            rescale: example.config.rescale || [[400, 4810]],
          });
        }
      } else {
        await this.addStacItemDefaultLayer(first);
      }
    } catch (err) {
      this.toast(`Échec exemple ${example.scenario} : ${err.message}`, true);
    }
  }

  async loadDirectUrl() {
    const kind = document.getElementById("direct-kind-select").value;
    const url = document.getElementById("direct-url-input").value.trim();
    const customName = document.getElementById("direct-name-input").value.trim();
    const preferDirect = document.getElementById("direct-prefer-browser").checked;
    if (!url) return;

    const label = customName || url.split("/").pop() || kind.toUpperCase();
    if (kind === "stac-item") {
      try {
        const item = await this.api.loadItemFromUrl(url);
        this.stacItems = [item];
        this.renderStacResults({ items: [item], number_returned: 1 });
        await this.addStacItemDefaultLayer(item);
      } catch (err) {
        this.toast(`Item STAC invalide : ${err.message}`, true);
      }
    } else if (kind === "zarr") {
      await this.addZarrLayer(url, label);
    } else if (kind === "geoparquet") {
      await this.addGeoParquetLayer(url, label);
    } else {
      await this.addCogLayer({
        url,
        name: label,
        preferDirect,
        isDem: kind === "dem",
      });
    }
  }

  renderLayersList() {
    const list = document.getElementById("layers-list");
    document.getElementById("layers-count-badge").textContent = String(this.layers.length);
    const clearBtn = document.getElementById("btn-clear-layers");
    if (clearBtn) clearBtn.disabled = this.layers.length === 0;

    if (!this.layers.length) {
      list.innerHTML = '<div class="empty-state">Aucune couche ARCO chargée. Choisissez un exemple ou lancez une recherche STAC.</div>';
      return;
    }

    list.innerHTML = "";
    // Affiche la couche la plus haute en premier dans l'UI
    for (let idx = this.layers.length - 1; idx >= 0; idx -= 1) {
      const layer = this.layers[idx];
      const belowMinZoom = this.currentZoom < (layer.minzoom || 0);
      const card = document.createElement("div");
      card.className = `layer-card${layer.id === this.selectedLayerId ? " selected" : ""}`;
      card.innerHTML = `
        <div class="item-top-row">
          <label class="checkbox-row" style="flex:1">
            <input type="checkbox" class="chk-vis" ${layer.visible ? "checked" : ""} />
            <span class="item-title">${escapeHtml(layer.name)}</span>
          </label>
          <span class="badge ${layer.mode === "direct" ? "badge-direct" : "badge-backend"}">${layer.mode === "direct" ? "Direct" : "Backend"}</span>
        </div>
        <div class="item-meta">
          ${layer.kind.toUpperCase()} · z${layer.minzoom}-${layer.maxzoom}
          ${layer.overviews?.length ? ` · Ovr: ${escapeHtml(layer.overviews.join(","))}` : ""}
          ${belowMinZoom ? ' <span class="badge badge-warn">Zoomer pour afficher</span>' : ""}
        </div>
        <label style="font-size:11px; color:var(--text-muted)">
          Opacité (${Math.round(layer.opacity * 100)}%)
          <input type="range" class="rng-opacity" min="0" max="1" step="0.05" value="${layer.opacity}" />
        </label>
        <div class="layer-controls">
          <button class="mini-btn btn-style">Style</button>
          <button class="mini-btn btn-zoom">Zoom</button>
          <button class="mini-btn btn-up" ${idx === this.layers.length - 1 ? "disabled" : ""}>&#9650;</button>
          <button class="mini-btn btn-down" ${idx === 0 ? "disabled" : ""}>&#9660;</button>
          ${layer.kind === "cog" || layer.kind === "dem" ? '<button class="mini-btn btn-as-3d">Relief 3D</button>' : ""}
          <button class="mini-btn btn-del" title="Supprimer">&times;</button>
        </div>
      `;

      card.querySelector(".chk-vis").addEventListener("change", (e) => {
        layer.visible = e.target.checked;
        this.mapEngine.syncLayers(this.layers);
      });
      card.querySelector(".rng-opacity").addEventListener("input", (e) => {
        layer.opacity = Number(e.target.value);
        this.mapEngine.syncLayers(this.layers);
      });
      card.querySelector(".btn-style").addEventListener("click", () => {
        this.selectedLayerId = layer.id;
        this.renderLayersList();
        this.renderSymbologyPanel();
      });
      card.querySelector(".btn-zoom").addEventListener("click", () => this.mapEngine.fitBounds(layer.bounds));
      card.querySelector(".btn-up").addEventListener("click", () => this.moveLayer(idx, idx + 1));
      card.querySelector(".btn-down").addEventListener("click", () => this.moveLayer(idx, idx - 1));
      card.querySelector(".btn-as-3d")?.addEventListener("click", () => this.activateLayerAsTerrain(layer));
      card.querySelector(".btn-del").addEventListener("click", () => this.removeLayer(layer.id));

      list.appendChild(card);
    }
  }

  moveLayer(fromIdx, toIdx) {
    if (toIdx < 0 || toIdx >= this.layers.length) return;
    const [item] = this.layers.splice(fromIdx, 1);
    this.layers.splice(toIdx, 0, item);
    this.mapEngine.syncLayers(this.layers);
    this.renderLayersList();
  }

  removeLayer(layerId) {
    this.layers = this.layers.filter((l) => l.id !== layerId);
    this.mapEngine.removeVectorFeatures(layerId);
    if (this.selectedLayerId === layerId) this.selectedLayerId = this.layers[0]?.id || null;
    this.mapEngine.syncLayers(this.layers);
    this.renderLayersList();
    this.renderSymbologyPanel();
  }

  clearAllLayers() {
    if (!this.layers.length) return;
    for (const layer of this.layers) {
      if (layer.kind === "geoparquet") {
        this.mapEngine.removeVectorFeatures(layer.id);
      }
    }
    this.layers = [];
    this.selectedLayerId = null;
    this.mapEngine.syncLayers(this.layers);
    // Réinitialise la source MNT personnalisée si le relief 3D était actif
    if (document.getElementById("chk-terrain-enabled").checked) {
      document.getElementById("chk-terrain-enabled").checked = false;
      document.getElementById("btn-toggle-3d").classList.remove("active");
      this.mapEngine.setTerrain({ enabled: false });
      this.mapEngine.set3DView(false);
    }
    this.renderLayersList();
    this.renderSymbologyPanel();
    this.toast("Toutes les couches affichées ont été effacées.");
  }

  renderSymbologyPanel() {
    const panel = document.getElementById("symbology-panel");
    const content = document.getElementById("symbology-content");
    const layer = this.layers.find((l) => l.id === this.selectedLayerId);
    if (!layer) {
      panel.classList.add("hidden");
      return;
    }

    panel.classList.remove("hidden");
    document.getElementById("symbology-layer-title").textContent = `Style · ${layer.name}`;
    const badge = document.getElementById("symbology-mode-badge");
    badge.textContent = layer.mode === "direct" ? "Direct JS" : "Backend";
    badge.className = `badge ${layer.mode === "direct" ? "badge-direct" : "badge-backend"}`;

    const cmaps = this.presets?.colormaps || ["viridis", "terrain", "rdylgn", "plasma", "coolwarm"];

    if (layer.kind === "geoparquet") {
      const cols = layer.sourceConfig?.info?.columns || [];
      const numCols = cols.filter((c) => c.is_numeric);
      content.innerHTML = `
        <label>
          Coloration par attribut
          <select id="sym-vec-color">
            <option value="">(Couleur uniforme)</option>
            ${cols.map((c) => `<option value="${escapeHtml(c.name)}" ${layer.renderConfig.colorField === c.name ? "selected" : ""}>${escapeHtml(c.name)} (${c.arrow_type})</option>`).join("")}
          </select>
        </label>
        <label>
          Extrusion 3D (attribut numérique)
          <select id="sym-vec-extrude">
            <option value="">(Aucune extrusion)</option>
            ${numCols.map((c) => `<option value="${escapeHtml(c.name)}" ${layer.renderConfig.extrudeField === c.name ? "selected" : ""}>${escapeHtml(c.name)}</option>`).join("")}
          </select>
        </label>
      `;
      content.querySelector("#sym-vec-color").addEventListener("change", (e) => {
        const col = cols.find((c) => c.name === e.target.value);
        layer.renderConfig.colorField = e.target.value;
        layer.renderConfig.colorMin = col?.sample_min ?? 0;
        layer.renderConfig.colorMax = col?.sample_max ?? 100;
        this.mapEngine.syncLayers(this.layers);
      });
      content.querySelector("#sym-vec-extrude").addEventListener("change", (e) => {
        layer.renderConfig.extrudeField = e.target.value;
        this.mapEngine.syncLayers(this.layers);
      });
      return;
    }

    if (layer.kind === "zarr") {
      const vars = layer.sourceConfig?.tree?.flat_variables || [];
      content.innerHTML = `
        <label>
          Variable Zarr / GeoZarr
          <select id="sym-zarr-var">
            ${vars.map((v) => `<option value="${escapeHtml(v.path)}" ${layer.renderConfig.variables?.[0] === v.name && layer.renderConfig.group === v.group ? "selected" : ""}>${escapeHtml(v.path)} [${v.dims.join(",")}]</option>`).join("")}
          </select>
        </label>
        <label>
          Palette de couleurs
          <select id="sym-cmap">
            <option value="">(Niveaux de gris)</option>
            ${cmaps.map((cm) => `<option value="${cm}" ${layer.renderConfig.colormap === cm ? "selected" : ""}>${cm}</option>`).join("")}
          </select>
        </label>
        <div class="form-row-2">
          <label>Min <input id="sym-min" type="number" step="any" value="${layer.renderConfig.rescale?.[0]?.[0] ?? ""}" /></label>
          <label>Max <input id="sym-max" type="number" step="any" value="${layer.renderConfig.rescale?.[0]?.[1] ?? ""}" /></label>
        </div>
        <button id="btn-apply-sym" class="primary-btn">Appliquer le rendu</button>
      `;
      content.querySelector("#btn-apply-sym").addEventListener("click", () => {
        const vPath = content.querySelector("#sym-zarr-var").value;
        const found = vars.find((v) => v.path === vPath);
        if (found) {
          layer.renderConfig.group = found.group;
          layer.renderConfig.variables = [found.name];
        }
        layer.renderConfig.colormap = content.querySelector("#sym-cmap").value;
        const vmin = content.querySelector("#sym-min").value;
        const vmax = content.querySelector("#sym-max").value;
        layer.renderConfig.rescale = vmin !== "" && vmax !== "" ? [[Number(vmin), Number(vmax)]] : null;
        layer.tileUrl = this.buildTileUrl(layer);
        this.mapEngine.syncLayers(this.layers);
      });
      return;
    }

    // COG / DEM / Mosaïque
    const presets = this.presets?.spectral_presets || [];
    content.innerHTML = `
      <label>
        Mode de lecture
        <select id="sym-mode">
          <option value="direct" ${layer.mode === "direct" ? "selected" : ""}>Direct navigateur (geotiff.js si CORS)</option>
          <option value="backend" ${layer.mode === "backend" ? "selected" : ""}>Backend Python (reprojection / expressions)</option>
        </select>
      </label>
      ${
        layer.kind !== "dem"
          ? `<label>
              Préréglage spectral (Sentinel-2)
              <select id="sym-preset">
                <option value="">(Personnalisé)</option>
                ${presets.map((p) => `<option value="${p.id}" ${layer.renderConfig.preset === p.id ? "selected" : ""}>${escapeHtml(p.label)}</option>`).join("")}
              </select>
            </label>`
          : ""
      }
      ${
        layer.kind === "mosaic"
          ? `<label>
              Priorité de recouvrement
              <select id="sym-mosaic-sort">
                <option value="cloud_asc" ${layer.renderConfig.sortStrategy === "cloud_asc" ? "selected" : ""}>Couverture nuageuse minimale</option>
                <option value="date_desc" ${layer.renderConfig.sortStrategy === "date_desc" ? "selected" : ""}>Produit le plus récent</option>
                <option value="selection_order" ${layer.renderConfig.sortStrategy === "selection_order" ? "selected" : ""}>Ordre de sélection</option>
              </select>
            </label>`
          : ""
      }
      <label>
        Palette de couleurs (mono-bande / indice)
        <select id="sym-cmap">
          <option value="">(Aucune / RGB)</option>
          ${cmaps.map((cm) => `<option value="${cm}" ${layer.renderConfig.colormap === cm ? "selected" : ""}>${cm}</option>`).join("")}
        </select>
      </label>
      <label>
        Expression spectrale (ex. (nir - red) / (nir + red))
        <input id="sym-expr" type="text" value="${escapeHtml(layer.renderConfig.expression || "")}" />
      </label>
      <div class="form-row-2">
        <label>Min <input id="sym-min" type="number" step="any" value="${layer.renderConfig.rescale?.[0]?.[0] ?? ""}" /></label>
        <label>Max <input id="sym-max" type="number" step="any" value="${layer.renderConfig.rescale?.[0]?.[1] ?? ""}" /></label>
      </div>
      <button id="btn-apply-sym" class="primary-btn">Appliquer le rendu</button>
    `;

    content.querySelector("#sym-preset")?.addEventListener("change", (e) => {
      const p = presets.find((pr) => pr.id === e.target.value);
      if (!p) return;
      if (layer.kind === "cog" && p.assets?.length) {
        const missing = p.assets.filter((k) => !resolveStacAssetHref(layer.sourceConfig?.stacItem?.assets, k));
        if (missing.length) {
          this.toast(
            `Bande(s) introuvable(s) sur cet item pour ${p.label} : ${missing.join(", ")}.`,
            true
          );
          return;
        }
      }
      layer.renderConfig.preset = p.id;
      layer.renderConfig.assets = p.assets;
      layer.renderConfig.expression = p.expression || "";
      layer.renderConfig.colormap = p.colormap || "";
      layer.renderConfig.rescale = p.rescale;
      if (p.expression || (p.assets && p.assets.length > 1) || layer.kind === "mosaic") layer.mode = "backend";
      layer.tileUrl = this.buildTileUrl(layer);
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();
    });

    content.querySelector("#btn-apply-sym").addEventListener("click", () => {
      layer.mode = content.querySelector("#sym-mode").value;
      layer.renderConfig.colormap = content.querySelector("#sym-cmap").value;
      layer.renderConfig.expression = content.querySelector("#sym-expr").value.trim();
      if (layer.kind === "mosaic") {
        layer.renderConfig.sortStrategy = content.querySelector("#sym-mosaic-sort").value;
        layer.mode = "backend";
      }
      if (layer.renderConfig.expression) layer.mode = "backend";
      const vmin = content.querySelector("#sym-min").value;
      const vmax = content.querySelector("#sym-max").value;
      layer.renderConfig.rescale = vmin !== "" && vmax !== "" ? [[Number(vmin), Number(vmax)]] : null;
      layer.tileUrl = this.buildTileUrl(layer);
      this.mapEngine.syncLayers(this.layers);
      this.renderLayersList();
      this.renderSymbologyPanel();
    });
  }

  async handleMapClick({ lon, lat, vectorFeature = null }) {
    if (!this.inspectorActive && !vectorFeature) return;
    const card = document.getElementById("inspector-card");
    const body = document.getElementById("inspector-body");
    card.classList.remove("hidden");

    const lines = [`<div><strong>Position :</strong> ${lat?.toFixed(5)}, ${lon?.toFixed(5)}</div>`];
    if (vectorFeature) {
      lines.push(`<hr/><div><strong>Entité (${escapeHtml(vectorFeature.layerName)})</strong></div>`);
      for (const [k, v] of Object.entries(vectorFeature.properties || {})) {
        lines.push(`<div class="item-meta">${escapeHtml(k)} : <strong>${escapeHtml(String(v))}</strong></div>`);
      }
    }

    body.innerHTML = lines.join("") + '<div class="item-meta">Interrogation des couches rasters...</div>';

    for (const layer of this.layers.filter((l) => l.visible && l.kind !== "geoparquet")) {
      try {
        let res = null;
        if (layer.kind === "cog" || layer.kind === "dem") {
          res = await this.api.pointQuery("/api/v1/cog/point", {
            lon,
            lat,
            url: layer.sourceConfig.url,
            catalog_id: layer.sourceConfig.catalogId,
          });
        } else if (layer.kind === "zarr") {
          res = await this.api.pointQuery("/api/v1/zarr/point", {
            lon,
            lat,
            url: layer.sourceConfig.url,
            group: layer.renderConfig.group || "",
            variables: (layer.renderConfig.variables || []).join(","),
            catalog_id: layer.sourceConfig.catalogId,
          });
        } else if (layer.kind === "mosaic") {
          res = await this.api.pointQuery(`/api/v1/mosaics/${layer.sourceConfig.mosaicId}/point`, {
            lon,
            lat,
            assets: (layer.renderConfig.assets || ["visual"]).join(","),
          });
        }
        if (res?.values && Object.keys(res.values).length) {
          const vals = Object.entries(res.values)
            .map(([k, v]) => `${k}=${v !== null ? Number(v).toFixed(3) : "nodata"}`)
            .join(" · ");
          lines.push(`<hr/><div><strong>${escapeHtml(layer.name)}</strong><div class="item-meta">${escapeHtml(vals)}</div></div>`);
        }
      } catch {
        // Point hors emprise de cette couche
      }
    }

    body.innerHTML = lines.join("");
  }

  async addCustomCatalog() {
    const urlInput = document.getElementById("custom-catalog-url");
    const url = urlInput.value.trim();
    if (!url) return;
    try {
      const inspected = await this.api.inspectCustomCatalog(url);
      const customEntry = { ...inspected, id: `custom-${Date.now().toString(36)}` };
      const existingCustom = this.loadCustomCatalogs();
      existingCustom.push(customEntry);
      this.saveCustomCatalogs(existingCustom);
      this.catalogs.push(customEntry);
      this.populateCatalogSelect();
      document.getElementById("stac-catalog-select").value = customEntry.id;
      urlInput.value = "";
      await this.loadCollectionsForSelectedCatalog();
      this.toast(`Catalogue ajouté : ${customEntry.title}`);
    } catch (err) {
      this.toast(`Catalogue invalide : ${err.message}`, true);
    }
  }

  async refreshAuthStatus() {
    try {
      const status = await this.api.getSessionStatus();
      document.getElementById("auth-status-summary").textContent =
        `Actifs : Planetary Computer (${status.planetary_computer ? "clé configurée" : "anonyme public"}), ` +
        `CDSE (${status.cdse ? "token actif" : "public"}), S3 (${status.s3 ? "clés actives" : "anonyme"}).`;
    } catch {
      document.getElementById("auth-status-summary").textContent = "Statut indisponible.";
    }
  }

  async saveCredentials() {
    const payload = {
      pc_subscription_key: document.getElementById("cred-pc-key").value.trim() || null,
      cdse_access_token: document.getElementById("cred-cdse-token").value.trim() || null,
      aws_access_key_id: document.getElementById("cred-s3-key").value.trim() || null,
      aws_secret_access_key: document.getElementById("cred-s3-secret").value.trim() || null,
      aws_s3_endpoint: document.getElementById("cred-s3-endpoint").value.trim() || null,
    };
    try {
      const res = await this.api.saveSessionCredentials(payload);
      this.api.setSessionToken(res.session_token);
      await this.refreshAuthStatus();
      this.toast("Credentials enregistrés en mémoire serveur pour la session.");
    } catch (err) {
      this.toast(`Erreur credentials : ${err.message}`, true);
    }
  }

  async clearCredentials() {
    try {
      await this.api.clearSessionCredentials();
      this.api.setSessionToken(null);
      await this.refreshAuthStatus();
      this.toast("Credentials de session purgés.");
    } catch (err) {
      this.toast(`Erreur purge : ${err.message}`, true);
    }
  }

  exportViewState() {
    const state = {
      version: 1,
      basemap: this.mapEngine.getBasemapId(),
      camera: this.mapEngine.getCameraState(),
      layers: this.layers.map((l) => ({
        name: l.name,
        kind: l.kind,
        visible: l.visible,
        opacity: l.opacity,
        mode: l.mode,
        sourceConfig: { url: l.sourceConfig.url, catalogId: l.sourceConfig.catalogId },
        renderConfig: l.renderConfig,
      })),
    };
    const blob = new Blob([JSON.stringify(state, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "satviewer-state.json";
    a.click();
  }

  async importViewState(file) {
    try {
      const state = JSON.parse(await file.text());
      if (state.basemap) {
        document.getElementById("basemap-select").value = state.basemap;
        this.mapEngine.setBasemap(state.basemap);
      }
      if (state.camera) {
        this.mapEngine.flyTo(state.camera);
        this.mapEngine.setTerrain({
          enabled: Boolean(state.camera.terrainEnabled),
          exaggeration: state.camera.exaggeration || 1.5,
        });
      }
      for (const l of state.layers || []) {
        if (!l.sourceConfig?.url) continue;
        if (l.kind === "zarr") await this.addZarrLayer(l.sourceConfig.url, l.name, l.sourceConfig.catalogId);
        else if (l.kind === "geoparquet") await this.addGeoParquetLayer(l.sourceConfig.url, l.name, l.sourceConfig.catalogId);
        else if (l.kind === "cog" || l.kind === "dem") {
          await this.addCogLayer({
            url: l.sourceConfig.url,
            name: l.name,
            catalogId: l.sourceConfig.catalogId,
            preferDirect: l.mode === "direct",
            isDem: l.kind === "dem",
            colormap: l.renderConfig?.colormap,
            rescale: l.renderConfig?.rescale,
          });
        }
      }
      this.toast("État de la vue importé.");
    } catch (err) {
      this.toast(`Fichier d'état invalide : ${err.message}`, true);
    }
  }
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

window.satViewer = new SatViewerApp();
