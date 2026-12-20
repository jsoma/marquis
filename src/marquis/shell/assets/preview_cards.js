// Compact, read-only embedded preview cards rendered inside chat replies.
// Cards reuse shipped components (<laceleaf-table readonly>, <laceleaf-map>, <laceleaf-gallery>),
// render point-in-time snapshots with an explicit Refresh button, keep at most one live
// WebGL map active at a time, and offer Open to side / Open tab / Bookmark actions.
import { html, nothing } from "./lit-html.esm.js";
import { apiJson } from "./api.js";
import { formatCellValue } from "/laceleaf/ui/laceleaf-bind.js";
import {
  assembleGalleryItems, bindingsOfKind, boundColsFor, boxLinkOf, canonicalSpec,
  clipSummaryOf, filterToQuery, finiteNum, firstBinding, fmtTimeRange, hasActiveFilter,
  isUngrouped, pictureOf, resolveGroupLabel, resolvePointColumn, tableBindings,
  tableColumnNames, tableKeyCol, truncateText,
} from "./pane_helpers.js";

const enc = encodeURIComponent;
const TABLE_ROW_LIMIT = 4;
const TABLE_COL_LIMIT = 4;
const GALLERY_LIMIT = 5;
const CLIPS_LIMIT = 3;
const GROUP_ROW_LIMIT = 200;
const GROUP_CHIP_LIMIT = 5;
const SEARCH_LIMIT = 3;

const HIDDEN_TABLE_COLS = new Set(["unit_ref", "input_unit_ref", "cite", "review_note", "review_status", "marquis_review_note", "marquis_review_status"]);
const REFRESHABLE_MODES = new Set(["table", "gallery", "clips", "group", "search", "map"]);

// key (`${projectKey}::${turnKey}::${idx}::${mode}::${canonicalSpec(pane)}`) -> { mode, status, data, error, inflight, onUpdate }
const previewCache = new Map();
const mapMetas = new Map(); // cardKey -> { mapped_rows, unique_locations, total_rows, filtered, unfiltered_mapped_rows, tile_version }
let activeMapKey = null;
let latestAutoMapKey = null;

function onMapMeta(key, detail, onUpdate, tm = null) {
  if (tm?.dataset) delete tm.dataset.previewReloading;
  if (!key || !detail || typeof detail !== "object") return;
  const next = {
    mapped_rows: Number(detail.mapped_rows ?? 0),
    unique_locations: Number(detail.unique_locations ?? 0),
    total_rows: Number(detail.total_rows ?? 0),
    filtered: Boolean(detail.filtered),
    unfiltered_mapped_rows: detail.unfiltered_mapped_rows != null ? Number(detail.unfiltered_mapped_rows) : null,
    tile_version: String(detail.tile_version || ""),
  };
  const prev = mapMetas.get(key);
  if (prev && JSON.stringify(prev) === JSON.stringify(next)) return;
  mapMetas.set(key, next);
  try { onUpdate?.(); } catch {}
}

function activateMap(cardKey, onUpdate) {
  activeMapKey = cardKey;
  mapMetas.delete(cardKey);
  try { onUpdate?.(); } catch {}
}

function reloadMap(tm) {
  if (!tm) return;
  tm.dataset.previewReloading = "1";
  tm.reload?.();
}

function syncMountedMaps(onUpdate) {
  queueMicrotask(() => {
    if (typeof document === "undefined") return;
    for (const tm of document.querySelectorAll(".chat-preview-map laceleaf-map")) {
      const key = tm.dataset.mapKey || "";
      if (!key) continue;
      const hadKey = tm.dataset.previewMapKey !== undefined;
      const changed = tm.dataset.previewMapKey !== key;
      if (changed) tm.dataset.previewMapKey = key;
      if (changed && hadKey) reloadMap(tm);
      else if (!mapMetas.has(key) && tm.meta && !tm.dataset.previewReloading) onMapMeta(key, tm.meta, onUpdate, tm);
    }
  });
}

export function clearPreviewCache() {
  previewCache.clear();
  mapMetas.clear();
  activeMapKey = null;
  latestAutoMapKey = null;
  if (typeof document !== "undefined") {
    for (const tm of document.querySelectorAll(".chat-preview-map laceleaf-map")) tm.dataset.previewMapKey = "";
  }
}

// ---------- formatting & query helpers ----------

const fmtNum = (n) => (Number.isFinite(Number(n)) ? Number(n).toLocaleString() : "0");
const countWord = (n, s, p = `${s}s`) => `${fmtNum(n)} ${n === 1 ? s : p}`;
const moreText = (n, s, p = `${s}s`) => `+ ${fmtNum(n)} more ${n === 1 ? s : p}`;
const buildRowsQuery = (pane, extra = {}) => filterToQuery(pane, { includeSort: true, ...extra });

// ---------- table column picker ----------

