// Marquis shell: split panes over the project's tables, a selection bar, chat and jobs.
// Each browser tab keeps its own panes, filters and selection in sessionStorage and sends them with every chat turn.
import { html, nothing, render as litRender } from "./lit-html.esm.js";
import { apiJson } from "./api.js";
import { createActionDialog } from "./action_dialog.js";
import { createJobToasts, jobId, parseTsMs } from "./job_toasts.js";
import { createChatPanel } from "./chat_panel.js";
import { clearPreviewCache } from "./preview_cards.js";
import { createViewHost } from "./view_pane.js";
import { createDockHost } from "./dock_host.js";
import { bookmarkNameFor, canonicalSpec, truncateText } from "./pane_helpers.js";
import {
  shell, el, btn, drawPane, paneNode, specOf, shapes, rowKey, keyOf, one, kind, rowTitle, selectionVerbs,
  markCurrent, loadLabels, fetchRows, boundCols, syncPaneBookmark,
} from "./panes.js";

const $ = (id) => document.getElementById(id);
const shellEl = $("shell-app");
const sidebarEl = $("shell-sidebar");
const sidebarToggleBtn = $("sidebar-toggle");
const tabbarEl = $("shell-tabbar");
const panesEl = $("panes");
const selbarEl = $("selbar");
const chatLogEl = $("chat-log");
const chatHeaderScopeEl = $("chat-header-scope");
const chatDockBtn = $("chat-dock-btn");
const chatFullBtn = $("chat-full-btn");
const chatMinimizeBtn = $("chat-minimize-btn");
const chatScopeChipEl = $("chat-scope-chip");
const chatHoverExpandBtn = $("chat-hover-expand");
const promptInput = $("prompt-input");
const promptSubmit = $("prompt-submit");
const noticesEl = $("shell-notices");
const shellModalEl = $("shell-modal");
const uploadDialogEl = $("shell-upload-dialog");
const filePicker = $("shell-file-picker");
const addSourcesBtn = $("shell-add-sources-btn");

// ---------- tab identity and per-tab workspace ----------
const LEGACY_WS_KEY = "marquis.workspace";
const WS_KEY_PREFIX = "marquis.workspace:";
const TAB_KEY = "marquis.tab_id";
const CHAT_KEY = "marquis.chat_collapsed";
const SIDEBAR_KEY = "marquis.sidebar_open";
const newId = () => crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
const TAB_ID = (() => {
  try {
    const navType = performance.getEntriesByType?.("navigation")?.[0]?.type
      || (performance.navigation?.type === 1 ? "reload" : (performance.navigation?.type === 2 ? "back_forward" : "navigate"));
    if (navType === "reload" || navType === "back_forward") {
      const known = sessionStorage.getItem(TAB_KEY);
      if (known) return known;
    }
    const id = newId();
    sessionStorage.setItem(TAB_KEY, id);
    return id;
  } catch { return newId(); }
})();

const S = { tables: {}, jobs: [], groups: [], secrets: [], files_count: 0, actions: [], project_key: "", _loaded: false };
let bookmarks = [];
let actionList = null;
const tableRowCounts = new Map();
const ws = { panes: [], focus: 0, nextId: 1 };
let lastUpload = {};
let sidebarOpen = false;
let chatCollapsed = false;
let chatFocus = false;
let hoverOpen = false;
let lastChatMode = "centered";
let dockHost = null;

