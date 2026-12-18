/**
 * Moteur de lecture ARCO directe dans le navigateur (sans serveur de tuiles)
 * + protocole instrumenté `sat-tile://` pour les tuiles backend (télémétrie & X-Session-Token)
 * + décodeur binaire GeoArrow (Arrow IPC + WKB) pour deck.gl.
 */

const COLORMAPS_JS = {
  viridis: [[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]],
  plasma: [[13, 8, 135], [126, 3, 168], [204, 71, 120], [248, 149, 64], [240, 249, 33]],
  inferno: [[0, 0, 4], [87, 16, 110], [188, 55, 84], [249, 142, 9], [252, 255, 164]],
  terrain: [[51, 51, 153], [0, 152, 254], [0, 202, 105], [254, 254, 152], [169, 126, 86], [255, 255, 255]],
  rdylgn: [[165, 0, 38], [244, 109, 67], [255, 255, 191], [102, 189, 99], [0, 104, 55]],
  coolwarm: [[59, 76, 192], [124, 159, 249], [221, 221, 221], [241, 141, 111], [180, 4, 38]],
  blues: [[247, 251, 255], [158, 202, 225], [49, 130, 189], [8, 48, 107]],
  greys: [[0, 0, 0], [255, 255, 255]],
};

const _geotiffCache = new Map();

// PNG 1x1 transparent valide (évite EncodingError dans MapLibre GL JS sur les tuiles 204 / hors emprise)
const EMPTY_PNG_BYTES = Uint8Array.from([
  137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 6, 0,
  0, 0, 31, 21, 196, 137, 0, 0, 0, 13, 73, 68, 65, 84, 120, 156, 99, 96, 0, 0, 0, 2, 0, 1, 226,
  33, 188, 51, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
]);

function emptyTileBuffer() {
  return EMPTY_PNG_BYTES.slice().buffer;
}

function tileToLonLatBounds(z, x, y) {
  const n = Math.pow(2, z);
  const west = (x / n) * 360 - 180;
  const east = ((x + 1) / n) * 360 - 180;
  const north = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
  const south = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
  return [west, south, east, north];
}

function lonLatToWebMercator(lon, lat) {
  const x = (lon * 20037508.342789244) / 180;
  const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const y =
    (Math.log(Math.tan(((90 + clampedLat) * Math.PI) / 360)) / (Math.PI / 180)) *
    (20037508.342789244 / 180);
  return [x, y];
}

function sampleColormap(name, t) {
  const stops = COLORMAPS_JS[name] || COLORMAPS_JS.viridis;
  const clamped = Math.max(0, Math.min(1, t));
  const pos = clamped * (stops.length - 1);
  const idx = Math.min(stops.length - 2, Math.floor(pos));
  const frac = pos - idx;
  const c0 = stops[idx];
  const c1 = stops[idx + 1];
  return [
    Math.round(c0[0] + (c1[0] - c0[0]) * frac),
    Math.round(c0[1] + (c1[1] - c0[1]) * frac),
    Math.round(c0[2] + (c1[2] - c0[2]) * frac),
  ];
}

async function openRemoteGeoTiff(url) {
  if (!_geotiffCache.has(url)) {
    if (!window.GeoTIFF?.fromUrl) {
      throw new Error("geotiff.js non disponible dans le navigateur.");
    }
    const promise = window.GeoTIFF.fromUrl(url, { allowFullFile: false }).then(async (tiff) => {
      const count = await tiff.getImageCount();
      const images = [];
      for (let i = 0; i < count; i += 1) {
        const img = await tiff.getImage(i);
        const geoKeys = img.getGeoKeys ? img.getGeoKeys() : {};
        const epsg = geoKeys?.ProjectedCSTypeGeoKey || geoKeys?.GeographicTypeGeoKey || 4326;
        images.push({
          index: i,
          img,
          width: img.getWidth(),
          height: img.getHeight(),
          bbox: img.getBoundingBox(),
          epsg,
          nodata: img.getGDALNoData ? img.getGDALNoData() : null,
          samplesPerPixel: img.getSamplesPerPixel(),
        });
      }
      return { tiff, images };
    });
    _geotiffCache.set(url, promise);
  }
  return _geotiffCache.get(url);
}

/**
 * Sélectionne l'overview COG interne adapté à la largeur cible en unités de la projection source.
 */