function pickPreviewColumns(columns, rows, tableMeta, maxCols = TABLE_COL_LIMIT) {
  const excluded = new Set([...HIDDEN_TABLE_COLS, ...(tableMeta?.cite_columns || [])]);
  for (const b of tableBindings(tableMeta)) {
    if (b.kind === "cite" && b.column) excluded.add(b.column);
    if (b.kind === "box") {
      if (b.ref) excluded.add(b.ref);
      for (const c of b.columns || []) excluded.add(c);
    }
  }
  const imageCols = new Set(bindingsOfKind(tableMeta, "image").map((b) => b.column).filter(Boolean));
  const rawCols = Array.isArray(columns) && columns.length ? columns : tableColumnNames(tableMeta);
  const srcCols = rawCols.length ? rawCols : (rows?.[0] && typeof rows[0] === "object" ? Object.keys(rows[0]) : []);
  const candidates = [...new Set(srcCols.filter((c) => typeof c === "string" && c))];
  const isInternal = (c) => c.startsWith("_") || c.endsWith("_cite") || excluded.has(c);
  const preferred = candidates.filter((c) => !isInternal(c) && !imageCols.has(c));
  if (preferred.length) return preferred.slice(0, maxCols);
  const withImages = candidates.filter((c) => !isInternal(c));
  return (withImages.length ? withImages : candidates.filter((c) => !c.startsWith("__"))).slice(0, maxCols);
}

// ---------- coverage text helper ----------

function formatCountBadge(total, unfiltered, hasFilter, singular, plural) {
  const t = Number(total), u = Number(unfiltered);
  if (!Number.isFinite(t)) return "";
  if (Number.isFinite(u) && (t < u || (hasFilter && u >= 0))) return `${fmtNum(t)} of ${fmtNum(u)} filtered`;
  return countWord(t, singular, plural);
}

// ---------- async fetchers per preview mode ----------

async function fetchTableSnapshot(pane, tableMeta) {
  const { qs, hasFilter } = buildRowsQuery(pane, { limit: TABLE_ROW_LIMIT, preview: true });
  const res = await apiJson(`/api/tables/${enc(pane.table)}/rows?${qs}`, { label: `Preview ${pane.table}` });
  const rows = Array.isArray(res.rows) ? res.rows : [];
  const total = Number(res.total_rows ?? rows.length);
  const unfiltered = Number(res.unfiltered_total_rows ?? res.total_rows ?? rows.length);
  const allCols = pickPreviewColumns(res.columns, rows, tableMeta, Infinity);
  const cols = allCols.slice(0, TABLE_COL_LIMIT);
  const extraCols = Math.max(0, allCols.length - cols.length);
  const gridConfig = {
    readOnly: true,
    keyCol: tableKeyCol(tableMeta),
    columns: cols.map((c) => ({ key: c, label: c, sortable: false })),
    rows,
    emptyMessage: "No rows yet.",
  };
  return { mode: "table", rows, cols, extraCols, total, unfiltered, hasFilter, gridConfig };
}

async function fetchGallerySnapshot(pane, tableMeta, state) {
  const tables = state?.tables;
  const hasGalleryBinding = Boolean(
    firstBinding(tableMeta, "image") || firstBinding(tableMeta, "cite") || firstBinding(tableMeta, "box"),
  );
  const cols = hasGalleryBinding ? boundColsFor(tableMeta) : [];
  const { qs, hasFilter } = buildRowsQuery(pane, {
    limit: GALLERY_LIMIT,
    preview: !cols.length,
    cols: cols.length ? cols : undefined,
  });
  const res = await apiJson(`/api/tables/${enc(pane.table)}/rows?${qs}`, { label: `Preview gallery ${pane.table}` });
  const rows = Array.isArray(res.rows) ? res.rows : [];
  const total = Number(res.total_rows ?? rows.length);
  const unfiltered = Number(res.unfiltered_total_rows ?? res.total_rows ?? rows.length);

  const link = boxLinkOf(tableMeta, tables);
  const needLink = link && rows.some((r) => !pictureOf(tableMeta, r) && r[link.ref] != null);
  const linkedMap = new Map();
  if (needLink && tables && Object.hasOwn(tables, link.table)) {
    const targetMeta = tables[link.table];
    const refVals = [...new Set(rows.map((r) => r[link.ref]).filter((v) => v != null).map(String))];
    if (refVals.length) {
      const targetCols = boundColsFor(targetMeta, [link.key]);
      const lqs = new URLSearchParams({ limit: String(refVals.length) });
      if (targetCols.length) {
        for (const c of targetCols) lqs.append("cols", c);
      } else {
        lqs.set("preview", "1");
      }
      for (const v of refVals) lqs.append("filter", `${link.key}:${v}`);
      const linkedRes = await apiJson(`/api/tables/${enc(link.table)}/rows?${lqs}`, { label: `Preview ${link.table}` }).catch(() => null);
      for (const r of linkedRes?.rows || []) {
        linkedMap.set(String(r[link.key]), r);
      }
    }
  }

  const { items, hasCrops } = assembleGalleryItems(tableMeta, rows, {
    table: pane.table,
    tables,
    linked: linkedMap,
    labels: state,
    maxLabel: 32,
  });
  return { mode: "gallery", items, total, unfiltered, hasFilter, hasCrops };
}

