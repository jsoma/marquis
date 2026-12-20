// Dockview workspace host wrapping dockview-core@8.11.1.
// Keeps each panel as `<section class="pane" data-pane="${paneId}">` so panes.js and views/*.js work unchanged.
import { createDockview, themeLight } from "./vendor/dockview-core.esm.js";

const COMPONENT_NAME = "marquis-pane";
const MIN_GROUP_WIDTH = 100;

function notifyMediaResize(paneEl) {
  if (!paneEl || !paneEl.isConnected) return;
  let needWindowResize = false;
  for (const mapEl of paneEl.querySelectorAll("laceleaf-map")) {
    if (typeof mapEl._map?.resize === "function") {
      try { mapEl._map.resize(); } catch {}
    } else {
      needWindowResize = true;
    }
  }
  for (const playerEl of paneEl.querySelectorAll("laceleaf-player")) {
    if (typeof playerEl.redraw === "function") {
      try { playerEl.redraw(); } catch {}
    }
  }
  if (needWindowResize) {
    scheduleWindowResize();
  }
}

let resizeFrame = null;
function scheduleWindowResize() {
  if (resizeFrame !== null) return;
  resizeFrame = requestAnimationFrame(() => {
    resizeFrame = null;
    window.dispatchEvent(new Event("resize"));
  });
}

const mediaResizeFrames = new WeakMap();
function scheduleMediaResize(paneEl) {
  if (!paneEl) return;
  const prev = mediaResizeFrames.get(paneEl);
  if (prev) {
    cancelAnimationFrame(prev.f1);
    cancelAnimationFrame(prev.f2);
  }
  const entry = { f1: 0, f2: 0 };
  entry.f1 = requestAnimationFrame(() => {
    entry.f2 = requestAnimationFrame(() => {
      mediaResizeFrames.delete(paneEl);
      notifyMediaResize(paneEl);
    });
  });
  mediaResizeFrames.set(paneEl, entry);
}

function validateGridNode(node, panelSet, seenViews) {
  if (!node || typeof node !== "object") return false;
  if (node.type === "branch") {
    if (!Array.isArray(node.data) || node.data.length === 0) return false;
    return node.data.every((child) => validateGridNode(child, panelSet, seenViews));
  }
  if (node.type === "leaf") {
    const views = node.data?.views;
    if (!Array.isArray(views) || views.length === 0) return false;
    for (const viewId of views) {
      const id = String(viewId);
      if (!panelSet.has(id) || seenViews.has(id)) return false;
      seenViews.add(id);
    }
    return true;
  }
  return false;
}

