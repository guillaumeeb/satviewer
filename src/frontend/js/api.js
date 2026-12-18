/**
 * Client HTTP instrumenté avec stratégie Direct-First pour STAC (CORS) + repli backend.
 */

const SESSION_KEY = "satviewer_session_token";

export class ApiClient {
  constructor(telemetry) {
    this.telemetry = telemetry;
    this._sessionToken = sessionStorage.getItem(SESSION_KEY) || null;
    this._controllers = new Map();
  }

  get sessionToken() {
    return this._sessionToken;
  }

  setSessionToken(token) {
    this._sessionToken = token;
    if (token) sessionStorage.setItem(SESSION_KEY, token);
    else sessionStorage.removeItem(SESSION_KEY);
  }

  /**
   * Annule une requête précédente de même clé (ex. recherche STAC ou inspection rapide).
   */
  _nextSignal(abortKey) {
    if (!abortKey) return undefined;
    const prev = this._controllers.get(abortKey);
    if (prev) prev.abort();
    const ctrl = new AbortController();
    this._controllers.set(abortKey, ctrl);
    return ctrl.signal;
  }

  async request(url, { method = "GET", body = null, headers = {}, meta = {}, abortKey = null, responseType = "json" } = {}) {
    const signal = this._nextSignal(abortKey);
    const reqHeaders = { ...headers };
    if (body && !(body instanceof FormData)) {
      reqHeaders["Content-Type"] = "application/json";
    }
    const isBackend = url.startsWith("/") || url.startsWith(window.location.origin);
    if (isBackend && this._sessionToken) {
      reqHeaders["X-Session-Token"] = this._sessionToken;
    }

    const tracker = this.telemetry.startRequest(meta);
    try {
      const resp = await fetch(url, {
        method,
        headers: reqHeaders,
        body: body ? JSON.stringify(body) : undefined,
        signal,
      });

      const serverTiming = resp.headers.get("Server-Timing");
      const cacheStatus = resp.headers.get("X-Cache") || "N/A";
      const overviewLevel = resp.headers.get("X-Overview-Level");
      const contentLen = Number(resp.headers.get("Content-Length") || 0);

      if (!resp.ok) {
        let errMsg = `HTTP ${resp.status}`;
        try {
          const errJson = await resp.json();
          errMsg = errJson?.error?.message || errJson?.detail || errMsg;
        } catch {
          // Garde le message HTTP par défaut
        }
        tracker.complete({
          status: "error",
          httpStatus: resp.status,
          errorMessage: errMsg,
          mode: isBackend ? "backend" : "direct",
        });
        throw new Error(errMsg);
      }

      let data;
      let bytes = contentLen;
      if (responseType === "arrayBuffer") {
        data = await resp.arrayBuffer();
        bytes = bytes || data.byteLength;
      } else {
        data = await resp.json();
        if (!bytes) bytes = JSON.stringify(data).length;
      }

      tracker.complete({
        status: "ok",
        serverTiming,
        cacheStatus,
        overviewLevel,
        transferBytes: bytes,
        mode: isBackend ? "backend" : "direct",
      });
      return data;
    } catch (err) {
      if (err && err.name === "AbortError") {
        tracker.complete({ status: "aborted" });
        throw err;
      }
      tracker.complete({
        status: "error",
        httpStatus: 0,
        errorMessage: err?.message || "Erreur réseau",
        mode: isBackend ? "backend" : "direct",
      });
      throw err;
    }
  }

  getPresets() {
    return this.request("/api/v1/presets", { meta: { category: "stac", layerId: "presets", layerName: "Presets" } });
  }

  getCatalogs() {
    return this.request("/api/v1/catalogs", { meta: { category: "stac", layerId: "catalogs", layerName: "Catalogues" } });
  }

  inspectCustomCatalog(url) {
    return this.request("/api/v1/catalogs/inspect", {
      method: "POST",
      body: { url },
      meta: { category: "stac", layerId: "stac-inspect", layerName: "Inspect STAC" },
    });
  }