async function fetchClipsSnapshot(pane, tableMeta) {
  const hasClipBinding = Boolean(firstBinding(tableMeta, "time") || firstBinding(tableMeta, "text"));
  const cols = hasClipBinding ? boundColsFor(tableMeta) : [];
  const { qs, hasFilter } = buildRowsQuery(pane, {
    limit: CLIPS_LIMIT,
    preview: !cols.length,
    cols: cols.length ? cols : undefined,
  });
  const res = await apiJson(`/api/tables/${enc(pane.table)}/rows?${qs}`, { label: `Preview clips ${pane.table}` });
  const rows = Array.isArray(res.rows) ? res.rows : [];
  const total = Number(res.total_rows ?? rows.length);
  const unfiltered = Number(res.unfiltered_total_rows ?? res.total_rows ?? rows.length);
  const clips = rows.map((row) => clipSummaryOf(tableMeta, row, {
    fallbackCols: true,
    formatValue: formatCellValue,
    maxText: 96,
    fallbackText: (r) => pickPreviewColumns(null, [r], tableMeta, 2)
      .map((c) => truncateText(formatCellValue(r[c]), 48)).filter(Boolean).join(" · "),
  }));
  return { mode: "clips", clips, total, unfiltered, hasFilter };
}

async function fetchGroupSnapshot(pane, tableMeta) {
  const groupCol =
    (typeof pane.group === "string" && pane.group.trim()) ||
    (typeof pane.column === "string" && pane.column.trim()) ||
    firstBinding(tableMeta, "group")?.column ||
    tableColumnNames(tableMeta).find((c) => /^(cluster_id|group_id|cluster|group)$/i.test(c)) ||
    null;

  if (groupCol) {
    const { qs, hasFilter } = buildRowsQuery(pane, { values: groupCol });
    // `query.py` excludes facet-column predicates when `values=<col>` is set;
    // if the pane filters directly on `groupCol`, fall through to the row scan.
    const filtersGroupCol =
      qs.getAll("filter").some((v) => v.startsWith(`${groupCol}:`)) ||
      qs.getAll("min").some((v) => v.startsWith(`${groupCol}:`)) ||
      qs.getAll("max").some((v) => v.startsWith(`${groupCol}:`)) ||
      qs.getAll("blank").includes(groupCol) ||
      qs.get("missing") === groupCol;
    if (!filtersGroupCol) {
      try {
        const facet = await apiJson(`/api/tables/${enc(pane.table)}/rows?${qs}`, { label: `Preview groups ${pane.table}` });
        if (Array.isArray(facet?.values)) {
          const clusters = facet.values
            .filter((v) => !isUngrouped(v?.value))
            .map((v) => ({ raw: v.value, count: Number(v.count) || 0 }));
          const ungrouped = facet.values
            .filter((v) => isUngrouped(v?.value))
            .reduce((acc, v) => acc + (Number(v.count) || 0), Number(facet.blank_count) || 0);
          const rawDistinct = Number(facet.distinct_count ?? clusters.length);
          const hasNegOne = facet.values.some((v) => String(v?.value) === "-1");
          const groupCount = Math.max(clusters.length, hasNegOne ? Math.max(0, rawDistinct - 1) : rawDistinct);
          return { mode: "group", clusters: clusters.slice(0, GROUP_CHIP_LIMIT), groupCount, ungrouped, hasFilter };
        }
      } catch {
        // Fall through to bounded row scan below.
      }
    }
  }

  const scanCols = groupCol ? boundColsFor(tableMeta, [groupCol]) : [];
  const { qs, hasFilter } = buildRowsQuery(pane, {
    limit: GROUP_ROW_LIMIT,
    preview: !scanCols.length,
    cols: scanCols.length ? scanCols : undefined,
  });
  const res = await apiJson(`/api/tables/${enc(pane.table)}/rows?${qs}`, { label: `Preview groups ${pane.table}` });
  const rows = Array.isArray(res.rows) ? res.rows : [];
  const detectedCol =
    groupCol ||
    (rows[0] && Object.keys(rows[0]).find((c) => /^(cluster_id|group_id|cluster|group)$/i.test(c))) ||
    null;
  const counts = new Map();
  let ungrouped = 0;
  if (detectedCol) {
    for (const r of rows) {
      const val = r?.[detectedCol];
      if (isUngrouped(val)) ungrouped += 1;
      else counts.set(String(val), (counts.get(String(val)) || 0) + 1);
    }
  }
  const sorted = [...counts.entries()]
    .sort((a, b) => (b[1] - a[1]) || a[0].localeCompare(b[0]))
    .map(([raw, count]) => ({ raw, count }));
  return { mode: "group", clusters: sorted.slice(0, GROUP_CHIP_LIMIT), groupCount: sorted.length, ungrouped, hasFilter };
}