function wsStorageKey() {
  return S.project_key ? `${WS_KEY_PREFIX}${S.project_key}` : "";
}
function saveWorkspace() {
  const key = wsStorageKey();
  if (!key) return;
  const sel = shell.sel ? { table: shell.sel.table, key: rowKey(shell.sel.table, shell.sel.row) } : null;
  const layout = ws.panes.length ? dockHost?.toLayoutJSON() : null;
  const data = {
    panes: ws.panes.map(specOf),
    pane_ids: ws.panes.map((p) => String(p.id)),
    focus: ws.focus,
    sel,
  };
  if (layout) data.layout = layout;
  const payload = JSON.stringify(data);
  try { sessionStorage.setItem(key, payload); } catch {}
  try { localStorage.setItem(key, payload); } catch {}
}
function readSessionWorkspace() {
  const key = wsStorageKey();
  if (!key) return null;
  try {
    const raw = sessionStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch { return null; }
}
function readLocalWorkspace() {
  const key = wsStorageKey();
  if (!key) return null;
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch { return null; }
}
const uiContext = () => ({
  ...lastUpload,
  tab_id: TAB_ID,
  panes: ws.panes.map(specOf),
  focus: ws.focus,
  selection: shell.sel ? { table: shell.sel.table, key: rowKey(shell.sel.table, shell.sel.row) } : null,
});

// ---------- layout: auto-progressing chat, tabs & sidebar ----------
const DOCK_MIN_WIDTH = 960;
function computeChatMode() {
  if (ws.panes.length === 0 || chatFocus) return "centered";
  if (ws.panes.length === 1 && window.innerWidth >= DOCK_MIN_WIDTH && !chatCollapsed) return "docked";
  return "hover";
}
function persistChatCollapsed() {
  try { localStorage.setItem(CHAT_KEY, chatCollapsed ? "1" : "0"); } catch {}
}
function shapeLabel(as) {
  const s = String(as || "table");
  if (s === "map" || s.startsWith("map:")) return "Map";
  if (s === "gallery") return "Gallery";
  if (s === "clips") return "Clips";
  return "Table";
}
function paneTabLabel(p) {
  if (!p) return "View";
  if (p.kind === "table") {
    if (!p.table) return "Tables";
    return `${shapeLabel(p.as || shapes(p.table)[0])}: ${p.table}`;
  }
  if (p.kind === "search") return p.q ? `Search: ${truncateText(p.q, 22)}` : "Search";
  if (p.kind === "source") {
    if (p.play?.file) return `Original: ${truncateText(p.play.file, 22)}`;
    if (shell.sel) return `Original: ${truncateText(rowTitle(shell.sel.table, shell.sel.row), 20)}`;
    return "Original";
  }
  if (p.kind === "group") return p.shown?.table ? `Group: ${p.shown.table}` : "Group";
  return p.kind || "View";
}
function tableCountFor(t) {
  if (!t) return null;
  if (t === "files" && Number.isFinite(S.files_count)) return S.files_count;
  const meta = S.tables[t];
  if (meta && typeof meta.row_count === "number") return meta.row_count;
  if (meta && typeof meta.count === "number") return meta.count;
  if (tableRowCounts.has(t)) return tableRowCounts.get(t);
  return null;
}
function activeScopeText() {
  const p = ws.panes[ws.focus] || ws.panes[0];
  if (!p) return "";
  if (p.kind === "table" && p.table) {
    let count = p.view?.state?.page?.total_rows;
    if (!Number.isFinite(count)) count = tableCountFor(p.table);
    if (!Number.isFinite(count)) {
      const node = paneNode(p);
      const rc = node?.querySelector("#row-count, .pane-range")?.textContent || "";
      const m = /^(\d[\d,]*)/.exec(rc.trim());
      if (m) count = Number(m[1].replace(/,/g, ""));
    }
    if (Number.isFinite(count)) return `${p.table} · ${count.toLocaleString()} ${count === 1 ? "row" : "rows"}`;
    return paneTabLabel(p);
  }
  return paneTabLabel(p);
}
function updateScopeChip() {
  const mode = computeChatMode();
  const text = activeScopeText();
  const showPillChip = mode === "hover" && !hoverOpen && Boolean(text);
  chatScopeChipEl.textContent = text;
  chatScopeChipEl.title = text;
  chatScopeChipEl.hidden = !showPillChip;
  chatHeaderScopeEl.textContent = text ? `· ${text}` : "";
}
function updateLayout({ resetHoverOnEnter = true } = {}) {
  const prevMode = lastChatMode;
  const mode = computeChatMode();
  if (mode === "hover" && lastChatMode !== "hover" && resetHoverOnEnter) hoverOpen = false;
  if (mode !== "hover") hoverOpen = false;
  lastChatMode = mode;
  shellEl.dataset.chatMode = mode;
  shellEl.dataset.hoverOpen = String(mode === "hover" && hoverOpen);
  shellEl.classList.toggle("chat-collapsed", chatCollapsed);
  shellEl.classList.toggle("sidebar-open", sidebarOpen);
  shellEl.classList.toggle("sidebar-collapsed", !sidebarOpen);
  sidebarToggleBtn.setAttribute("aria-expanded", String(sidebarOpen));
  chatDockBtn.hidden = !(mode === "hover" && hoverOpen && ws.panes.length === 1 && window.innerWidth >= DOCK_MIN_WIDTH);
  chatFullBtn.hidden = mode === "centered";
  chatHoverExpandBtn.hidden = !(mode === "hover" && !hoverOpen);
  if (mode !== "centered") {
    dockHost?.relayout(prevMode === "centered");
  }
  updateScopeChip();
  renderTabbar();
  if (sidebarOpen) renderSidebar();
}

function focusPane(index) {
  if (index < 0 || index >= ws.panes.length) return;
  chatFocus = false;
  hoverOpen = false;
  ws.focus = index;
  updateLayout({ resetHoverOnEnter: false });
  const target = ws.panes[index];
  if (target) dockHost?.activate(String(target.id));
  markFocus();
  saveWorkspace();
}

function replaceFocusedPane(spec) {
  chatFocus = false;
  hoverOpen = false;
  if (ws.panes.length === 0) {
    replacePanes([spec]);
    return ws.panes[0];
  }
  const activeIdx = Math.min(Math.max(0, ws.focus), ws.panes.length - 1);
  const prevPane = ws.panes[activeIdx];
  prevPane.drawSeq = (prevPane.drawSeq || 0) + 1;
  views.unmount(prevPane);
  const nextPane = { id: prevPane.id, ...specOf(spec) };
  ws.panes[activeIdx] = nextPane;
  ws.focus = activeIdx;
  renderSidebar();
  const existingNode = paneNode(nextPane);
  if (existingNode) {
    existingNode.replaceChildren();
    dockHost?.setTitle(String(nextPane.id), paneTabLabel(nextPane));
    updateLayout({ resetHoverOnEnter: false });
    dockHost?.activate(String(nextPane.id));
    markFocus();
    Promise.resolve(drawPane(nextPane)).then(() => { updateScopeChip(); renderTabbar(); }).catch(() => {});
    saveWorkspace();
  } else {
    renderPanes();
  }
  return ws.panes[activeIdx];
}
function openTableShape(table, shape) {
  chatFocus = false;
  hoverOpen = false;
  if (shape === "group") {
    if (table && !ws.panes.some((p) => p.kind === "table" && p.table === table)) {
      replaceFocusedPane({ kind: "table", table, as: "table" });
    }
    ensurePane("group");
    return;
  }
  const as = shape || shapes(table)[0] || "table";
  const existingIdx = ws.panes.findIndex((p) => p.kind === "table" && p.table === table && (p.as || shapes(table)[0]) === as);
  if (existingIdx >= 0) {
    focusPane(existingIdx);
    return;
  }
  replaceFocusedPane({ kind: "table", table, as });
}

function renderTabbar() {
  const isChatActive = ws.panes.length === 0 || chatFocus;
  for (const p of ws.panes) {
    dockHost?.setTitle(String(p.id), paneTabLabel(p));
  }
  litRender(html`
    <div class="shell-tabs-list" role="tablist">
      <button type="button" class="shell-tab shell-tab-home ${isChatActive ? "is-active" : ""}"
        data-tab="chat" role="tab" aria-current=${isChatActive ? "true" : "false"}
        aria-selected=${isChatActive ? "true" : "false"}
        @click=${() => { chatFocus = true; hoverOpen = false; updateLayout({ resetHoverOnEnter: false }); promptInput.focus(); }}>
        Chat
      </button>
      ${ws.panes.map((p, i) => {
        const active = !isChatActive && i === ws.focus;
        const label = paneTabLabel(p);
        return html`<div class="shell-tab ${active ? "is-active" : ""}" data-pane-id=${String(p.id)}
          role="tab" aria-current=${active ? "true" : "false"} aria-selected=${active ? "true" : "false"}
          title=${label} @click=${() => focusPane(i)}>
          <span class="shell-tab-label">${label}</span>
          <button type="button" class="shell-tab-close" aria-label=${`Close ${label}`} title="Close tab"
            @click=${(e) => { e.stopPropagation(); closePane(p); }}>×</button>
        </div>`;
      })}
    </div>
  `, tabbarEl);
}

let actionsLoadPromise = null;
async function ensureActionsLoaded() {
  if (actionList !== null) return actionList;
  if (!actionsLoadPromise) {
    actionsLoadPromise = apiJson("/api/actions", { label: "Load actions" })
      .then((data) => {
        actionList = data?.actions || [];
        renderSidebar();
        return actionList;
      })
      .catch(() => actionList || [])
      .finally(() => { actionsLoadPromise = null; });
  }
  return actionsLoadPromise;
}

const SYSTEM_TABLES = new Set([
  "page_text",
  "page_text_coverage",
  "page_text_embedded",
  "page_text_ocr",
  "page_text_pending",
  "transcripts",
]);
function isSystemTable(t) {
  return !t || t.startsWith("_") || SYSTEM_TABLES.has(t);
}

const ACTION_CATEGORIES = [
  { id: "documents", label: "Documents & OCR", names: ["read_pages", "read_text", "find"] },
  { id: "extract", label: "Extract & Tables", names: ["extract_fields", "classify", "enrich"] },
  { id: "media", label: "Audio & Video", names: ["transcribe", "sample_frames"] },
  { id: "geo-vision", label: "Geo & Vision", names: ["geocode", "detect_faces"] },
];

function visibleActions() {
  const src = actionList
    ? actionList
    : (Array.isArray(S.actions) ? S.actions : []).map((a) => (typeof a === "string"
      ? { name: a, title: a.replace(/_/g, " "), summary: "" }
      : a));
  return src.filter((a) => a && a.name && !a.internal);
}

function focusedTableContext() {
  const p = ws.panes[ws.focus] || ws.panes.find((x) => x.kind === "table" && x.table);
  if (!p || p.kind !== "table" || !p.table) return { table: null, review: null };
  return { table: p.table, review: p.filter?.review || null };
}

let actionsPickerSeq = 0;
let actionsPickerQuery = "";
let actionsPickerLoading = false;

function groupActionsForPicker(items, query) {
  const q = String(query || "").trim().toLowerCase();
  const byName = new Map(items.map((a) => [a.name, a]));
  const assigned = new Set();
  const groups = [];
  const matches = (a, catLabel) => {
    if (!q) return true;
    const hay = `${a.name} ${a.title || ""} ${a.summary || ""} ${catLabel}`.toLowerCase();
    return hay.includes(q);
  };
  for (const cat of ACTION_CATEGORIES) {
    const matched = [];
    for (const name of cat.names) {
      const a = byName.get(name);
      if (!a) continue;
      assigned.add(name);
      if (matches(a, cat.label)) matched.push(a);
    }
    if (matched.length) groups.push({ id: cat.id, label: cat.label, items: matched });
  }
  const other = items
    .filter((a) => !assigned.has(a.name) && matches(a, "Other"))
    .sort((a, b) => (a.title || a.name).localeCompare(b.title || b.name));
  if (other.length) groups.push({ id: "other", label: "Other", items: other });
  return groups;
}

async function launchActionWithContext(actionName, seq) {
  const { table, review } = focusedTableContext();
  const prefills = {};
  if (table) {
    const meta = await apiJson(`/api/actions/${encodeURIComponent(actionName)}`, { label: `Load ${actionName}` }).catch(() => ({}));
    if (seq !== actionsPickerSeq || !shellModalEl.open) return;
    const role = S.tables[table]?.role;
    for (const p of meta.params || []) {
      if (p.type !== "table") continue;
      const allowed = Array.isArray(p.roles) && p.roles.length ? p.roles : ["table", "layer"];
      if (!role || allowed.includes(role)) prefills[p.name] = table;
    }
    if (review && review !== "all") prefills.review = review;
  }
  actionDialog.openAction(actionName, prefills);
}

function renderActionsPicker(seq) {
  const items = visibleActions();
  const groups = groupActionsForPicker(items, actionsPickerQuery);
  const { table } = focusedTableContext();
  const closePicker = () => {
    actionsPickerSeq += 1;
    actionDialog.close();
  };
  litRender(html`
    <form class="shell-modal-inner" data-modal="actions-picker" @submit=${(e) => e.preventDefault()}>
      <div class="shell-modal-head">
        <div>
          <h2 class="shell-modal-title">Actions</h2>
          <p class="shell-modal-sub">${table ? `Focused table: ${table}` : "Choose an action to configure and run"}</p>
        </div>
        <button type="button" class="shell-notice-dismiss" aria-label="Close" @click=${closePicker}>×</button>
      </div>
      <div class="shell-modal-body">
        <input id="actions-picker-search" class="actions-picker-search" type="search"
          placeholder="Filter actions…" aria-label="Filter actions" autocomplete="off"
          .value=${actionsPickerQuery}
          @input=${(e) => { actionsPickerQuery = e.target.value; renderActionsPicker(seq); }}>
        ${actionsPickerLoading && !actionList
          ? html`<div class="v-muted actions-picker-empty">Loading actions…</div>`
          : groups.length
            ? html`<div class="actions-picker-groups">
                ${groups.map((g) => html`
                  <div class="actions-picker-group" data-category=${g.id}>
                    <div class="actions-picker-group-title">${g.label}</div>
                    <div class="shell-action-list">
                      ${g.items.map((a) => html`
                        <button type="button" class="shell-action-item" data-action=${a.name}
                          @click=${() => launchActionWithContext(a.name, seq)}>
                          <span class="actions-picker-item-title">${a.title || a.name}</span>
                          ${a.summary ? html`<span class="actions-picker-item-summary">${a.summary}</span>` : nothing}
                        </button>`)}
                    </div>
                  </div>`)}
              </div>`
            : html`<div class="v-muted actions-picker-empty">${actionsPickerQuery.trim() ? "No matching actions." : "No actions available."}</div>`}
      </div>
    </form>
  `, shellModalEl);
}

async function openActionsPicker() {
  if (uploadDialogEl.open) uploadDialogEl.close();
  actionDialog.close();
  const seq = ++actionsPickerSeq;
  actionsPickerQuery = "";
  actionsPickerLoading = actionList === null;
  renderActionsPicker(seq);
  if (!shellModalEl.open) shellModalEl.showModal();
  requestAnimationFrame(() => shellModalEl.querySelector("#actions-picker-search")?.focus());
  if (actionList === null) {
    await ensureActionsLoaded();
    actionsPickerLoading = false;
    if (seq === actionsPickerSeq && shellModalEl.open && shellModalEl.querySelector('[data-modal="actions-picker"]')) {
      renderActionsPicker(seq);
    }
  }
}

let sidebarCountReq = 0;
async function refreshSidebarCounts() {
  if (!sidebarOpen) return;
  const seq = ++sidebarCountReq;
  const targets = Object.keys(S.tables).filter((t) => {
    if (t === "files") return false;
    const meta = S.tables[t];
    return typeof meta?.row_count !== "number" && typeof meta?.count !== "number" && !tableRowCounts.has(t);
  });
  for (const t of targets) {
    if (seq !== sidebarCountReq) return;
    try {
      const sql = `SELECT count(*) AS n FROM "${t.replaceAll('"', '""')}"`;
      const data = await apiJson("/api/sql", { method: "POST", body: { sql }, label: `Count ${t}` });
      const n = Number(data?.rows?.[0]?.n);
      if (Number.isFinite(n)) tableRowCounts.set(t, n);
    } catch {}
  }
  if (seq === sidebarCountReq) {
    renderSidebar();
    updateScopeChip();
  }
}

function sidebarShapesFor(t) {
  const all = shapes(t);
  const meta = S.tables[t] || {};
  const out = [{ key: "table", label: "Table" }];
  const mapShape = all.find((s) => s.startsWith("map"));
  if (mapShape || (Array.isArray(meta.point_columns) && meta.point_columns.length > 0) || kind(t, "geo").length > 0) {
    out.push({ key: mapShape || "map", label: "Map" });
  }
  if (all.includes("gallery") || one(t, "box")) {
    out.push({ key: "gallery", label: "Gallery" });
  }
  if (all.includes("clips") || one(t, "time")) {
    out.push({ key: "clips", label: "Clips" });
  }
  if (kind(t, "group").length > 0) {
    out.push({ key: "group", label: "Group" });
  }
  return out;
}

function renderSidebar() {
  const allTables = Object.keys(S.tables).filter((t) => t !== "files").sort((a, b) => a.localeCompare(b));
  const userTables = allTables.filter((t) => !isSystemTable(t));
  const sysTables = allTables.filter((t) => isSystemTable(t));
  const focusedPane = !chatFocus ? ws.panes[ws.focus] : null;
  const activeTable = focusedPane?.kind === "table" ? focusedPane.table : null;
  const activeSpecKey = focusedPane ? specKeyOf(specOf(focusedPane)) : "";

  const renderTableRow = (t) => {
    const cnt = tableCountFor(t);
    const secondaryShapes = sidebarShapesFor(t).filter((sb) => sb.key !== "table");
    return html`<li class="sidebar-table-item" data-table=${t}>
      <button type="button" class="sidebar-item-btn sidebar-table-btn"
        aria-current=${String(activeTable === t)}
        @click=${() => openTableShape(t, "table")}>
        <span class="sidebar-item-name">${t}</span>
        ${Number.isFinite(cnt) ? html`<span class="sidebar-count">${cnt.toLocaleString()}</span>` : nothing}
      </button>
      ${secondaryShapes.length ? html`<div class="sidebar-shapes">
        ${secondaryShapes.map((sb) => html`<button type="button" class="sidebar-shape-btn"
          @click=${() => openTableShape(t, sb.key)}>${sb.label}</button>`)}
      </div>` : nothing}
    </li>`;
  };

  litRender(html`
    <section class="sidebar-section" data-section="bookmarks">
      <div class="sidebar-section-head"><h3>Bookmarks</h3></div>
      ${bookmarks.length ? html`<ul class="sidebar-list">
        ${bookmarks.map((bm) => {
          const bmKey = bm.spec ? specKeyOf(bm.spec) : (bm.spec_key || "");
          return html`<li class="sidebar-item sidebar-bookmark-row" data-bookmark-id=${bm.id}>
            <button type="button" class="sidebar-item-btn" title=${bm.name}
              aria-current=${String(Boolean(activeSpecKey) && activeSpecKey === bmKey)}
              @click=${() => openBookmark(bm)}>
              <span class="sidebar-item-name">${bm.name}</span>
            </button>
            <button type="button" class="sidebar-bookmark-delete" aria-label=${`Remove bookmark ${bm.name}`} title="Remove bookmark"
              @click=${(e) => { e.stopPropagation(); deleteBookmark(bm.id); }}>×</button>
          </li>`;
        })}
      </ul>` : html`<div class="sidebar-empty">No bookmarks yet.</div>`}
    </section>

    <section class="sidebar-section" data-section="tables">
      <div class="sidebar-section-head"><h3>Tables</h3></div>
      ${userTables.length ? html`<ul class="sidebar-list sidebar-user-tables">
        ${userTables.map(renderTableRow)}
      </ul>` : html`<div class="sidebar-empty">${sysTables.length ? "No user tables yet." : "No tables yet."}</div>`}
      ${sysTables.length ? html`<details class="sidebar-system-tables">
        <summary>System (${sysTables.length})</summary>
        <ul class="sidebar-list">
          ${sysTables.map(renderTableRow)}
        </ul>
      </details>` : nothing}
    </section>

    <section class="sidebar-section" data-section="sources">
      <div class="sidebar-section-head"><h3>Sources</h3></div>
      <ul class="sidebar-list">
        <li class="sidebar-item">
          <button type="button" class="sidebar-item-btn"
            aria-current=${String(activeTable === "files")}
            @click=${() => openTableShape("files", "table")}>
            <span class="sidebar-item-name">files</span>
            <span class="sidebar-count">${Number(S.files_count || 0).toLocaleString()}</span>
          </button>
        </li>
      </ul>
    </section>
  `, sidebarEl);
}

// ---------- panes ----------
const newPane = (spec) => ({ id: ws.nextId++, ...specOf(spec) });
const views = createViewHost({
  tables: () => S.tables,
  jobs: () => S.jobs,
  groups: () => S.groups,
  sql: async (sql, params) => {
    const data = await apiJson("/api/sql", { method: "POST", body: params === undefined ? { sql } : { sql, params }, label: "SQL" });
    return { columns: data.columns || [], rows: data.rows || [] };
  },
  save: (table, rows, opts) => {
    const body = { rows: Array.isArray(rows) ? rows : [rows] };
    if (typeof opts === "string" || Array.isArray(opts)) body.key = [opts].flat();
    else if (opts && typeof opts === "object") {
      if (opts.key !== undefined) body.key = [opts.key].flat();
      if (opts.mode !== undefined) body.mode = opts.mode;
    }
    return apiJson(`/api/tables/${encodeURIComponent(String(table))}`, { method: "POST", body, label: "Save" });
  },
  upload: (files, opts) => uploadFilesBatch(files, opts),
  stopJob: (jid) => stopJob(jid),
  refresh: () => refreshData(),
  openAction: (name, prefills, opts) => actionDialog.openAction(name, prefills, opts),
  onSelect: (p, row) => { ws.focus = ws.panes.indexOf(p); dockHost?.activate(String(p.id)); select(p.table, row); },
  onNavigate: (p, slug, params) => navigateFrom(p, slug, params),
  onError: (p, err) => showNotice(err?.message || String(err), { key: `view-${ws.panes.indexOf(p)}`, isError: true }),
  onChange: (p) => { saveWorkspace(); updateScopeChip(); renderTabbar(); syncPaneBookmark(p); if (sidebarOpen) renderSidebar(); },
});

dockHost = createDockHost(panesEl, {
  onPanelClose(paneId) {
    const p = ws.panes.find((x) => String(x.id) === String(paneId));
    if (p) closePane(p);
  },
  onActiveChange(paneId) {
    const idx = ws.panes.findIndex((x) => String(x.id) === String(paneId));
    if (idx < 0) return;
    chatFocus = false;
    ws.focus = idx;
    markFocus();
    renderTabbar();
    updateScopeChip();
    if (sidebarOpen) renderSidebar();
    saveWorkspace();
  },
  onLayoutChange() {
    const focusedPane = ws.panes[ws.focus] || null;
    const order = dockHost.getPanelOrder();
    if (order.length === ws.panes.length) {
      const byId = new Map(ws.panes.map((p) => [String(p.id), p]));
      const reordered = order.map((id) => byId.get(id)).filter(Boolean);
      if (reordered.length === ws.panes.length) {
        ws.panes = reordered;
        if (focusedPane) {
          const nextFocus = ws.panes.indexOf(focusedPane);
          if (nextFocus >= 0) ws.focus = nextFocus;
        }
      }
    }
    const activeId = dockHost.getActivePanelId();
    if (activeId) {
      const activeIdx = ws.panes.findIndex((x) => String(x.id) === activeId);
      if (activeIdx >= 0) ws.focus = activeIdx;
    }
    markFocus();
    renderTabbar();
    updateScopeChip();
    if (sidebarOpen) renderSidebar();
    saveWorkspace();
  },
});

function renderPanes({ save = true, layout = null } = {}) {
  updateLayout();
  const fresh = new Set();
  dockHost.sync(
    ws.panes.map((p) => ({ id: p.id, title: paneTabLabel(p) })),
    {
      focusIndex: ws.focus,
      layout,
      onBuildPane(paneId, section) {
        section.addEventListener("pointerdown", () => {
          const idx = ws.panes.findIndex((x) => String(x.id) === paneId);
          if (idx < 0) return;
          const changed = ws.focus !== idx;
          ws.focus = idx;
          dockHost.activate(paneId);
          markFocus();
          updateScopeChip();
          renderTabbar();
          if (changed) saveWorkspace();
        }, true);
        fresh.add(paneId);
      },
    },
  );
  for (const p of ws.panes) {
    if (!fresh.has(String(p.id))) continue;
    Promise.resolve(drawPane(p)).then(() => { updateScopeChip(); renderTabbar(); }).catch(() => {});
  }
  markFocus();
  updateScopeChip();
  renderTabbar();
  if (save) saveWorkspace();
}
function markFocus() {
  ws.focus = Math.min(Math.max(0, ws.focus), Math.max(0, ws.panes.length - 1));
  ws.panes.forEach((p, i) => paneNode(p)?.classList.toggle("is-focused", i === ws.focus && ws.panes.length > 1));
}
function addPane(spec, after = null) {
  chatFocus = false;
  hoverOpen = false;
  const p = newPane(spec);
  const at = after ? ws.panes.indexOf(after) + 1 : ws.panes.length;
  ws.panes.splice(at, 0, p);
  ws.focus = at;
  renderPanes();
  return p;
}
function closePane(p) {
  const idx = ws.panes.indexOf(p);
  views.unmount(p);
  ws.panes = ws.panes.filter((x) => x !== p);
  if (idx >= 0 && idx < ws.focus) ws.focus -= 1;
  ws.focus = Math.min(Math.max(0, ws.focus), Math.max(0, ws.panes.length - 1));
  if (!ws.panes.length) renderSidebar();
  renderPanes();
}
function ensurePane(kind) {
  chatFocus = false;
  hoverOpen = false;
  const p = ws.panes.find((x) => x.kind === kind);
  if (p) {
    ws.focus = ws.panes.indexOf(p);
    drawPane(p);
    updateLayout({ resetHoverOnEnter: false });
    dockHost?.activate(String(p.id));
    markFocus();
    return p;
  }
  return addPane({ kind });
}
function replacePanes(specs) {
  for (const p of ws.panes) views.unmount(p);
  ws.panes = Array.isArray(specs) ? specs.map(newPane) : [];
  ws.focus = 0;
  if (ws.panes.length) { chatFocus = false; hoverOpen = false; }
  renderPanes();
}
function refreshAll() {
  renderSelbar();
  for (const p of ws.panes) Promise.resolve(drawPane(p)).then(() => { updateScopeChip(); renderTabbar(); }).catch(() => {});
  updateScopeChip();
  renderTabbar();
  if (sidebarOpen) renderSidebar();
}

// A view asked to go somewhere: same pane for its own kind, a pane beside it for anything else.
function navigateFrom(p, slug, params = {}) {
  if (slug === "search" && p.kind === "search") {
    p.q = params.q ?? p.q;
    if (p.view && params.q != null) p.view.params.q = params.q;
    drawPane(p);
    shell.changed();
    return;
  }
  if (slug === "table" && p.kind === "table") {
    const table = params.table || p.table;
    if (table !== p.table) { views.unmount(p); Object.assign(p, { table, as: "table", filter: {} }); }
    if (p.view) { p.view.params.missing = params.missing; }
    drawPane(p);
    shell.changed();
    return;
  }
  return openTarget(slug, params, p);
}
let globalSearchSeq = 0;
function openTarget(slug, params = {}, after = null) {
  chatFocus = false;
  hoverOpen = false;
  if (slug === "search") {
    const existing = ws.panes.find((x) => x.kind === "search");
    if (existing) {
      ws.focus = ws.panes.indexOf(existing);
      if (params.q != null) {
        existing.q = String(params.q).trim() || undefined;
        // The top bar reruns its query from scratch (clearing the pane's filters) even when the query repeats.
        if (existing.view && params.global) existing.view.state.pendingGlobalSearch = { q: params.q, seq: ++globalSearchSeq };
        else if (existing.view) existing.view.params.q = params.q;
      }
      drawPane(existing);
      updateLayout({ resetHoverOnEnter: false });
      dockHost?.activate(String(existing.id));
      markFocus();
      syncPaneBookmark(existing);
      renderTabbar();
      renderSidebar();
      saveWorkspace();
      return existing;
    }
    return addPane({ kind: "search", q: params.q || undefined }, after);
  }
  if (slug === "browse" && (params.unit_ref || params.file)) {
    const src = ws.panes.find((x) => x.kind === "source") || addPane({ kind: "source" }, after);
    ws.focus = ws.panes.indexOf(src);
    const timed = params.t0 != null && Number.isFinite(Number(params.t0));
    src.play = {
      file: params.file, ref: params.unit_ref || null,
      t0: timed ? Number(params.t0) : undefined, t1: timed && params.t1 != null ? Number(params.t1) : undefined,
      page: timed ? undefined : Number(params.page ?? 1),
    };
    drawPane(src);
    updateLayout({ resetHoverOnEnter: false });
    dockHost?.activate(String(src.id));
    markFocus();
    return src;
  }
  if (params.table && S.tables[params.table]) {
    const as = slug === "map" ? shapes(params.table).find((s) => s.startsWith("map")) : slug === "table" || params.missing ? "table" : undefined;
    const spec = { kind: "table", table: params.table, as };
    const pane = after ? addPane(spec, after) : replaceFocusedPane(spec);
    // The table view shows the rows missing a column once it has mounted.
    if (params.missing) setTimeout(() => navigateFrom(pane, "table", { table: params.table, missing: params.missing }));
    return pane;
  }
  return after ? addPane({ kind: "table" }, after) : replaceFocusedPane({ kind: "table" });
}

Object.assign(shell, {
  addPane, closePane, ensurePane, refreshAll,
  changed: () => { saveWorkspace(); renderTabbar(); updateScopeChip(); for (const p of ws.panes) syncPaneBookmark(p); if (sidebarOpen) renderSidebar(); },
  mountView: (p, container, kind) => views.mount(p, container, kind),
  unmountView: (p) => views.unmount(p),
  select: (table, row) => select(table, row),
  openActions: (menuEl, scope) => fillActionsMenu(menuEl, scope),
  isBookmarked: (spec) => isBookmarked(spec),
  toggleBookmark: (spec) => toggleBookmark(spec),
});

// ---------- selection ----------
// Every select or selectByKey takes a ticket on entry; a call whose ticket is stale after an await stops.
let selectTicket = 0;
async function select(table, row, { quiet = false, ticket = ++selectTicket } = {}) {
  if (!table || !row || ticket !== selectTicket) return;
  for (const s of ws.panes) if (s.kind === "source") s.play = null;
  const mine = { table, row };
  shell.sel = mine;
  // Rows from the table view carry visible columns only; the bound columns (citations, refs) come from the rows API.
  // A row the view sent without the shell's key column (a preview row) can't be looked up, and must not move the view.
  const known = rowKey(table, row) !== "";
  const missing = boundCols(table).filter((c) => !(c in row));
  if (known && missing.length) {
    try {
      const full = (await fetchRows(table, { selection: rowKey(table, row), limit: 1 })).rows[0];
      if (ticket !== selectTicket) return; // a newer selection owns the panes now
      if (full) { mine.row = { ...row, ...full }; }
    } catch {
      if (ticket !== selectTicket) return;
    }
  }
  renderSelbar();
  const key = rowKey(table, shell.sel.row);
  for (const p of ws.panes) {
    if (p.kind === "group" || p.kind === "source") drawPane(p);
    else if (known && p.kind === "table" && p.as === "table" && p.table === table && p.view && p.view.state.selectedKey !== key) {
      p.view.state.selectedKey = key;
      views.render(p, "ui");
    } else markCurrent(p);
  }
  if (!quiet) saveWorkspace();
}
async function selectByKey(table, key) {
  const ticket = ++selectTicket;
  if (!S.tables[table] || key == null) return false;
  const row = (await fetchRows(table, { selection: key, limit: 1 })).rows[0];
  if (!row || ticket !== selectTicket) return false;
  await select(table, row, { ticket });
  return true;
}

function renderSelbar() {
  if (!shell.sel) {
    selbarEl.dataset.hasSelection = "false";
    selbarEl.replaceChildren(el("span", { className: "v-muted", textContent: "Nothing selected." }));
    return;
  }
  selbarEl.dataset.hasSelection = "true";
  const { table: t, row } = shell.sel;
  const verbs = selectionVerbs(t, row);
  const fileActions = one(t, "media") ? [btn("Run on this file…", (e) => {
    const menu = el("div", { className: "menu" });
    e.currentTarget.after(menu);
    fillActionsMenu(menu, { file: row.file ?? row[one(t, "text")?.column], close: () => menu.remove() });
  }, { className: "v-btn sel-file-actions" })] : [];
  selbarEl.replaceChildren(el("span", { className: "what", textContent: `${t} · ${rowTitle(t, row)}` }), ...verbs, ...fileActions);
}

// ---------- actions: a table's "…" menu and a file row's actions, forms from each action's PARAMS ----------
async function fillActionsMenu(menuEl, { table = null, review = null, file = null, close = () => {} } = {}) {
  menuEl.replaceChildren(el("span", { className: "v-muted", textContent: "Loading…" }));
  try {
    actionList ??= (await apiJson("/api/actions", { label: "Load actions" })).actions || [];
  } catch (err) {
    menuEl.replaceChildren(el("span", { className: "v-muted", textContent: String(err.message || err) }));
    return;
  }
  const items = actionList.filter((a) => !a.internal);
  menuEl.replaceChildren(...items.map((a) => btn(`${a.title || a.name}…`, async () => {
    close();
    const meta = await apiJson(`/api/actions/${encodeURIComponent(a.name)}`, { label: `Load ${a.name}` }).catch(() => ({}));
    const prefills = {};
    for (const p of meta.params || []) {
      if (p.type === "table" && table) prefills[p.name] = table;
      if (p.type === "files" && file) prefills[p.name] = [file];
    }
    // A pane narrowed to a review status offers the action on those rows first.
    if (table && review && review !== "all") prefills.review = review;
    actionDialog.openAction(a.name, prefills);
  }, { className: "v-btn menu-item", dataset: { action: a.name } })));
  if (!items.length) menuEl.append(el("span", { className: "v-muted", textContent: "No actions." }));
}

// ---------- bookmarks ----------
const bookmarkSpecOf = (raw) => specOf(raw, { fillAs: true });
const specKeyOf = (raw) => canonicalSpec(bookmarkSpecOf(raw));
function bookmarkByKey(raw) {
  const key = specKeyOf(raw);
  return bookmarks.find((bm) => bm && (bm.spec_key === key || (bm.spec && specKeyOf(bm.spec) === key))) || null;
}
const isBookmarked = (raw) => Boolean(bookmarkByKey(raw));

function syncBookmarksUi() {
  for (const p of ws.panes) syncPaneBookmark(p);
  renderSidebar();
  chatPanel.refresh?.();
}
async function loadBookmarks() {
  const gen = projectGeneration;
  const res = await apiJson("/api/bookmarks", { label: "Load bookmarks" }).catch(() => null);
  if (gen !== projectGeneration || !res) return;
  bookmarks = Array.isArray(res.bookmarks) ? res.bookmarks : [];
  syncBookmarksUi();
}
async function mutateBookmarks(url, opts) {
  const gen = projectGeneration;
  try {
    const res = await apiJson(url, opts);
    if (gen !== projectGeneration) return;
    if (Array.isArray(res?.bookmarks)) bookmarks = res.bookmarks;
    syncBookmarksUi();
  } catch (err) {
    if (gen !== projectGeneration) return;
    showNotice(err instanceof Error ? err.message : String(err), { isError: true });
  }
}
function toggleBookmark(raw) {
  const spec = bookmarkSpecOf(raw);
  const existing = bookmarkByKey(spec);
  return existing
    ? mutateBookmarks(`/api/bookmarks/${encodeURIComponent(existing.id)}`, { method: "DELETE", label: "Remove bookmark" })
    : mutateBookmarks("/api/bookmarks", { method: "POST", body: { name: bookmarkNameFor(spec), spec, spec_key: canonicalSpec(spec) }, label: "Bookmark view" });
}
const deleteBookmark = (id) => mutateBookmarks(`/api/bookmarks/${encodeURIComponent(id)}`, { method: "DELETE", label: "Remove bookmark" });
function openBookmark(bm) {
  if (!bm?.spec) return;
  const spec = bookmarkSpecOf(bm.spec);
  const key = canonicalSpec(spec);
  chatFocus = false;
  hoverOpen = false;
  const idx = ws.panes.findIndex((p) => specKeyOf(specOf(p)) === key);
  if (idx >= 0) {
    focusPane(idx);
    return;
  }
  if (ws.panes.length === 0) replacePanes([spec]);
  else addPane(spec);
}

// ---------- chat & preview cards ----------
const SLUGS = new Set(["table", "search", "map", "browse", "files"]);
const hasViewSlug = (slug) => SLUGS.has(slug);
const showNote = (kind, text) => chatPanel.note({ kind, text, chips: [] });
let pendingTurnId = null;

function openPreviewSide(raw) {
  const spec = specOf(raw);
  chatFocus = false;
  hoverOpen = false;
  if (ws.panes.length === 0) replacePanes([spec]);
  else addPane(spec);
}
function openPreviewTab(raw) {
  const spec = specOf(raw);
  const key = specKeyOf(spec);
  chatFocus = false;
  hoverOpen = false;
  const idx = ws.panes.findIndex((p) => specKeyOf(specOf(p)) === key);
  if (idx >= 0) {
    focusPane(idx);
    return;
  }
  replaceFocusedPane(spec);
}

const chatPanel = createChatPanel({
  container: chatLogEl,
  hasViewSlug,
  getState: () => ({ ...S, labels: shell.labels }),
  onOpenSide: openPreviewSide,
  onOpenTab: openPreviewTab,
  isBookmarked,
  onToggleBookmark: toggleBookmark,
  onNavigate: (slug, params) => openTarget(slug, params || {}),
  onStopJob: (jid) => stopJob(jid),
  onStartJob: (jid) => apiJson(`/api/jobs/${encodeURIComponent(String(jid))}/start`, { method: "POST", body: {}, label: "Run job" }),
  onOpenAction: (name, prefills, opts) => actionDialog.openAction(name, prefills, opts),
  onOpenSecrets: (payload) => actionDialog.openSecretsDialog({ name: payload?.env_var }),
  onAnswer: ({ questionId, text }) => sendPrompt(text, { questionId, withAttachments: false }),
  async onRetry({ action, params, turnId }) {
    const qs = new URLSearchParams({ background: "1" });
    if (turnId) qs.set("turn_id", turnId);
    try {
      const data = await apiJson(`/api/actions/${encodeURIComponent(action)}?${qs}`, { method: "POST", body: { params } });
      if (data?.job_id) launchedJobIds.add(String(data.job_id));
    } catch (err) {
      showNote("error", `${action}: ${err instanceof Error ? err.message : String(err)}`);
    }
  },
});
chatLogEl.addEventListener("click", (e) => {
  const link = e.target instanceof Element ? e.target.closest("a.reply-deep-link") : null;
  const m = link && /^#([a-z_]+)(?:\?(.*))?$/.exec(link.getAttribute("href") || "");
  if (!m || !hasViewSlug(m[1])) return;
  e.preventDefault();
  openTarget(m[1], Object.fromEntries(new URLSearchParams(m[2] || "")));
});

function applyTurn(turn) {
  const id = String(turn?.id || turn?.turn_id || "");
  if (!id) return;
  chatPanel.upsertTurn(turn);
  if ((turn.status === "done" || turn.status === "error") && id === pendingTurnId) pendingTurnId = null;
}

let projectGeneration = 0;
let pendingAttachments = [];
const chatAttachEl = $("chat-attachments");
const chatAttachInput = $("chat-attach-input");
function renderChatAttachments() {
  litRender(pendingAttachments.map((a, i) => html`<span class="chat-attachment-chip ${a.uploading ? "is-uploading" : ""}" title=${a.name}><span>${
      a.uploading ? `${a.name} (uploading…)` : a.name}</span>${a.uploading ? nothing : html`<button type="button" class="chat-attachment-remove" aria-label=${`Remove ${a.name}`}
      @click=${() => { pendingAttachments.splice(i, 1); renderChatAttachments(); }}>×</button>`}</span>`), chatAttachEl);
  chatAttachEl.hidden = pendingAttachments.length === 0;
  promptSubmit.disabled = pendingAttachments.some((a) => a.uploading);
}
async function attachToChat(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const gen = projectGeneration;
  const placeholders = files.map((f) => ({ name: f.name, uploading: true }));
  pendingAttachments.push(...placeholders);
  renderChatAttachments();
  try {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    const data = await apiJson("/api/chat-attachments", { method: "POST", body: fd, label: "Attach" });
    if (gen !== projectGeneration) return;
    const added = (data?.attachments || []).filter((a) => a?.id);
    pendingAttachments = pendingAttachments.filter((a) => !placeholders.includes(a))
      .concat(added.map((a) => ({ id: String(a.id), name: String(a.name || a.id) })));
  } catch (err) {
    if (gen !== projectGeneration) return;
    pendingAttachments = pendingAttachments.filter((a) => !placeholders.includes(a));
    showNotice(`Attach failed: ${err instanceof Error ? err.message : String(err)}`, { isError: true });
  }
  renderChatAttachments();
}
$("chat-attach-btn").addEventListener("click", () => chatAttachInput.click());
chatAttachInput.addEventListener("change", () => { attachToChat(chatAttachInput.files); chatAttachInput.value = ""; });
const chatPanelEl = $("chat-panel");
chatPanelEl.addEventListener("dragover", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  e.preventDefault();
  chatPanelEl.classList.add("drag-over");
});
chatPanelEl.addEventListener("dragleave", (e) => { if (!chatPanelEl.contains(e.relatedTarget)) chatPanelEl.classList.remove("drag-over"); });
chatPanelEl.addEventListener("drop", (e) => {
  if (!e.dataTransfer?.files?.length) return;
  e.preventDefault();
  e.stopPropagation();
  chatPanelEl.classList.remove("drag-over");
  attachToChat(e.dataTransfer.files);
});

