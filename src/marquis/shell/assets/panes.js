// Panes driven by table bindings. Nothing here names a table or column: displays, overlays, verbs and the
// group tools come from the `bindings` each table carries in /api/state. Every draw takes (pane, node), so the
// same renderer can fill a split pane or any other container.
import "/laceleaf/ui/laceleaf-gallery.js";
import "/laceleaf/ui/laceleaf-map.js";
import { apiJson } from "./api.js";
import {
  assembleGalleryItems, bindingsOfKind, boundColsFor, boxLinkOf, boxOf, clipSummaryOf,
  extractTimeSpan, fileUrl, filterCount, filterQuery, firstBinding, fmtTime, fmtTimeRange,
  isUngrouped, lookupGroupLabel, normalizePaneFilter, normalizePaneSpec, resolveGeoBinding,
  resolveGroupLabel, resolvePointColumn, rowLabel, tableBindings, tableKeyCol,
} from "./pane_helpers.js";

export { filterCount, filterQuery };

export const PAGE_SIZE = 200;
const enc = encodeURIComponent;
export const el = (tag, { dataset, ...props } = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  if (dataset) Object.assign(n.dataset, dataset);
  for (const k of kids.flat()) if (k != null && k !== false) n.append(k);
  return n;
};
export const btn = (text, onclick, props = {}) => el("button", { type: "button", className: "v-btn", textContent: text, onclick, ...props });

// The shell fills this in: tables, labels, selection, pane list and the callbacks panes use.
export const shell = {
  tables: {},
  labels: new Map(),
  sel: null,
  select: () => {},
  addPane: () => {},
  closePane: () => {},
  changed: () => {},
  refreshAll: () => {},
  openActions: () => {},
  mountView: async () => {},
  isBookmarked: () => false,
  toggleBookmark: () => {},
};

// ---------- bindings ----------
const T = (t) => shell.tables[t] || {};
export const keyOf = (t) => tableKeyCol(T(t));
export const bindings = (t) => tableBindings(T(t));
export const kind = (t, k) => bindingsOfKind(T(t), k);
export const one = (t, k) => firstBinding(T(t), k);
export const rowKey = (t, row) => String(row?.[keyOf(t)] ?? "");
const mediaTable = () => Object.keys(shell.tables).find((t) => one(t, "media")) || null;

// Columns a pane needs from the rows endpoint: the key plus every column a binding names.
export const boundCols = (t) => boundColsFor(T(t), [keyOf(t)], { filterKnown: false });

const boxLink = (t) => boxLinkOf(T(t), shell.tables);

// The ways a table can be shown, in the order its bindings suggest.
export function shapes(t) {
  const out = [];
  const cite = one(t, "cite");
  const link = boxLink(t);
  const hasGallery = one(t, "image") || cite?.location === "box" || (link && one(link.table, "image"));
  const imageFirst = one(t, "image") || Boolean(link);
  if (hasGallery && imageFirst) out.push("gallery");
  const geos = kind(t, "geo");
  for (const g of geos) out.push(geos.length > 1 ? `map:${g.name}` : "map");
  if (one(t, "time") || cite?.location === "time_range") out.push("clips");
  out.push("table");
  if (hasGallery && !imageFirst) out.push("gallery");
  return out;
}
const overlaysFor = (t) => Object.keys(shell.tables).filter((u) => boxLink(u)?.table === t);

const ungrouped = isUngrouped;
const groupName = (t, g) => lookupGroupLabel(t, g, shell.labels);
export const groupText = (t, g) => resolveGroupLabel(t, g, shell.labels, { prefix: "group", alwaysPrefix: true });

const timeOf = (t, row) => extractTimeSpan(T(t), row);
const fmtSpan = ([a, b]) => fmtTimeRange(Number(a) || 0, b, "–") || fmtTime(0);
export const rowTitle = (t, row) => rowLabel(T(t), row, {
  table: t, labels: shell.labels, groupOpts: { prefix: "group", alwaysPrefix: true },
  timeSep: "–", includeEmptyText: true, includeEmptyGroup: true,
});