  async getCollections(catalog) {
    // Lecture directe navigateur pour les catalogues publics CORS compatibles
    if (catalog.direct_browser_cors && !this._sessionToken && catalog.url) {
      try {
        const directUrl = `${catalog.url.replace(/\/$/, "")}/collections`;
        const data = await this.request(directUrl, {
          meta: { category: "stac", layerId: `stac:${catalog.id}`, layerName: catalog.title, format: "STAC" },
          abortKey: "collections",
        });
        const cols = (data.collections || []).map((c) => ({
          id: c.id,
          title: c.title || c.id,
          description: c.description || "",
        }));
        if (cols.length) return cols;
      } catch (err) {
        if (err?.name === "AbortError") throw err;
        // Repli transparent vers le backend Python
      }
    }
    const qs = new URLSearchParams();
    if (catalog.url && catalog.id === "custom") qs.set("catalog_url", catalog.url);
    return this.request(`/api/v1/catalogs/${encodeURIComponent(catalog.id)}/collections?${qs}`, {
      meta: { category: "stac", layerId: `stac:${catalog.id}`, layerName: catalog.title, format: "STAC" },
      abortKey: "collections",
    });
  }

  async searchStac(query, catalogMeta = null) {
    // Requête STAC directe navigateur dès que CORS est supporté et sans credentials privés
    if (catalogMeta?.direct_browser_cors && !this._sessionToken && catalogMeta.url) {
      try {
        const payload = { limit: query.limit || 15 };
        if (query.collections?.length) payload.collections = query.collections;
        if (query.bbox) payload.bbox = query.bbox;
        if (query.datetime_range) payload.datetime = query.datetime_range;
        if (query.cql2_filter) {
          payload["filter-lang"] = "cql2-json";
          payload.filter = query.cql2_filter;
        } else if (query.max_cloud_cover !== null && query.max_cloud_cover !== undefined) {
          payload.query = { "eo:cloud_cover": { lte: query.max_cloud_cover } };
        }
        if (query.next_token) payload.token = query.next_token;

        let raw;
        if (query.next_link?.href) {
          const nlMethod = String(query.next_link.method || "GET").toUpperCase();
          const nlBody =
            nlMethod === "POST"
              ? query.next_link.merge
                ? { ...payload, ...(query.next_link.body || {}) }
                : query.next_link.body || payload
              : null;
          raw = await this.request(query.next_link.href, {
            method: nlMethod,
            body: nlBody,
            meta: { category: "stac", layerId: `stac:${catalogMeta.id}`, layerName: catalogMeta.title, format: "STAC" },
            abortKey: "stac-search",
          });
        } else {
          raw = await this.request(`${catalogMeta.url.replace(/\/$/, "")}/search`, {
            method: "POST",
            body: payload,
            meta: { category: "stac", layerId: `stac:${catalogMeta.id}`, layerName: catalogMeta.title, format: "STAC" },
            abortKey: "stac-search",
          });
        }
        return normalizeDirectSearchResult(raw, catalogMeta.id);
      } catch (err) {
        if (err?.name === "AbortError") throw err;
        // Repli automatique vers le backend Python
      }
    }

    return this.request("/api/v1/catalogs/search", {
      method: "POST",
      body: query,
      meta: {
        category: "stac",
        layerId: `stac:${query.catalog_id}`,
        layerName: catalogMeta?.title || query.catalog_id,
        format: "STAC",
      },
      abortKey: "stac-search",
    });
  }

  loadItemFromUrl(url) {
    return this.request(`/api/v1/catalogs/item?url=${encodeURIComponent(url)}`, {
      meta: { category: "stac", layerId: "stac-item", layerName: "Item STAC", format: "STAC" },
    });
  }

  signAssetHref(href, catalogId = null) {
    const qs = new URLSearchParams({ href });
    if (catalogId) qs.set("catalog_id", catalogId);
    return this.request(`/api/v1/catalogs/sign?${qs}`, {
      meta: { category: "stac", layerId: "stac-sign", layerName: "Signature SAS", format: "STAC" },
    });
  }