async function sendPrompt(prompt, { questionId = "", withAttachments = true } = {}) {
  if (withAttachments && pendingAttachments.some((a) => a.uploading)) {
    showNotice("Wait for attachments to finish uploading.", { key: "attach-wait" });
    return false;
  }
  const attachments = withAttachments ? pendingAttachments.map(({ id, name }) => ({ id, name })) : [];
  const tempId = `local_${Date.now()}`;
  chatPanel.upsertTurn({ id: tempId, prompt, attachments, status: "pending", created_at: Date.now() / 1000 });
  if (withAttachments) { pendingAttachments = []; renderChatAttachments(); }
  try {
    const body = { prompt, tab_id: TAB_ID, ui_context: uiContext() };
    if (attachments.length) body.attachments = attachments;
    if (questionId) body.question_id = questionId;
    const data = await apiJson("/api/ask", { method: "POST", body });
    chatPanel.removeTurn(tempId);
    if (data?.turn_id) {
      const tid = String(data.turn_id);
      const existing = chatPanel.turns.get(tid);
      if (existing) applyTurn(existing);
      else {
        pendingTurnId = tid;
        applyTurn({ id: tid, prompt, attachments, status: "pending", created_at: Date.now() / 1000 });
      }
    }
    return true;
  } catch (err) {
    chatPanel.upsertTurn({ id: tempId, prompt, attachments, status: "error", error: err instanceof Error ? err.message : String(err), created_at: Date.now() / 1000 });
    return false;
  }
}
$("prompt-bar").addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = promptInput.value.trim();
  if (!prompt) return;
  if (pendingAttachments.some((a) => a.uploading)) {
    showNotice("Wait for attachments to finish uploading.", { key: "attach-wait" });
    return;
  }
  if (computeChatMode() === "hover" && !hoverOpen) {
    hoverOpen = true;
    chatCollapsed = false;
    updateLayout({ resetHoverOnEnter: false });
  }
  promptInput.value = "";
  promptSubmit.disabled = true;
  try {
    await sendPrompt(prompt, { questionId: chatPanel.openQuestionId() });
  } finally {
    promptSubmit.disabled = pendingAttachments.some((a) => a.uploading);
  }
});
promptInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("prompt-bar").requestSubmit();
  }
});
$("chat-toggle").addEventListener("click", () => {
  if (ws.panes.length > 0 && chatFocus) {
    chatFocus = false;
    hoverOpen = false;
    chatCollapsed = true;
    persistChatCollapsed();
  } else if (ws.panes.length >= 2 || (ws.panes.length === 1 && window.innerWidth < DOCK_MIN_WIDTH)) {
    hoverOpen = !hoverOpen;
    chatCollapsed = !hoverOpen;
    persistChatCollapsed();
  } else {
    chatCollapsed = !chatCollapsed;
    persistChatCollapsed();
    if (chatCollapsed) hoverOpen = false;
  }
  updateLayout({ resetHoverOnEnter: false });
});
sidebarToggleBtn.addEventListener("click", () => {
  sidebarOpen = !sidebarOpen;
  try { localStorage.setItem(SIDEBAR_KEY, sidebarOpen ? "1" : "0"); } catch {}
  updateLayout({ resetHoverOnEnter: false });
  if (sidebarOpen) {
    ensureActionsLoaded();
    refreshSidebarCounts();
  }
});
chatHoverExpandBtn.addEventListener("click", () => {
  hoverOpen = true;
  chatCollapsed = false;
  updateLayout({ resetHoverOnEnter: false });
  promptInput.focus();
});
chatDockBtn.addEventListener("click", () => {
  chatCollapsed = false;
  hoverOpen = false;
  chatFocus = false;
  persistChatCollapsed();
  updateLayout({ resetHoverOnEnter: false });
});
chatFullBtn.addEventListener("click", () => {
  chatFocus = true;
  hoverOpen = false;
  updateLayout({ resetHoverOnEnter: false });
  promptInput.focus();
});
chatMinimizeBtn.addEventListener("click", () => {
  hoverOpen = false;
  chatCollapsed = true;
  persistChatCollapsed();
  updateLayout({ resetHoverOnEnter: false });
});
function closeHoverPopover() {
  hoverOpen = false;
  chatCollapsed = true;
  if (document.activeElement instanceof HTMLElement && chatPanelEl.contains(document.activeElement)) {
    document.activeElement.blur();
  }
  updateLayout({ resetHoverOnEnter: false });
}
window.addEventListener("resize", () => updateLayout());
document.addEventListener("pointerdown", (e) => {
  if (computeChatMode() !== "hover" || !hoverOpen) return;
  if (shellModalEl.open || uploadDialogEl.open) return;
  if (e.target instanceof Element && e.target.closest("#chat-panel, #chat-toggle")) return;
  closeHoverPopover();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (computeChatMode() === "hover" && hoverOpen && !shellModalEl.open && !uploadDialogEl.open) {
    closeHoverPopover();
  }
});