// ---------- data: one row path, the table rows endpoint ----------
// `selection` is a row key, possibly from an older version of the row; the server answers with the row as it is now.
export async function fetchRows(t, { filter = {}, cols = boundCols(t), limit = PAGE_SIZE, offset = 0, selection = null } = {}) {
  const qs = filterQuery(filter, { cols, limit, offset, selection });
  const res = await apiJson(`/api/tables/${enc(t)}/rows?${qs}`, { label: `Load ${t}` });
  const rows = res.rows || [];
  return { rows, total: Number(res.total_rows ?? rows.length), unfiltered: Number(res.unfiltered_total_rows ?? res.total_rows ?? rows.length) };
}
// Every row whose `col` is one of `ids`; one id can match many rows (a frame's faces), so page to the end.
const MAX_LIMIT = 2000;
async function rowsIn(t, col, ids) {
  const out = [];
  const unique = [...new Set(ids.filter((v) => v != null).map(String))];
  for (let i = 0; i < unique.length; i += PAGE_SIZE) {
    const filter = { filter: unique.slice(i, i + PAGE_SIZE).map((v) => `${col}:${v}`) };
    for (let offset = 0; ; offset += MAX_LIMIT) {
      const page = await fetchRows(t, { filter, limit: MAX_LIMIT, offset });
      out.push(...page.rows);
      if (!page.rows.length || offset + page.rows.length >= page.total) break;
    }
  }
  return out;
}
export async function loadLabels() {
  const { rows } = await apiJson("/api/labels", { label: "Load group names" });
  shell.labels = new Map((rows || []).map((r) => [`${r.source_table}\u0000${r.group_id}`, r.label]));
}

// Gallery items for one page of rows, plus boxes from the overlay tables the pane shows.
async function galleryItems(t, rows, overlays = []) {
  const link = boxLink(t);
  const linked = link ? new Map((await rowsIn(link.table, link.key, rows.map((r) => r[link.ref]))).map((r) => [String(r[link.key]), r])) : new Map();
  const extra = new Map();
  for (const u of overlays) {
    const l = boxLink(u);
    if (!l) continue;
    const g = one(u, "group");
    for (const r of await rowsIn(u, l.ref, rows.map((x) => rowKey(t, x)))) {
      const b = boxOf(T(u), r);
      if (!b) continue;
      const list = extra.get(String(r[l.ref])) || [];
      list.push({ ...b, id: rowKey(u, r), group: g ? groupText(u, r[g.column]) : undefined, table: u, row: r });
      extra.set(String(r[l.ref]), list);
    }
  }
  return assembleGalleryItems(T(t), rows, {
    table: t,
    tables: shell.tables,
    linked,
    overlays: extra,
    labels: shell.labels,
    groupOpts: { prefix: "group", alwaysPrefix: true },
    timeSep: "–",
    includeRow: true,
  }).items;
}

// ---------- pane chrome ----------
const BOOKMARK_SVG = `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4 2.25A1.25 1.25 0 0 1 5.25 1h5.5A1.25 1.25 0 0 1 12 2.25V14.5l-4-2.6-4 2.6V2.25Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" fill="none"/></svg>`;
export const paneNode = (p) => document.querySelector(`.pane[data-pane="${p.id}"]`);

function applyBookmarkBtn(bmBtn, p) {
  const active = Boolean(shell.isBookmarked?.(specOf(p)));
  const label = active ? "Remove bookmark" : "Bookmark view";
  bmBtn.setAttribute("aria-pressed", String(active));
  bmBtn.title = label;
  bmBtn.setAttribute("aria-label", label);
}

export function syncPaneBookmark(p) {
  const bmBtn = paneNode(p)?.querySelector(":scope > .pane-head .bookmark-btn");
  if (bmBtn) applyBookmarkBtn(bmBtn, p);
}

function paneHead(p, title, ...extra) {
  const bookmark = el("button", {
    type: "button", className: "v-btn bookmark-btn", innerHTML: BOOKMARK_SVG,
    onclick: () => shell.toggleBookmark?.(specOf(p)),
  });
  applyBookmarkBtn(bookmark, p);
  const close = btn("×", () => shell.closePane(p), { title: "Close pane", ariaLabel: "Close pane", className: "v-btn pane-close" });
  const beside = btn("Split", () => shell.addPane(specOf(p), p), { title: "Open a copy beside this pane", className: "v-btn pane-split" });
  return el("div", { className: "pane-head" }, el("h2", { textContent: title }), ...extra,
    el("div", { className: "end" }, bookmark, beside, close));
}