async function fetchSearchSnapshot(pane) {
  const q = String(pane.q || "").trim();
  const qs = new URLSearchParams({ q, limit: String(SEARCH_LIMIT) });
  const filterObj = pane.filter && typeof pane.filter === "object" && !Array.isArray(pane.filter) ? pane.filter : null;
  const explicitKind =
    pane.search_kind ??
    pane.relation ??
    (filterObj?.kind && filterObj.kind !== "search" ? filterObj.kind : null);
  if (typeof explicitKind === "string" && explicitKind.trim() && explicitKind.trim() !== "search") {
    qs.set("kind", explicitKind.trim());
  }
  const rawFiles = pane.file ?? filterObj?.file;
  const fileList = Array.isArray(rawFiles) ? rawFiles : rawFiles != null ? [rawFiles] : [];
  for (const f of fileList) {
    if (typeof f === "string" && f.trim()) qs.append("file", f.trim());
  }
  for (const k of ["table", "col", "val"]) {
    const v = pane[k] ?? filterObj?.[k];
    if (typeof v === "string" && v.trim()) qs.set(k, v.trim());
  }
  const res = await apiJson(`/api/search?${qs}`, { label: `Preview search "${q}"` });
  const hits = Array.isArray(res.hits) ? res.hits.slice(0, SEARCH_LIMIT) : [];
  return { mode: "search", q, hits, hasMore: Boolean(res.has_more) };
}

// ---------- snapshot cache orchestration ----------

function previewCacheKey(pane, mode, state, cardId = "") {
  const projectKey = typeof state?.project_key === "string" ? state.project_key : "";
  return `${projectKey}::${cardId}::${mode}::${canonicalSpec(pane)}`;
}

function tableMetaFor(pane, state) {
  const table = typeof pane?.table === "string" ? pane.table.trim() : "";
  const tablesObj = state?.tables && typeof state.tables === "object" ? state.tables : null;
  return table && tablesObj && Object.hasOwn(tablesObj, table) ? tablesObj[table] : null;
}

const SNAPSHOT_FETCHERS = {
  table: (pane, meta) => fetchTableSnapshot(pane, meta),
  gallery: (pane, meta, state) => fetchGallerySnapshot(pane, meta, state),
  clips: (pane, meta) => fetchClipsSnapshot(pane, meta),
  group: (pane, meta) => fetchGroupSnapshot(pane, meta),
  search: (pane) => fetchSearchSnapshot(pane),
};

function startPreviewFetch(key, entry, pane, mode, tableMeta, state) {
  const req = (async () => (SNAPSHOT_FETCHERS[mode] ? SNAPSHOT_FETCHERS[mode](pane, tableMeta, state) : { mode }))();
  entry.inflight = req;
  req.then(
    (data) => {
      if (previewCache.get(key) !== entry || entry.inflight !== req) return;
      Object.assign(entry, { inflight: null, status: "ready", data, error: undefined });
      try { entry.onUpdate?.(); } catch {}
    },
    (err) => {
      if (previewCache.get(key) !== entry || entry.inflight !== req) return;
      Object.assign(entry, { inflight: null, status: "error", data: undefined, error: err instanceof Error && err.message ? err.message : String(err || "Preview failed") });
      try { entry.onUpdate?.(); } catch {}
    },
  );
  return req;
}

function ensureCacheEntry(key, mode, onUpdate) {
  let entry = previewCache.get(key);
  if (!entry) {
    entry = { mode, status: "loading", data: undefined, error: undefined, inflight: null, onUpdate: null };
    previewCache.set(key, entry);
  }
  if (typeof onUpdate === "function") entry.onUpdate = onUpdate;
  return entry;
}

function getOrFetchPreview(pane, mode, state, onUpdate, cardId = "") {
  const key = previewCacheKey(pane, mode, state, cardId);
  const entry = ensureCacheEntry(key, mode, onUpdate);
  if (entry.status === "loading" && !entry.inflight) startPreviewFetch(key, entry, pane, mode, tableMetaFor(pane, state), state);
  return entry;
}

function refreshPreviewCard(pane, mode, state, onUpdate, cardId = "") {
  const key = previewCacheKey(pane, mode, state, cardId);
  const entry = ensureCacheEntry(key, mode, onUpdate);
  if (entry.inflight) return;
  if (entry.status === "error") { entry.status = "loading"; entry.error = undefined; }
  startPreviewFetch(key, entry, pane, mode, tableMetaFor(pane, state), state);
  try { onUpdate?.(); } catch {}
}

// ---------- card mode resolution & rendering ----------

export const isValidPreview = (item) =>
  Boolean(item && typeof item === "object" && item.pane && typeof item.pane === "object" && typeof item.pane.kind === "string" && item.pane.kind.trim());