// Chat steers the tab that asked: a ui_command for another tab, or for no tab, is ignored.
async function applyUiCommand(msg) {
  if (msg?.tab_id !== TAB_ID) return;
  const args = msg?.args || {};
  if (msg.command === "open_panes" && Array.isArray(args.panes)) {
    chatFocus = false;
    hoverOpen = false;
    if (args.replace) { replacePanes(args.panes); renderSidebar(); }
    else for (const spec of args.panes) addPane(spec);
  } else if (msg.command === "select_row" && args.table) {
    await selectByKey(args.table, args.key);
  }
}

// ---------- notices ----------
const notices = [];
function paintNotices() {
  litRender(notices.map((n) => html`<div class="shell-notice ${n.isError ? "is-error" : ""}" role="status" data-notice-key=${n.key || nothing}>
    <span class="shell-notice-text">${n.text}</span>
    <button type="button" class="shell-notice-dismiss" aria-label="Dismiss" @click=${() => dropNotice(n)}>×</button>
  </div>`), noticesEl);
}
function dropNotice(n) {
  clearTimeout(n.timer);
  const i = notices.indexOf(n);
  if (i >= 0) notices.splice(i, 1);
  paintNotices();
}
function showNotice(text, { key = "", isError = false, sticky = false } = {}) {
  if (!text) return;
  let n = key ? notices.find((x) => x.key === key) : null;
  if (!n) notices.push((n = { key }));
  clearTimeout(n.timer);
  Object.assign(n, { text, isError: Boolean(isError) });
  if (!isError && !sticky) n.timer = setTimeout(() => dropNotice(n), 5000);
  paintNotices();
}