// The saved shape of a pane: the same object goes into bookmarks, workspace storage, ui_context and ui_command.
export const specOf = (p, { fillAs = false } = {}) => normalizePaneSpec(p, {
  defaultOverlays: overlaysFor,
  defaultAs: fillAs ? (t) => (shell.tables[t] ? shapes(t)[0] : "table") || "table" : null,
});

export async function drawPane(p) {
  const node = paneNode(p);
  if (!node) return;
  try {
    if (p.kind === "group") await drawGroupPane(p, node);
    else if (p.kind === "source") await drawSourcePane(p, node);
    else if (p.kind === "search") await drawViewPane(p, node, "Search");
    else await drawTablePane(p, node);
  } catch (err) {
    node.replaceChildren(paneHead(p, p.table || p.kind), el("div", { className: "pane-body pane-error", role: "alert", textContent: String(err?.message || err) }));
  }
}

function tablePicker(p, node) {
  const names = Object.keys(shell.tables).filter((t) => ["table", "layer"].includes(T(t).role) || bindings(t).length);
  const body = names.length
    ? el("table", { className: "rows table-picker" }, el("tbody", {}, names.map((t) => {
        const kinds = [...new Set(bindings(t).map((b) => b.kind))].join(" · ");
        const tr = el("tr", { dataset: { table: t } }, el("td", { textContent: t }), el("td", { className: "v-muted", textContent: kinds }));
        tr.onclick = () => { Object.assign(p, { table: t, as: shapes(t)[0], overlays: null, filter: {}, offset: 0 }); drawPane(p); shell.changed(); };
        return tr;
      })))
    : el("p", { className: "v-muted", textContent: "No tables yet. Use + Add sources to add PDFs, video, images or spreadsheets." });
  node.replaceChildren(paneHead(p, "Tables"), el("div", { className: "pane-body" }, body));
}