function resolvePreviewMode(pane) {
  const kind = String(pane.kind || "").trim();
  if (kind === "search" || kind === "source" || kind === "tables") return { kind, as: "", mode: kind };
  if (kind === "group") return { kind: "group", as: "group", mode: pane.table ? "group" : "group_summary" };
  if (kind === "table") {
    if (!pane.table) return { kind: "table", as: "table", mode: "tables" };
    const rawAs = typeof pane.as === "string" && pane.as.trim() ? pane.as.trim() : "table";
    if (rawAs === "map" || rawAs.startsWith("map:")) return { kind: "table", as: rawAs, mode: "map" };
    if (rawAs === "gallery" || rawAs === "clips" || rawAs === "group") return { kind: "table", as: rawAs, mode: rawAs };
    return { kind: "table", as: "table", mode: "table" };
  }
  return { kind, as: String(pane.as || ""), mode: "unsupported" };
}

export function previewMapCardKey(projectKey, turnId, idx, pane) {
  return `${projectKey || ""}::${turnId ?? ""}::${idx}::${canonicalSpec(pane)}`;
}

export function isMapPreviewPane(pane) {
  return resolvePreviewMode(pane || {}).mode === "map";
}

function cardTitle(pane, resolved) {
  if (resolved.kind === "search") {
    const q = String(pane.q || "").trim();
    return q ? `Search: "${truncateText(q, 36)}"` : "Search";
  }
  if (resolved.kind === "source") {
    const src = pane.play || pane;
    const name = src.file || src.label || src.ref || src.unit_ref || "";
    return name ? `Original: ${truncateText(name, 36)}` : "Original";
  }
  if (resolved.mode === "tables") return "Tables";
  if (pane.table) return String(pane.table);
  if (resolved.kind === "group") return "Groups";
  return resolved.kind || "Preview";
}

function shapeLabel(resolved) {
  if (resolved.mode === "map") {
    return resolved.as.startsWith("map:") ? `map (${resolved.as.slice(4)})` : "map";
  }
  if (resolved.mode === "source") return "original";
  if (resolved.mode === "tables") return "tables";
  if (resolved.mode === "group_summary") return "groups";
  return resolved.mode;
}

function coverageBadge(resolved, entry, state, pane, mapMeta = null) {
  if (resolved.mode === "source") {
    const src = pane.play || pane;
    const t0 = finiteNum(src.t0);
    const t1 = finiteNum(src.t1);
    if (t0 !== null) return fmtTimeRange(t0, t1);
    if (src.page != null && src.page !== "") return `p.${src.page}`;
    return "";
  }
  if (resolved.mode === "tables") {
    const tables = state?.tables && typeof state.tables === "object" ? state.tables : {};
    const count = Object.keys(tables).filter((t) => {
      const meta = tables[t];
      return meta && (["table", "layer"].includes(meta.role) || tableBindings(meta).length);
    }).length;
    return `${fmtNum(count)} ${count === 1 ? "table" : "tables"}`;
  }
  if (resolved.mode === "group_summary") {
    const count = Array.isArray(state?.groups) ? state.groups.length : 0;
    return count ? `${fmtNum(count)} ${count === 1 ? "group" : "groups"}` : "";
  }
  if (resolved.mode === "map") {
    if (!mapMeta) return "";
    const hasFilter = hasActiveFilter(pane);
    const m = Number(mapMeta.mapped_rows);
    const u = mapMeta.unfiltered_mapped_rows != null ? Number(mapMeta.unfiltered_mapped_rows) : NaN;
    if (Number.isFinite(u) && (m < u || ((hasFilter || mapMeta.filtered) && u >= 0))) {
      return `${fmtNum(m)} of ${fmtNum(u)} mapped`;
    }
    return `${fmtNum(m)} mapped`;
  }
  if (!entry || entry.status !== "ready" || !entry.data) return "";
  const d = entry.data;
  if (d.mode === "table") return formatCountBadge(d.total, d.unfiltered, d.hasFilter, "row", "rows");
  if (d.mode === "gallery") {
    const unit = d.hasCrops ? ["crop", "crops"] : ["item", "items"];
    return formatCountBadge(d.total, d.unfiltered, d.hasFilter, unit[0], unit[1]);
  }
  if (d.mode === "clips") return formatCountBadge(d.total, d.unfiltered, d.hasFilter, "clip", "clips");
  if (d.mode === "group") return `${fmtNum(d.groupCount)} ${d.groupCount === 1 ? "group" : "groups"}`;
  if (d.mode === "search") {
    const n = d.hits.length;
    if (n === 0) return "0 hits";
    return d.hasMore ? `${fmtNum(n)}+ hits` : `${fmtNum(n)} ${n === 1 ? "hit" : "hits"}`;
  }
  return "";
}

function renderTableBody(data) {
  if (!data.rows.length) {
    return html`<div class="chat-preview-empty">No matching rows.</div>`;
  }
  const remaining = Math.max(0, data.total - data.rows.length);
  const extraCols = Number(data.extraCols || 0);
  const foot = [];
  if (remaining > 0) foot.push(moreText(remaining, "row"));
  if (extraCols > 0) foot.push(moreText(extraCols, "column"));
  return html`
    <laceleaf-table class="chat-preview-grid" readonly .config=${data.gridConfig}></laceleaf-table>
    ${foot.length ? html`<div class="chat-preview-foot">${foot.join(" · ")}</div>` : nothing}
  `;
}

