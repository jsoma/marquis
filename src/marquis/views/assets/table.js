export const title = "Table";

export const css = `
  .import-err { color: var(--shell-error-text); }
  #record-viewer[hidden] { display: none; }
  .col-badge { margin-left: 6px; padding: 0 5px; border-radius: var(--shell-radius-sm); background: var(--shell-surface-muted); font-size: 11px; font-weight: 400; white-space: nowrap; }
  .col-bolt { display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px; margin-left: 4px; padding: 0; border: 0; border-radius: 3px; background: #eee7fb; color: #7c5ce6; vertical-align: -3px; }
  button.col-bolt { cursor: pointer; }
  button.col-bolt:hover { background: #e0d4f8; }
  /* The view fills the visible stage; the table and the record pane scroll inside it, so the stage itself (and the
     toolbar) never scrolls when a row takes focus. */
  #table-view { container-type: inline-size; height: 100cqh; gap: 8px; }
  .table-bar, .table-foot { gap: 2px 4px; }
  .table-bar .v-btn, .table-bar .v-input, .table-foot .v-btn, .table-foot .v-input { border-color: transparent; background: transparent; }
  .table-bar .v-btn:hover:not(:disabled), .table-foot .v-btn:hover:not(:disabled), .table-bar .v-input:hover, .table-foot .v-input:hover { background: rgba(28, 25, 23, 0.06); }
  .table-bar #row-count { margin-right: 6px; }
  .table-foot { justify-content: space-between; padding-top: 4px; }
  .table-foot > div { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
  .table-split { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); gap: 14px; flex: 1 1 auto; min-height: 0; }
  .table-split.pane-open { grid-template-columns: minmax(0, 1fr) minmax(280px, 380px); }
  .table-main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
  #records-table-slot { flex: 1 1 auto; min-width: 0; min-height: 0; overflow: hidden; background: var(--shell-surface); }
  #records-table { display: block; width: 100%; height: 100%; }
  #records-table .review-cell { display: inline-flex; align-items: center; justify-content: flex-end; gap: 6px; min-width: 64px; width: 100%; }
  .row-open { display: inline-flex; padding: 3px; border: 0; border-radius: 4px; background: none; color: var(--shell-subtle); cursor: pointer; opacity: 0.55; }
  #records-table .tt-row:is(:hover, [aria-selected="true"]) .row-open, .row-open:focus-visible { opacity: 1; }
  .row-open:hover { background: rgba(28, 25, 23, 0.08); color: var(--shell-text); }
  .table-rail { display: flex; flex-direction: column; min-width: 0; min-height: 0; padding-left: 14px; border-left: 1px solid var(--shell-border); }
  .table-rail[hidden], .rail-pane[hidden] { display: none; }
  .rail-head { display: flex; align-items: center; gap: 2px; padding-bottom: 6px; border-bottom: 1px solid var(--shell-border); }
  .rail-tab { padding: 4px 10px; border: 0; border-bottom: 2px solid transparent; background: none; font: 600 12.5px var(--shell-font); color: var(--shell-muted); cursor: pointer; }
  .rail-tab[aria-selected="true"] { color: var(--shell-text); border-bottom-color: var(--shell-accent); }
  .rail-tabs { display: flex; gap: 2px; }
  .rail-head .icon-btn { margin-left: auto; }
  .rail-pane { display: flex; flex-direction: column; gap: 10px; flex: 1 1 auto; min-width: 0; min-height: 0; overflow-y: auto; overflow-x: hidden; padding-top: 10px; }
  .filter-count { display: inline-block; min-width: 16px; margin-left: 4px; padding: 0 4px; border-radius: 999px; background: var(--shell-accent); color: #fff; font-size: 11px; line-height: 16px; text-align: center; }
  #filter-toggle[aria-pressed="true"] { background: var(--shell-accent-bg); color: var(--shell-accent-strong); }
  .fp-section { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  .fp-section + .fp-section { padding-top: 10px; border-top: 1px solid var(--shell-border); }
  .fp-label { display: flex; align-items: center; justify-content: space-between; font: 600 11px var(--shell-font); letter-spacing: 0.06em; text-transform: uppercase; color: var(--shell-subtle); }
  .fp-row { display: grid; grid-template-columns: 36px minmax(0, 1fr) auto; align-items: center; gap: 6px; font-size: 12.5px; color: var(--shell-muted); }
  .fp-row > :nth-child(2):last-child { grid-column: 2 / 4; }
  .fp-row .v-input { width: 100%; padding: 4px 7px; }
  .fp-seg { display: inline-flex; border: 1px solid var(--shell-border-strong); border-radius: var(--shell-radius-sm); overflow: hidden; }
  .fp-seg button { padding: 3px 8px; border: 0; background: var(--shell-surface); font: 12px var(--shell-font); color: var(--shell-muted); cursor: pointer; }
  .fp-seg button + button { border-left: 1px solid var(--shell-border); }
  .fp-seg button[aria-pressed="true"] { background: var(--shell-accent-bg); color: var(--shell-accent-strong); font-weight: 600; }
  .fp-seg button:disabled { opacity: 0.45; cursor: default; }
  .fp-show { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .fp-row .fp-show .v-input { width: 72px; flex: none; }
  .fc-list { display: flex; flex-direction: column; gap: 6px; }
  .filter-card { border: 1px solid var(--shell-border); border-radius: var(--shell-radius); background: var(--shell-surface); min-width: 0; }
  .fc-head { display: flex; align-items: center; gap: 6px; width: 100%; padding: 6px 8px; border: 0; background: none; font: inherit; color: inherit; text-align: left; cursor: pointer; }
  .fc-head:hover { background: var(--shell-surface-muted); }
  .fc-name { font-weight: 600; font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fc-meta { color: var(--shell-subtle); font-size: 11px; white-space: nowrap; }
  .fc-head .filter-count { margin-left: 0; }
  .fc-head::after { content: "▾"; margin-left: auto; color: var(--shell-subtle); font-size: 11px; }
  .fc-head[aria-expanded="true"]::after { content: "▴"; }
  .fc-body { display: flex; flex-direction: column; gap: 6px; padding: 2px 8px 8px; min-width: 0; }
  .fc-tools { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .fc-link { padding: 1px 6px; border: 1px solid var(--shell-border); border-radius: var(--shell-radius-sm); background: var(--shell-surface-muted); font: 11.5px var(--shell-font); color: var(--shell-accent-strong); cursor: pointer; }
  .fc-values { display: flex; flex-direction: column; max-height: 220px; overflow-y: auto; }
  .fc-opt { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 6px; padding: 2px 0; font-size: 12.5px; cursor: pointer; }
  .fc-opt span:nth-child(2) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fc-opt .chip-count { text-align: right; }
  .fc-opt.fc-blank-opt { color: var(--shell-muted); }
  .fc-search { width: 100%; padding: 3px 7px; }
  .fc-hist { display: flex; align-items: flex-end; gap: 2px; height: 44px; border-bottom: 1px solid var(--shell-border-strong); }
  .fc-bar { flex: 1 1 0; min-height: 1px; border-radius: 2px 2px 0 0; background: var(--shell-border); }
  .fc-bar.in-range { background: var(--shell-accent); opacity: 0.75; }
  .fc-bounds { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 6px; }
  .fc-bounds label { display: flex; align-items: center; gap: 4px; min-width: 0; font-size: 11px; color: var(--shell-subtle); }
  .fc-bounds .v-input { width: 100%; padding: 3px 6px; font-size: 12px; }
  .fc-range { position: relative; height: 18px; }
  .fc-range input { position: absolute; inset: 0; width: 100%; margin: 0; background: none; pointer-events: none; -webkit-appearance: none; appearance: none; }
  .fc-range input::-webkit-slider-thumb { pointer-events: auto; -webkit-appearance: none; width: 14px; height: 14px; border: 2px solid var(--shell-accent); border-radius: 50%; background: var(--shell-surface); cursor: pointer; }
  .fc-range input::-moz-range-thumb { pointer-events: auto; width: 12px; height: 12px; border: 2px solid var(--shell-accent); border-radius: 50%; background: var(--shell-surface); cursor: pointer; }
  .fc-range::before { content: ""; position: absolute; left: 7px; right: 7px; top: 8px; height: 2px; background: var(--shell-border-strong); }
  .clear-filters { border: 0; background: none; padding: 2px 4px; font: 12px var(--shell-font); color: var(--shell-accent-strong); cursor: pointer; text-decoration: underline; }
  .icon-btn { border: 0; background: none; padding: 2px 7px; border-radius: 4px; font: 16px/1 var(--shell-font); color: var(--shell-muted); cursor: pointer; }
  .icon-btn:hover { background: rgba(28, 25, 23, 0.08); color: var(--shell-text); }
  .active-filters { gap: 6px; }
  .chip { display: inline-flex; align-items: center; gap: 5px; padding: 2px 9px; border: 1px solid var(--shell-border); border-radius: 999px; background: var(--shell-surface); color: var(--shell-text); font: 12px var(--shell-font); cursor: pointer; }
  .chip[aria-pressed="true"], .chip.active-filter { background: var(--shell-accent-bg); border-color: var(--shell-accent); color: var(--shell-accent-strong); }
  .chip-count { color: var(--shell-subtle); font-size: 11px; }
  /* Stacked on a narrow stage the grid sizes to its content and the stage scrolls: the table and the rail each keep a
     usable height instead of sharing the stage. */
  @container (max-width: 760px) {
    .table-split.pane-open { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto auto; flex: none; }
    .table-split.pane-open #records-table-slot { flex: none; height: 55cqh; max-height: 60cqh; }
    .table-rail { padding: 10px 0 0; border-left: 0; border-top: 1px solid var(--shell-border); }
    .rail-pane { flex: none; min-height: 240px; max-height: 60cqh; }
  }
  #record-inspector tr.ti-field .ti-sources::before { content: "Sources: "; }
  #cell-dialog { width: min(72ch, 85vw); color: inherit; border: 1px solid var(--shell-border); border-radius: var(--shell-radius); }
  #cell-dialog::backdrop { background: rgb(0 0 0 / 35%); }
  #cell-reader { display: block; max-height: 70vh; overflow: auto; overflow-wrap: anywhere; line-height: 1.6; }
  #cell-reader nav { position: sticky; top: 0; background: var(--shell-surface, white); padding-block: 10px; z-index: 1; }
  #cell-reader button { font: inherit; }
  .import-update-popover { position: fixed; inset: auto; margin: 0; padding: 0; border: 0; background: transparent; overflow: visible; }
  .import-update-panel { min-width: 340px; max-width: min(520px, calc(100vw - 16px)); max-height: calc(100vh - 16px); overflow-y: auto; box-shadow: 0 6px 18px rgba(28, 25, 23, 0.12); display: flex; flex-direction: column; gap: 8px; }
  .import-modes, .import-key-cols { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; }
  .import-key-section { display: flex; flex-direction: column; gap: 6px; padding: 8px 10px; border-radius: var(--shell-radius-sm); background: var(--shell-surface-muted); border: 1px solid var(--shell-border); }
  .import-opt { display: inline-flex; align-items: center; gap: 5px; font-size: 12.5px; cursor: pointer; }
`;