async function drawTablePane(p, node) {
  const seq = (p.drawSeq = (p.drawSeq || 0) + 1);
  const current = () => p.drawSeq === seq && node.isConnected;
  if (!p.table || !shell.tables[p.table]) return tablePicker(p, node);
  const t = p.table;
  const all = shapes(t);
  if (!all.includes(p.as)) p.as = all[0];
  p.filter = normalizePaneFilter(p, { kind: "table", includeSort: true });
  delete p.q;
  delete p.missing;
  const tabs = all.length < 2 ? null : el("span", { className: "tabs", role: "tablist" }, all.map((s) => {
    const b = btn(s, () => { p.as = s; p.offset = 0; drawPane(p); shell.changed(); }, { role: "tab", ariaSelected: String(s === p.as) });
    b.setAttribute("aria-selected", String(s === p.as));
    return b;
  }));
  if (p.as === "table") {
    if (liveView(p, node, "table")) return shell.mountView(p, p.view.container, "table");
    node.replaceChildren(paneHead(p, t, tabs), el("div", { className: "pane-body pane-view" }));
    return shell.mountView(p, node.querySelector(".pane-view"), "table");
  }
  shell.unmountView?.(p);
  if (p.overlays == null) p.overlays = overlaysFor(t);
  p.offset ||= 0;
  const page = await fetchRows(t, { filter: p.filter, limit: PAGE_SIZE, offset: p.offset });
  if (!current()) return;
  if (p.offset > 0 && p.offset >= page.total) { p.offset = 0; return drawTablePane(p, node); }
  const ov = p.as === "gallery" && one(t, "image") ? overlaysFor(t).map((u) => {
    const cb = el("input", { type: "checkbox", checked: p.overlays.includes(u) });
    cb.onchange = () => { p.overlays = cb.checked ? [...p.overlays, u] : p.overlays.filter((x) => x !== u); drawPane(p); shell.changed(); };
    return el("label", {}, cb, ` ${u}`);
  }) : [];
  const search = el("input", { type: "search", className: "v-input pane-filter", placeholder: "Filter rows", value: p.filter.q || "", size: 14 });
  search.onchange = () => { p.filter = normalizePaneFilter({ ...p.filter, q: search.value.trim() || undefined }, { includeSort: true }); p.offset = 0; drawPane(p); shell.changed(); };
  const n = filterCount(p.filter);
  const chip = n ? el("span", { className: "filter-chip" }, `${n} column filter${n === 1 ? "" : "s"}`,
    btn("Clear", () => { p.filter = normalizePaneFilter({ q: p.filter.q, sort: p.filter.sort, dir: p.filter.dir }, { includeSort: true }); p.offset = 0; drawPane(p); shell.changed(); }, { title: "Clear column filters" })) : null;
  const rows = page.rows;
  const range = page.total === 0 ? "0 rows"
    : page.total > PAGE_SIZE ? `${p.offset + 1}–${Math.min(p.offset + rows.length, page.total)} of ${page.total}`
    : `${page.total} of ${page.unfiltered}`;
  const pager = page.total > PAGE_SIZE ? [
    btn("Prev", () => { p.offset = Math.max(0, p.offset - PAGE_SIZE); drawPane(p); }, { disabled: p.offset === 0 }),
    btn("Next", () => { p.offset += PAGE_SIZE; drawPane(p); }, { disabled: p.offset + rows.length >= page.total }),
  ] : [];
  const head = paneHead(p, t, tabs, ...ov, search, chip, el("span", { className: "v-muted pane-range", textContent: range }), ...pager);
  // A map already showing this table and point column stays put when filters did not change (keeping zoom, pan, and
  // any open picker); when the pane filter changed, update its query attribute so it reloads tiles and bounds in place.
  const liveMap = p.as.startsWith("map") ? node.querySelector(":scope > .pane-body laceleaf-map") : null;
  if (liveMap && liveMap.getAttribute("table") === t && liveMap.getAttribute("point") === resolvePointColumn({ as: p.as }, T(t))) {
    node.querySelector(":scope > .pane-head")?.replaceWith(head);
    const nextQuery = filterQuery(p.filter).toString();
    if ((liveMap.getAttribute("query") || "") !== nextQuery) {
      liveMap._clearPointPicker?.();
      if (nextQuery) liveMap.setAttribute("query", nextQuery);
      else liveMap.removeAttribute("query");
    } else {
      reloadIfStale(liveMap, t, nextQuery);
    }
    return markCurrent(p);
  }
  const body = el("div", { className: "pane-body" });
  node.replaceChildren(head, body);
  await drawRows(t, rows, p.as, body, (row) => shell.select(t, row), p.overlays, () => p.filter);
  if (!current()) return;
  markCurrent(p);
}

// A view already mounted in this pane re-renders in place, keeping its scroll and open popovers.
const liveView = (p, node, kind) => p.view?.kind === kind && p.view.container.isConnected && node.contains(p.view.container)
  && (kind !== "table" || p.view.state.table === p.table);

async function drawViewPane(p, node, title) {
  if (liveView(p, node, p.kind)) return shell.mountView(p, p.view.container, p.kind);
  node.replaceChildren(paneHead(p, title), el("div", { className: "pane-body pane-view" }));
  return shell.mountView(p, node.querySelector(".pane-view"), p.kind);
}

export function markCurrent(p) {
  const node = paneNode(p);
  if (!node || p.as === "table") return;
  const k = shell.sel && shell.sel.table === p.table ? rowKey(p.table, shell.sel.row) : null;
  for (const rowEl of node.querySelectorAll(".pane-body tbody tr, .clip-row")) rowEl.toggleAttribute("aria-current", rowEl.dataset.key === k);
  const gal = node.querySelector(".pane-body laceleaf-gallery");
  if (gal) gal.selected = k;
}