function renderMapBody(pane, table, tableMeta, cardKey, opts) {
  const onUpdate = opts?.onUpdate;
  const pointCol = resolvePointColumn(pane, tableMeta);
  const { qs } = buildRowsQuery(pane, { map: true });
  const mapQuery = qs.toString();
  const isActive = activeMapKey === cardKey;
  if (isActive) syncMountedMaps(onUpdate);

  return html`
    <div class="chat-preview-map" data-map-key=${cardKey} data-map-table=${table}>
      ${isActive
        ? html`<laceleaf-map
            data-map-key=${cardKey}
            table=${table}
            point=${pointCol || nothing}
            prefix="/api"
            query=${mapQuery || nothing}
            basemap="osm"
            @map-meta=${(e) => onMapMeta(e.currentTarget?.dataset?.mapKey || cardKey, e.detail, onUpdate, e.currentTarget)}
          ></laceleaf-map>`
        : html`<div class="chat-preview-map-placeholder">
            <button type="button" class="chat-preview-btn" @click=${() => activateMap(cardKey, onUpdate)}>Show map</button>
          </div>`}
    </div>
  `;
}

function preventGallerySelect(e) {
  e.preventDefault();
  e.stopPropagation();
}

function renderGalleryBody(data) {
  if (!data.items.length) {
    return html`<div class="chat-preview-empty">No matching items.</div>`;
  }
  const remaining = Math.max(0, data.total - data.items.length);
  return html`
    <div class="chat-preview-gallery">
      <laceleaf-gallery
        layout="grid"
        .items=${data.items}
        @item-select=${preventGallerySelect}
        @box-select=${preventGallerySelect}
      ></laceleaf-gallery>
    </div>
    ${remaining > 0 ? html`<div class="chat-preview-foot">${moreText(remaining, "item")}</div>` : nothing}
  `;
}

function renderClipsBody(data) {
  if (!data.clips.length) {
    return html`<div class="chat-preview-empty">No matching clips.</div>`;
  }
  const remaining = Math.max(0, data.total - data.clips.length);
  return html`
    <div class="chat-preview-clips">
      ${data.clips.map((c) => html`
        <div class="chat-preview-clip">
          ${c.time ? html`<span class="chat-preview-clip-time">${c.time}</span>` : nothing}
          <span class="chat-preview-clip-text">${c.text || "(no transcript text)"}</span>
        </div>
      `)}
    </div>
    ${remaining > 0 ? html`<div class="chat-preview-foot">${moreText(remaining, "clip")}</div>` : nothing}
  `;
}

function renderGroupBody(data, table, state) {
  if (!data.clusters.length) {
    const msg = data.ungrouped > 0
      ? `${fmtNum(data.ungrouped)} ungrouped ${data.ungrouped === 1 ? "row" : "rows"}.`
      : "No groups found.";
    return html`<div class="chat-preview-empty">${msg}</div>`;
  }
  const remaining = Math.max(0, data.groupCount - data.clusters.length);
  return html`
    <div class="chat-preview-groups">
      ${data.clusters.map((c) => {
        const label = resolveGroupLabel(table, c.raw, state);
        return html`
          <span class="chat-preview-chip" title=${`${label} (${c.count})`}>${truncateText(label, 28)} · ${fmtNum(c.count)}</span>
        `;
      })}
    </div>
    ${remaining > 0 || data.ungrouped > 0
      ? html`<div class="chat-preview-foot">${[
          remaining > 0 ? `+ ${fmtNum(remaining)} more ${remaining === 1 ? "group" : "groups"}` : "",
          data.ungrouped > 0 ? `${fmtNum(data.ungrouped)} ungrouped` : "",
        ].filter(Boolean).join(" · ")}</div>`
      : nothing}
  `;
}

function renderSearchBody(data) {
  if (!data.hits.length) {
    return html`<div class="chat-preview-empty">No matches for "${truncateText(data.q, 32)}".</div>`;
  }
  return html`
    <div class="chat-preview-hits">
      ${data.hits.map((hit) => {
        const file = hit.file || hit.found_in || "Match";
        const t0 = finiteNum(hit.t0);
        const t1 = finiteNum(hit.t1);
        const page = hit.surface?.page ?? hit.page;
        const loc = t0 !== null ? fmtTimeRange(t0, t1) : (page != null && page !== "" ? `p.${page}` : "");
        const snippet = truncateText(hit.snippet ?? hit.text ?? "", 110);
        return html`
          <div class="chat-preview-hit">
            <div class="chat-preview-hit-head">
              <span class="chat-preview-hit-file" title=${file}>${truncateText(file, 34)}</span>
              ${loc ? html`<span class="chat-preview-hit-loc">${loc}</span>` : nothing}
            </div>
            ${snippet ? html`<div class="chat-preview-hit-snippet">${snippet}</div>` : nothing}
          </div>
        `;
      })}
    </div>
    ${data.hasMore ? html`<div class="chat-preview-foot">More matches available in Search</div>` : nothing}
  `;
}