  getCogInfo(url, catalogId = null) {
    const qs = new URLSearchParams({ url });
    if (catalogId) qs.set("catalog_id", catalogId);
    return this.request(`/api/v1/cog/info?${qs}`, {
      meta: { category: "cog", layerId: "cog-info", layerName: "COG Info", format: "COG" },
    });
  }

  getZarrTree(url, catalogId = null) {
    const qs = new URLSearchParams({ url });
    if (catalogId) qs.set("catalog_id", catalogId);
    return this.request(`/api/v1/zarr/tree?${qs}`, {
      meta: { category: "zarr", layerId: "zarr-tree", layerName: "Zarr Tree", format: "ZARR" },
    });
  }

  getGeoParquetInfo(url, catalogId = null) {
    const qs = new URLSearchParams({ url });
    if (catalogId) qs.set("catalog_id", catalogId);
    return this.request(`/api/v1/geoparquet/info?${qs}`, {
      meta: { category: "geoparquet", layerId: "gpq-info", layerName: "GeoParquet Info", format: "GEOPARQUET" },
    });
  }

  fetchGeoParquetArrow(url, { bbox = null, columns = null, limit = 25000, catalogId = null, layerId = "geoparquet", layerName = "GeoParquet" } = {}) {
    const qs = new URLSearchParams({ url, limit: String(limit) });
    if (bbox) qs.set("bbox", bbox.join(","));
    if (columns?.length) qs.set("columns", columns.join(","));
    if (catalogId) qs.set("catalog_id", catalogId);
    return this.request(`/api/v1/geoparquet/arrow?${qs}`, {
      responseType: "arrayBuffer",
      meta: { category: "geoparquet", layerId, layerName, format: "GEOPARQUET" },
      abortKey: `gpq:${layerId}`,
    });
  }

  getOsmBuildingsInfo(bbox) {
    const qs = new URLSearchParams({ bbox: bbox.join(",") });
    return this.request(`/api/v1/geoparquet/osm-buildings/info?${qs}`, {
      meta: { category: "geoparquet", layerId: "osm-buildings-info", layerName: "OSM Buildings Info", format: "GEOPARQUET" },
    });
  }

  fetchOsmBuildingsArrow({ bbox, limit = 3000, minHeight = null, layerId = "osm-buildings", layerName = "Bâtiments OSM" }) {
    const qs = new URLSearchParams({ bbox: bbox.join(","), limit: String(limit) });
    if (minHeight !== null && minHeight !== "" && Number.isFinite(Number(minHeight))) {
      qs.set("min_height", String(minHeight));
    }
    return this.request(`/api/v1/geoparquet/osm-buildings/arrow?${qs}`, {
      responseType: "arrayBuffer",
      meta: { category: "geoparquet", layerId, layerName, format: "GEOPARQUET" },
      abortKey: "osm-buildings-arrow",
    });
  }

  createMosaic(payload) {
    return this.request("/api/v1/mosaics", {
      method: "POST",
      body: payload,
      meta: { category: "mosaic", layerId: "mosaic-create", layerName: "Mosaïque", format: "MOSAIC" },
    });
  }

  pointQuery(endpoint, params) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v === null || v === undefined || v === "") continue;
      if (Array.isArray(v)) v.forEach((item) => qs.append(k, String(item)));
      else qs.set(k, String(v));
    }
    return this.request(`${endpoint}?${qs}`, {
      meta: { category: "stac", layerId: "inspector", layerName: "Inspecteur", format: "POINT" },
    });
  }

  getSessionStatus() {
    return this.request("/api/v1/session/status", {
      meta: { category: "stac", layerId: "session", layerName: "Session" },
    });
  }

  saveSessionCredentials(payload) {
    return this.request("/api/v1/session/credentials", {
      method: "POST",
      body: payload,
      meta: { category: "stac", layerId: "session", layerName: "Session" },
    });
  }

  clearSessionCredentials() {
    return this.request("/api/v1/session/credentials", {
      method: "DELETE",
      meta: { category: "stac", layerId: "session", layerName: "Session" },
    });
  }
}

