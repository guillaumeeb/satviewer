/**
 * Moteur cartographique 2D/3D basé sur MapLibre GL JS + deck.gl (MapboxOverlay interleaved).
 */

import { registerMapProtocols } from "./directArco.js";

const DEFAULT_GLOBAL_TERRARIUM =
  "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png";

export class MapEngine {
  constructor(containerId, { apiClient, telemetry, onMapClick, onFootprintClick, onCursorMove, onDirectFallback, onTileError }) {
    this.apiClient = apiClient;
    this.telemetry = telemetry;
    this.onMapClick = onMapClick;
    this.onFootprintClick = onFootprintClick;
    this.onCursorMove = onCursorMove;
    this.onDirectFallback = onDirectFallback;
    this.onTileError = onTileError;

    this._basemaps = [];
    this._currentBasemapId = "osm";
    this._layers = [];
    this._footprintsGeoJson = { type: "FeatureCollection", features: [] };
    this._footprintsVisible = true;
    this._highlightedItemId = null;
    this._selectedItemIds = new Set();
    this._vectorLayerData = new Map();
    this._terrainEnabled = false;
    this._terrainSourceUrl = DEFAULT_GLOBAL_TERRARIUM;
    this._exaggeration = 1.5;
    this._hillshadeEnabled = true;
    this._globeEnabled = false;
    this._isReady = false;
    this._deckOverlay = null;
    this._bboxMode = false;
    this._bboxStart = null;
    this._drawnBbox = null;

    registerMapProtocols(
      window.maplibregl,
      apiClient,
      telemetry,
      (lid, reason) => {
        if (this.onDirectFallback) this.onDirectFallback(lid, reason);
      },
      (lid, status, message) => {
        if (this.onTileError) this.onTileError(lid, status, message);
      }
    );

    this.map = new window.maplibregl.Map({
      container: containerId,
      center: [2.2, 46.2],
      zoom: 5.2,
      pitch: 0,
      bearing: 0,
      maxPitch: 85,
      style: {
        version: 8,
        sources: {},
        layers: [{ id: "bg", type: "background", paint: { "background-color": "#0b1220" } }],
      },
    });

    this.map.addControl(new window.maplibregl.NavigationControl({ visualizePitch: true }), "bottom-right");
    this.map.addControl(new window.maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-left");

    this.map.on("load", () => {
      this._isReady = true;
      if (window.deck?.MapboxOverlay) {
        this._deckOverlay = new window.deck.MapboxOverlay({ interleaved: false, layers: [] });
        this.map.addControl(this._deckOverlay);
      }
      this._applyBasemap();
      this._syncTerrain();
      this._syncRasterLayers();
      this._syncDeckLayers();
    });

    this.map.on("dataloading", () => this.telemetry.markViewLoadingStart());
    this.map.on("idle", () => this.telemetry.markViewIdle());

    this.map.on("mousemove", (e) => {
      if (this.onCursorMove) {
        this.onCursorMove({
          lat: e.lngLat.lat,
          lon: e.lngLat.lng,
          zoom: this.map.getZoom(),
        });
      }
    });

    this.map.on("zoom", () => {
      const c = this.map.getCenter();
      if (this.onCursorMove) {
        this.onCursorMove({ lat: c.lat, lon: c.lng, zoom: this.map.getZoom() });
      }
    });

    this.map.on("click", (e) => {
      if (this._bboxMode) {
        this._handleBboxClick(e.lngLat);
        return;
      }
      if (this.onMapClick) {
        this.onMapClick({ lon: e.lngLat.lng, lat: e.lngLat.lat });
      }
    });
  }

  setBasemaps(basemaps, initialId = "osm") {
    this._basemaps = basemaps;
    this._currentBasemapId = initialId;
    if (this._isReady) this._applyBasemap();
  }

  setBasemap(basemapId) {
    this._currentBasemapId = basemapId;
    if (this._isReady) this._applyBasemap();
  }

  getBasemapId() {
    return this._currentBasemapId;
  }

  _applyBasemap() {
    if (!this._isReady) return;
    if (this.map.getLayer("basemap-layer")) this.map.removeLayer("basemap-layer");
    if (this.map.getSource("basemap-src")) this.map.removeSource("basemap-src");

    if (this._currentBasemapId === "none") return;
    const bm = this._basemaps.find((b) => b.id === this._currentBasemapId);
    if (!bm) return;

    this.map.addSource("basemap-src", {
      type: "raster",
      tiles: bm.tiles,
      tileSize: bm.tile_size || 256,
      maxzoom: bm.maxzoom || 19,
      attribution: bm.attribution,
    });

    // Place toujours le fond cartographique juste au-dessus du fond noir et sous toutes les couches satellites
    const firstOverlay = this._layers.find((l) => this.map.getLayer(`layer-${l.id}`));
    this.map.addLayer(
      { id: "basemap-layer", type: "raster", source: "basemap-src" },
      firstOverlay ? `layer-${firstOverlay.id}` : (this.map.getLayer("terrain-hillshade") ? "terrain-hillshade" : undefined)
    );
  }

  setTerrain({ enabled, sourceUrl = null, exaggeration = null, hillshade = null }) {
    if (typeof enabled === "boolean") this._terrainEnabled = enabled;
    if (sourceUrl) this._terrainSourceUrl = sourceUrl;
    if (typeof exaggeration === "number") this._exaggeration = exaggeration;
    if (typeof hillshade === "boolean") this._hillshadeEnabled = hillshade;
    if (this._isReady) this._syncTerrain();
  }

  _syncTerrain() {
    if (!this._isReady) return;
    if (!this._terrainEnabled) {
      this.map.setTerrain(null);
      if (this.map.getLayer("terrain-hillshade")) this.map.removeLayer("terrain-hillshade");
      if (this.map.getSource("terrain-dem-src")) this.map.removeSource("terrain-dem-src");
      return;
    }

    const currentSrc = this.map.getSource("terrain-dem-src");
    const desiredTiles = [this._terrainSourceUrl || DEFAULT_GLOBAL_TERRARIUM];
    if (!currentSrc || currentSrc.tiles?.[0] !== desiredTiles[0]) {
      this.map.setTerrain(null);
      if (this.map.getLayer("terrain-hillshade")) this.map.removeLayer("terrain-hillshade");
      if (this.map.getSource("terrain-dem-src")) this.map.removeSource("terrain-dem-src");

      this.map.addSource("terrain-dem-src", {
        type: "raster-dem",
        tiles: desiredTiles,
        tileSize: 256,
        encoding: "terrarium",
        maxzoom: 14,
      });
    }

    this.map.setTerrain({ source: "terrain-dem-src", exaggeration: this._exaggeration });

    if (this._hillshadeEnabled && !this.map.getLayer("terrain-hillshade")) {
      const firstOverlay = this._layers.find((l) => this.map.getLayer(`layer-${l.id}`));
      this.map.addLayer(
        {
          id: "terrain-hillshade",
          type: "hillshade",
          source: "terrain-dem-src",
          paint: { "hillshade-exaggeration": 0.45, "hillshade-shadow-color": "#090d16" },
        },
        firstOverlay ? `layer-${firstOverlay.id}` : undefined
      );
    } else if (!this._hillshadeEnabled && this.map.getLayer("terrain-hillshade")) {
      this.map.removeLayer("terrain-hillshade");
    }
  }

  set3DView(enabled, { pitch = 60, bearing = 25 } = {}) {
    this.map.easeTo({
      pitch: enabled ? pitch : 0,
      bearing: enabled ? bearing : 0,
      duration: 600,
    });
  }

  toggleGlobe(enabled) {
    this._globeEnabled = enabled;
    if (this.map.setProjection) {
      this.map.setProjection({ type: enabled ? "globe" : "mercator" });
    }
  }

  flyTo({ center, zoom, pitch = 0, bearing = 0 }) {
    this.map.flyTo({ center, zoom, pitch, bearing, duration: 900 });
  }

  fitBounds(bounds) {
    if (!bounds || bounds.length !== 4) return;
    this.map.fitBounds(
      [
        [bounds[0], bounds[1]],
        [bounds[2], bounds[3]],
      ],
      { padding: 50, duration: 750, maxZoom: 13 }
    );
  }

  getViewportBbox() {
    const b = this.map.getBounds();
    return [
      Number(b.getWest().toFixed(4)),
      Number(b.getSouth().toFixed(4)),
      Number(b.getEast().toFixed(4)),
      Number(b.getNorth().toFixed(4)),
    ];
  }

  setBboxDrawMode(active) {
    this._bboxMode = active;
    this._bboxStart = null;
    this.map.getCanvas().style.cursor = active ? "crosshair" : "";
    if (!active) {
      this._drawnBbox = null;
      this._syncDeckLayers();
    }
  }

  getActiveSearchBbox() {
    return this._drawnBbox || this.getViewportBbox();
  }

  _handleBboxClick(lngLat) {
    if (!this._bboxStart) {
      this._bboxStart = [lngLat.lng, lngLat.lat];
    } else {
      const [x1, y1] = this._bboxStart;
      const x2 = lngLat.lng;
      const y2 = lngLat.lat;
      this._drawnBbox = [
        Number(Math.min(x1, x2).toFixed(4)),
        Number(Math.min(y1, y2).toFixed(4)),
        Number(Math.max(x1, x2).toFixed(4)),
        Number(Math.max(y1, y2).toFixed(4)),
      ];
      this._bboxStart = null;
      this._bboxMode = false;
      this.map.getCanvas().style.cursor = "";
      this._syncDeckLayers();
    }
  }

  setFootprints(featureCollection, { highlightedId = null, selectedIds = new Set() } = {}) {
    this._footprintsGeoJson = featureCollection || { type: "FeatureCollection", features: [] };
    this._highlightedItemId = highlightedId;
    this._selectedItemIds = selectedIds;
    this._syncDeckLayers();
  }

  setFootprintsVisible(visible) {
    this._footprintsVisible = Boolean(visible);
    this._syncDeckLayers();
  }

  setVectorFeatures(layerId, features) {
    this._vectorLayerData.set(layerId, features);
    this._syncDeckLayers();
  }

  removeVectorFeatures(layerId) {
    this._vectorLayerData.delete(layerId);
    this._syncDeckLayers();
  }

  syncLayers(layers) {
    this._layers = layers;
    if (!this._isReady) return;
    this._syncRasterLayers();
    this._syncDeckLayers();
  }

  _syncRasterLayers() {
    const activeIds = new Set(this._layers.filter((l) => l.kind !== "geoparquet").map((l) => l.id));

    // Supprime les couches MapLibre disparues
    for (const styleLayer of [...(this.map.getStyle()?.layers || [])]) {
      if (styleLayer.id.startsWith("layer-")) {
        const lid = styleLayer.id.slice(6);
        if (!activeIds.has(lid)) {
          this.map.removeLayer(styleLayer.id);
          if (this.map.getSource(`src-${lid}`)) this.map.removeSource(`src-${lid}`);
        }
      }
    }

    // Ajoute ou met à jour chaque couche raster dans l'ordre d'empilement (du bas vers le haut)
    const rasterLayers = this._layers.filter((l) => l.kind !== "geoparquet");
    for (const layer of rasterLayers) {
      const srcId = `src-${layer.id}`;
      const layerId = `layer-${layer.id}`;
      const desiredTileUrl = layer.tileUrl;
      const existingSrc = this.map.getSource(srcId);

      if (existingSrc && existingSrc.tiles?.[0] !== desiredTileUrl) {
        if (this.map.getLayer(layerId)) this.map.removeLayer(layerId);
        this.map.removeSource(srcId);
      }

      if (!this.map.getSource(srcId) && desiredTileUrl) {
        const use512 = desiredTileUrl.includes("tile_size=512");
        this.map.addSource(srcId, {
          type: "raster",
          tiles: [desiredTileUrl],
          tileSize: use512 ? 512 : 256,
          minzoom: layer.minzoom || 0,
          maxzoom: layer.maxzoom || 18,
          bounds: layer.bounds || undefined,
        });
      }

      if (this.map.getSource(srcId) && !this.map.getLayer(layerId)) {
        this.map.addLayer({
          id: layerId,
          type: "raster",
          source: srcId,
          layout: { visibility: layer.visible ? "visible" : "none" },
          paint: { "raster-opacity": layer.opacity },
        });
      } else if (this.map.getLayer(layerId)) {
        this.map.setLayoutProperty(layerId, "visibility", layer.visible ? "visible" : "none");
        this.map.setPaintProperty(layerId, "raster-opacity", layer.opacity);
        this.map.moveLayer(layerId);
      }
    }
  }

  _syncDeckLayers() {
    if (!this._deckOverlay || !window.deck) return;
    const deckLayers = [];

    // Emprises STAC interactives
    if (this._footprintsVisible && this._footprintsGeoJson?.features?.length) {
      deckLayers.push(
        new window.deck.GeoJsonLayer({
          id: "stac-footprints",
          data: this._footprintsGeoJson,
          pickable: true,
          stroked: true,
          filled: true,
          lineWidthMinPixels: 2,
          getLineColor: (f) => {
            const fid = f.properties?.id || f.id;
            if (fid === this._highlightedItemId) return [250, 204, 21, 255];
            if (this._selectedItemIds.has(fid)) return [34, 197, 94, 255];
            return [56, 189, 248, 220];
          },
          getFillColor: (f) => {
            const fid = f.properties?.id || f.id;
            if (fid === this._highlightedItemId) return [250, 204, 21, 65];
            if (this._selectedItemIds.has(fid)) return [34, 197, 94, 55];
            return [56, 189, 248, 25];
          },
          onClick: (info) => {
            if (info.object && this.onFootprintClick) {
              this.onFootprintClick(info.object.properties?.id || info.object.id);
            }
          },
          updateTriggers: {
            getLineColor: [this._highlightedItemId, this._selectedItemIds.size],
            getFillColor: [this._highlightedItemId, this._selectedItemIds.size],
          },
        })
      );
    }

    // Emprise BBOX dessinée
    if (this._drawnBbox) {
      const [w, s, e, n] = this._drawnBbox;
      deckLayers.push(
        new window.deck.GeoJsonLayer({
          id: "drawn-bbox",
          data: {
            type: "Feature",
            geometry: {
              type: "Polygon",
              coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
            },
          },
          stroked: true,
          filled: true,
          lineWidthMinPixels: 2,
          getLineColor: [245, 158, 11, 255],
          getFillColor: [245, 158, 11, 35],
        })
      );
    }

    // Couches vectorielles GeoParquet (GeoArrow -> deck.gl WebGL)
    for (const layer of this._layers) {
      if (layer.kind !== "geoparquet" || !layer.visible) continue;
      const features = this._vectorLayerData.get(layer.id);
      if (!features?.length) continue;

      const colorField = layer.renderConfig?.colorField || "";
      const minVal = layer.renderConfig?.colorMin ?? 0;
      const maxVal = layer.renderConfig?.colorMax ?? 100;
      const extrudeField = layer.renderConfig?.extrudeField || "";
      const elevScale = layer.renderConfig?.elevationScale ?? 1;
      const alpha = Math.round((layer.opacity ?? 0.85) * 200);

      deckLayers.push(
        new window.deck.GeoJsonLayer({
          id: `deck-vec-${layer.id}`,
          data: { type: "FeatureCollection", features },
          pickable: true,
          stroked: true,
          filled: true,
          extruded: Boolean(extrudeField),
          wireframe: false,
          pointRadiusMinPixels: 4,
          lineWidthMinPixels: 1,
          getElevation: (f) => {
            if (!extrudeField) return 0;
            const raw = Number(f.properties?.[extrudeField]);
            if (Number.isFinite(raw) && raw > 0) return raw * elevScale;
            const floors = Number(f.properties?.num_floors);
            if (Number.isFinite(floors) && floors > 0) return floors * 3.2 * elevScale;
            return 7 * elevScale;
          },
          getFillColor: (f) => {
            if (!colorField) return [56, 189, 248, alpha];
            let raw = f.properties?.[colorField];
            if ((raw === null || raw === undefined) && colorField === "height") {
              const floors = Number(f.properties?.num_floors);
              if (Number.isFinite(floors) && floors > 0) raw = floors * 3.2;
              else return [96, 165, 250, alpha];
            }
            if (typeof raw === "number" && Number.isFinite(raw)) {
              const t = Math.max(0, Math.min(1, (raw - minVal) / Math.max(1e-6, maxVal - minVal)));
              return [Math.round(59 + t * 190), Math.round(130 + (1 - t) * 100), Math.round(246 - t * 180), alpha];
            }
            if (raw === null || raw === undefined || raw === "") {
              return [100, 149, 237, alpha];
            }
            const hash = String(raw).split("").reduce((acc, ch) => acc + ch.charCodeAt(0), 0);
            return [(hash * 53) % 210 + 40, (hash * 97) % 210 + 40, (hash * 151) % 210 + 40, alpha];
          },
          getLineColor: [226, 232, 240, 220],
          onClick: (info) => {
            if (info.object && this.onMapClick) {
              this.onMapClick({
                lon: info.coordinate?.[0],
                lat: info.coordinate?.[1],
                vectorFeature: { layerName: layer.name, properties: info.object.properties },
              });
            }
          },
          updateTriggers: {
            getFillColor: [colorField, minVal, maxVal, alpha],
            getElevation: [extrudeField],
          },
        })
      );
    }

    this._deckOverlay.setProps({ layers: deckLayers });
  }

  getCameraState() {
    const c = this.map.getCenter();
    return {
      center: [Number(c.lng.toFixed(5)), Number(c.lat.toFixed(5))],
      zoom: Number(this.map.getZoom().toFixed(2)),
      pitch: Number(this.map.getPitch().toFixed(1)),
      bearing: Number(this.map.getBearing().toFixed(1)),
      terrainEnabled: this._terrainEnabled,
      exaggeration: this._exaggeration,
      globeEnabled: this._globeEnabled,
    };
  }
}