function collectGridLeafViewIds(node, out, seen) {
  if (!node || typeof node !== "object") return;
  if (node.type === "branch" && Array.isArray(node.data)) {
    for (const child of node.data) collectGridLeafViewIds(child, out, seen);
    return;
  }
  if (node.type === "leaf" && Array.isArray(node.data?.views)) {
    for (const viewId of node.data.views) {
      const id = String(viewId);
      if (!seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
  }
}

function isValidLayoutForPanes(layout, panes) {
  if (!layout || typeof layout !== "object") return false;
  if (!Array.isArray(panes) || panes.length === 0) return false;
  const grid = layout.grid;
  if (!grid || typeof grid !== "object" || !grid.root || typeof grid.root !== "object") return false;
  if (!layout.panels || typeof layout.panels !== "object") return false;
  const layoutIds = Object.keys(layout.panels);
  if (layoutIds.length !== panes.length) return false;
  const layoutSet = new Set(layoutIds);
  for (const p of panes) {
    if (!layoutSet.has(String(p.id))) return false;
  }
  const seenViews = new Set();
  if (!validateGridNode(grid.root, layoutSet, seenViews)) return false;
  return seenViews.size === layoutSet.size;
}

function normalizeLayoutForRestore(layout) {
  const copy = structuredClone(layout);
  if (copy.panels && typeof copy.panels === "object") {
    for (const panel of Object.values(copy.panels)) {
      if (!panel || typeof panel !== "object") continue;
      panel.contentComponent = COMPONENT_NAME;
      if (panel.minimumWidth == null || panel.minimumWidth > MIN_GROUP_WIDTH) {
        panel.minimumWidth = MIN_GROUP_WIDTH;
      }
    }
  }
  return copy;
}

export function createDockHost(panesEl, {
  onPanelClose = () => {},
  onActiveChange = () => {},
  onLayoutChange = () => {},
} = {}) {
  let syncing = 0;
  let layoutSuppressGen = 0;
  let layoutSuppressed = false;
  let activeBuildPane = null;
  let lastW = 0;
  let lastH = 0;
  let wasHidden = false;
  let disposed = false;

  const paneElements = new Map();
  const pendingCloses = new Set();

  function withSync(fn) {
    syncing += 1;
    layoutSuppressed = true;
    try {
      return fn();
    } finally {
      syncing -= 1;
      // Dockview's onDidLayoutChange fires via an internal microtask buffer;
      // only release suppression after the outermost sync finishes and microtasks flush.
      if (syncing === 0) {
        const gen = ++layoutSuppressGen;
        queueMicrotask(() => {
          if (syncing === 0 && layoutSuppressGen === gen) {
            layoutSuppressed = false;
          }
        });
      }
    }
  }

  const dockApi = createDockview(panesEl, {
    theme: themeLight,
    defaultRenderer: "always",
    disableFloatingGroups: true,
    disableAutoResizing: true,
    createComponent({ id }) {
      const paneId = String(id);
      const section = document.createElement("section");
      section.className = "pane";
      section.dataset.pane = paneId;
      paneElements.set(paneId, section);

      const panelDisposables = [];
      return {
        element: section,
        init(params) {
          const panelApi = params?.api;
          if (panelApi) {
            if (typeof panelApi.onDidDimensionsChange === "function") {
              panelDisposables.push(panelApi.onDidDimensionsChange(() => scheduleMediaResize(section)));
            }
            if (typeof panelApi.onDidGroupChange === "function") {
              panelDisposables.push(panelApi.onDidGroupChange(() => scheduleMediaResize(section)));
            }
          }
          activeBuildPane?.(paneId, section, panelApi);
        },
        dispose() {
          for (const d of panelDisposables.splice(0)) {
            try { d?.dispose?.(); } catch {}
          }
          if (paneElements.get(paneId) === section) {
            paneElements.delete(paneId);
          }
        },
      };
    },
  });

  function applyLayout(w, h, force = false) {
    if (disposed) return false;
    const rw = Math.round(w);
    const rh = Math.round(h);
    if (rw <= 0 || rh <= 0) {
      wasHidden = true;
      return false;
    }
    if (!force && !wasHidden && rw === lastW && rh === lastH) return false;
    wasHidden = false;
    lastW = rw;
    lastH = rh;
    withSync(() => {
      dockApi.layout(rw, rh);
    });
    return true;
  }

  function relayout(force = false) {
    if (disposed) return false;
    const rect = panesEl.getBoundingClientRect();
    const w = rect.width || panesEl.clientWidth || 0;
    const h = rect.height || panesEl.clientHeight || 0;
    return applyLayout(w, h, force);
  }

  const resizeObserver = new ResizeObserver((entries) => {
    const entry = entries[entries.length - 1];
    const cr = entry?.contentRect;
    const w = cr ? cr.width : panesEl.clientWidth;
    const h = cr ? cr.height : panesEl.clientHeight;
    applyLayout(w, h, false);
  });
  resizeObserver.observe(panesEl);

  const eventDisposables = [
    dockApi.onDidRemovePanel((panel) => {
      if (syncing > 0 || disposed) return;
      const paneId = panel?.id != null ? String(panel.id) : null;
      if (!paneId) return;
      pendingCloses.add(paneId);
      // Defer until Dockview finishes panel dispose, empty group removal, and fallback activation.
      queueMicrotask(() => {
        pendingCloses.delete(paneId);
        if (!disposed) onPanelClose(paneId);
      });
    }),
    dockApi.onDidActivePanelChange((ev) => {
      if (syncing > 0 || disposed) return;
      const panel = ev && typeof ev === "object" && "panel" in ev ? ev.panel : ev;
      const paneId = panel?.id != null ? String(panel.id) : null;
      if (paneId) onActiveChange(paneId);
    }),
    dockApi.onDidLayoutChange(() => {
      if (syncing > 0 || layoutSuppressed || pendingCloses.size > 0 || disposed) return;
      onLayoutChange();
    }),
  ];

  function addPanesLeftToRight(panes, focusIndex) {
    const wantedIds = new Set(panes.map((p) => String(p.id)));
    for (const panel of dockApi.panels.slice()) {
      if (!wantedIds.has(String(panel.id))) {
        dockApi.removePanel(panel);
      }
    }
    for (let i = 0; i < panes.length; i += 1) {
      const p = panes[i];
      const id = String(p.id);
      const title = p.title || id;
      const existing = dockApi.getPanel(id);
      if (existing) {
        if (existing.title !== title) existing.api.setTitle(title);
        continue;
      }
      let position;
      if (i > 0) {
        const prevId = String(panes[i - 1].id);
        if (dockApi.getPanel(prevId)) {
          position = { referencePanel: prevId, direction: "right" };
        }
      }
      if (!position && dockApi.panels.length > 0) {
        position = { referencePanel: dockApi.panels[dockApi.panels.length - 1].id, direction: "right" };
      }
      dockApi.addPanel({
        id,
        component: COMPONENT_NAME,
        title,
        minimumWidth: MIN_GROUP_WIDTH,
        inactive: i !== focusIndex,
        ...(position ? { position } : {}),
      });
    }
    if (focusIndex >= 0 && focusIndex < panes.length) {
      dockApi.getPanel(String(panes[focusIndex].id))?.api.setActive();
    }
  }

  function sync(panes, { focusIndex = 0, layout = null, onBuildPane = null } = {}) {
    if (disposed) return;
    const list = Array.isArray(panes) ? panes : [];
    const prevBuild = activeBuildPane;
    activeBuildPane = onBuildPane;
    try {
      withSync(() => {
        if (list.length === 0) {
          if (dockApi.panels.length > 0) dockApi.clear();
          return;
        }
        relayout(false);
        let restoredFromLayout = false;
        if (isValidLayoutForPanes(layout, list)) {
          try {
            dockApi.fromJSON(normalizeLayoutForRestore(layout));
            restoredFromLayout = dockApi.panels.length === list.length
              && list.every((p) => Boolean(dockApi.getPanel(String(p.id))));
          } catch {
            restoredFromLayout = false;
          }
          if (!restoredFromLayout) {
            try { dockApi.clear(); } catch {}
          }
        }
        if (restoredFromLayout) {
          for (const p of list) {
            const panel = dockApi.getPanel(String(p.id));
            if (panel && p.title && panel.title !== p.title) {
              panel.api.setTitle(p.title);
            }
          }
          if (focusIndex >= 0 && focusIndex < list.length) {
            dockApi.getPanel(String(list[focusIndex].id))?.api.setActive();
          }
          relayout(true);
        } else {
          addPanesLeftToRight(list, focusIndex);
          relayout(false);
        }
      });
    } finally {
      activeBuildPane = prevBuild;
    }
  }

  function activate(paneId) {
    if (disposed) return;
    const panel = dockApi.getPanel(String(paneId));
    if (!panel) return;
    withSync(() => {
      panel.api.setActive();
    });
  }

  function setTitle(paneId, title) {
    if (disposed) return;
    const panel = dockApi.getPanel(String(paneId));
    if (!panel) return;
    const next = String(title || "");
    if (panel.title === next) return;
    withSync(() => {
      panel.api.setTitle(next);
    });
  }

  function toLayoutJSON() {
    if (disposed || dockApi.panels.length === 0) return null;
    if (dockApi.width <= 0 || dockApi.height <= 0) return null;
    try {
      const json = dockApi.toJSON();
      if (!json || !json.grid || !json.panels || Object.keys(json.panels).length === 0) return null;
      return json;
    } catch {
      return null;
    }
  }

  function clear() {
    if (disposed) return;
    withSync(() => {
      if (dockApi.panels.length > 0) dockApi.clear();
    });
    for (const el of panesEl.querySelectorAll('[aria-live], [role="status"]')) {
      el.textContent = "";
    }
  }

  function getPanelOrder() {
    if (disposed) return [];
    const seen = new Set();
    const order = [];
    try {
      const json = dockApi.toJSON();
      if (json?.grid?.root) {
        collectGridLeafViewIds(json.grid.root, order, seen);
      }
    } catch {}
    for (const group of dockApi.groups) {
      for (const panel of group.panels || []) {
        const id = String(panel.id);
        if (!seen.has(id)) {
          seen.add(id);
          order.push(id);
        }
      }
    }
    for (const panel of dockApi.panels) {
      const id = String(panel.id);
      if (!seen.has(id)) {
        seen.add(id);
        order.push(id);
      }
    }
    return order;
  }

  function getActivePanelId() {
    if (disposed) return null;
    const active = dockApi.activePanel;
    return active?.id != null ? String(active.id) : null;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    resizeObserver.disconnect();
    for (const d of eventDisposables.splice(0)) {
      try { d?.dispose?.(); } catch {}
    }
    paneElements.clear();
    try { dockApi.dispose(); } catch {}
  }

  return {
    sync,
    activate,
    setTitle,
    toLayoutJSON,
    relayout,
    clear,
    getPanelOrder,
    getActivePanelId,
    dispose,
  };
}