async function drawRows(t, rows, as, body, onPick, overlays = [], getFilter = () => ({})) {
  if (as === "gallery") {
    const g = el("laceleaf-gallery", { layout: "grid" });
    g.items = await galleryItems(t, rows, overlays);
    g.addEventListener("item-select", (e) => onPick(e.detail.item.row));
    g.addEventListener("box-select", (e) => { e.stopPropagation(); const b = e.detail.box; shell.select(b.table, b.row); });
    body.replaceChildren(g);
  } else if (as.startsWith("map")) {
    body.replaceChildren(...mapView(t, as, onPick, getFilter));
  } else if (as === "clips") {
    body.replaceChildren(await clipList(t, rows, onPick));
  } else {
    const hide = new Set([...kind(t, "cite").map((c) => c.column), ...kind(t, "box").map((b) => b.ref).filter(Boolean), keyOf(t)]);
    const allCols = rows.length ? Object.keys(rows[0]) : [];
    const cols = allCols.filter((c) => !hide.has(c));
    const shown = cols.length ? cols : allCols;
    const groupCols = new Set(kind(t, "group").map((g) => g.column));
    const text = (c, v) => (groupCols.has(c) ? groupText(t, v)
      : typeof v === "number" && !Number.isInteger(v) ? String(Math.round(v * 1000) / 1000)
      : v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));
    const tb = el("tbody", {}, rows.map((row) => {
      const tr = el("tr", { dataset: { key: rowKey(t, row) } }, shown.map((c) => el("td", { textContent: text(c, row[c]), title: text(c, row[c]) })));
      tr.onclick = () => onPick(row);
      return tr;
    }));
    body.replaceChildren(el("table", { className: "rows" }, el("thead", {}, el("tr", {}, shown.map((c) => el("th", { textContent: c })))), tb));
  }
}

const mapGeo = (t, as) => resolveGeoBinding(as, T(t));
async function reloadIfStale(m, t, filterQs = "") {
  const qs = new URLSearchParams(filterQs);
  qs.set("point", m.getAttribute("point") || "");
  const meta = await apiJson(`/api/tables/${enc(t)}/tiles/meta?${qs}`).catch(() => null);
  if (!m.isConnected || (m.getAttribute("query") || "") !== filterQs) return;
  if (meta?.tile_version && m.tileVersion && meta.tile_version !== m.tileVersion) {
    m._clearPointPicker?.();
    m.reload();
  }
}
function mapView(t, as, onPick, getFilter = () => ({})) {
  const geo = mapGeo(t, as);
  const pointCol = resolvePointColumn({ as }, T(t));
  const m = el("laceleaf-map");
  m.setAttribute("table", t);
  if (pointCol) m.setAttribute("point", pointCol);
  m.setAttribute("prefix", "/api");
  const initialQs = filterQuery(getFilter()).toString();
  if (initialQs) m.setAttribute("query", initialQs);
  m.setAttribute("basemap", "osm");
  const stack = el("div", { className: "map-stack", hidden: true });
  let pickSeq = 0;
  m._clearPointPicker = () => {
    pickSeq += 1;
    stack.hidden = true;
    stack.replaceChildren();
  };
  // Rows stacked on one point load 500 at a time; the count is the server's total, and More reaches the rest.
  const STACK_PAGE = 500;
  m.addEventListener("point-select", async (e) => {
    const seq = ++pickSeq;
    const load = (offset) => {
      const qs = filterQuery(getFilter());
      qs.set("lat", String(e.detail.lat));
      qs.set("lon", String(e.detail.lon));
      if (pointCol) qs.set("point", pointCol);
      qs.set("offset", String(offset));
      qs.set("limit", String(STACK_PAGE));
      return apiJson(`/api/tables/${enc(t)}/tiles/points?${qs}`, { label: "Find rows at point" });
    };
    const res = await load(0);
    if (seq !== pickSeq) return;
    const hits = res.rows || [];
    const total = Number(res.total_rows ?? hits.length);
    if (!hits.length) {
      stack.hidden = true;
      stack.replaceChildren();
      return;
    }
    if (total === 1) {
      stack.hidden = true;
      stack.replaceChildren();
      return onPick(hits[0]);
    }
    const picker = el("select", { className: "v-input" });
    const addOptions = (rows) => picker.append(...rows.map((r) => el("option", { value: hits.indexOf(r), textContent: rowTitle(t, r) })));
    addOptions(hits);
    picker.onchange = () => onPick(hits[Number(picker.value)]);
    const more = btn("More", async () => {
      more.disabled = true;
      const next = (await load(hits.length)).rows || [];
      if (seq !== pickSeq) return;
      hits.push(...next);
      addOptions(next);
      more.hidden = !next.length || hits.length >= total;
      more.disabled = false;
    }, { title: `Load the next ${STACK_PAGE} rows at this point` });
    more.hidden = hits.length >= total;
    stack.replaceChildren(el("span", { textContent: `${total.toLocaleString()} rows at this point: ` }), picker, more);
    stack.hidden = false;
    onPick(hits[0]);
  });
  const note = geo?.precision ? `Coordinates are ${geo.precision}-level.` : geo?.provider ? `Geocoded via ${geo.provider}.` : "";
  return [note ? el("p", { className: "v-muted", textContent: note }) : null, stack, m].filter(Boolean);
}