function pickGeoTiffOverview(images, reqWidthUnits, tileSize) {
  const base = images[0];
  const baseRes = (base.bbox[2] - base.bbox[0]) / base.width;
  const targetRes = reqWidthUnits / tileSize;
  let chosen = base;
  for (const cand of images) {
    const res = (cand.bbox[2] - cand.bbox[0]) / cand.width;
    if (res <= targetRes * 1.35) {
      chosen = cand;
    }
  }
  const factor = Math.max(1, Math.round(base.width / chosen.width));
  return { chosen, label: factor === 1 ? "native" : `ovr-${factor}x` };
}

async function encodeCanvasPng(imageData, width, height) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.putImageData(imageData, 0, 0);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  return blob.arrayBuffer();
}

/**
 * Enregistre les protocoles personnalisés MapLibre :
 * - `cog-direct://` : lecture directe COG via geotiff.js (sans serveur de tuiles)
 * - `dem-direct://` : lecture directe MNT COG -> encodage Terrarium 3D côté navigateur
 * - `sat-tile://`   : tuiles backend Python instrumentées (Server-Timing, X-Cache, X-Session-Token)
 */
export function registerMapProtocols(maplibregl, apiClient, telemetry, onDirectFallback, onTileError) {
  // 1. Protocole backend instrumenté (en-tête X-Session-Token jamais dans l'URL)
  maplibregl.addProtocol("sat-tile", async (params, abortController) => {
    const httpUrl = params.url.replace(/^sat-tile:\/\//, "");
    const u = new URL(httpUrl, window.location.origin);
    const layerId = u.searchParams.get("_lid") || "backend-tile";
    const layerName = u.searchParams.get("_lname") || layerId;
    const format = u.searchParams.get("_lfmt") || "COG";
    u.searchParams.delete("_lid");
    u.searchParams.delete("_lname");
    u.searchParams.delete("_lfmt");

    const headers = {};
    if (apiClient.sessionToken) {
      headers["X-Session-Token"] = apiClient.sessionToken;
    }

    const tracker = telemetry.startRequest({
      category: format.toLowerCase(),
      layerId,
      layerName,
      format,
    });

    try {
      const resp = await fetch(u.toString(), {
        headers,
        signal: abortController.signal,
      });

      if (resp.status === 204) {
        tracker.complete({
          status: "ok",
          serverTiming: resp.headers.get("Server-Timing"),
          cacheStatus: resp.headers.get("X-Cache") || "BYPASS",
          overviewLevel: resp.headers.get("X-Overview-Level"),
          transferBytes: 0,
          mode: "backend",
        });
        return { data: emptyTileBuffer() };
      }

      if (!resp.ok) {
        let errDetail = `Tuile HTTP ${resp.status}`;
        try {
          const errJson = await resp.json();
          if (errJson?.error?.message) errDetail = errJson.error.message;
        } catch {
          // garde le statut HTTP
        }
        tracker.complete({
          status: "error",
          httpStatus: resp.status,
          errorMessage: errDetail,
          mode: "backend",
        });
        if (onTileError) onTileError(layerId, resp.status, errDetail);
        throw new Error(errDetail);
      }

      const blob = await resp.blob();
      const byteLength = blob.size;
      tracker.complete({
        status: "ok",
        serverTiming: resp.headers.get("Server-Timing"),
        cacheStatus: resp.headers.get("X-Cache") || "MISS",
        overviewLevel: resp.headers.get("X-Overview-Level"),
        transferBytes: byteLength,
        mode: "backend",
      });
      if (typeof createImageBitmap === "function") {
        // Décode explicitement avec le vrai Content-Type (image/webp ou image/png), évitant le type "image/png" forcé par MapLibre
        const bitmap = await createImageBitmap(blob);
        return { data: bitmap };
      }
      return { data: await blob.arrayBuffer() };
    } catch (err) {
      if (err?.name === "AbortError" || abortController.signal.aborted) {
        tracker.complete({ status: "aborted" });
        throw err;
      }
      tracker.complete({
        status: "error",
        httpStatus: 0,
        errorMessage: err?.message || "Erreur réseau tuile",
        mode: "backend",
      });
      throw err;
    }
  });

  // 2. Protocole COG direct navigateur via geotiff.js (EPSG:4326 et EPSG:3857 sans reprojection lourde)
  maplibregl.addProtocol("cog-direct", async (params, abortController) => {
    const parsed = new URL(params.url.replace(/^cog-direct:\/\//, "https://direct.local/"));
    const cogUrl = parsed.searchParams.get("url");
    const layerId = parsed.searchParams.get("lid") || "cog-direct";
    const layerName = parsed.searchParams.get("lname") || "COG Direct";
    const colormap = parsed.searchParams.get("colormap") || "";
    const rescaleStr = parsed.searchParams.get("rescale") || "";
    const z = Number(parsed.searchParams.get("z"));
    const x = Number(parsed.searchParams.get("x"));
    const y = Number(parsed.searchParams.get("y"));
    const tileSize = 256;

    const tracker = telemetry.startRequest({
      category: "cog",
      layerId,
      layerName,
      format: "COG",
    });

    try {
      const { images } = await openRemoteGeoTiff(cogUrl);
      const epsg = images[0].epsg;
      // Si le COG est en projection UTM/locale, on bascule proprement vers le backend reprojecteur
      if (epsg !== 4326 && epsg !== 3857) {
        tracker.complete({ status: "aborted" });
        if (onDirectFallback) onDirectFallback(layerId, `Projection native EPSG:${epsg} -> reprojection backend`);
        return { data: emptyTileBuffer() };
      }

      const [west, south, east, north] = tileToLonLatBounds(z, x, y);
      let reqBbox = [west, south, east, north];
      if (epsg === 3857) {
        const [minX, minY] = lonLatToWebMercator(west, south);
        const [maxX, maxY] = lonLatToWebMercator(east, north);
        reqBbox = [minX, minY, maxX, maxY];
      }

      const imgBbox = images[0].bbox;
      if (
        reqBbox[2] <= imgBbox[0] ||
        reqBbox[0] >= imgBbox[2] ||
        reqBbox[3] <= imgBbox[1] ||
        reqBbox[1] >= imgBbox[3]
      ) {
        tracker.complete({ status: "ok", cacheStatus: "N/A", overviewLevel: "outside", mode: "direct" });
        return { data: emptyTileBuffer() };
      }

      const { chosen, label } = pickGeoTiffOverview(images, reqBbox[2] - reqBbox[0], tileSize);
      const rasters = await chosen.img.readRasters({
        bbox: reqBbox,
        width: tileSize,
        height: tileSize,
        interleave: false,
        resampleMethod: "bilinear",
        signal: abortController.signal,
      });

      const rgba = new Uint8ClampedArray(tileSize * tileSize * 4);
      const nodata = chosen.nodata;
      let vmin = 0;
      let vmax = 255;
      if (rescaleStr.includes(",")) {
        const [a, b] = rescaleStr.split(",").map(Number);
        if (Number.isFinite(a) && Number.isFinite(b) && b > a) {
          vmin = a;
          vmax = b;
        }
      }

      const bandCount = rasters.length;
      if (bandCount >= 3 && !colormap) {
        const rArr = rasters[0];
        const gArr = rasters[1];
        const bArr = rasters[2];
        const aArr = bandCount >= 4 ? rasters[3] : null;
        const isByte = rArr instanceof Uint8Array;
        const scale = isByte && !rescaleStr ? 1 : 255 / Math.max(1e-6, vmax - vmin);
        const offset = isByte && !rescaleStr ? 0 : vmin;

        for (let i = 0; i < tileSize * tileSize; i += 1) {
          const rv = rArr[i];
          const gv = gArr[i];
          const bv = bArr[i];
          const isNoData =
            (nodata !== null && rv === nodata && gv === nodata && bv === nodata) ||
            (rv === 0 && gv === 0 && bv === 0) ||
            (aArr && aArr[i] === 0);
          const p = i * 4;
          if (isNoData || !Number.isFinite(rv)) {
            rgba[p + 3] = 0;
          } else {
            rgba[p] = Math.max(0, Math.min(255, Math.round((rv - offset) * scale)));
            rgba[p + 1] = Math.max(0, Math.min(255, Math.round((gv - offset) * scale)));
            rgba[p + 2] = Math.max(0, Math.min(255, Math.round((bv - offset) * scale)));
            rgba[p + 3] = 255;
          }
        }
      } else {
        const arr = rasters[0];
        if (!rescaleStr) {
          let lo = Infinity;
          let hi = -Infinity;
          for (let i = 0; i < arr.length; i += 4) {
            const v = arr[i];
            if (Number.isFinite(v) && (nodata === null || v !== nodata)) {
              if (v < lo) lo = v;
              if (v > hi) hi = v;
            }
          }
          if (Number.isFinite(lo) && hi > lo) {
            vmin = lo;
            vmax = hi;
          }
        }
        const span = Math.max(1e-6, vmax - vmin);
        for (let i = 0; i < tileSize * tileSize; i += 1) {
          const v = arr[i];
          const p = i * 4;
          if (!Number.isFinite(v) || (nodata !== null && v === nodata)) {
            rgba[p + 3] = 0;
          } else {
            const t = (v - vmin) / span;
            const [r, g, b] = sampleColormap(colormap || "viridis", t);
            rgba[p] = r;
            rgba[p + 1] = g;
            rgba[p + 2] = b;
            rgba[p + 3] = 255;
          }
        }
      }

      const pngBuffer = await encodeCanvasPng(new ImageData(rgba, tileSize, tileSize), tileSize, tileSize);
      tracker.complete({
        status: "ok",
        cacheStatus: "N/A",
        overviewLevel: label,
        transferBytes: pngBuffer.byteLength,
        mode: "direct",
      });
      return { data: pngBuffer };
    } catch (err) {
      if (err?.name === "AbortError" || abortController.signal.aborted) {
        tracker.complete({ status: "aborted" });
        throw err;
      }
      tracker.complete({
        status: "error",
        httpStatus: 0,
        errorMessage: `Direct COG indisponible (${err?.message || "CORS"})`,
        mode: "direct",
      });
      if (onDirectFallback) onDirectFallback(layerId, "CORS / format -> bascule automatique vers le backend");
      return { data: emptyTileBuffer() };
    }
  });

  // 3. Protocole MNT 3D direct navigateur (COG altitude -> Terrarium RGB)
  maplibregl.addProtocol("dem-direct", async (params, abortController) => {
    const parsed = new URL(params.url.replace(/^dem-direct:\/\//, "https://direct.local/"));
    const cogUrl = parsed.searchParams.get("url");
    const layerId = parsed.searchParams.get("lid") || "dem-direct";
    const layerName = parsed.searchParams.get("lname") || "MNT 3D Direct";
    const z = Number(parsed.searchParams.get("z"));
    const x = Number(parsed.searchParams.get("x"));
    const y = Number(parsed.searchParams.get("y"));
    const tileSize = 256;

    const tracker = telemetry.startRequest({
      category: "dem",
      layerId,
      layerName,
      format: "DEM",
    });

    try {
      const { images } = await openRemoteGeoTiff(cogUrl);
      if (images[0].epsg !== 4326 && images[0].epsg !== 3857) {
        tracker.complete({ status: "aborted" });
        if (onDirectFallback) onDirectFallback(layerId, "MNT projeté -> bascule Terrarium backend");
        return { data: emptyTileBuffer() };
      }

      const [west, south, east, north] = tileToLonLatBounds(z, x, y);
      const reqBbox =
        images[0].epsg === 3857
          ? [...lonLatToWebMercator(west, south), ...lonLatToWebMercator(east, north)]
          : [west, south, east, north];

      const { chosen, label } = pickGeoTiffOverview(images, reqBbox[2] - reqBbox[0], tileSize);
      const rasters = await chosen.img.readRasters({
        bbox: reqBbox,
        width: tileSize,
        height: tileSize,
        interleave: false,
        resampleMethod: "bilinear",
        signal: abortController.signal,
      });

      const elev = rasters[0];
      const nodata = chosen.nodata;
      const rgba = new Uint8ClampedArray(tileSize * tileSize * 4);
      for (let i = 0; i < tileSize * tileSize; i += 1) {
        const raw = elev[i];
        const h = Number.isFinite(raw) && (nodata === null || raw !== nodata) ? raw : 0;
        const shifted = Math.max(0, Math.min(65535.996, h + 32768));
        const r = Math.floor(shifted / 256);
        const g = Math.floor(shifted % 256);
        const b = Math.floor((shifted - Math.floor(shifted)) * 256);
        const p = i * 4;
        rgba[p] = r;
        rgba[p + 1] = g;
        rgba[p + 2] = b;
        rgba[p + 3] = 255;
      }

      const pngBuffer = await encodeCanvasPng(new ImageData(rgba, tileSize, tileSize), tileSize, tileSize);
      tracker.complete({
        status: "ok",
        cacheStatus: "N/A",
        overviewLevel: label,
        transferBytes: pngBuffer.byteLength,
        mode: "direct",
      });
      return { data: pngBuffer };
    } catch (err) {
      if (err?.name === "AbortError" || abortController.signal.aborted) {
        tracker.complete({ status: "aborted" });
        throw err;
      }
      tracker.complete({ status: "error", errorMessage: err?.message || "Direct DEM échoué", mode: "direct" });
      if (onDirectFallback) onDirectFallback(layerId, "Direct DEM indisponible -> bascule backend");
      return { data: emptyTileBuffer() };
    }
  });
}

/**
 * Décode un flux binaire Apache Arrow IPC (GeoArrow WKB) en GeoJSON léger pour deck.gl.
 */
export function decodeGeoArrowIpcToFeatures(arrayBuffer) {
  if (!window.Arrow?.tableFromIPC) {
    throw new Error("Bibliothèque Apache Arrow non chargée.");
  }
  const table = window.Arrow.tableFromIPC(new Uint8Array(arrayBuffer));
  const geomCol = table.getChild("geometry");
  if (!geomCol) return [];

  const attrNames = table.schema.fields
    .map((f) => f.name)
    .filter((name) => name !== "geometry");
  const attrCols = attrNames.map((name) => [name, table.getChild(name)]);

  const features = [];
  for (let i = 0; i < table.numRows; i += 1) {
    const wkb = geomCol.get(i);
    if (!wkb) continue;
    const geometry = parseWkb(wkb);
    if (!geometry) continue;
    const properties = {};
    for (const [name, col] of attrCols) {
      const val = col.get(i);
      properties[name] = typeof val === "bigint" ? Number(val) : val;
    }
    features.push({ type: "Feature", geometry, properties });
  }
  return features;
}

/**
 * Parseur WKB minimal et rapide (Point, LineString, Polygon, MultiPoint, MultiLineString, MultiPolygon).
 */
function parseWkb(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let offset = 0;

  function readGeom() {
    const littleEndian = view.getUint8(offset) === 1;
    offset += 1;
    const rawType = view.getUint32(offset, littleEndian);
    offset += 4;
    const hasZ = (rawType & 0x80000000) !== 0 || (rawType >= 1000 && rawType < 2000);
    const hasM = (rawType & 0x40000000) !== 0 || (rawType >= 2000 && rawType < 3000);
    const hasSrid = (rawType & 0x20000000) !== 0;
    if (hasSrid) offset += 4;
    const geomType = rawType & 0xff;
    const dims = 2 + (hasZ ? 1 : 0) + (hasM ? 1 : 0);

    const readPoint = () => {
      const x = view.getFloat64(offset, littleEndian);
      const y = view.getFloat64(offset + 8, littleEndian);
      offset += dims * 8;
      return [x, y];
    };
    const readRing = () => {
      const count = view.getUint32(offset, littleEndian);
      offset += 4;
      const pts = new Array(count);
      for (let i = 0; i < count; i += 1) pts[i] = readPoint();
      return pts;
    };

    if (geomType === 1) return { type: "Point", coordinates: readPoint() };
    if (geomType === 2) return { type: "LineString", coordinates: readRing() };
    if (geomType === 3) {
      const numRings = view.getUint32(offset, littleEndian);
      offset += 4;
      const rings = [];
      for (let i = 0; i < numRings; i += 1) rings.push(readRing());
      return { type: "Polygon", coordinates: rings };
    }
    if (geomType === 4) {
      const count = view.getUint32(offset, littleEndian);
      offset += 4;
      const coords = [];
      for (let i = 0; i < count; i += 1) coords.push(readGeom().coordinates);
      return { type: "MultiPoint", coordinates: coords };
    }
    if (geomType === 5) {
      const count = view.getUint32(offset, littleEndian);
      offset += 4;
      const coords = [];
      for (let i = 0; i < count; i += 1) coords.push(readGeom().coordinates);
      return { type: "MultiLineString", coordinates: coords };
    }
    if (geomType === 6) {
      const count = view.getUint32(offset, littleEndian);
      offset += 4;
      const coords = [];
      for (let i = 0; i < count; i += 1) coords.push(readGeom().coordinates);
      return { type: "MultiPolygon", coordinates: coords };
    }
    return null;
  }

  try {
    return readGeom();
  } catch {
    return null;
  }
}
