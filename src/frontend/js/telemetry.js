/**
 * Collecteur central de télémétrie (EX-M-01..05, US-PERF-01..04).
 *
 * Mesure les latences STAC (fenêtre 20), tuiles ARCO (fenêtre 100, moy/P95),
 * le temps complet de chargement d'une vue (jusqu'à MapLibre idle),
 * le taux de cache HIT, la part Direct JS vs Backend, le volume transféré
 * et exclut proprement les requêtes annulées (AbortError).
 */

const STAC_WINDOW = 20;
const TILE_WINDOW = 100;

export function parseServerTiming(headerValue) {
  const parsed = { appMs: null, upstreamMs: null, renderMs: null };
  if (!headerValue || typeof headerValue !== "string") return parsed;
  for (const part of headerValue.split(",")) {
    const trimmed = part.trim();
    const match = trimmed.match(/^([a-zA-Z0-9_-]+).*?dur=([0-9.]+)/);
    if (!match) continue;
    const [, name, durStr] = match;
    const dur = Number(durStr);
    if (!Number.isFinite(dur)) continue;
    if (name === "app") parsed.appMs = dur;
    else if (name === "upstream") parsed.upstreamMs = dur;
    else if (name === "render") parsed.renderMs = dur;
  }
  return parsed;
}

export function percentile(values, p) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[idx];
}

export function average(values) {
  if (!values.length) return null;
  return values.reduce((acc, v) => acc + v, 0) / values.length;
}

export function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 Ko";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} Ko`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} Mo`;
}

export function formatDuration(ms) {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  return `${Math.round(ms)} ms`;
}

export class TelemetryCollector {
  constructor() {
    this._listeners = new Set();
    this.reset();
  }

  subscribe(listener) {
    this._listeners.add(listener);
    listener(this.getSnapshot());
    return () => this._listeners.delete(listener);
  }

  _emit() {
    const snap = this.getSnapshot();
    for (const fn of this._listeners) fn(snap);
  }

  reset() {
    this._stacSamples = [];
    this._tileSamples = [];
    this._layers = new Map();
    this._inFlight = 0;
    this._totalBytes = 0;
    this._errorCount = 0;
    this._lastError = null;
    this._viewStartTs = null;
    this._lastViewLoadMs = null;
    this._cacheHits = 0;
    this._cacheKnownTotal = 0;
    this._directCount = 0;
    this._totalCompleted = 0;
    this._emit();
  }

  startRequest(meta = {}) {
    this._inFlight += 1;
    if (this._viewStartTs === null && meta.category !== "stac") {
      this._viewStartTs = performance.now();
    }
    this._emit();
    const startTs = performance.now();
    let settled = false;

    return {
      complete: ({
        status = "ok",
        serverTiming = null,
        cacheStatus = "N/A",
        overviewLevel = null,
        transferBytes = 0,
        mode = "backend",
        httpStatus = 200,
        errorMessage = null,
      } = {}) => {
        if (settled) return;
        settled = true;
        this._inFlight = Math.max(0, this._inFlight - 1);
        const clientDurationMs = performance.now() - startTs;

        // US-PERF-04 : les requêtes annulées ne faussent ni la latence ni les erreurs
        if (status === "aborted") {
          this._emit();
          return;
        }

        const timing = typeof serverTiming === "string"
          ? parseServerTiming(serverTiming)
          : (serverTiming || { appMs: null, upstreamMs: null, renderMs: null });

        const category = meta.category || "tile";
        const layerKey = meta.layerId || category;
        const layerLabel = meta.layerName || layerKey;

        if (!this._layers.has(layerKey)) {
          this._layers.set(layerKey, {
            id: layerKey,
            label: layerLabel,
            format: (meta.format || category).toUpperCase(),
            mode,
            count: 0,
            latencies: [],
            serverLatencies: [],
            cacheHits: 0,
            cacheKnown: 0,
            overviewLevel: overviewLevel || "—",
            errors: 0,
          });
        }
        const entry = this._layers.get(layerKey);
        entry.mode = mode;
        if (overviewLevel) entry.overviewLevel = overviewLevel;

        if (status === "error") {
          this._errorCount += 1;
          entry.errors += 1;
          this._lastError = {
            source: layerLabel,
            httpStatus,
            message: errorMessage || `HTTP ${httpStatus}`,
            time: new Date().toLocaleTimeString(),
          };
          this._emit();
          return;
        }

        entry.count += 1;
        entry.latencies.push(clientDurationMs);
        if (entry.latencies.length > TILE_WINDOW) entry.latencies.shift();
        if (timing.appMs !== null) {
          entry.serverLatencies.push(timing.appMs);
          if (entry.serverLatencies.length > TILE_WINDOW) entry.serverLatencies.shift();
        }

        if (cacheStatus === "HIT" || cacheStatus === "MISS") {
          this._cacheKnownTotal += 1;
          entry.cacheKnown += 1;
          if (cacheStatus === "HIT") {
            this._cacheHits += 1;
            entry.cacheHits += 1;
          }
        }

        this._totalCompleted += 1;
        if (mode === "direct") this._directCount += 1;
        if (Number.isFinite(transferBytes) && transferBytes > 0) {
          this._totalBytes += transferBytes;
        }

        if (category === "stac") {
          this._stacSamples.push(clientDurationMs);
          if (this._stacSamples.length > STAC_WINDOW) this._stacSamples.shift();
        } else {
          this._tileSamples.push(clientDurationMs);
          if (this._tileSamples.length > TILE_WINDOW) this._tileSamples.shift();
        }

        this._emit();
      },
    };
  }

  markViewLoadingStart() {
    if (this._viewStartTs === null) {
      this._viewStartTs = performance.now();
    }
  }

  markViewIdle() {
    if (this._viewStartTs !== null && this._inFlight === 0) {
      this._lastViewLoadMs = performance.now() - this._viewStartTs;
      this._viewStartTs = null;
      this._emit();
    }
  }

  getSnapshot() {
    const lastStac = this._stacSamples.length ? this._stacSamples[this._stacSamples.length - 1] : null;
    const avgStac = average(this._stacSamples);
    const avgTiles = average(this._tileSamples);
    const p95Tiles = percentile(this._tileSamples, 95);
    const cacheHitPct = this._cacheKnownTotal > 0
      ? Math.round((this._cacheHits / this._cacheKnownTotal) * 100)
      : null;
    const directPct = this._totalCompleted > 0
      ? Math.round((this._directCount / this._totalCompleted) * 100)
      : null;

    const layers = Array.from(this._layers.values()).map((entry) => ({
      id: entry.id,
      label: entry.label,
      format: entry.format,
      mode: entry.mode,
      count: entry.count,
      avgMs: average(entry.latencies),
      p95Ms: percentile(entry.latencies, 95),
      backendAvgMs: average(entry.serverLatencies),
      cacheHitPct: entry.cacheKnown > 0 ? Math.round((entry.cacheHits / entry.cacheKnown) * 100) : null,
      overviewLevel: entry.overviewLevel,
      errors: entry.errors,
    }));

    return {
      lastStacMs: lastStac,
      avgStacMs: avgStac,
      avgTilesMs: avgTiles,
      p95TilesMs: p95Tiles,
      lastViewLoadMs: this._lastViewLoadMs,
      cacheHitPct,
      directPct,
      totalBytes: this._totalBytes,
      inFlight: this._inFlight,
      errorCount: this._errorCount,
      lastError: this._lastError,
      layers,
    };
  }
}
