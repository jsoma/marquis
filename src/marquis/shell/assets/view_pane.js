// Mounts the built-in table and search views in a pane. Each pane gets its own view instance and ctx; the
// pane's filter is the view's filter window, so a filter set here is the one the pane saves and chat sees.
import { html, noChange, nothing, render as litRender, svg } from "./lit-html.esm.js";
import { apiJson } from "./api.js";
import { SEARCH_FILTER_KEYS, cleanSearchFilter, fileUrl, fmtTime as formatDuration, normalizePaneFilter } from "./pane_helpers.js";
import "/laceleaf/ui/laceleaf-table.js";

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const peaksUrl = (ref) => (ref ? `/laceleaf/peaks/${encodeURIComponent(String(ref))}` : "");
const pageUrl = (ref, page = 1, dpi = 150) => {
  if (!ref) return "";
  const qs = new URLSearchParams();
  if (page != null && page !== "") qs.set("page", String(page));
  const d = typeof dpi === "object" && dpi !== null ? dpi.dpi : dpi;
  if (d != null && d !== "") qs.set("dpi", String(d));
  return `/laceleaf/page/${encodeURIComponent(String(ref))}?${qs}`;
};

const modules = new Map();
const loadModule = (kind) => {
  if (!modules.has(kind)) {
    modules.set(kind, import(`/views/${kind}.js`).then((mod) => {
      if (mod.css) {
        const style = Object.assign(document.createElement("style"), { textContent: mod.css });
        style.dataset.view = kind;
        document.head.append(style);
      }
      return mod;
    }));
  }
  return modules.get(kind);
};

// host: { tables(), jobs(), groups(), sql, save, upload, stopJob, refresh, openAction, onSelect(p, row),
//         onNavigate(p, slug, params), onChange(p) }
export function createViewHost(host) {
  // One render at a time per view: a render asked for while one runs waits and then draws the latest state, so a slow,
  // older fetch can never paint over a newer one. Preserve mount > data > ui priority so a UI redraw cannot downgrade
  // a queued data refresh.
  const REASON_RANK = { ui: 1, data: 2, mount: 3 };
  function render(p, reason) {
    const v = p.view;
    if (!v) return Promise.resolve();
    if (v.rendering) {
      if (!v.again || (REASON_RANK[reason] || 0) >= (REASON_RANK[v.again] || 0)) v.again = reason;
      return v.rendering;
    }
    // A failed pass (say the server rejected the view's filter) is shown as a notice, and the redraw the view queued
    // still runs, so it can put back the state that last loaded.
    const pass = (why) => renderOnce(p, why).catch((err) => { if (!err?.cancelled) host.onError?.(p, err); });
    v.rendering = (async () => {
      try {
        await pass(reason);
        while (v.again && p.view === v) {
          const next = v.again;
          v.again = null;
          await pass(next);
        }
      } finally {
        v.rendering = null;
      }
    })();
    return v.rendering;
  }

  async function renderOnce(p, reason) {
    const v = p.view;
    if (!v || !v.container.isConnected) return;
    const afterFns = [];
    const ctx = {
      slug: v.kind, rev: 1, reason, root: v.container, html, svg, nothing, noChange, esc,
      get tables() { return host.tables(); },
      get views() { return [{ slug: "table" }, { slug: "search" }]; },
      get jobs() { return host.jobs(); },
      get groups() { return host.groups(); },
      get params() { return v.params; },
      get state() { return v.state; },
      api: apiJson, upload: host.upload, fileUrl, peaksUrl, pageUrl, formatDuration,
      sql: host.sql, save: host.save, stopJob: host.stopJob,
      refresh: () => host.refresh(),
      redraw: () => render(p, "ui"),
      navigate: (slug, params = {}) => host.onNavigate(p, slug, params || {}),
      afterRender(fn) { if (typeof fn === "function") afterFns.push(fn); },
      action: (name, params = {}) => apiJson(`/api/actions/${encodeURIComponent(String(name))}`, { method: "POST", body: { params }, label: "Action" }),
      openAction: (name, prefills = {}, opts = {}) => host.openAction(name, prefills, opts),
      select(sel) { if (sel && typeof sel === "object") Object.assign(v.selection, sel); },
    };
    const tpl = await v.inst.render(ctx);
    if (p.view !== v || !v.container.isConnected) return;
    litRender(tpl ?? nothing, v.container);
    for (const fn of afterFns) fn(v.container);
    if (v.kind === "table") {
      const before = JSON.stringify(p.filter || {});
      p.filter = normalizePaneFilter(v.state.window, { includeSort: true });
      if (v.state.table && v.state.table !== p.table) p.table = v.state.table;
      if (JSON.stringify(p.filter) !== before) host.onChange(p);
    } else if (v.kind === "search") {
      const q = v.state.search?.query;
      const nextQ = q != null ? String(q).trim() || undefined : undefined;
      const nextExtra = cleanSearchFilter(v.state.search?.extra);
      if ((q !== undefined && nextQ !== p.q) || JSON.stringify(nextExtra) !== JSON.stringify(cleanSearchFilter(p.filter))) {
        if (q !== undefined) p.q = nextQ;
        p.filter = Object.keys(nextExtra).length ? nextExtra : undefined;
        host.onChange(p);
      }
    }
  }

  async function mount(p, container, kind) {
    const v = p.view;
    if (v && v.kind === kind && v.container === container && (kind !== "table" || v.state.table === p.table)) return render(p, "data");
    if (v && v.kind === kind && (kind !== "table" || v.state.table === p.table)) {
      v.container = container;
      return render(p, "mount");
    }
    unmount(p);
    const mod = await loadModule(kind);
    const inst = mod.createView();
    const norm = kind === "table" ? normalizePaneFilter(p, { kind: "table", includeSort: true }) : {};
    if (kind === "table") {
      p.filter = norm;
      delete p.q;
      delete p.missing;
    }
    let state = {};
    let params = {};
    if (kind === "table") {
      state = { table: p.table, window: { offset: 0, review: "all", ...normalizePaneFilter(norm, { includeSort: true }) } };
      if (norm.missing) params = { missing: norm.missing };
    } else if (kind === "search") {
      const q = typeof p.q === "string" ? p.q.trim() : "";
      const extra = cleanSearchFilter(p.filter);
      p.q = q || undefined;
      p.filter = Object.keys(extra).length ? extra : undefined;
      const fields = { q, ...Object.fromEntries(SEARCH_FILTER_KEYS.map((k) => [k, extra[k] || ""])) };
      state = { search: { query: q, fields, extra, selectedIdx: 0, offset: 0, hasMore: false, errorMsg: "", lastGlobalSeq: 0 } };
    }
    p.view = { kind, inst, container, state, params, selection: {} };
    // The table view's <laceleaf-table> reports a picked row with a bubbling `select` event.
    container.addEventListener("select", (e) => {
      const row = e.detail?.rows?.[0];
      if (kind === "table" && row && e.target?.id === "records-table") host.onSelect(p, row);
    });
    return render(p, "mount");
  }

  function unmount(p) {
    if (!p.view) return;
    try { p.view.inst.unmount?.(); } catch {}
    p.view = null;
  }

  return { mount, render, unmount };
}