const HIDE = new Set(["unit_ref", "input_unit_ref", "cite"]);
const EYE = `<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M1.8 10S5 4.5 10 4.5 18.2 10 18.2 10 15 15.5 10 15.5 1.8 10 1.8 10z"/><circle cx="10" cy="10" r="2.6"/></svg>`;
const refsKey = (refs) => (refs.length ? JSON.stringify(refs) : null);
const isVisCol = (c, isLayer = false) =>
  !HIDE.has(c) && !(isLayer && c === "key") && !c.endsWith("_cite") && !c.startsWith("_");
const splitFilter = (f) => { const i = f.indexOf(":"); return [f.slice(0, i), f.slice(i + 1)]; };
// Repeatable query params the rows, `values=` and export requests share; each item is `col` (blank) or `col:value`.
const LIST_PARAMS = ["filter", "blank", "min", "max"];
const listOf = (win, k) => (Array.isArray(win[k]) ? win[k] : []);
const colOf = (k, item) => (k === "blank" ? item : splitFilter(item)[0]);
const SLIDER_STEPS = 1000;
const SEARCH_DEBOUNCE_MS = 300;
const SEARCH_PAST = 20;
const PAGE_SIZES = [10, 25, 50, 100, 250, 500, 1000];
const defaultLimitForCols = (n) => {
  const cols = Math.max(1, n || 1);
  return [500, 250, 100, 50, 25, 10].find((r) => r * cols <= 50000) || 10;
};
// Range bounds arrive as numbers, or as ISO date/timestamp strings for date columns. Timestamps without a zone read as
// UTC both ways, so a bound round-trips to the same text the server sent.
const isoMs = (v) => Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(v) || v.length <= 10 ? v : v.replace(" ", "T") + "Z");
const boundNum = (v, isDate) => (isDate ? isoMs(String(v)) : typeof v === "number" ? v : Number(v));
const ZONED = /([zZ]|[+-]\d\d:?\d\d)$/;
// A bound on a time-zone-aware column keeps its `Z`; without it the server reads a naive time in the session zone.
const boundText = (n, isDate, lo, hi) => {
  if (isDate) {
    const iso = new Date(n).toISOString();
    return String(lo).length <= 10 ? iso.slice(0, 10) : iso.slice(0, 19) + (ZONED.test(String(lo)) ? "Z" : "");
  }
  // With a whole-number range and a step of at least 1, rounding cannot reach the next step; otherwise the exact value.
  const whole = Number.isInteger(lo) && Number.isInteger(hi) && hi - lo >= SLIDER_STEPS;
  return String(whole ? Math.round(n) : n);
};
// Only text the server parses: a decimal number (no hex, no Infinity); for a DATE column a bare calendar date; for a
// timestamp column a date with optional time, but no hour 24 and no lowercase `z`, which Python's fromisoformat rejects.
const NUMBER_TEXT = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const ISO_TEXT = /^(\d{4})-(\d\d)-(\d\d)([T ]\d\d:\d\d(:\d\d(\.\d{1,6})?)?([zZ]|[+-]\d\d:?\d\d)?)?$/;
const validBound = (v, kind) => {
  if (kind === "number") return NUMBER_TEXT.test(v) && Number.isFinite(Number(v));
  const m = ISO_TEXT.exec(v);
  if (!m || Number.isNaN(isoMs(v))) return false;
  if (kind === "day" ? m[4] : /z$|[T ]24:/.test(v)) return false;
  const day = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return day.getUTCFullYear() === +m[1] && day.getUTCMonth() === +m[2] - 1 && day.getUTCDate() === +m[3];
};