async function clipList(t, rows, onPick) {
  const tb = one(t, "time");
  const mt = mediaTable();
  let names = new Map();
  const mText = mt && one(mt, "text");
  if (tb?.source && mText) {
    const media = await rowsIn(mt, keyOf(mt), rows.map((r) => r[tb.source]));
    names = new Map(media.map((r) => [rowKey(mt, r), r[mText.column]]));
  }
  return el("div", { className: "clip-list" }, rows.map((row) => {
    const { time, text, thumb } = clipSummaryOf(T(t), row, { mediaNames: names, timeSep: "–" });
    const thumbEl = thumb ? el("img", { className: "clip-thumb", src: thumb, alt: "", loading: "lazy" }) : null;
    return el("button", { type: "button", className: "clip-row", dataset: { key: rowKey(t, row) }, onclick: () => onPick(row) },
      thumbEl, el("span", { className: "clip-time", textContent: time }), el("span", { className: "clip-label", textContent: text }));
  }));
}

// ---------- group pane: name, merge, exclude, for tables with an explicit group binding ----------
async function drawGroupPane(p, node) {
  const seq = (p.drawSeq = (p.drawSeq || 0) + 1);
  const current = () => p.drawSeq === seq && node.isConnected;
  const sel = shell.sel;
  const g = sel && one(sel.table, "group");
  const value = g ? sel.row[g.column] : null;
  if (p.shown && sel && p.shown.table === sel.table && p.shown.value === String(value) && p.shown.offset === p.offset) {
    markGroupMember(node);
    return;
  }
  if (!g || ungrouped(value)) {
    p.shown = null;
    p.offset = 0;
    node.replaceChildren(paneHead(p, "Group"), el("div", { className: "pane-body v-muted", textContent: g ? "This row is ungrouped." : "Select a grouped row." }));
    return;
  }
  const t = sel.table;
  if (!p.shown || p.shown.table !== t || p.shown.value !== String(value)) p.offset = 0;
  p.offset ||= 0;
  const filter = { filter: [`${g.column}:${value}`] };
  const page = await fetchRows(t, { filter, offset: p.offset });
  if (!current()) return;
  if (p.offset > 0 && p.offset >= page.total) {
    p.offset = Math.max(0, Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE);
    p.shown = null;
    return drawGroupPane(p, node);
  }
  p.shown = { table: t, value: String(value), offset: p.offset };
  const members = page.rows;
  const edit = async (path, body) => {
    await apiJson(path, { method: "POST", body: { source_table: t, group_id: String(value), ...body }, label: "Edit group" });
    await loadLabels();
    p.shown = null;
    shell.refreshAll();
  };
  const name = el("input", { className: "v-input", value: groupName(t, value) || "", placeholder: `Name ${groupText(t, value)}` });
  const saveName = () => edit("/api/labels", { label: name.value.trim() });
  name.onkeydown = (e) => { if (e.key === "Enter") saveName(); };
  const into = el("select", { className: "v-input group-merge" }, el("option", { value: "", textContent: "Merge into…" }));
  const facets = await apiJson(`/api/tables/${enc(t)}/rows?values=${enc(g.column)}`, { label: "Load groups" }).catch(() => ({ values: [] }));
  if (!current()) return;
  for (const v of facets.values || []) {
    if (String(v.value) !== String(value) && !ungrouped(v.value)) into.append(el("option", { value: v.value, textContent: `${groupText(t, v.value)} (${v.count})` }));
  }
  into.onchange = async () => {
    if (!into.value) return;
    const dest = into.value;
    if (shell.sel?.table === t && String(shell.sel.row[g.column]) === String(value)) shell.sel.row = { ...shell.sel.row, [g.column]: dest };
    const carried = groupName(t, value) && !groupName(t, dest) ? groupName(t, value) : null;
    await edit("/api/merge", { into: dest });
    // A merged group's name moves with its members unless the target already has one.
    if (carried) await edit("/api/labels", { group_id: String(dest), label: carried });
  };
  const cite = one(t, "cite");
  const notThis = btn("Not in this group", async () => {
    const r = shell.sel;
    if (!r || r.table !== t || String(r.row[g.column]) !== String(value)) return;
    let next = members.find((m) => rowKey(t, m) !== rowKey(t, r.row)) || null;
    await apiJson("/api/exclude", { method: "POST", body: { source_table: t, group_id: String(value), cite: r.row[cite.column] }, label: "Edit group" });
    if (!next && page.total > 1) next = (await fetchRows(t, { filter, limit: 1 })).rows[0] || null;
    shell.sel = next ? { table: t, row: next } : { table: t, row: { ...r.row, [g.column]: null } };
    p.shown = null;
    shell.refreshAll();
  }, { title: "Remove the selected member from this group", disabled: !cite });
  const pager = page.total > PAGE_SIZE ? [
    el("span", { className: "v-muted", textContent: `${p.offset + 1}–${Math.min(p.offset + members.length, page.total)} of ${page.total}` }),
    btn("Prev", () => { p.offset = Math.max(0, p.offset - PAGE_SIZE); drawPane(p); }, { disabled: p.offset === 0 }),
    btn("Next", () => { p.offset += PAGE_SIZE; drawPane(p); }, { disabled: p.offset + members.length >= page.total }),
  ] : [];
  const body = el("div", { className: "group-members" });
  node.replaceChildren(paneHead(p, `${groupText(t, value)} · ${page.total}`, ...pager),
    el("div", { className: "pane-body" }, el("div", { className: "group-tools" }, name, btn("Save name", saveName), into, notThis), body));
  await drawRows(t, members, shapes(t)[0] === "gallery" ? "gallery" : "table", body, (row) => shell.select(t, row));
  if (!current()) return;
  markGroupMember(node);
}
function markGroupMember(node) {
  const k = shell.sel ? rowKey(shell.sel.table, shell.sel.row) : null;
  const gal = node.querySelector("laceleaf-gallery");
  if (gal) gal.selected = k;
  for (const tr of node.querySelectorAll("tbody tr")) tr.toggleAttribute("aria-current", tr.dataset.key === k);
}