// ---------- uploads ----------
const UPLOAD_CHUNK_SIZE = 100;
function formatUploadMsg(d) {
  const parts = [];
  const tables = d.tables_added || [];
  if (tables.length) parts.push(`Imported table${tables.length === 1 ? "" : "s"}: ${tables.join(", ")}`);
  const docs = Math.max(0, d.uploaded - tables.length);
  if (docs > 0 || !tables.length) {
    const count = tables.length ? docs : d.uploaded;
    parts.push(`Uploaded ${count} file${count === 1 ? "" : "s"}${d.files_count != null ? ` (${d.files_count} total)` : ""}`);
  }
  return `${parts.join("; ")}.`;
}
async function uploadFilesBatch(fileList, { onProgress } = {}) {
  const files = Array.from(fileList || []);
  const data = { uploaded: 0, tables_added: [], files_count: null, open_table: null };
  if (!files.length) return { ...data, message: formatUploadMsg(data) };
  const batch = {};
  lastUpload = batch;
  let names = [];
  let budget = 8192;
  let lastOpen = null;
  onProgress?.({ uploaded: 0, total: files.length });
  for (let i = 0; i < files.length; i += UPLOAD_CHUNK_SIZE) {
    const fd = new FormData();
    for (const f of files.slice(i, i + UPLOAD_CHUNK_SIZE)) fd.append("files", f);
    const part = await apiJson("/api/upload", { method: "POST", body: fd, label: "Upload" });
    data.uploaded += Number(part?.uploaded ?? 0);
    if (names && Array.isArray(part?.filenames) && part.filenames.length === part.uploaded) {
      budget -= JSON.stringify(part.filenames).length;
      if (budget >= 0) names.push(...part.filenames); else names = null;
    } else names = null;
    if (Array.isArray(part?.tables_added)) data.tables_added.push(...part.tables_added);
    if (part?.files_count != null) data.files_count = part.files_count;
    lastOpen = part?.open_table || null;
    onProgress?.({ uploaded: Math.min(i + UPLOAD_CHUNK_SIZE, files.length), total: files.length });
  }
  if (names?.length) batch.last_uploaded_files = names;
  else if (data.uploaded) batch.last_upload_count = data.uploaded;
  const docs = Math.max(0, data.uploaded - data.tables_added.length);
  data.open_table = files.length <= UPLOAD_CHUNK_SIZE ? lastOpen : (data.tables_added.length && !docs ? data.tables_added[0] : null);
  return { ...data, message: formatUploadMsg(data) };
}
let uploading = false;
async function uploadShellFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length || uploading) return;
  uploading = true;
  addSourcesBtn.disabled = true;
  showNotice(`Uploading ${files.length} file${files.length === 1 ? "" : "s"}…`, { key: "upload", sticky: true });
  try {
    const data = await uploadFilesBatch(files, {
      onProgress({ uploaded, total }) {
        if (uploaded > 0 && uploaded < total) showNotice(`Uploading ${uploaded}/${total} files…`, { key: "upload", sticky: true });
      },
    });
    showNotice(data.message, { key: "upload" });
    await refreshData();
    const target = data.open_table || (S.tables.files ? "files" : null);
    if (target) {
      chatFocus = false;
      if (!ws.panes.some((p) => p.kind === "table" && p.table === target)) {
        const empty = ws.panes.find((p) => p.kind === "table" && !p.table);
        if (empty) { Object.assign(empty, { table: target, as: shapes(target)[0], filter: {} }); drawPane(empty); saveWorkspace(); updateLayout(); }
        else addPane({ kind: "table", table: target });
      } else {
        updateLayout({ resetHoverOnEnter: false });
      }
    }
  } catch (err) {
    showNotice(err instanceof Error ? err.message : String(err), { key: "upload", isError: true });
  } finally {
    uploading = false;
    addSourcesBtn.disabled = false;
  }
}
let pickDone = null;
function openUploadModal() {
  if (shellModalEl.open) actionDialog.close();
  const close = () => { if (uploadDialogEl.open) uploadDialogEl.close(); };
  litRender(html`<div class="shell-upload-modal">
    <div class="shell-upload-modal-head">
      <strong>Add sources</strong>
      <button type="button" class="shell-notice-dismiss" aria-label="Close" @click=${close}>×</button>
    </div>
    <div id="shell-upload-drop" class="shell-empty-drop"
      @dragover=${(e) => { e.preventDefault(); e.currentTarget.classList.add("drag-over"); }}
      @dragleave=${(e) => e.currentTarget.classList.remove("drag-over")}
      @drop=${(e) => { e.preventDefault(); e.currentTarget.classList.remove("drag-over"); close(); uploadShellFiles(e.dataTransfer?.files); }}>
      <strong>Add sources</strong>
      <div class="v-muted">Drop PDFs, images, audio, video, CSV, Parquet, or JSONL here</div>
      <button type="button" class="v-btn primary" @click=${() => { pickDone = close; filePicker.click(); }}>Choose files</button>
    </div>
  </div>`, uploadDialogEl);
  uploadDialogEl.showModal();
}
addSourcesBtn.addEventListener("click", () => openUploadModal());
filePicker.addEventListener("change", (e) => {
  const picked = Array.from(e.target.files || []);
  e.target.value = "";
  if (picked.length) pickDone?.();
  pickDone = null;
  uploadShellFiles(picked);
});
panesEl.addEventListener("dragover", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  e.preventDefault();
  e.stopPropagation();
}, true);
panesEl.addEventListener("drop", (e) => {
  if (!e.dataTransfer?.types?.includes("Files") || !e.dataTransfer?.files?.length) return;
  e.preventDefault();
  e.stopPropagation();
  uploadShellFiles(e.dataTransfer.files);
}, true);