// One instance per pane: every pane gets its own state and its own ids for document-wide references.
let instances = 0;
export function createView() {
  const uid = `table-${++instances}`;
  let page, loadedTable = "", queryKey = "";
  let configuring = false;
  const chosen = new Set();
  let lastImportTable = "", lastViewerRef = undefined;
  let importMode = "append", importBusy = false, importMsg = "", importErr = false;
  // Filter-rail column cards: col -> {open, key, loading, values, hasMore, blank, distinct, type, hist, q}.
  let cards = new Map();
  let searchText = null, searchTimer = 0, showFirstN = 100;
  let lastGood = null; // the window that last loaded, to restore if the server rejects a filter
  let searchReset = false;
  const cancelSearch = () => { clearTimeout(searchTimer); searchTimer = 0; searchText = null; searchReset = true; };
  const resetImport = () => { importMode = "append"; importMsg = ""; importErr = false; };

  function unmount() {
    lastViewerRef = undefined;
    cards = new Map();
    clearTimeout(searchTimer);
    searchText = null;
    if (!importBusy) {
      resetImport();
      chosen.clear();
    }
  }

  async function render(ctx) {
    if (ctx.reason === "mount") lastViewerRef = undefined;
    if (ctx.params.table && ctx.tables[ctx.params.table]) {
      ctx.state.table = ctx.params.table;
      ctx.state.selectedKey = null;
      delete ctx.params.table;
    }

    const tables = Object.entries(ctx.tables)
      .filter(([name, meta]) => meta && (meta.role === "table" || meta.role === "layer" || name === ctx.state.table))
      .map(([name]) => name);

    let tableName = ctx.state.table || "";
    // A pane opens with its saved filter window; only a switch to another table starts a fresh one.
    const restored = !loadedTable && Boolean(tableName) && tables.includes(tableName);
    if (!tables.includes(tableName)) {
      tableName = tables.find((t) => ctx.tables[t]?.role === "table") || tables[0] || "";
    }
    const tableMeta = ctx.tables[tableName];
    const isLayer = tableMeta?.role === "layer";
    const existingKeyCols = tableMeta?.key_columns || [];
    // list_tables keeps `columns` physical; derived columns (enrich, geocode) are listed in column_meta.
    const physicalCols = (tableMeta?.columns || []).map((c) => (typeof c === "string" ? c : c?.name));
    const derivedCols = Object.keys(tableMeta?.column_meta || {}).filter((c) => !physicalCols.includes(c));
    const allCols = [...physicalCols, ...derivedCols].filter((c) => isVisCol(c, isLayer));
    const tableSwitched = tableName !== loadedTable;
    if (tableSwitched && !restored) {
      cards = new Map();
      cancelSearch();
      ctx.state.selectedKey = null;
      ctx.state.window = null;
      chosen.clear();
    }
    ctx.state.table = tableName;
    const win = ctx.state.window ??= { offset: 0, review: "all" };
    if (!win.limit) win.limit = defaultLimitForCols(allCols.length);
    const missing = String(ctx.params.missing || "");
    if ((win.missing || "") !== missing) {
      delete win.after;
      win.offset = 0;
      if (missing) win.missing = missing;
      else delete win.missing;
    }
    const base = "/api/tables/" + encodeURIComponent(tableName);
    const filters = listOf(win, "filter");
    const blanks = listOf(win, "blank"), mins = listOf(win, "min"), maxs = listOf(win, "max");
    const activeCount = filters.length + blanks.length + mins.length + maxs.length + (win.q ? 1 : 0) + (missing ? 1 : 0);
    const narrowed = activeCount > 0 || (win.review || "all") !== "all";
    // `first` caps the rows on screen without changing the filtered set the export and counts describe.
    const rowsQuery = () => {
      const query = new URLSearchParams();
      for (const [k, v] of Object.entries(win)) {
        if (k === "first" || k === "q_col" || LIST_PARAMS.includes(k) || v == null || (k === "q" && !v)) continue;
        query.set(k, v);
      }
      if (win.q && win.q_col) query.set("q_col", win.q_col);
      // First N pages like the full table, with a shorter last page, so it is not cut by the server's page size.
      if (win.first) query.set("limit", Math.max(1, Math.min(win.limit, win.first - (win.offset || 0))));
      query.set("preview", 1);
      for (const k of LIST_PARAMS) for (const item of listOf(win, k)) query.append(k, item);
      return query;
    };
    const qs = rowsQuery();
    const queryChanged = queryKey !== String(qs);
    const needFetch = ctx.reason !== "ui" || tableSwitched || queryChanged;
    if (needFetch) {
      let next;
      try {
        next = tableName ? await ctx.api(base + "/rows?" + qs) : { rows: [], columns: [], total_rows: 0 };
      } catch (err) {
        // One rollback per success: if the restored filters are rejected too, stop rather than retry forever.
        if (err?.status >= 400 && err.status < 500 && lastGood?.table === tableName && ctx.state.window === win) {
          ctx.state.window = structuredClone(lastGood.win);
          lastGood = null;
          cancelSearch();
          ctx.redraw();
        }
        throw err;
      }
      if (ctx.state.table !== tableName || String(rowsQuery()) !== String(qs)) return ctx.noChange;
      page = next;
      queryKey = String(qs);
      lastGood = { table: tableName, win: structuredClone(win) };
      loadedTable = tableName;
    } else if (!lastGood && tableName && tableName === loadedTable) {
      lastGood = { table: tableName, win: structuredClone(win) };
    }
    const displayRows = page.rows, userCols = page.columns.filter((c) => isVisCol(c, isLayer));
    const columnMeta = page.column_meta && typeof page.column_meta === "object" ? page.column_meta : {};
    const metaOf = (c) => (columnMeta[c] && typeof columnMeta[c] === "object" ? columnMeta[c] : {});
    const layerOf = (c) => { const l = metaOf(c).layer; return l && l !== tableName && ctx.tables[l] ? String(l) : ""; };
    const isListCol = (c) => /^list|\[\]$/i.test(String(metaOf(c).type || "")) || displayRows.some((r) => Array.isArray(r[c]));
    const keyCol = page.key_column || "unit_ref";
    const reviewStatusCol = page.review_status_column || "review_status";
    const reviewNoteCol = page.review_note_column || "review_note";
    const flags = new Map(displayRows.map((r) => [String(r[keyCol]), { status: r[reviewStatusCol], note: r[reviewNoteCol] }]));
    const update = (changes) => {
      delete win.after;
      Object.assign(win, changes);
      return ctx.redraw();
    };
    // The rows on screen (review, missing, search and filters), as CSV export and the value counts ask for them.
    const scopedQuery = (params, skipCol = null) => {
      const query = new URLSearchParams(params);
      if (win.missing) query.set("missing", win.missing);
      if (win.q) query.set("q", win.q);
      if (win.q && win.q_col) query.set("q_col", win.q_col);
      for (const k of LIST_PARAMS) for (const item of listOf(win, k)) if (colOf(k, item) !== skipCol) query.append(k, item);
      return query;
    };
    const go = (offset) => {
      const next = { offset: Math.max(0, offset) };
      if (!win.sort && offset === win.offset + win.limit && displayRows.length) next.after = displayRows.at(-1)[keyCol];
      return update(next);
    };
    // The server lists, per preview row, the columns it shortened.
    const truncatedCols = (row) => (page._truncated?.[displayRows.indexOf(row)] || []).filter((c) => userCols.includes(c));
    // A row without a unit_ref has no reader for its long text, so the pane shows the full row instead.
    const full = async (row) => {
      if (!row || row.unit_ref || !truncatedCols(row).length) return row;
      return (await ctx.api(base + "/row?" + new URLSearchParams({ row: row[keyCol] }))).rows[0] || null;
    };
    let selectedKey = ctx.state.selectedKey ?? null;
    if (!displayRows.some((r) => String(r[keyCol]) === String(selectedKey))) {
      selectedKey = displayRows[0]?.[keyCol] ?? null;
    }
    ctx.state.selectedKey = selectedKey;
    const activeRow = selectedKey != null ? displayRows.find((r) => String(r[keyCol]) === String(selectedKey)) || null : null;

    const selectedRowLabel = (row) => {
      if (!row) return null;
      if (existingKeyCols.length === 1 && existingKeyCols[0] in row) return String(row[existingKeyCols[0]] ?? "");
      if (existingKeyCols.length > 1 && existingKeyCols.every((c) => c in row)) return existingKeyCols.map((c) => String(row[c] ?? "")).join(" / ");
      if (isLayer && "file" in row && row.file != null) return String(row.file);
      return String(row[keyCol] ?? "");
    };

    ctx.select({ selected_file: activeRow?.file ?? null, selected_row: selectedRowLabel(activeRow) });

    // Citation refs resolve through Laceleaf's batched route, once per ref and render, shared by the record viewer and
    // the per-field sources. A ref that fails to resolve comes back as null.
    const citeCache = new Map();
    const resolveCites = (items) => {
      const unresolved = [...new Set(items.filter((r) => typeof r === "string" && r && !citeCache.has(r)))];
      if (unresolved.length) {
        const batch = ctx.api("/laceleaf/citations?" + new URLSearchParams(unresolved.map((r) => ["ref", r])))
          .then((res) => res.citations, () => []);
        unresolved.forEach((r, i) => citeCache.set(r, batch.then((list) => (list?.[i] && !list[i].error ? list[i] : null))));
      }
      return Promise.all(items.map((r) => (typeof r === "string" ? citeCache.get(r) ?? null : r)));
    };

    const showInViewer = async (viewer, items) => {
      if (!viewer) return;
      const key = (lastViewerRef = refsKey(items));
      const pages = (await resolveCites(items)).filter((c) => c?.surface?.unit_ref);
      if (key !== lastViewerRef) return;
      viewer.hidden = !pages.length;
      if (pages.length) viewer.show(pages, { silent: true });
      else { viewer.src = null; viewer.note = ""; }
    };

    const rowCitationsFor = async (row) => {
      const refs = row ? [row.cite].flat().filter((r) => typeof r === "string" && r) : [];
      if (!refs.length || userCols.every((c) => row[`${c}_cite`] != null)) return [];
      const resolved = (await resolveCites(refs)).filter(Boolean);
      const labelled = resolved.filter((c) => c.label);
      if (labelled.length) return labelled.filter((c) => row[`${c.label}_cite`] == null);
      return resolved.length === 1 ? resolved : [];
    };

    const buildInspectorData = (row, rowCites = []) => {
      if (!row) return null;
      const key = String(row[keyCol]);
      const present = (r) => (typeof r === "string" ? r.trim() : Boolean(r));
      const rowRefs = [row.cite].flat().filter(present);
      const allRefs = [...new Map([...rowRefs, ...userCols.flatMap((c) => [row[`${c}_cite`]].flat())].filter(present)
        .map((r) => [typeof r === "string" ? r : JSON.stringify(r), r])).values()];
      const rf = flags.get(key) || {};
      const label = selectedRowLabel(row) || key;
      const rowRef = label.startsWith(`${tableName}:`) ? label : `${tableName}:${label}`;
      return {
        refs: allRefs,
        data: {
          row_ref: rowRef,
          citations: rowCites,
          fields: [
            ...userCols.map((c) => {
              const own = row[`${c}_cite`];
              return own != null
                ? { name: c, value: row[c], readonly: true, citations: own }
                : { name: c, value: row[c], readonly: true };
            }),
            { name: "review_status", type: "select", value: rf.status || "", options: [{ value: "", label: "Not reviewed" }, { value: "verified", label: "Verified" }, { value: "flagged", label: "Flagged" }], citations: [] },
            { name: "review_note", type: "textarea", value: rf.note || "", citations: [] },
          ],
        },
      };
    };

    // One rail holds the Filter and Record tabs; the record (full row, citations) loads only while its tab shows.
    const paneOpen = Boolean(ctx.state.paneOpen);
    const railTab = ctx.state.railTab === "filter" ? "filter" : "record";
    const recordOpen = paneOpen && railTab === "record";
    const activeDetail = recordOpen ? await full(activeRow) : null;
    const builtActive = recordOpen ? buildInspectorData(activeDetail, await rowCitationsFor(activeDetail)) : null;
    const recordNow = () => Boolean(ctx.state.paneOpen) && ctx.state.railTab !== "filter";
    if (ctx.state.table !== tableName || recordNow() !== recordOpen
        || (recordOpen && String(ctx.state.selectedKey ?? "") !== String(selectedKey ?? ""))) return ctx.noChange;
    const refs = builtActive?.refs || [];
    const inspectorData = builtActive?.data ?? null;

    const isMutable = Boolean(tableName && (tableMeta?.role === "table" || tableMeta?.kind === "table"));
    const tableChanged = isMutable && lastImportTable !== tableName;
    if (tableChanged) {
      lastImportTable = tableName;
      resetImport();
    }

    const sortDirOf = (c) => (win.sort === c ? (win.dir === "desc" ? "descending" : "ascending") : "none");
    const headerMenuFor = (c) => {
      const m = metaOf(c), layer = layerOf(c);
      const items = [];
      if (m.description) items.push({ label: String(m.description), disabled: true });
      items.push(
        { label: "Sort A -> Z", action: "sort-asc" },
        { label: "Sort Z -> A", action: "sort-desc" },
        { label: "Filter this column...", action: "filter-col" },
        missing === c
          ? { label: "Show all rows", action: "clear-missing" }
          : { label: "Show missing rows", action: "show-missing" },
      );
      if (layer) items.push({ label: `Open ${layer}`, action: "open-layer" });
      if (m.action && m.action_params && typeof m.action_params === "object") {
        items.push({ label: "Edit & re-run", action: "edit-layer" });
      }
      return items;
    };
    const badgeFor = (c) => {
      const m = metaOf(c), layer = layerOf(c);
      const populating = m.status === "running" || m.status === "populating";
      const generated = m.mode === "generated" && m.derived !== false;
      if (!populating && !generated) return null;
      const canEdit = Boolean(m.action && m.action_params && typeof m.action_params === "object");
      return {
        populating,
        generated,
        layer,
        action: layer ? "open-layer" : canEdit ? "edit-layer" : null,
        title: layer ? "Model-generated; open layer" : "Model-generated",
      };
    };
    const tableColumns = [
      ...userCols.map((c) => ({
        key: c,
        label: c,
        sortable: true,
        sortDir: sortDirOf(c),
        headerMenu: headerMenuFor(c),
        badge: badgeFor(c),
      })),
      {
        key: "__review__",
        label: "Review",
        width: 96,
        frozen: true,
        sortable: true,
        sortDir: sortDirOf(reviewStatusCol),
        cellClass: "row-open-cell",
        formatter: (row) => {
          const wrap = document.createElement("span");
          wrap.className = "review-cell";
          const status = document.createElement("span");
          status.textContent = row?.[reviewStatusCol] ?? "";
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "v-btn row-open";
          btn.dataset.action = "open";
          btn.setAttribute("aria-label", "Open record");
          btn.setAttribute("title", "Open record");
          btn.innerHTML = EYE;
          wrap.append(status, btn);
          return wrap;
        },
      },
    ];
    const emptyMessage = missing ? `No rows are missing ${missing}.` : activeCount ? "No rows match the filters." : "No rows yet.";
    const refsSig = refsKey(refs);

    ctx.afterRender((root) => {
      // lit skips a bound it already wrote, so text typed since (or an invalid entry) is replaced here.
      for (const el of root.querySelectorAll(".filter-card .fc-min, .filter-card .fc-max")) {
        if (el === document.activeElement) continue;
        el.value = boundOf(el.classList.contains("fc-min") ? "min" : "max", el.closest(".filter-card").dataset.col);
        el.removeAttribute("aria-invalid");
      }
      const search = root.querySelector("#filter-search");
      if (search && searchText == null && (searchReset || search !== document.activeElement)) search.value = win.q || "";
      if (search) searchReset = false;
      if (tableChanged) {
        root.querySelector(`#${uid}-import-update`)?.hidePopover?.();
        root.querySelector("#import-update-form")?.reset();
      }
      const tableEl = root.querySelector("#records-table");
      if (tableEl) {
        const sel = selectedKey != null ? String(selectedKey) : null;
        if (needFetch || ctx.reason === "mount" || tableEl.rows !== displayRows) {
          configuring = true;
          try {
            tableEl.configure?.({
              columns: tableColumns,
              rows: displayRows,
              keyCol,
              height: "100%",
              emptyMessage,
              resetScrollTop: tableSwitched || queryChanged,
              resetScrollLeft: tableSwitched,
            });
          } finally {
            configuring = false;
          }
          tableEl.select?.(sel ? [sel] : []);
          if (tableEl.setCurrent) tableEl.setCurrent(sel, { scroll: false });
          else tableEl.current = sel;
        } else {
          const curSel = tableEl.selected?.size === 1 ? String([...tableEl.selected][0]) : (tableEl.selected?.size ? "__multi__" : null);
          if (curSel !== sel) tableEl.select?.(sel ? [sel] : []);
          if ((tableEl.current != null ? String(tableEl.current) : null) !== sel) {
            tableEl.current = sel;
          }
        }
      }
      if (ctx.reason === "mount" || refsSig !== lastViewerRef) showInViewer(root.querySelector("#record-viewer"), refs);
    });

    let selectRedraw = null;
    const onRowSelect = (e) => {
      if (!(e instanceof CustomEvent) || e.target?.id !== "records-table") return;
      const row = e.detail?.rows?.[0] ?? null;
      if (!row) return;
      ctx.state.selectedKey = String(row[keyCol]);
      if (e.target.setCurrent) e.target.setCurrent(ctx.state.selectedKey, { scroll: false });
      else e.target.current = ctx.state.selectedKey;
      const inspector = recordNow() && ctx.root.querySelector("#record-inspector");
      if (inspector) inspector.data = buildInspectorData(row)?.data ?? null;
      selectRedraw = ctx.redraw();
    };

    const onCitationPlay = (e) => {
      const { citation, t0, t1 } = e.detail || {};
      const file = citation?.file || citation?.found_in;
      const unit_ref = citation?.unit_ref;
      if (!(file || unit_ref) || !Number.isFinite(t0)) return;
      ctx.navigate("browse", Number.isFinite(t1) && t1 > t0 ? { file, unit_ref, t0, t1 } : { file, unit_ref, t0 });
    };

    const onFieldEdit = async (e) => {
      const key = String(ctx.state.selectedKey || selectedKey || "");
      const tbl = ctx.state.table || tableName;
      if (!key || !tbl) return;
      const prev = flags.get(key) || { status: "", note: "" };
      const next = {
        table_name: tbl,
        record_id: key,
        status: e.detail.name === "review_status" ? String(e.detail.value ?? "") : prev.status || "",
        note: e.detail.name === "review_note" ? String(e.detail.value ?? "") : prev.note || "",
      };
      await ctx.save("review_flags", next, { key: ["table_name", "record_id"] });
      flags.set(key, next);
      const idx = displayRows.findIndex((r) => String(r[keyCol]) === key);
      if (idx >= 0) displayRows[idx] = { ...displayRows[idx], [reviewStatusCol]: next.status, [reviewNoteCol]: next.note };
      await ctx.refresh();
    };

    const onImportSubmit = async (e) => {
      e.preventDefault();
      if (!tableName || importBusy) return;
      const form = e.currentTarget;
      const fail = (message) => { importMsg = message; importErr = true; return ctx.redraw(); };
      const file = form.querySelector("#import-file")?.files?.[0] || null;
      if (!file) return fail("Choose a file to import.");
      const matchMode = existingKeyCols.length > 0 || form.querySelector('input[name="import_mode"]:checked')?.value === "match";
      const chosenKeys = existingKeyCols.length ? existingKeyCols : [...chosen];
      if (matchMode && !chosenKeys.length) return fail("Choose at least one column to match rows.");
      const replaceChecked = existingKeyCols.length
        ? Boolean(form.querySelector("#import-replace-keyed")?.checked)
        : Boolean(form.querySelector("#import-replace-match")?.checked);

      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", matchMode && replaceChecked ? "replace" : "append");
      if (matchMode) fd.append("key", JSON.stringify(chosenKeys));

      importBusy = true;
      importMsg = "";
      importErr = false;
      await ctx.redraw();
      try {
        await ctx.api(`/api/tables/${encodeURIComponent(tableName)}/import`, { method: "POST", body: fd, label: "Import" });
        form.reset();
        resetImport();
        ctx.root.querySelector(`#${uid}-import-update`)?.hidePopover?.();
        await ctx.refresh();
      } catch (err) {
        importMsg = err instanceof Error ? err.message : String(err);
        importErr = true;
      } finally {
        importBusy = false;
        await ctx.redraw();
      }
    };

    const canExport = Boolean(tableName && displayRows.length > 0 && userCols.length > 0);
    const pointCols = Array.isArray(tableMeta?.point_columns) ? tableMeta.point_columns : [];
    const onExportCsv = () => {
      if (!canExport) return;
      const query = scopedQuery({ review: win.review || "all", sort: win.sort || "", dir: win.dir || "asc" });
      const link = document.createElement("a");
      link.href = base + "/export.csv?" + query + (pointCols.length && ctx.state.splitPoints ? "&split_points=1" : "");
      link.download = tableName + ".csv";
      link.click();
    };

    // Opening a record selects it the same way a click does, so an open inspector switches rows at once.
    const openRecord = async (key) => {
      const k = String(key);
      const tableEl = ctx.root.querySelector("#records-table");
      const active = document.activeElement;
      const keepFocus = Boolean(tableEl && !active?.closest?.(".tabulator-header") && (tableEl.contains(active) || active === tableEl));
      ctx.state.paneOpen = true;
      ctx.state.railTab = "record";
      if (tableEl) {
        selectRedraw = null;
        tableEl.select([k], { emit: true });
        await (selectRedraw || ctx.redraw());
      } else {
        ctx.state.selectedKey = k;
        await ctx.redraw();
      }
      if (keepFocus) {
        const refocus = () => {
          const t = ctx.root.querySelector("#records-table");
          const a = document.activeElement;
          if (t && !a?.closest?.(".tabulator-header") && (!a || a === document.body || t.contains(a))) t.focusRow?.(ctx.state.selectedKey);
        };
        refocus();
        requestAnimationFrame(() => requestAnimationFrame(refocus));
      }
    };
    const closePane = async () => {
      ctx.state.paneOpen = false;
      await ctx.redraw();
      const refocus = () => ctx.root.querySelector("#records-table")?.focusRow?.(ctx.state.selectedKey);
      refocus();
      requestAnimationFrame(() => requestAnimationFrame(refocus));
    };
    const setSort = (col, dir) => {
      delete win.sort;
      delete win.dir;
      return update(dir ? { sort: col, dir, offset: 0 } : { offset: 0 });
    };
    const onSort = (e) => {
      if (configuring) return;
      const { col, dir } = e.detail || {};
      if (!col) return;
      const target = col === "__review__" ? reviewStatusCol : col;
      if (win.sort === target && win.dir === "desc" && dir === "asc") return setSort(target, null);
      setSort(target, dir || null);
    };
    const onColAction = async (e) => {
      const { col, action } = e.detail || {};
      if (!col || !action) return;
      if (action === "sort-asc") return setSort(col, "asc");
      if (action === "sort-desc") return setSort(col, "desc");
      if (action === "show-missing") return ctx.navigate("table", { table: tableName, missing: col });
      if (action === "clear-missing") return ctx.navigate("table", { table: tableName });
      if (action === "open-layer") {
        const layer = layerOf(col);
        if (layer) return ctx.navigate("table", { table: layer });
        return;
      }
      if (action === "edit-layer") {
        const m = metaOf(col);
        if (m.action && m.action_params && typeof m.action_params === "object") {
          ctx.openAction(String(m.action), { ...m.action_params });
        }
        return;
      }
      if (action === "filter-col") {
        ctx.state.paneOpen = true;
        ctx.state.railTab = "filter";
        const card = cards.get(col) || { open: false, key: null, q: "" };
        card.open = true;
        cards.set(col, card);
        await ctx.redraw();
        const cardEl = ctx.root.querySelector(`.filter-card[data-col="${CSS.escape(col)}"]`);
        cardEl?.scrollIntoView({ block: "nearest" });
        cardEl?.querySelector(".fc-head")?.focus();
      }
    };
    const toggleFilter = (col, value) => {
      const f = `${col}:${value}`;
      return update({ filter: filters.includes(f) ? filters.filter((x) => x !== f) : [...filters, f], offset: 0 });
    };
    const toggleBlank = (col) => update({ blank: blanks.includes(col) ? blanks.filter((c) => c !== col) : [...blanks, col], offset: 0 });
    const boundOf = (k, col) => { const hit = listOf(win, k).find((x) => splitFilter(x)[0] === col); return hit == null ? "" : splitFilter(hit)[1]; };
    const setBound = (k, col, value, end = null) => {
      const rest = listOf(win, k).filter((x) => splitFilter(x)[0] !== col);
      const v = String(value ?? "").trim();
      return update({ [k]: v && v !== end ? [...rest, `${col}:${v}`] : rest, offset: 0 });
    };
    const toggleRail = async (tab) => {
      const opening = !(paneOpen && railTab === tab);
      if (opening) { ctx.state.paneOpen = true; ctx.state.railTab = tab; }
      else ctx.state.paneOpen = false;
      await ctx.redraw();
      if (opening) ctx.root.querySelector(".table-rail")?.scrollIntoView({ block: "nearest" });
    };
    const showTab = (tab) => { ctx.state.railTab = tab; return ctx.redraw(); };
    const commitSearch = () => {
      clearTimeout(searchTimer);
      searchTimer = 0;
      const q = (searchText ?? "").trim();
      searchText = null;
      if (q === (win.q || "")) return ctx.redraw();
      if (q) return update({ q, offset: 0 });
      delete win.q;
      return update({ offset: 0 });
    };
    const onSearchInput = (e) => {
      searchText = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(commitSearch, SEARCH_DEBOUNCE_MS);
    };
    const clearAll = () => {
      cancelSearch();
      for (const k of [...LIST_PARAMS, "q"]) delete win[k];
      if (missing) return ctx.navigate("table", { table: tableName });
      return update({ offset: 0 });
    };
    const loadedValues = (col) => {
      const choices = metaOf(col).choices;
      const listed = Array.isArray(choices) && choices.length > 0;
      const seen = [...new Set((listed ? choices : displayRows.flatMap((r) => [r[col]].flat())).filter((v) => v != null && v !== "").map(String))];
      return (listed ? seen : seen.sort()).map((value) => ({ value }));
    };
    const onImportToggle = (e) => {
      if (e.newState !== "open") return;
      const el = e.currentTarget, r = ctx.root.querySelector("#import-update-btn")?.getBoundingClientRect();
      if (!r) return;
      const w = el.offsetWidth || 340, h = el.offsetHeight || 200;
      el.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - w - 8))}px`;
      el.style.top = `${Math.max(8, Math.min(r.bottom + 4, window.innerHeight - h - 8))}px`;
    };

    // Column cards ask `values=<col>` with every filter but the column's own, which the server leaves out of its counts;
    // a card refetches when that scope changes. Without the server's column_type (or on a failed request) a card shows
    // the loaded rows' values as text.
    const pageTypes = page.column_types && typeof page.column_types === "object" ? page.column_types : {};
    const cardScope = (col) => String(scopedQuery({ values: col, review: win.review || "all" }, col));
    const loadCard = async (col, offset = 0) => {
      const card = cards.get(col);
      if (!card) return;
      const key = cardScope(col);
      card.loading = key;
      const query = scopedQuery({ values: col, review: win.review || "all" });
      if (offset) query.set("offset", offset);
      const res = await ctx.api(base + "/rows?" + query).catch(() => null);
      if (cards.get(col) !== card || card.loading !== key) return;
      card.loading = null;
      card.key = key;
      const got = Array.isArray(res?.values) ? res.values.map((v) => ({ value: String(v.value), count: v.count })) : null;
      card.values = got ? [...(offset ? card.values || [] : []), ...got] : loadedValues(col);
      card.hasMore = Boolean(got && res.has_more);
      card.blank = Number.isFinite(res?.blank_count) ? res.blank_count : null;
      card.distinct = Number.isFinite(res?.distinct_count) ? res.distinct_count : null;
      card.type = typeof res?.column_type === "string" ? res.column_type : null;
      card.hist = res?.histogram && Array.isArray(res.histogram.bins) && res.histogram.min != null ? res.histogram : null;
      if (ctx.root?.isConnected !== false) ctx.redraw();
    };
    const toggleCard = (col) => {
      const card = cards.get(col) || { open: false, key: null, q: "" };
      card.open = !card.open;
      cards.set(col, card);
      return ctx.redraw();
    };
    const reloadCards = () => { for (const card of cards.values()) card.key = null; return ctx.redraw(); };
    const filterOpen = paneOpen && railTab === "filter";
    if (filterOpen) {
      for (const [col, card] of cards) {
        if (card.open && userCols.includes(col) && card.key !== cardScope(col) && card.loading !== cardScope(col)) loadCard(col);
      }
    }
    const colTypeOf = (col) => cards.get(col)?.type || pageTypes[col] || (isListCol(col) ? "list" : "text");
    const colActiveCount = (col) => LIST_PARAMS.reduce((n, k) => n + listOf(win, k).filter((x) => colOf(k, x) === col).length, 0);

    const blankOpt = (col, card) => card.blank === 0 && !blanks.includes(col) ? ctx.nothing : ctx.html`
      <label class="fc-opt fc-blank-opt"><input type="checkbox" class="fc-blank" .checked=${blanks.includes(col)}
        @change=${() => toggleBlank(col)}><span>${card.blank == null ? "Blank" : `${card.blank} blank`}</span><span></span></label>`;

    const rangeBody = (col, card, isDate) => {
      const hist = card.hist;
      const sample = String(hist?.min ?? displayRows.find((r) => r[col] != null && r[col] !== "")?.[col] ?? "");
      const kind = !isDate ? "number" : sample.length > 10 ? "timestamp" : "day";
      const lo = boundOf("min", col), hi = boundOf("max", col);
      const ends = hist ? [boundNum(hist.min, isDate), boundNum(hist.max, isDate)] : null;
      const span = ends ? ends[1] - ends[0] : 0;
      const pos = (v, fallback) => {
        if (!ends || !validBound(v, kind) || span <= 0) return fallback;
        return Math.max(0, Math.min(SLIDER_STEPS, Math.round(((boundNum(v, isDate) - ends[0]) / span) * SLIDER_STEPS)));
      };
      const valueAt = (p) => (p <= 0 ? String(hist.min) : p >= SLIDER_STEPS ? String(hist.max) : boundText(ends[0] + (span * p) / SLIDER_STEPS, isDate, hist.min, hist.max));
      const curLo = lo && validBound(lo, kind) ? boundNum(lo, isDate) : -Infinity;
      const curHi = hi && validBound(hi, kind) ? boundNum(hi, isDate) : Infinity;
      const peak = hist ? Math.max(1, ...hist.bins.map((b) => b.count || 0)) : 1;
      const commit = (k) => (e) => {
        const v = e.target.value.trim();
        if (v && !validBound(v, kind)) { e.target.setAttribute("aria-invalid", "true"); return; }
        e.target.removeAttribute("aria-invalid");
        const endOfDay = kind === "timestamp" && k === "max" && /^\d{4}-\d\d-\d\d$/.test(v);
        setBound(k, col, endOfDay ? `${v}T23:59:59.999999${ZONED.test(sample) ? "Z" : ""}` : v);
      };
      const slide = (k) => (e) => {
        const box = e.target.closest(".fc-body");
        const loEl = box.querySelector(".fc-range-lo"), hiEl = box.querySelector(".fc-range-hi");
        if (+loEl.value > +hiEl.value) e.target.value = k === "min" ? hiEl.value : loEl.value;
        loEl.style.zIndex = +loEl.value > SLIDER_STEPS / 2 ? "2" : "";
        box.querySelector(k === "min" ? ".fc-min" : ".fc-max").value = valueAt(+e.target.value);
      };
      const release = (k) => (e) => setBound(k, col, valueAt(+e.target.value), String(k === "min" ? hist.min : hist.max));
      return ctx.html`
        ${hist ? ctx.html`<div class="fc-hist" aria-hidden="true">${hist.bins.map((b) => ctx.html`<span
          class=${"fc-bar" + (boundNum(b.hi, isDate) >= curLo && boundNum(b.lo, isDate) <= curHi && b.count ? " in-range" : "")}
          style=${`height:${Math.round(((b.count || 0) / peak) * 100)}%`} title=${String(b.lo) === String(b.hi) ? `${b.lo}: ${b.count}` : `${b.lo} – ${b.hi}: ${b.count}`}></span>`)}</div>` : ctx.nothing}
        <div class="fc-bounds">
          <label>Min <input class="v-input fc-min" aria-label=${`Minimum ${col}`} placeholder=${hist ? String(hist.min) : ""}
            .value=${lo} @change=${commit("min")}></label>
          <label>Max <input class="v-input fc-max" aria-label=${`Maximum ${col}`} placeholder=${hist ? String(hist.max) : ""}
            .value=${hi} @change=${commit("max")}></label>
        </div>
        ${hist && span > 0 ? ctx.html`<div class="fc-range">
          <input type="range" class="fc-range-lo" min="0" max=${SLIDER_STEPS} aria-label=${`Minimum ${col} slider`}
            style=${pos(lo, 0) > SLIDER_STEPS / 2 ? "z-index:2" : ""}
            .value=${String(pos(lo, 0))} @input=${slide("min")} @change=${release("min")}>
          <input type="range" class="fc-range-hi" min="0" max=${SLIDER_STEPS} aria-label=${`Maximum ${col} slider`}
            .value=${String(pos(hi, SLIDER_STEPS))} @input=${slide("max")} @change=${release("max")}>
        </div>` : ctx.nothing}
        ${blankOpt(col, card)}`;
    };

    const valuesBody = (col, card) => {
      const all = (card.values || []).filter((v) => v.value.trim() !== "");
      const q = (card.q || "").trim().toLowerCase();
      const shown = q ? all.filter((v) => v.value.toLowerCase().includes(q)) : all;
      const searchable = card.hasMore || all.length > SEARCH_PAST;
      const typed = (card.q || "").trim();
      const selectAll = () => update({ filter: [...filters, ...shown.map((v) => `${col}:${v.value}`).filter((f) => !filters.includes(f))], offset: 0 });
      return ctx.html`
        ${searchable ? ctx.html`<input type="search" class="v-input fc-search" placeholder=${`Find a ${col} value`} aria-label=${`Find a ${col} value`}
          .value=${card.q || ""} @input=${(e) => { card.q = e.target.value; ctx.redraw(); }}>` : ctx.nothing}
        <div class="fc-tools">
          <button type="button" class="fc-link fc-select-all" ?disabled=${!shown.length} @click=${selectAll}>Select all shown</button>
        </div>
        <div class="fc-values" aria-label=${`Filter ${col}`}>
          ${blankOpt(col, card)}
          ${shown.map((v) => ctx.html`<label class="fc-opt" title=${v.value}><input type="checkbox" class="fc-value" data-value=${v.value}
            .checked=${filters.includes(`${col}:${v.value}`)} @change=${() => toggleFilter(col, v.value)}><span>${v.value}</span>${v.count != null
            ? ctx.html`<span class="chip-count">${v.count}</span>` : ctx.html`<span></span>`}</label>`)}
          ${!all.length ? ctx.html`<span class="v-muted">No values</span>` : ctx.nothing}
        </div>
        ${searchable && typed && !all.some((v) => v.value.toLowerCase() === typed.toLowerCase()) ? ctx.html`<button type="button"
          class="fc-link fc-typed" data-typed=${typed} @click=${() => toggleFilter(col, typed)}>Filter: ${typed}</button>` : ctx.nothing}
        ${card.hasMore ? ctx.html`<button type="button" class="fc-link fc-more" @click=${() => loadCard(col, all.length)}>More…</button>` : ctx.nothing}`;
    };

    const columnCard = (col) => {
      const card = cards.get(col);
      const open = Boolean(card?.open);
      const type = colTypeOf(col);
      const n = colActiveCount(col);
      const distinct = card?.distinct ?? (card?.values && !card.loading ? card.values.length : null);
      const ranged = type === "numeric" || type === "date";
      return ctx.html`<div class="filter-card" data-col=${col} data-type=${type}>
        <button type="button" class="fc-head" aria-expanded=${open ? "true" : "false"} @click=${() => toggleCard(col)}>
          <span class="fc-name">${col}</span><span class="fc-meta">${type}${distinct != null ? ` · ${distinct}${card?.hasMore && card?.distinct == null ? "+" : ""} ${distinct === 1 ? "value" : "values"}` : ""}</span>
          ${n ? ctx.html`<span class="filter-count">${n}</span>` : ctx.nothing}
        </button>
        ${open ? ctx.html`<div class="fc-body">${card.values == null ? ctx.html`<span class="v-muted">Loading…</span>`
          : ranged ? rangeBody(col, card, type === "date") : valuesBody(col, card)}</div>` : ctx.nothing}
      </div>`;
    };

    const filterChips = [
      ...(win.q ? [{ key: "q", label: `Search: ${win.q}${win.q_col ? ` in ${win.q_col}` : ""}`, attrs: { chip: "q" },
        remove: () => { cancelSearch(); delete win.q; return update({ offset: 0 }); } }] : []),
      ...filters.map((f) => { const [col, value] = splitFilter(f); return { key: f, label: `${col}: ${value}`, attrs: { filter: f }, remove: () => toggleFilter(col, value) }; }),
      ...blanks.map((col) => ({ key: "blank:" + col, label: `${col}: blank`, attrs: { blank: col }, remove: () => toggleBlank(col) })),
      ...mins.map((m) => { const [col, v] = splitFilter(m); return { key: "min:" + m, label: `${col} ≥ ${v}`, attrs: { min: m }, remove: () => setBound("min", col, "") }; }),
      ...maxs.map((m) => { const [col, v] = splitFilter(m); return { key: "max:" + m, label: `${col} ≤ ${v}`, attrs: { max: m }, remove: () => setBound("max", col, "") }; }),
    ];
    const unfiltered = Number.isFinite(page.unfiltered_total_rows) ? page.unfiltered_total_rows : null;
    const plural = (n) => `${n} row${n === 1 ? "" : "s"}`;
    const rowCountText = narrowed && unfiltered != null ? `${page.total_rows} of ${plural(unfiltered)}` : plural(page.total_rows);
    const searchValue = searchText ?? (win.q || "");

    const readerCols = recordOpen && activeRow?.unit_ref ? truncatedCols(activeRow) : [];
    const openReader = (column) => {
      const dialog = ctx.root.querySelector("#cell-dialog");
      dialog.querySelector(`#${uid}-cell-title`).textContent = column;
      dialog.showModal();
      dialog.querySelector("#cell-reader").open({ relation: tableName, column, unit_ref: activeRow.unit_ref });
    };

    const shownTotal = win.first ? Math.min(win.first, page.total_rows) : page.total_rows;
    const pager = shownTotal > displayRows.length || win.offset > 0;
    const hasNext = win.first ? win.offset + displayRows.length < shownTotal : page.has_more;

    return ctx.html`
      <div id="table-view" class="v-stack" data-table=${tableName}>
        <div class="v-bar table-bar">
          <label id="review-filter"><select class="v-input" aria-label="Review status" .value=${win.review}
            @change=${(e) => update({ review: e.target.value, offset: 0 })}>
            <option value="all">All rows</option><option value="verified">Verified</option>
            <option value="flagged">Flagged</option><option value="unflagged">Unflagged</option>
          </select></label>
          <span id="row-count" class="v-muted">${rowCountText}</span>
          <button id="filter-toggle" type="button" class="v-btn" ?hidden=${!tableName} aria-pressed=${filterOpen ? "true" : "false"}
            aria-label=${activeCount ? `Filter, ${activeCount} active` : "Filter"} @click=${() => toggleRail("filter")}>Filter${activeCount
            ? ctx.html`<span class="filter-count">${activeCount}</span>` : ctx.nothing}</button>
          <button id="inspect-btn" type="button" class="v-btn" ?hidden=${!tableName} ?disabled=${selectedKey == null}
            @click=${() => openRecord(selectedKey)}>Inspect</button>
          <button id="table-export-csv-btn" type="button" class="v-btn" ?hidden=${!tableName} ?disabled=${!canExport}
            @click=${onExportCsv}>${narrowed ? `Export CSV (${page.total_rows})` : "Export CSV"}</button>
          <label class="v-muted export-split" ?hidden=${!tableName || !pointCols.length}><input id="export-split-points" type="checkbox"
            .checked=${Boolean(ctx.state.splitPoints)} @change=${(e) => { ctx.state.splitPoints = e.target.checked; }}> Split point columns into lat and lon</label>
          <button id="import-update-btn" type="button" class="v-btn" popovertarget="${uid}-import-update" ?hidden=${!isMutable}>Add / update rows</button>
          <div id="${uid}-import-update" popover class="import-update-popover" @toggle=${onImportToggle}>
            <form id="import-update-form" class="v-card import-update-panel" @submit=${onImportSubmit}>
              <input id="import-file" class="v-input" type="file" accept=".csv,.parquet,.jsonl,.jsonl.gz" required>
              <div id="import-existing-keys" class="import-key-section" ?hidden=${!existingKeyCols.length}>
                <div id="import-existing-label" class="v-muted">Matching rows by: <strong>${existingKeyCols.join(", ")}</strong></div>
                <label class="import-opt"><input id="import-replace-keyed" type="checkbox" name="import_replace_keyed"> Delete rows missing from this upload</label>
              </div>
              <div id="import-keyless-box" class="v-stack" style="gap:8px" ?hidden=${existingKeyCols.length > 0}>
                <div class="import-modes">
                  <label class="import-opt"><input type="radio" name="import_mode" value="append" .checked=${importMode === "append"} @change=${() => { importMode = "append"; ctx.redraw(); }}> Append all rows</label>
                  <label class="import-opt"><input type="radio" name="import_mode" value="match" .checked=${importMode === "match"} @change=${() => { importMode = "match"; ctx.redraw(); }}> Match by columns</label>
                </div>
                <div id="import-key-section" class="import-key-section" ?hidden=${importMode !== "match"}>
                  <div class="v-muted">Choose column(s) to match rows:</div>
                  <div id="import-key-cols" class="import-key-cols">
                    ${importMode === "match" ? allCols.map((c) => ctx.html`
                      <label class="import-opt"><input type="checkbox" name="key_col" value=${c} .checked=${chosen.has(c)}
                        @change=${(e) => (e.target.checked ? chosen.add(c) : chosen.delete(c))}> ${c}</label>`) : ctx.nothing}
                  </div>
                  <label class="import-opt"><input id="import-replace-match" type="checkbox" name="import_replace_match"> Delete rows missing from this upload</label>
                </div>
              </div>
              <div class="v-bar">
                <button id="import-submit" class="v-btn primary" type="submit" ?disabled=${importBusy}>${importBusy ? "Importing…" : "Import"}</button>
                <span id="import-status" class=${importErr && importMsg ? "import-err" : "v-muted"}>${importMsg}</span>
              </div>
            </form>
          </div>
        </div>
        ${(missing && tableName) || filterChips.length ? ctx.html`<div id="active-filters" class="v-bar active-filters">
          ${missing && tableName ? ctx.html`<span id="missing-banner" class="v-muted">Showing rows missing ${missing}
            <a id="missing-show-all" href=${"#table?table=" + encodeURIComponent(tableName)}
              @click=${(e) => { e.preventDefault(); ctx.navigate("table", { table: tableName }); }}>Show all</a></span>` : ctx.nothing}
          ${filterChips.map((c) => ctx.html`
            <button type="button" class="chip active-filter" data-chip=${c.attrs.chip ?? ctx.nothing} data-filter=${c.attrs.filter ?? ctx.nothing}
              data-blank=${c.attrs.blank ?? ctx.nothing} data-min=${c.attrs.min ?? ctx.nothing} data-max=${c.attrs.max ?? ctx.nothing}
              aria-label=${`Remove filter ${c.label}`} @click=${c.remove}>${c.label} <span aria-hidden="true">×</span></button>`)}
          ${activeCount ? ctx.html`<button id="clear-filters" type="button" class="clear-filters" @click=${clearAll}>Clear all</button>` : ctx.nothing}
        </div>` : ctx.nothing}
        <div class=${"table-split" + (paneOpen ? " pane-open" : "")}>
          <div class="table-main">
            <div id="records-table-slot">
              <laceleaf-table id="records-table" key=${keyCol} selectable
                @select=${onRowSelect}
                @sort=${onSort}
                @col-action=${onColAction}
                @row-action=${(e) => { if (e.detail?.action === "open") openRecord(e.detail.key); }}>
              </laceleaf-table>
            </div>
            <div class="v-bar table-foot" ?hidden=${!tableName}>
              <div id="table-pager">
                <button class="v-btn" ?hidden=${!pager} ?disabled=${!win.offset} @click=${() => go(0)}>First</button>
                <button class="v-btn" ?hidden=${!pager} ?disabled=${!win.offset} @click=${() => go(win.offset - win.limit)}>Previous</button>
                <span class="v-muted">${shownTotal ? win.offset + 1 : 0}–${win.offset + displayRows.length} of ${shownTotal}</span>
                <button id="table-next" class="v-btn" ?hidden=${!pager} ?disabled=${!hasNext} @click=${() => go(win.offset + win.limit)}>Next</button>
                <button id="table-last" class="v-btn" ?hidden=${!pager} ?disabled=${!hasNext} @click=${() => go(Math.floor((shownTotal - 1) / win.limit) * win.limit)}>Last</button>
                <select class="v-input" aria-label="Rows per page" @change=${(e) => update({ limit: +e.target.value, offset: 0 })}>
                  ${PAGE_SIZES.map((n) => ctx.html`<option .selected=${n === win.limit} value=${n}>${n} rows</option>`)}
                </select>
              </div>
            </div>
          </div>
          <aside class="table-rail" aria-label="Filter and record" ?hidden=${!paneOpen}>
            <div class="rail-head"><span class="rail-tabs" role="tablist">
              <button id="rail-tab-filter" type="button" class="rail-tab" role="tab" aria-controls="${uid}-filter-pane"
                aria-selected=${railTab === "filter" ? "true" : "false"} @click=${() => showTab("filter")}>Filter</button>
              <button id="rail-tab-record" type="button" class="rail-tab" role="tab" aria-controls="${uid}-record-pane"
                aria-selected=${railTab === "record" ? "true" : "false"} @click=${() => showTab("record")}>Record</button></span>
              <button id="rail-close" type="button" class="icon-btn" aria-label="Close panel" title="Close panel" @click=${closePane}>×</button>
            </div>
            <section id="${uid}-filter-pane" class="rail-pane filter-pane" role="tabpanel" aria-label="Filter" ?hidden=${!filterOpen}>
              ${filterOpen ? ctx.html`
              <div class="fp-section" id="filter-rows">
                <div class="fp-label">Rows</div>
                <input id="filter-search" class="v-input" type="search" placeholder="Search" aria-label="Search rows"
                  .value=${searchValue} @input=${onSearchInput} @keydown=${(e) => { if (e.key === "Enter") commitSearch(); }}>
                <label class="fp-row"><span>in</span><select id="filter-search-col" class="v-input" aria-label="Search in"
                  @change=${(e) => { const v = e.target.value; if (v) win.q_col = v; else delete win.q_col; update({ offset: 0 }); }}>
                  <option value="" .selected=${!win.q_col}>All visible columns</option>
                  ${allCols.map((c) => ctx.html`<option value=${c} .selected=${win.q_col === c}>${c}</option>`)}
                </select></label>
                <div class="fp-row"><span>Sort</span><select id="filter-sort" class="v-input" aria-label="Sort by"
                  @change=${(e) => setSort(e.target.value, e.target.value ? win.dir || "asc" : null)}>
                  <option value="" .selected=${!win.sort}>Row order</option>
                  ${allCols.map((c) => ctx.html`<option value=${c} .selected=${win.sort === c}>${c}</option>`)}
                  <option value=${reviewStatusCol} .selected=${win.sort === reviewStatusCol}>Review</option>
                </select>
                  <span class="fp-seg"><button type="button" id="sort-asc" ?disabled=${!win.sort} aria-pressed=${win.sort && win.dir !== "desc" ? "true" : "false"}
                    @click=${() => setSort(win.sort, "asc")}>Asc</button><button type="button" id="sort-desc" ?disabled=${!win.sort}
                    aria-pressed=${win.sort && win.dir === "desc" ? "true" : "false"} @click=${() => setSort(win.sort, "desc")}>Desc</button></span></div>
                <div class="fp-row"><span>Show</span><div class="fp-show">
                  <span class="fp-seg"><button type="button" id="show-all" aria-pressed=${win.first ? "false" : "true"}
                    @click=${() => { delete win.first; update({ offset: 0 }); }}>All rows</button><button type="button" id="show-first"
                    aria-pressed=${win.first ? "true" : "false"} @click=${() => update({ first: showFirstN, offset: 0 })}>First</button></span>
                  <input id="show-first-n" class="v-input" type="number" min="1" step="1" aria-label="Number of rows to show"
                    .value=${String(win.first || showFirstN)} @change=${(e) => {
                      const n = Math.floor(Number(e.target.value));
                      if (!(n >= 1)) { e.target.value = String(win.first || showFirstN); return; }
                      showFirstN = n;
                      update({ first: n, offset: 0 });
                    }}><span>rows</span></div></div>
              </div>
              <div class="fp-section" id="filter-columns">
                <div class="fp-label">Columns <button id="filter-reload" type="button" class="icon-btn" aria-label="Reload column values"
                  title="Reload column values" @click=${reloadCards}>↻</button></div>
                <div class="fc-list">${userCols.map(columnCard)}</div>
              </div>` : ctx.nothing}
            </section>
            <section id="${uid}-record-pane" class="rail-pane record-pane" role="tabpanel" aria-label="Record" ?hidden=${!recordOpen}>
            <laceleaf-page-viewer id="record-viewer" prefix="/laceleaf" hidden></laceleaf-page-viewer>
            <div class="v-bar" id="cell-buttons">${readerCols.map((column) => ctx.html`
              <button type="button" class="v-btn" @click=${() => openReader(column)}>Read full ${column}</button>`)}</div>
            <dialog id="cell-dialog" aria-labelledby="${uid}-cell-title" @close=${(e) => { e.target.querySelector("#cell-reader").text = ""; }}>
              <form method="dialog" class="v-bar"><strong id="${uid}-cell-title"></strong><button class="v-btn">Close</button></form>
              <laceleaf-text-view id="cell-reader"></laceleaf-text-view>
            </dialog>
            <laceleaf-inspector id="record-inspector" layout="stack" prefix="/laceleaf" .data=${inspectorData}
              @citation-open=${(e) => { if (e.detail?.citation) showInViewer(ctx.root.querySelector("#record-viewer"), [e.detail.citation]); }}
              @citation-play=${onCitationPlay}
              @field-edit=${onFieldEdit}>
            </laceleaf-inspector>
            </section>
          </aside>
        </div>
      </div>`;
  }
  return { unmount, render };
}