// ---------- source pane: the original page or recording for the selected row ----------
// What the source pane shows, so a refresh that changes nothing for it leaves playback alone.
function sourceTarget(p) {
  if (p.play) return JSON.stringify(["play", p.play]);
  const sel = shell.sel;
  if (!sel) return "none";
  const cite = one(sel.table, "cite"), tb = one(sel.table, "time");
  const row = sel.row;
  return JSON.stringify(["row", sel.table, cite ? row[cite.column] : null, timeOf(sel.table, row), tb?.source ? row[tb.source] : null]);
}
async function drawSourcePane(p, node) {
  const target = sourceTarget(p);
  if (p.player && p.shownTarget === target && node.contains(p.player)) return;
  p.shownTarget = target;
  const seq = (p.drawSeq = (p.drawSeq || 0) + 1);
  const current = () => p.drawSeq === seq;
  if (!p.player) {
    p.player = el("laceleaf-player", { stacked: true });
    p.page = el("laceleaf-page-viewer");
    p.page.setAttribute("prefix", "/laceleaf");
    p.note = el("p", { className: "v-muted source-note" });
    p.where = el("span");
  }
  node.replaceChildren(paneHead(p, "Original"), el("div", { className: "pane-body" }, p.note, p.page, p.player));
  p.page.hidden = p.player.hidden = true;
  p.where.textContent = "";
  if (p.play) {
    const { file, t0, t1, page } = p.play;
    const ref = p.play.ref || (await fileRef(file));
    if (!current()) return;
    if (!ref) { p.note.textContent = `${file || "This file"} is not in the project.`; return; }
    if (!Number.isFinite(t0)) {
      p.note.textContent = `${file || ref} p.${page || 1}`;
      p.player.hidden = true;
      p.page.hidden = false;
      p.page.src = `/laceleaf/page/${enc(ref)}?page=${enc(page || 1)}&dpi=150`;
      return;
    }
    p.note.textContent = `${file || ref} at ${fmtSpan([t0, t1 ?? t0])}`;
    return play(p, ref, t0, t1);
  }
  const sel = shell.sel;
  if (!sel) { p.note.textContent = "Select a row."; return; }
  const { table: t, row } = sel;
  const tm = timeOf(t, row), tb = one(t, "time");
  if (tm && tb?.source && row[tb.source]) { p.note.textContent = `${t} · ${fmtSpan(tm)}`; return play(p, row[tb.source], tm[0], tm[1]); }
  const cite = one(t, "cite");
  const ref = cite && row[cite.column];
  if (!ref) { p.note.textContent = "This row has no citation."; return; }
  const refs = Array.isArray(ref) ? ref : [ref];
  if (refs.length > 1) {
    let names = refs.map((_, i) => `source ${i + 1}`);
    try {
      const batch = await apiJson(`/laceleaf/citations?${refs.map((r) => `ref=${enc(r)}`).join("&")}`);
      if (Array.isArray(batch.citations)) names = batch.citations.map((c, i) => c?.label || names[i]);
    } catch {}
    if (!current()) return;
    const pick = el("select", { className: "v-input" }, refs.map((r, i) => el("option", { value: i, textContent: names[i] })));
    pick.onchange = () => {
      const mine = (p.drawSeq = (p.drawSeq || 0) + 1);
      return openRef(p, refs[Number(pick.value)], true, () => p.drawSeq === mine);
    };
    p.note.replaceChildren(`${refs.length} sources: `, pick, p.where);
    return openRef(p, refs[0], true, current);
  }
  p.note.replaceChildren(`${t} · ${rowTitle(t, row)}`, p.where);
  return openRef(p, refs[0], false, current);
}
async function openRef(p, ref, hasPicker, current) {
  const c = await apiJson(`/laceleaf/citation?ref=${enc(ref)}&chain=1`);
  if (!current()) return;
  const timed = [c, ...(c.chain || [])].find((s) => s.kind === "time_range");
  if (timed) {
    const t0 = timed.location?.t0 ?? c.time_range?.t0, t1 = timed.location?.t1 ?? c.time_range?.t1;
    p.where.textContent = ` · ${timed.file || ""} at ${fmtSpan([Number(t0), Number(t1)])}`;
    return play(p, timed.unit_ref, t0, t1);
  }
  const bits = [];
  if (c.label && !hasPicker) bits.push(c.label);
  if (c.file) bits.push(`${c.file}${c.page ? ` p.${c.page}` : ""}`);
  const located = Array.isArray(c.highlights) && c.highlights.length > 0 && c.status !== "not_located";
  if (!located) bits.push("Not located on the page; showing the whole page");
  p.where.textContent = bits.length ? ` · ${bits.join(" · ")}` : "";
  p.player.hidden = true;
  p.page.hidden = false;
  p.page.show(located ? c : { ...c, highlights: [] });
}
// A file named in a navigation (a view's "open in Browse") resolves to its row in the files table.
async function fileRef(file) {
  if (!file || !shell.tables.files) return null;
  const res = await apiJson(`/api/tables/files/rows?filter=${enc(`file:${file}`)}&cols=file&limit=1`).catch(() => null);
  return res?.rows?.[0]?.unit_ref || null;
}
function play(p, unitRef, t0, t1) {
  p.page.hidden = true;
  p.player.hidden = false;
  if (p.player.src !== fileUrl(unitRef)) p.player.open({ src: fileUrl(unitRef) });
  if (t0 != null) p.player.playRange(Number(t0), Number(t1 ?? Number(t0) + 3));
}

// ---------- selection bar: what the selected row offers ----------
export function selectionVerbs(t, row) {
  const verbs = [];
  const cite = one(t, "cite");
  const ensure = (k) => () => shell.ensurePane(k);
  if (timeOf(t, row)) verbs.push(btn("Play clip", ensure("source")));
  else if (cite && row[cite.column]) verbs.push(btn("Open original", ensure("source")));
  const groups = kind(t, "group");
  for (const g of groups) if (!ungrouped(row[g.column])) verbs.push(btn(groups.length > 1 ? `Show ${g.name}` : "Show group", ensure("group")));
  const geos = kind(t, "geo");
  for (const g of geos) verbs.push(btn(geos.length > 1 ? `Map ${g.name}` : "Map", () => shell.addPane({ kind: "table", table: t, as: geos.length > 1 ? `map:${g.name}` : "map" })));
  return verbs;
}