// ---------- jobs ----------
const jobsMap = new Map();
const launchedJobIds = new Set();
const dismissedJobs = new Set();
const toastJobs = new Set();
const stopJob = (jid) => apiJson(`/api/jobs/${encodeURIComponent(String(jid))}/stop`, { method: "POST", body: {}, label: "Stop job" });

function shouldToast(job, prev, { fromState, now }) {
  const launched = launchedJobIds.has(jobId(job));
  const watched = prev?.status === "running" || launched;
  if (job.status === "done") {
    const failed = Number(job.failed ?? job.result?.failed ?? 0);
    return watched && !(job.action === "read_text" && !launched && !(failed > 0));
  }
  if (job.status !== "error" && job.status !== "stopped") return false;
  const finished = parseTsMs(job.finished_at);
  return watched || !fromState || (Number.isFinite(finished) && now - finished < 15000);
}
function recordJob(job, { fromState = false, now = Date.now() } = {}) {
  const id = jobId(job);
  if (!id) return null;
  const prev = jobsMap.get(id);
  jobsMap.set(id, job);
  if (job.status === "running") { dismissedJobs.delete(id); toastJobs.delete(id); }
  else if (job.status === "stopped" && (prev?.status === "pending" || (Number(job.countdown_seconds) > 0 && job.error === "Cancelled"))) dismissJob(id, { quiet: true });
  else if (!dismissedJobs.has(id) && shouldToast(job, prev, { fromState, now })) toastJobs.add(id);
  if (prev?.status === "running" && job.status === "done") showJobResult(job);
  return id;
}
function dismissJob(id, { quiet = false } = {}) {
  dismissedJobs.add(id);
  toastJobs.delete(id);
  if (!quiet) renderJobs();
}
const jobTimeMs = (job) => {
  const fin = parseTsMs(job?.finished_at);
  if (Number.isFinite(fin)) return fin;
  const start = parseTsMs(job?.started_at);
  return Number.isFinite(start) ? start : 0;
};
function renderJobs() {
  const jobs = Array.from(jobsMap.values());
  const lastGood = new Map();
  for (const j of jobs) {
    const a = String(j?.action || "");
    if (a && (j.status === "running" || j.status === "done")) lastGood.set(a, Math.max(lastGood.get(a) ?? -Infinity, jobTimeMs(j)));
  }
  const finished = [];
  const failures = new Map();
  for (const id of toastJobs) {
    const j = jobsMap.get(id);
    if (!j || dismissedJobs.has(id) || !["done", "error", "stopped"].includes(j.status)) continue;
    const a = String(j.action || "");
    if (j.status === "done" || !a) { finished.push(j); continue; }
    const t = jobTimeMs(j);
    if (lastGood.get(a) >= t) continue;
    const prev = failures.get(a);
    if (!prev || t >= jobTimeMs(prev)) failures.set(a, j);
  }
  jobToasts.render([...jobs.filter((j) => j?.status === "running"), ...finished, ...failures.values()]);
  chatPanel.setJobs(jobs);
}
function syncJobs(jobs, { fromState = false } = {}) {
  if (!Array.isArray(jobs)) return;
  S.jobs = jobs.slice();
  const now = Date.now();
  const seen = new Set();
  for (const j of jobs) { const id = j && recordJob(j, { fromState, now }); if (id) seen.add(id); }
  for (const id of Array.from(jobsMap.keys())) if (!seen.has(id)) { jobsMap.delete(id); toastJobs.delete(id); }
  renderJobs();
}
let jobsFrame = null;
function applyJobUpdate(job) {
  if (!job || typeof job !== "object") return;
  const id = recordJob(job);
  if (!id) return;
  const i = S.jobs.findIndex((j) => jobId(j) === id);
  if (job.status === "invalid_argument") { jobsMap.delete(id); if (i >= 0) S.jobs.splice(i, 1); }
  else if (i >= 0) S.jobs[i] = job;
  else S.jobs.push(job);
  jobsFrame ??= requestAnimationFrame(() => { jobsFrame = null; renderJobs(); });
}
// A job this tab started that wrote a table brings that table into view.
async function showJobResult(job) {
  const table = job?.result?.table || job?.table;
  if (!table || !launchedJobIds.has(jobId(job))) return;
  await fetchState();
  if (!launchedJobIds.has(jobId(job)) || !S.tables[table]) return;
  chatFocus = false;
  hoverOpen = false;
  const open = ws.panes.find((p) => p.kind === "table" && p.table === table);
  if (open) {
    open.as = shapes(table)[0];
    open.offset = 0;
    ws.focus = ws.panes.indexOf(open);
    drawPane(open);
    updateLayout({ resetHoverOnEnter: false });
    dockHost?.activate(String(open.id));
    markFocus();
  } else addPane({ kind: "table", table, as: shapes(table)[0] });
}
const jobToasts = createJobToasts({
  container: $("job-toasts"),
  hasViewSlug,
  onOpen(slug, table, jid, missingCol) {
    if (jid) dismissJob(jid);
    chatFocus = false;
    hoverOpen = false;
    const open = table && S.tables[table] ? ws.panes.find((p) => p.kind === "table" && p.table === table) : null;
    if (open && slug === "map") {
      open.as = shapes(table).find((x) => x.startsWith("map")) || open.as;
      ws.focus = ws.panes.indexOf(open);
      drawPane(open);
      updateLayout({ resetHoverOnEnter: false });
      dockHost?.activate(String(open.id));
      markFocus();
      saveWorkspace();
    } else if (open && missingCol) {
      ws.focus = ws.panes.indexOf(open);
      navigateFrom(open, "table", { table, missing: missingCol });
      updateLayout({ resetHoverOnEnter: false });
      dockHost?.activate(String(open.id));
      markFocus();
    } else if (open) {
      focusPane(ws.panes.indexOf(open));
    } else openTarget(slug || "table", table ? { table, missing: missingCol || undefined } : {});
  },
  onStop: (jid) => stopJob(jid),
  onDismiss: (jid) => dismissJob(jid),
});