function renderSourceBody(pane) {
  const src = pane.play || pane;
  const file = src.file || src.label || src.ref || src.unit_ref || "";
  const t0 = finiteNum(src.t0);
  const t1 = finiteNum(src.t1);
  const page = src.page;
  const details = [];
  if (file) details.push(file);
  if (t0 !== null) details.push(fmtTimeRange(t0, t1));
  else if (page != null && page !== "") details.push(`page ${page}`);
  return html`<div class="chat-preview-summary">${
    details.length ? details.join(" · ") : "Open to view the original document or recording."
  }</div>`;
}

function renderTablesBody(state) {
  const tables = state?.tables && typeof state.tables === "object" ? state.tables : {};
  const names = Object.keys(tables).filter((t) => {
    const meta = tables[t];
    return meta && (["table", "layer"].includes(meta.role) || tableBindings(meta).length);
  });
  if (!names.length) {
    const filesCount = Number(state?.files_count || 0);
    return html`<div class="chat-preview-empty">${
      filesCount > 0 ? `${fmtNum(filesCount)} source ${filesCount === 1 ? "file" : "files"}, no tables yet.` : "No tables yet."
    }</div>`;
  }
  const shown = names.slice(0, 6);
  const remaining = Math.max(0, names.length - shown.length);
  return html`
    <div class="chat-preview-groups">
      ${shown.map((name) => html`<span class="chat-preview-chip">${truncateText(name, 28)}</span>`)}
    </div>
    ${remaining > 0 ? html`<div class="chat-preview-foot">+ ${fmtNum(remaining)} more ${remaining === 1 ? "table" : "tables"}</div>` : nothing}
  `;
}

function renderGroupSummaryBody(state) {
  const groups = Array.isArray(state?.groups) ? state.groups : [];
  if (!groups.length) {
    return html`<div class="chat-preview-empty">Open to inspect groups for a selected row.</div>`;
  }
  const names = [...new Set(groups.map((g) => (typeof g === "string" ? g : g?.group_name || g?.name)).filter(Boolean))];
  const shown = names.slice(0, GROUP_CHIP_LIMIT);
  const remaining = Math.max(0, names.length - shown.length);
  return html`
    <div class="chat-preview-groups">
      ${shown.map((name) => html`<span class="chat-preview-chip">${truncateText(name, 28)}</span>`)}
    </div>
    ${remaining > 0 ? html`<div class="chat-preview-foot">+ ${fmtNum(remaining)} more ${remaining === 1 ? "group" : "groups"}</div>` : nothing}
  `;
}