function detectFormat(key, asset) {
  const href = String(asset?.href || "").toLowerCase();
  const type = String(asset?.type || "").toLowerCase();
  const roles = (asset?.roles || []).map((r) => String(r).toLowerCase());
  if (roles.includes("thumbnail") || key === "thumbnail" || key === "rendered_preview") return ["thumbnail", true];
  if (type.includes("jp2") || href.endsWith(".jp2")) return ["jp2", false];
  if (type.includes("zarr") || href.endsWith(".zarr") || href.includes(".zarr/")) return ["zarr", href.startsWith("https://")];
  if (type.includes("parquet") || href.endsWith(".parquet")) return ["geoparquet", false];
  if (type.includes("geotiff") || type.includes("cloud-optimized") || href.endsWith(".tif") || href.endsWith(".tiff")) {
    return ["cog", href.startsWith("https://")];
  }
  return ["unknown", false];
}

function normalizeDirectSearchResult(raw, catalogId) {
  const features = raw.features || [];
  const items = features.map((f) => {
    const props = f.properties || {};
    const assets = {};
    const formats = [];
    let thumb = null;
    for (const [key, val] of Object.entries(f.assets || {})) {
      if (!val?.href) continue;
      const [fmt, direct] = detectFormat(key, val);
      if (fmt === "thumbnail" && !thumb) thumb = val.href;
      if (["cog", "zarr", "geozarr", "geoparquet"].includes(fmt) && !formats.includes(fmt)) {
        formats.push(fmt);
      }
      assets[key] = {
        key,
        href: val.href,
        title: val.title || null,
        media_type: val.type || null,
        roles: val.roles || [],
        arco_format: fmt,
        direct_capable: direct,
      };
    }
    const selfLink = (f.links || []).find((l) => l.rel === "self");
    return {
      id: f.id,
      catalog_id: catalogId,
      collection: f.collection || null,
      datetime: props.datetime || props.start_datetime || null,
      bbox: f.bbox || null,
      geometry: f.geometry || null,
      cloud_cover: typeof props["eo:cloud_cover"] === "number" ? props["eo:cloud_cover"] : null,
      thumbnail_url: thumb,
      self_href: selfLink?.href || null,
      properties: props,
      assets,
      available_formats: formats,
    };
  });

  let nextToken = null;
  let nextLinkObj = null;
  const nextLink = (raw.links || []).find((l) => l.rel === "next");
  if (nextLink && nextLink.href) {
    nextLinkObj = {
      href: nextLink.href,
      method: String(nextLink.method || (nextLink.body ? "POST" : "GET")).toUpperCase(),
      body: nextLink.body || null,
      merge: Boolean(nextLink.merge),
    };
    const bodyTok = nextLink.body?.token || nextLink.body?.next || nextLink.body?.page;
    if (bodyTok !== undefined && bodyTok !== null) {
      nextToken = String(bodyTok);
    } else {
      try {
        const sp = new URL(nextLink.href).searchParams;
        nextToken = sp.get("token") || sp.get("next") || sp.get("page");
      } catch {
        nextToken = null;
      }
    }
  }

  return {
    catalog_id: catalogId,
    items,
    number_matched: raw.numberMatched ?? raw.context?.matched ?? null,
    number_returned: items.length,
    next_token: nextToken,
    next_link: nextLinkObj,
    feature_collection: {
      type: "FeatureCollection",
      features: items
        .filter((it) => it.geometry)
        .map((it) => ({
          type: "Feature",
          id: it.id,
          bbox: it.bbox,
          geometry: it.geometry,
          properties: {
            id: it.id,
            catalog_id: it.catalog_id,
            collection: it.collection,
            datetime: it.datetime,
            cloud_cover: it.cloud_cover,
            formats: it.available_formats,
          },
        })),
    },
  };
}