const actionDialog = createActionDialog({
  dialogEl: shellModalEl,
  getTables: () => S.tables,
  getSecrets: () => S.secrets,
  setSecrets: (list) => { S.secrets = Array.isArray(list) ? list.slice() : []; },
  runSql: async (sql, params) => {
    const data = await apiJson("/api/sql", { method: "POST", body: params === undefined ? { sql } : { sql, params }, label: "SQL" });
    return { columns: data.columns || [], rows: data.rows || [] };
  },
  onJobStarted(data, action) {
    const jid = data?.job_id ? String(data.job_id) : "";
    if (jid) launchedJobIds.add(jid);
    if (jid && !jobsMap.has(jid) && data?.status !== "done") {
      applyJobUpdate({ id: jid, job_id: jid, action, status: "running", started_at: Date.now() / 1000 });
    }
  },
  onError(msg, action) { showNote("error", action ? `${action}: ${msg}` : msg); },
});
$("shell-actions-btn")?.addEventListener("click", () => openActionsPicker());
$("shell-secrets-btn").addEventListener("click", () => actionDialog.openSecretsDialog());

// ---------- global search ----------
$("global-search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("global-search-input").value.trim();
  openTarget("search", q ? { q, global: true } : {});
});

function restoreWorkspaceForCurrentProject() {
  const sessionSaved = readSessionWorkspace();
  const localSaved = sessionSaved === null ? readLocalWorkspace() : null;
  const saved = sessionSaved ?? localSaved;
  if (saved && Array.isArray(saved.panes)) {
    const savedIds = Array.isArray(saved.pane_ids) && saved.pane_ids.length === saved.panes.length ? saved.pane_ids : null;
    const restored = [];
    const usedIds = new Set();
    let droppedAny = false;
    let idMismatch = false;
    if (savedIds) {
      for (const raw of savedIds) {
        if (raw != null && /^\d+$/.test(String(raw))) {
          const n = Number(raw);
          if (n >= ws.nextId) ws.nextId = n + 1;
        }
      }
    }
    saved.panes.forEach((spec, i) => {
      if (!spec || (spec.kind === "table" && spec.table && !S.tables[spec.table])) {
        droppedAny = true;
        return;
      }
      const rawId = savedIds ? savedIds[i] : null;
      const numId = rawId != null && /^\d+$/.test(String(rawId)) ? Number(rawId) : null;
      let pane;
      if (numId != null && numId > 0 && !usedIds.has(numId)) {
        usedIds.add(numId);
        pane = { id: numId, ...specOf(spec) };
      } else {
        if (savedIds) idMismatch = true;
        while (usedIds.has(ws.nextId)) ws.nextId += 1;
        pane = newPane(spec);
        usedIds.add(pane.id);
      }
      restored.push(pane);
    });
    ws.panes = restored;
    ws.focus = Math.min(Math.max(0, Number(saved.focus) || 0), Math.max(0, restored.length - 1));
    return { saved, layout: !droppedAny && !idMismatch && saved.layout ? saved.layout : null };
  }
  ws.panes = [];
  ws.focus = 0;
  return { saved, layout: null };
}