function renderCard(item, idx, opts) {
  const pane = item.pane;
  const state = opts?.state || {};
  const resolved = resolvePreviewMode(pane);
  const table = typeof pane.table === "string" ? pane.table : "";
  const caption = typeof item.caption === "string" ? item.caption.trim() : "";

  const projectKey = typeof state?.project_key === "string" ? state.project_key : "";
  const turnKey = opts?.turnId != null ? String(opts.turnId) : (item.turn_id != null ? String(item.turn_id) : "");
  const cardId = `${turnKey}::${idx}`;
  const mapCardKey = previewMapCardKey(projectKey, turnKey, idx, pane);

  const needsTableMeta = ["table", "map", "gallery", "clips", "group"].includes(resolved.mode);
  const needsTableFetch = ["table", "gallery", "clips", "group"].includes(resolved.mode);
  const tablesObj = state?.tables && typeof state.tables === "object" ? state.tables : null;
  const tablesBooting = !tablesObj || (!state._loaded && Object.keys(tablesObj).length === 0);
  const hasTable = Boolean(table && tablesObj && Object.hasOwn(tablesObj, table));
  const tableMeta = hasTable ? tablesObj[table] : null;
  const waitingForBoot = needsTableMeta && Boolean(table) && tablesBooting;
  const missingTable = needsTableMeta && (!table || (!tablesBooting && !hasTable));
  const emptySearch = resolved.mode === "search" && !String(pane.q || "").trim();

  let entry = null;
  if (needsTableFetch && !waitingForBoot && !missingTable) {
    entry = getOrFetchPreview(pane, resolved.mode, state, opts?.onUpdate, cardId);
  } else if (resolved.mode === "search" && !emptySearch) {
    entry = getOrFetchPreview(pane, "search", state, opts?.onUpdate, cardId);
  }

  let body;
  if (waitingForBoot) {
    body = html`<div class="chat-preview-loading">Loading preview…</div>`;
  } else if (missingTable) {
    body = html`<div class="chat-preview-empty">${table ? `Table "${truncateText(table, 32)}" is not available.` : "No table specified."}</div>`;
  } else if (emptySearch) {
    body = html`<div class="chat-preview-empty">Enter a query to search sources.</div>`;
  } else if (resolved.mode === "source") {
    body = renderSourceBody(pane);
  } else if (resolved.mode === "tables") {
    body = renderTablesBody(state);
  } else if (resolved.mode === "group_summary") {
    body = renderGroupSummaryBody(state);
  } else if (resolved.mode === "map") {
    body = renderMapBody(pane, table, tableMeta, mapCardKey, opts);
  } else if (resolved.mode === "unsupported") {
    body = html`<div class="chat-preview-empty">Open to view this pane.</div>`;
  } else if (!entry || entry.status === "loading") {
    body = html`<div class="chat-preview-loading">Loading preview…</div>`;
  } else if (entry.status === "error") {
    body = html`<div class="chat-preview-error">${truncateText(entry.error || "Could not load preview.", 120)}</div>`;
  } else {
    const d = entry.data;
    if (d.mode === "table") body = renderTableBody(d);
    else if (d.mode === "gallery") body = renderGalleryBody(d);
    else if (d.mode === "clips") body = renderClipsBody(d);
    else if (d.mode === "group") body = renderGroupBody(d, table, state);
    else if (d.mode === "search") body = renderSearchBody(d);
    else body = nothing;
  }

  const badge = shapeLabel(resolved);
  const mapMeta = resolved.mode === "map" ? mapMetas.get(mapCardKey) || null : null;
  const coverage = (waitingForBoot || missingTable) ? "" : coverageBadge(resolved, entry, state, pane, mapMeta);
  const showRefresh = REFRESHABLE_MODES.has(resolved.mode);
  const refreshDisabled = Boolean(entry?.inflight) || waitingForBoot || missingTable || emptySearch;
  const onRefresh = (e) => {
    if (resolved.mode === "map") {
      if (activeMapKey !== mapCardKey) {
        activateMap(mapCardKey, opts?.onUpdate);
      } else {
        mapMetas.delete(mapCardKey);
        reloadMap(e.currentTarget?.closest?.(".chat-preview-card")?.querySelector("laceleaf-map"));
        try { opts?.onUpdate?.(); } catch {}
      }
      return;
    }
    refreshPreviewCard(pane, resolved.mode, state, opts?.onUpdate, cardId);
  };
  const cardSpec = resolved.kind === "table" && table && !(typeof pane.as === "string" && pane.as.trim())
    ? { ...pane, as: resolved.as }
    : pane;
  const bookmarked = Boolean(opts?.isBookmarked?.(cardSpec));
  const bmLabel = bookmarked ? "Remove bookmark" : "Bookmark view";

  return html`<div
    class="chat-preview-card"
    data-preview-kind=${resolved.kind}
    data-preview-as=${resolved.as}
    data-preview-table=${table}
  >
    <div class="chat-preview-head">
      <div class="chat-preview-ident">
        <span class="chat-preview-title" title=${cardTitle(pane, resolved)}>${cardTitle(pane, resolved)}</span>
        <span class="chat-preview-meta">
          <span class="chat-preview-badge">${badge}</span>
          ${coverage ? html`<span class="chat-preview-coverage">${coverage}</span>` : nothing}
        </span>
      </div>
      <div class="chat-preview-actions">
        <button type="button" class="chat-preview-btn" data-preview-action="side" @click=${() => opts?.onOpenSide?.(cardSpec)}>Open to side</button>
        <button type="button" class="chat-preview-btn" data-preview-action="tab" @click=${() => opts?.onOpenTab?.(cardSpec)}>Open tab</button>
        ${showRefresh ? html`<button type="button" class="chat-preview-btn" data-preview-action="refresh" ?disabled=${refreshDisabled} @click=${onRefresh}>Refresh</button>` : nothing}
        <button type="button" class="bookmark-btn" aria-pressed=${String(bookmarked)} title=${bmLabel} aria-label=${bmLabel}
          @click=${() => opts?.onToggleBookmark?.(cardSpec)}>
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <path d="M4 2.25A1.25 1.25 0 0 1 5.25 1h5.5A1.25 1.25 0 0 1 12 2.25V14.5l-4-2.6-4 2.6V2.25Z"
              stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" fill="none"/>
          </svg>
        </button>
      </div>
    </div>
    ${caption ? html`<div class="chat-preview-caption">${caption}</div>` : nothing}
    <div class="chat-preview-body">${body}</div>
  </div>`;
}

export function renderPreviewCards(previews, opts = {}) {
  if (!Array.isArray(previews) || !previews.length) return nothing;
  const newestMapKey = opts?.newestMapKey || null;
  if (newestMapKey && newestMapKey !== latestAutoMapKey) {
    latestAutoMapKey = newestMapKey;
    activeMapKey = newestMapKey;
  }
  const valid = previews.filter(isValidPreview);
  if (!valid.length) return nothing;
  return html`<div class="chat-previews">${valid.map((item, idx) => renderCard(item, idx, opts))}</div>`;
}

export const _previewHelpers = {
  boundColsFor,
  buildRowsQuery,
  canonicalSpec,
  formatCountBadge,
  getOrFetchPreview,
  pickPreviewColumns,
  previewCache,
  resolveGroupLabel,
  resolvePointColumn,
  resolvePreviewMode,
};
