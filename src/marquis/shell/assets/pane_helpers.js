// Pure-ESM shared helpers for table bindings, canonical pane specs/filters, URLs, and formatting.
// Zero DOM or /laceleaf/ui/ imports so both browser modules and Node unit tests can import it directly.

const enc = encodeURIComponent;
const nonEmptyStr = (v) => (typeof v === "string" && v.trim() ? v.trim() : "");
const clipStr = (s, lim) => (Number.isFinite(lim) ? truncateText(s, lim) : String(s ?? ""));

// ---------- URL, ref & formatting helpers ----------

export const fileUrl = (ref) => (ref ? `/laceleaf/file/${enc(String(ref))}` : "");
export const cropUrl = (ref) => (ref ? `/laceleaf/crop?ref=${enc(String(ref))}&pad=0.35` : "");
export const isPageOnlyRef = (ref) => typeof ref === "string" && /#unit(?:~|$)/.test(ref);

export function finiteNum(v) {
  if (v === null || v === undefined || typeof v === "boolean" || (typeof v === "string" && !v.trim())) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

export function fmtTime(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${r}` : `${m}:${r}`;
}

export function fmtTimeRange(t0, t1, sep = " - ") {
  const a = finiteNum(t0);
  if (a === null) return "";
  const b = finiteNum(t1);
  return b === null || b - a < 1 ? fmtTime(a) : `${fmtTime(a)}${sep}${fmtTime(b)}`;
}

export function truncateText(text, max = 42) {
  const s = String(text ?? "").replace(/\s+/g, " ").trim();
  return s.length <= max ? s : `${s.slice(0, Math.max(1, max - 1))}…`;
}

function canonVal(v) {
  if (!v || typeof v !== "object") return v;
  if (Array.isArray(v)) return v.map(canonVal);
  const out = {};
  for (const k of Object.keys(v).sort()) {
    if (v[k] !== undefined) out[k] = canonVal(v[k]);
  }
  return out;
}

export const canonicalSpec = (val) => JSON.stringify(canonVal(val));

// ---------- table metadata & binding helpers ----------

export function tableBindings(tableMeta) {
  const raw = tableMeta?.bindings;
  if (!raw || typeof raw !== "object") return [];
  return Object.entries(raw).flatMap(([name, b]) =>
    b && typeof b === "object" ? [{ name, ...b }]
      : name === "point" && nonEmptyStr(b) ? [{ name: "point", kind: "point", column: b.trim() }] : [],
  );
}

export const bindingsOfKind = (tableMeta, k) => tableBindings(tableMeta).filter((b) => b.kind === k);
export const firstBinding = (tableMeta, k) => bindingsOfKind(tableMeta, k)[0] || null;

export function tableColumnNames(tableMeta) {
  const cols = [
    ...(Array.isArray(tableMeta?.columns) ? tableMeta.columns.map((c) => (typeof c === "string" ? c : c?.name)) : []),
    ...(tableMeta?.column_meta && typeof tableMeta.column_meta === "object" ? Object.keys(tableMeta.column_meta) : []),
  ];
  return [...new Set(cols.filter((c) => typeof c === "string" && c))];
}

export const tableKeyCol = (tableMeta) =>
  tableMeta?.key || (Array.isArray(tableMeta?.key_columns) && tableMeta.key_columns[0]) || "unit_ref";

export function boundColsFor(tableMeta, extraCols = [], { filterKnown = true } = {}) {
  if (!tableMeta || typeof tableMeta !== "object") return [];
  const known = filterKnown ? new Set(tableColumnNames(tableMeta)) : null;
  const restrict = Boolean(known?.size && !tableMeta.columns_truncated);
  const all = [
    tableMeta.key,
    ...(Array.isArray(tableMeta.key_columns) ? tableMeta.key_columns : []),
    ...tableBindings(tableMeta).flatMap((b) => [b.column, ...(Array.isArray(b.columns) ? b.columns : []), b.ref, b.type_column, b.source]),
    ...extraCols,
  ];
  return [...new Set(all.filter((c) => typeof c === "string" && c.trim() && (!restrict || known.has(c))))];
}

export function boxLinkOf(tableMeta, tables) {
  const b = firstBinding(tableMeta, "box");
  const [table, key] = typeof b?.to === "string" && b.ref ? b.to.split(".") : [];
  if (!table) return null;
  const targetMeta = tables && Object.hasOwn(tables, table) ? tables[table] : null;
  return { ...b, table, key: key || tableKeyCol(targetMeta) };
}

export function pictureOf(tableMeta, row) {
  if (!row || typeof row !== "object") return null;
  const img = firstBinding(tableMeta, "image");
  if (img?.column && row[img.column]) return { src: fileUrl(row[img.column]), isCrop: false };
  const cite = firstBinding(tableMeta, "cite");
  const raw = cite?.location === "box" && cite.column ? row[cite.column] : null;
  const ref = (Array.isArray(raw) ? raw : raw ? [raw] : []).find((r) => typeof r === "string" && r && !isPageOnlyRef(r));
  return ref ? { src: cropUrl(ref), isCrop: true } : null;
}

export function boxOf(tableMeta, row) {
  const cols = row && typeof row === "object" ? firstBinding(tableMeta, "box")?.columns : null;
  if (!Array.isArray(cols) || cols.length < 4) return null;
  const [x0, y0, x1, y1] = cols.slice(0, 4).map((c) => finiteNum(row[c]));
  return x0 !== null && y0 !== null && x1 !== null && y1 !== null ? { x0, y0, x1, y1 } : null;
}

export function extractTimeSpan(tableMeta, row, { fallbackCols = false } = {}) {
  if (!row || typeof row !== "object") return null;
  const cols = firstBinding(tableMeta, "time")?.columns;
  const t0 = cols?.length ? finiteNum(row[cols[0]]) : (fallbackCols ? finiteNum(row.t0 ?? row.start ?? row.start_s) : null);
  const t1 = cols?.length >= 2 ? finiteNum(row[cols[1]]) : (!cols?.length && fallbackCols ? finiteNum(row.t1 ?? row.end ?? row.end_s) : null);
  return t0 !== null ? [t0, t1] : null;
}

export function rowLabel(tableMeta, row, {
  table = "", labels = null, groupOpts, timeSep = " - ", maxLabel = Infinity, span = null,
  includeEmptyText = false, includeEmptyGroup = false,
} = {}) {
  const ownSpan = span || extractTimeSpan(tableMeta, row);
  if (ownSpan) return fmtTimeRange(ownSpan[0], ownSpan[1], timeSep);
  const tx = firstBinding(tableMeta, "text") || firstBinding(tableMeta, "address");
  if (tx?.column && row?.[tx.column] != null && (includeEmptyText || String(row[tx.column]).trim())) {
    return clipStr(row[tx.column], maxLabel);
  }
  const g = firstBinding(tableMeta, "group");
  if (g?.column && (includeEmptyGroup || row?.[g.column] != null)) {
    return clipStr(resolveGroupLabel(table, row?.[g.column], labels, groupOpts), maxLabel);
  }
  const keyCols = Array.isArray(tableMeta?.key_columns) ? tableMeta.key_columns : [];
  const named = keyCols.map((c) => row?.[c]).filter((v) => v != null && v !== "");
  if (named.length) return clipStr(named.join(" · "), maxLabel);
  const rawKey = row?.[tableKeyCol(tableMeta)];
  if (rawKey == null) return "";
  return clipStr(shortId(rawKey), Number.isFinite(maxLabel) ? Math.min(maxLabel, 24) : Infinity);
}

export function assembleGalleryItems(tableMeta, rows, {
  table = "", tables = null, linked = null, overlays = null, labels = null,
  groupOpts, timeSep = " - ", maxLabel = Infinity, includeRow = false,
} = {}) {
  const link = boxLinkOf(tableMeta, tables);
  const targetMeta = link && tables && Object.hasOwn(tables, link.table) ? tables[link.table] : null;
  const keyCol = tableKeyCol(tableMeta);
  const g = firstBinding(tableMeta, "group");
  let hasCrops = Boolean(firstBinding(tableMeta, "cite")?.location === "box" || link);

  const items = (Array.isArray(rows) ? rows : []).map((row, idx) => {
    const rawKey = row?.[keyCol];
    const key = rawKey != null && String(rawKey) !== "" ? String(rawKey) : (includeRow ? "" : String(idx));
    let pic = pictureOf(tableMeta, row);
    let boxes = overlays?.get(key) ? [...overlays.get(key)] : [];
    const target = link && targetMeta && row?.[link.ref] != null ? linked?.get(String(row[link.ref])) || null : null;
    const label = rowLabel(tableMeta, row, {
      table, labels, groupOpts, timeSep, maxLabel,
      span: target ? extractTimeSpan(targetMeta, target) : null,
    });
    if (!pic && target) {
      pic = pictureOf(targetMeta, target);
      const b = boxOf(tableMeta, row);
      if (b) boxes = [includeRow ? { ...b, id: key, table, row } : { ...b, id: key }];
    }
    if (pic?.isCrop) hasCrops = true;
    const sublabel = g?.column && (includeRow || row?.[g.column] != null)
      ? clipStr(resolveGroupLabel(table, row?.[g.column], labels, groupOpts), maxLabel) : "";
    return includeRow
      ? { key, src: pic?.src || "", label, sublabel, boxes, row, table }
      : { key, src: pic?.src || "", label, sublabel, boxes };
  });
  return { items, hasCrops };
}

export function clipSummaryOf(tableMeta, row, {
  mediaNames = null, fallbackCols = false, timeSep = " - ",
  formatValue = (v) => (v == null ? "" : String(v)), maxText = Infinity, fallbackText = null,
} = {}) {
  const span = extractTimeSpan(tableMeta, row, { fallbackCols });
  const tb = firstBinding(tableMeta, "time"), img = firstBinding(tableMeta, "image");
  const tx = firstBinding(tableMeta, "text") || (fallbackCols ? firstBinding(tableMeta, "address") : null);
  const src = tb?.source ? row?.[tb.source] : null;
  const media = src != null && mediaNames instanceof Map ? mediaNames.get(String(src)) : null;
  let raw = media ? media : (tx?.column && row?.[tx.column] != null ? row[tx.column] : null);
  if (raw == null && fallbackCols) {
    const col = ["text", "transcript", "snippet", "summary", "file", "title"].find((c) => row?.[c] != null && String(row[c]).trim());
    raw = col ? row[col] : null;
  }
  const text = raw != null ? clipStr(formatValue(raw), maxText)
    : fallbackCols ? (typeof fallbackText === "function" ? fallbackText(row) : "")
    : clipStr(String(src ?? row?.[tableKeyCol(tableMeta)] ?? ""), maxText);
  return {
    time: span ? fmtTimeRange(span[0], span[1], timeSep) : "",
    text,
    thumb: img?.column && row?.[img.column] ? fileUrl(row[img.column]) : "",
  };
}

const mapSuffix = (p) => {
  const as = nonEmptyStr(typeof p === "string" ? p : p?.as);
  return as.startsWith("map:") ? as.slice(4).trim() : "";
};

export function resolveGeoBinding(paneOrAs, tableMeta) {
  const geos = tableBindings(tableMeta).filter((b) => (b.kind === "geo" || b.kind === "point" || b.name === "point") && nonEmptyStr(b.column));
  const suffix = mapSuffix(paneOrAs);
  return (suffix && geos.find((g) => g.name === suffix || g.column === suffix)) || geos[0] || null;
}

export function resolvePointColumn(pane, tableMeta) {
  if (nonEmptyStr(pane?.point)) return pane.point.trim();
  const geo = resolveGeoBinding(pane, tableMeta), suffix = mapSuffix(pane);
  const pts = Array.isArray(tableMeta?.point_columns) ? tableMeta.point_columns.filter((c) => nonEmptyStr(c)) : [];
  if (suffix && geo && (geo.name === suffix || geo.column === suffix)) return geo.column;
  return (suffix && pts.includes(suffix) ? suffix : null) || geo?.column || pts[0] || null;
}

// ---------- group helpers ----------

export const isUngrouped = (v) =>
  v === null || v === undefined || String(v).trim() === "" || String(v) === "-1";

export const shortId = (v) => {
  const s = String(v);
  return /^[0-9a-f]{16,}$/i.test(s) ? s.slice(0, 6) : s;
};

export function lookupGroupLabel(table, val, labelsOrState) {
  if (isUngrouped(val)) return null;
  const src = labelsOrState && !(labelsOrState instanceof Map) && !Array.isArray(labelsOrState) && "labels" in labelsOrState
    ? labelsOrState.labels : labelsOrState;
  const found = src instanceof Map ? src.get(`${table}\u0000${val}`)
    : Array.isArray(src) ? src.find((r) => r?.source_table === table && String(r.group_id) === String(val))?.label : null;
  return found ? String(found) : null;
}

export function resolveGroupLabel(table, val, labelsOrState, { prefix = "Group", alwaysPrefix = false } = {}) {
  if (isUngrouped(val)) return "Ungrouped";
  const found = lookupGroupLabel(table, val, labelsOrState);
  if (found) return found;
  const s = String(val).trim();
  return alwaysPrefix || /^\d+$/.test(s) || /^[0-9a-f]{16,}$/i.test(s) ? `${prefix} ${shortId(s)}` : s;
}

// ---------- canonical filter & pane-spec normalization ----------

export const SEARCH_FILTER_KEYS = ["kind", "file", "table", "col", "val"];

export function cleanSearchFilter(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  for (const k of SEARCH_FILTER_KEYS) {
    const v = nonEmptyStr(raw[k]);
    if (v) out[k] = v;
  }
  return out;
}

const isPaneLike = (x) =>
  Boolean(x && typeof x === "object" && !Array.isArray(x) && ("kind" in x || "table" in x || "as" in x || "overlays" in x || "play" in x));

const pushPair = (list, col, val) => {
  if (col && val !== null && val !== undefined && val !== "") list.push(`${col}:${val}`);
};

function collectPairs(val, target) {
  if (Array.isArray(val)) {
    for (const item of val) if (typeof item === "string" && item.includes(":")) target.push(item);
  } else if (typeof val === "string" && val.includes(":")) {
    target.push(val);
  } else if (val && typeof val === "object") {
    for (const [col, v] of Object.entries(val)) {
      for (const item of Array.isArray(v) ? v : [v]) pushPair(target, col, item);
    }
  }
}

// Normalize any pane object or raw filter (including legacy/preview aliases) to the canonical
// agent.py filter shape: { q?, q_col?, review?, missing?, sort?, dir?, filter?, min?, max?, blank? }.
export function normalizePaneFilter(input, { kind = null, includeSort = false } = {}) {
  const pane = isPaneLike(input) ? input : null;
  const raw = pane ? pane.filter : input;
  const effKind = kind ?? (pane ? (pane.kind || (pane.table ? "table" : "")) : "");
  const filters = [], mins = [], maxs = [], blanks = [];
  let q = "", qCol = "", rev = "", miss = "", sort = "", dir = "";

  if (typeof raw === "string") {
    q = raw.trim();
  } else if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    q = nonEmptyStr(raw.q);
    qCol = nonEmptyStr(raw.q_col);
    const r = nonEmptyStr(raw.review);
    if (r && r !== "all") rev = r;
    miss = nonEmptyStr(raw.missing);
    if (includeSort && (sort = nonEmptyStr(raw.sort))) {
      const d = nonEmptyStr(raw.dir).toLowerCase();
      if (d === "asc" || d === "desc") dir = d;
    }
    collectPairs(raw.filter, filters);
    collectPairs(raw.filters, filters);
    collectPairs(raw.min, mins);
    collectPairs(raw.max, maxs);
    if (Array.isArray(raw.ranges)) {
      for (const item of raw.ranges) {
        if (item && typeof item === "object") { pushPair(mins, item.col || item.column, item.min); pushPair(maxs, item.col || item.column, item.max); }
      }
    } else if (raw.ranges && typeof raw.ranges === "object") {
      for (const [col, s] of Object.entries(raw.ranges)) {
        if (Array.isArray(s)) { pushPair(mins, col, s[0]); pushPair(maxs, col, s[1]); }
        else if (s && typeof s === "object") { pushPair(mins, col, s.min); pushPair(maxs, col, s.max); }
      }
    }
    for (const k of ["blank", "blanks"]) {
      const val = raw[k];
      for (const col of Array.isArray(val) ? val : val ? [val] : []) {
        const c = nonEmptyStr(col);
        if (c) blanks.push(c);
      }
    }
  }
  if (pane) {
    if (!q && effKind === "table") q = nonEmptyStr(pane.q);
    if (!miss) miss = nonEmptyStr(pane.missing);
  }
  const out = {};
  if (q) out.q = q;
  if (qCol) out.q_col = qCol;
  if (rev) out.review = rev;
  if (miss) out.missing = miss;
  if (sort) out.sort = sort;
  if (dir) out.dir = dir;
  if (filters.length) out.filter = filters;
  if (mins.length) out.min = mins;
  if (maxs.length) out.max = maxs;
  if (blanks.length) out.blank = blanks;
  return out;
}

const isCanonicalActive = (f) =>
  Boolean(f.q || (f.review && f.review !== "all") || f.missing || f.filter?.length || f.min?.length || f.max?.length || f.blank?.length);

export function filterCount(input, opts) {
  const f = normalizePaneFilter(input, opts);
  return (f.filter?.length || 0) + (f.min?.length || 0) + (f.max?.length || 0) + (f.blank?.length || 0) + (f.missing ? 1 : 0);
}

export const hasActiveFilter = (input, opts) => isCanonicalActive(normalizePaneFilter(input, opts));

export function filterToQuery(input, extra = {}) {
  const includeSort = Boolean(extra.includeSort) && !extra.map;
  const f = normalizePaneFilter(input, { kind: extra.kind ?? null, includeSort });
  const qs = new URLSearchParams();
  for (const k of ["q", "q_col", "review", "missing", ...(includeSort ? ["sort", "dir"] : [])]) if (f[k]) qs.set(k, f[k]);
  for (const k of ["filter", "min", "max", "blank"]) for (const item of f[k] || []) qs.append(k, item);
  for (const k of ["values", "selection", "limit", "offset"]) if (extra[k] != null && (k !== "values" || extra[k])) qs.set(k, String(extra[k]));
  if (extra.preview) qs.set("preview", "1");
  if (Array.isArray(extra.cols)) for (const c of extra.cols) if (c) qs.append("cols", c);
  return { qs, hasFilter: isCanonicalActive(f) };
}

export const filterQuery = (input, extra) => filterToQuery(input, extra).qs;

export function normalizePaneSpec(raw, { defaultOverlays = null, defaultAs = null } = {}) {
  const src = raw && typeof raw === "object" && raw.pane && typeof raw.pane === "object" ? raw.pane : raw;
  if (!src || typeof src !== "object") return { kind: "table" };
  const hasSource = Boolean(src.play || src.file || src.ref || src.unit_ref || src.page != null || src.t0 != null || src.t1 != null);
  const kind = nonEmptyStr(src.kind) || (src.table ? "table" : hasSource ? "source" : "search");
  const spec = { kind };
  if (src.table) spec.table = src.table;
  if (kind === "table") {
    const as = nonEmptyStr(src.as) || (spec.table && typeof defaultAs === "function" ? nonEmptyStr(defaultAs(spec.table)) : "");
    if (as) spec.as = as;
    const f = normalizePaneFilter(src, { kind: "table", includeSort: true });
    if (hasActiveFilter(f) || f.sort) spec.filter = f;
    if (spec.as === "gallery" && Array.isArray(src.overlays)) {
      const ov = [...new Set(src.overlays.map(nonEmptyStr).filter(Boolean))].sort();
      const defRaw = typeof defaultOverlays === "function" ? defaultOverlays(spec.table) : defaultOverlays;
      const def = Array.isArray(defRaw) ? [...new Set(defRaw.map(nonEmptyStr).filter(Boolean))].sort() : [];
      if (ov.length !== def.length || ov.some((x, i) => x !== def[i])) spec.overlays = ov;
    }
  } else if (kind === "search") {
    const q = nonEmptyStr(src.q);
    if (q) spec.q = q;
    const f = cleanSearchFilter(src.filter);
    if (Object.keys(f).length) spec.filter = f;
  } else if (kind === "source") {
    const p = src.play && typeof src.play === "object" ? src.play : src;
    const play = {};
    if (p.file) play.file = p.file;
    const ref = p.ref ?? p.unit_ref;
    if (ref) play.ref = ref;
    const t0 = finiteNum(p.t0);
    if (t0 !== null) {
      play.t0 = t0;
      const t1 = finiteNum(p.t1);
      if (t1 !== null) play.t1 = t1;
    } else {
      const page = finiteNum(p.page);
      if (page !== null) play.page = page;
    }
    if (Object.keys(play).length) spec.play = play;
  } else {
    const q = nonEmptyStr(src.q);
    if (q) spec.q = q;
    if (hasActiveFilter(src.filter)) spec.filter = structuredClone(src.filter);
  }
  return spec;
}

const PAIR_OPS = [["filter", ": "], ["min", " >= "], ["max", " <= "]];

export function bookmarkNameFor(spec) {
  if (!spec || typeof spec !== "object") return "View";
  const kind = nonEmptyStr(spec.kind) || (spec.table ? "table" : "");
  if (kind === "search") {
    const q = nonEmptyStr(spec.q);
    return [q ? `search: ${q}` : "search", ...Object.entries(cleanSearchFilter(spec.filter)).map(([k, v]) => `${k}: ${v}`)].join(", ");
  }
  if (kind === "source") {
    const p = spec.play && typeof spec.play === "object" ? spec.play : spec, name = p.file || p.ref || "";
    if (!name) return "Original";
    const t0 = finiteNum(p.t0);
    return t0 !== null ? `${name} (${fmtTimeRange(t0, finiteNum(p.t1))})`
      : (p.page != null && p.page !== "" ? `${name} p.${p.page}` : String(name));
  }
  if (kind === "group") return spec.table ? `${spec.table} group` : "Group";
  if (kind === "table" && spec.table) {
    const as = nonEmptyStr(spec.as) || "table";
    const shape = as === "table" ? "" : (as.startsWith("map:") ? `map (${as.slice(4)})` : as);
    const parts = [shape ? `${spec.table} ${shape}` : String(spec.table)];
    const f = normalizePaneFilter(spec, { kind: "table", includeSort: true });
    if (f.q) parts.push(f.q_col ? `${f.q_col} ~ ${f.q}` : `"${f.q}"`);
    if (f.review) parts.push(`review: ${f.review}`);
    if (f.missing) parts.push(`missing: ${f.missing}`);
    for (const [k, op] of PAIR_OPS) {
      for (const s of f[k] || []) {
        const i = s.indexOf(":");
        parts.push(i >= 0 ? `${s.slice(0, i)}${op}${s.slice(i + 1)}` : s);
      }
    }
    for (const col of f.blank || []) parts.push(`${col}: blank`);
    if (f.sort) parts.push(`sort: ${f.sort}${f.dir ? ` ${f.dir}` : ""}`);
    return parts.join(", ");
  }
  return kind || "View";
}