// ---------- state & events ----------
async function fetchState({ jobsFromState = true } = {}) {
  const res = await fetch("/api/state");
  if (!res.ok) return null;
  const state = await res.json().catch(() => null);
  if (!state || typeof state !== "object") return null;
  const prevProjectKey = S.project_key;
  const nextProjectKey = typeof state.project_key === "string" ? state.project_key : "";
  const projectSwitched = Boolean(prevProjectKey && nextProjectKey && nextProjectKey !== prevProjectKey);
  if (projectSwitched) {
    for (const p of ws.panes) views.unmount(p);
    dockHost?.clear();
    ++selectTicket;
    ++projectGeneration;
    ws.panes = [];
    ws.focus = 0;
    shell.sel = null;
    chatFocus = false;
    hoverOpen = false;
    lastUpload = {};
    pendingTurnId = null;
    promptInput.value = "";
    pendingAttachments = [];
    chatAttachInput.value = "";
    renderChatAttachments();
    actionList = null;
    bookmarks = [];
    tableRowCounts.clear();
    launchedJobIds.clear();
    dismissedJobs.clear();
    toastJobs.clear();
    clearPreviewCache();
    for (const id of Array.from(chatPanel.turns.keys())) chatPanel.removeTurn(id);
  }
  S.tables = state.tables || {};
  shell.tables = S.tables;
  S.groups = state.groups || [];
  if (Array.isArray(state.actions)) S.actions = state.actions.slice();
  if (typeof state.project_key === "string") S.project_key = state.project_key;
  if (Array.isArray(state.secrets)) S.secrets = state.secrets.slice();
  S.files_count = Number(state.files_count ?? 0) || 0;
  S._loaded = true;
  if (Array.isArray(state.jobs)) syncJobs(state.jobs, { fromState: jobsFromState });
  for (const t of state.turns || []) if (t?.id) applyTurn(t);
  if (projectSwitched) {
    const { saved, layout } = restoreWorkspaceForCurrentProject();
    renderPanes({ save: false, layout });
    renderSelbar();
    renderSidebar();
    renderTabbar();
    loadBookmarks();
    if (saved?.sel?.table && S.tables[saved.sel.table]) {
      selectByKey(saved.sel.table, saved.sel.key).catch(() => false);
    }
    return state;
  }
  renderSidebar();
  renderTabbar();
  return state;
}
function changedTablesFromEvent(ev) {
  if (!ev || typeof ev !== "object") return null;
  if (typeof ev.table === "string" && ev.table) return [ev.table];
  if (Array.isArray(ev.tables_added)) return ["files", ...ev.tables_added.filter((x) => typeof x === "string" && x)];
  if (Array.isArray(ev.tables) && ev.tables.length) return ev.tables.filter((x) => typeof x === "string" && x);
  if (ev.source === "groups") return []; // source groups only, no table rows changed
  return null; // unknown/global change -> clear cached row counts
}

// Calls within 100 ms share one refresh, and every caller's promise settles when it has run.
let refreshPending = null;
let refreshChangedTables = undefined;
function mergeRefreshTables(changedTables) {
  if (refreshChangedTables === null) return;
  if (!Array.isArray(changedTables)) {
    refreshChangedTables = null;
    return;
  }
  if (!(refreshChangedTables instanceof Set)) refreshChangedTables = new Set();
  for (const t of changedTables) {
    if (typeof t === "string" && t) refreshChangedTables.add(t);
  }
}
function refreshData(changedTables = null) {
  mergeRefreshTables(changedTables);
  if (refreshPending) return refreshPending;
  refreshPending = new Promise((resolve) => {
    setTimeout(async () => {
      refreshPending = null;
      const merged = refreshChangedTables;
      refreshChangedTables = undefined;
      const mergedTables = merged instanceof Set ? Array.from(merged) : null;
      try {
        if (Array.isArray(mergedTables)) {
          for (const t of mergedTables) tableRowCounts.delete(t);
        } else {
          tableRowCounts.clear();
        }
        const prevProjectKey = S.project_key;
        await fetchState({ jobsFromState: false }).catch(() => null);
        const projectSwitched = Boolean(prevProjectKey && S.project_key && S.project_key !== prevProjectKey);
        const activeProjectKey = S.project_key;
        await loadLabels().catch(() => {});
        chatPanel.refresh?.();
        // Another tab or the chat may have rewritten the selected row (a merge or exclude): follow it to its current version.
        const cur = shell.sel;
        if (!projectSwitched && cur && S.tables[cur.table]) {
          const fresh = (await fetchRows(cur.table, { selection: rowKey(cur.table, cur.row), limit: 1 }).catch(() => null))?.rows?.[0];
          if (fresh && shell.sel === cur && S.project_key === activeProjectKey) {
            shell.sel = { table: cur.table, row: { ...cur.row, ...fresh } };
            const key = rowKey(cur.table, shell.sel.row);
            for (const p of ws.panes) if (p.kind === "table" && p.table === cur.table && p.view) p.view.state.selectedKey = key;
            saveWorkspace();
          }
        }
        for (const p of ws.panes) if (p.kind === "group") p.shown = null;
        refreshAll();
        renderSidebar();
        if (sidebarOpen) refreshSidebarCounts();
      } finally {
        resolve();
      }
    }, 100);
  });
  return refreshPending;
}

function connectEvents() {
  return new Promise((resolve) => {
    let settled = false, opened = false, es = null, retry = null;
    const settle = () => { if (!settled) { settled = true; resolve(); } };
    const parse = (e) => { try { return JSON.parse(e.data); } catch { return {}; } };
    const open = () => {
      es = new EventSource("/api/events");
      es.addEventListener("ready", () => {
        window.__marquisSseReady = true;
        settle();
        if (opened) refreshData();
        opened = true;
      });
      es.addEventListener("job_updated", (e) => applyJobUpdate(parse(e)));
      es.addEventListener("data_changed", (e) => {
        const ev = parse(e);
        if (ev?.reason === "bookmarks") loadBookmarks();
        else refreshData(changedTablesFromEvent(ev));
      });
      es.addEventListener("turn_updated", (e) => applyTurn(parse(e)));
      es.addEventListener("turn_event", (e) => chatPanel.addEvent(parse(e)));
      es.addEventListener("ui_command", (e) => applyUiCommand(parse(e)));
      es.onerror = () => {
        window.__marquisSseReady = false;
        settle();
        if (es?.readyState === EventSource.CLOSED && !retry) {
          es.close();
          retry = setTimeout(() => { retry = null; open(); }, 500);
        }
      };
    };
    open();
  });
}
window.addEventListener("online", () => refreshData());

// Test and agent hook: the live workspace of this tab.
window.marquis = {
  tabId: TAB_ID,
  workspace: () => ({ ...uiContext(), chatMode: computeChatMode(), hoverOpen, sidebarOpen }),
  openPanes: (panes, replace = true) => applyUiCommand({ tab_id: TAB_ID, command: "open_panes", args: { panes, replace } }),
  selectRow: (table, key) => selectByKey(table, key),
};

(async () => {
  try { sessionStorage.removeItem(LEGACY_WS_KEY); } catch {}
  try { chatCollapsed = localStorage.getItem(CHAT_KEY) === "1"; } catch {}
  sidebarOpen = (() => {
    try {
      const stored = localStorage.getItem(SIDEBAR_KEY);
      if (stored === "1") return true;
      if (stored === "0") return false;
    } catch {}
    return window.innerWidth >= 1500;
  })();
  await fetchState();
  await Promise.all([loadLabels().catch(() => {}), loadBookmarks()]);
  chatPanel.refresh?.();
  const sse = connectEvents();
  const { saved, layout } = restoreWorkspaceForCurrentProject();
  const hasSavedSel = Boolean(saved?.sel?.table && S.tables[saved.sel.table]);
  renderPanes({ save: !hasSavedSel, layout });
  renderSelbar();
  renderSidebar();
  if (sidebarOpen) {
    ensureActionsLoaded();
    refreshSidebarCounts();
  }
  if (hasSavedSel) {
    const selected = await selectByKey(saved.sel.table, saved.sel.key).catch(() => false);
    if (!selected) saveWorkspace();
  }
  await sse;
  window.__ready = true;
})();
