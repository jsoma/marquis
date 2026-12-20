import { pyToJs } from "/laceleaf/ui/index.js";

export const title = "Search";

export const css = `
  #search-view { height: 100cqh; }
  #search-view > .v-split { flex: 1 1 0; min-height: 0; align-items: stretch; grid-auto-rows: minmax(0, 1fr); }
  #search-view > .v-split > * { min-width: 0; min-height: 0; }
  #search-view > .v-split > :last-child { overflow: auto; }
  #search-results { flex: 1 1 0; min-height: 120px; overflow: hidden; }
  #search-results .tabulator-cell .cell-clamp { display: block; -webkit-line-clamp: unset; white-space: normal; overflow: visible; overflow-wrap: break-word; }
  @media (max-width: 1320px) {
    .shell:not(.chat-collapsed) #search-view { height: auto; min-height: 100cqh; }
    .shell:not(.chat-collapsed) #search-view > .v-split { flex: none; grid-auto-rows: auto; }
    .shell:not(.chat-collapsed) #search-results { flex: none; height: clamp(180px, 48cqh, 420px); }
  }
  @media (max-width: 960px) {
    #search-view { height: auto; min-height: 100cqh; }
    #search-view > .v-split { flex: none; grid-auto-rows: auto; }
    #search-results { flex: none; height: clamp(180px, 48cqh, 420px); }
  }
  .search-hit-quote { margin: 8px 0 0; font-size: 13px; color: var(--shell-muted); }
  /* A media hit gets a wider preview; video stacks above the timeline at the pane's width. */
  @media (min-width: 1321px) { .v-split:has(#search-media-box:not([hidden])) { grid-template-columns: minmax(0, 1fr) minmax(300px, 45%); } }
  @media (min-width: 961px) and (max-width: 1320px) {
    .shell.chat-collapsed .v-split:has(#search-media-box:not([hidden])) { grid-template-columns: minmax(0, 1fr) minmax(300px, 45%); }
  }
`;

const isTranscriptHit = (h) => Boolean(h && (h.kind === "transcript" || h.kind === "transcripts" || (!h.surface && h.t0 != null && h.t1 != null)));
const hitUnitRef = (hit) => hit?.file_unit_ref || hit?.cite?.[0]?.unit_ref || hit?.input_unit_ref || null;
const SEARCH_PAGE_SIZE = 100;

// Boxes of the words a hit matched, found by walking the hit's words through its text in order. OCR that returns
// only line boxes gets the boxes of the matched lines. Null when nothing lines up with a match, so the caller shows
// the hit's own citation.
function matchedWordBoxes(hit) {
  const text = typeof hit?.text === "string" ? hit.text : "";
  const words = Array.isArray(hit?.words) && hit.words.length ? hit.words : Array.isArray(hit?.lines) ? hit.lines : [];
  // laceleaf counts match_spans in code points, as Python does.
  const spans = (Array.isArray(hit?.match_spans) ? hit.match_spans : [])
    .map((m) => [pyToJs(text, m.start), pyToJs(text, m.end)]);
  if (!text || !words.length || !spans.length) return null;
  const boxes = [];
  let cursor = 0;
  for (const w of words) {
    const wt = typeof w?.text === "string" ? w.text : "";
    const at = wt ? text.indexOf(wt, cursor) : -1;
    if (at < 0) continue;
    cursor = at + wt.length;
    if (spans.some(([a, z]) => at < z && cursor > a)) boxes.push({ x0: w.x0, y0: w.y0, x1: w.x1, y1: w.y1 });
  }
  return boxes.length ? boxes : null;
}
// A search across several relations returns hits without word boxes; the matched words come from the page's own text.
async function pageWords(hit) {
  const ref = hit.surface?.unit_ref;
  if (!ref) return null;
  const page = hit.file_kind === "image" ? null : hit.surface.page ?? hit.page ?? null;
  const res = await fetch(`/laceleaf/page-text/${encodeURIComponent(ref)}${page != null ? `?page=${encodeURIComponent(page)}` : ""}`);
  if (!res.ok) return null;
  const data = await res.json();
  return Array.isArray(data?.words) && data.words.length ? data.words : null;
}
// Filter fields, each sent as the /api/search parameter of the same name.
const FILTERS = ["kind", "file", "table", "col", "val"];
const resetFields = (q) => ({ q, ...Object.fromEntries(FILTERS.map((name) => [name, ""])) });

export function createView() {
  let memo = {}, hits = [], fileNames = [], fileQuery = "", filePage = 0, moreFiles = false, autoPlayNext = false, lastHitKey = "";

  // Only a newer search or leaving the view supersedes a submission. Typing also redraws.
  let searchSeq = 0;

  function unmount() {
    searchSeq++;
    hits = [];
    autoPlayNext = false;
    lastHitKey = "";
  }

  async function render(ctx) {
    if (ctx.reason === "mount") lastHitKey = "";
    const loadNames = async (q, offset) => {
      fileQuery = q;
      filePage = offset;
      const result = "files" in ctx.tables ? (await ctx.sql(
        "SELECT file FROM files WHERE error IS NULL AND contains(lower(file),lower(?)) ORDER BY file LIMIT 101 OFFSET ?",
        [q, offset])).rows : [];
      if (fileQuery !== q || filePage !== offset) return;
      fileNames = result.slice(0,100).map(r=>r.file);
      moreFiles = result.length > 100;
    };
    if (ctx.reason !== "ui") await loadNames(fileQuery, filePage);

    const userTables = Object.entries(ctx.tables)
      .filter(([, meta]) => meta?.role === "table")
      .map(([name]) => name);

    const search = ctx.state.search ??= { query: "", fields: resetFields(""), extra: {}, selectedIdx: 0, offset: 0, hasMore: false, errorMsg: "", lastGlobalSeq: 0 };

    const executeSearch = async (q, extra = {}, { offset = 0, keepSelection = false } = {}) => {
      const seq = ++searchSeq;
      search.query = q;
      search.extra = { ...extra };
      search.offset = offset;
      search.hasMore = false;
      search.errorMsg = "";
      if (!keepSelection) {
        search.selectedIdx = 0;
        lastHitKey = "";
      }
      hits = [];
      if (!q) return true;
      const qs = new URLSearchParams({ q, limit: String(SEARCH_PAGE_SIZE), offset: String(offset) });
      for (const [param, val] of Object.entries(extra)) {
        const clean = String(val || "").trim();
        if (clean) qs.set(param, clean);
      }
      try {
        const data = await ctx.api(`/api/search?${qs}`, { label: "Search" });
        if (seq !== searchSeq) return false;
        search.hasMore = data.has_more;
        hits = Array.isArray(data.hits) ? data.hits : [];
        if (keepSelection && search.selectedIdx >= hits.length) {
          search.selectedIdx = Math.max(0, hits.length - 1);
        }
      } catch (err) {
        if (seq !== searchSeq) return false;
        search.errorMsg = err instanceof Error ? err.message : String(err);
      }
      return true;
    };

    // A top-bar search always runs, even when it repeats the query; a ?q= link runs only when the query is new.
    let incomingQ = null;
    const pendingGlobal = ctx.state.pendingGlobalSearch;
    if (pendingGlobal && typeof pendingGlobal === "object" && Number(pendingGlobal.seq) > Number(search.lastGlobalSeq || 0)) {
      search.lastGlobalSeq = Number(pendingGlobal.seq);
      delete ctx.state.pendingGlobalSearch;
      incomingQ = String(pendingGlobal.q || "").trim();
    } else if (typeof ctx.params.q === "string") {
      const q = ctx.params.q.trim();
      if (q && q !== search.query) incomingQ = q;
    }
    delete ctx.params.q;
    delete ctx.state.q;
    const freshQuery = incomingQ != null;
    if (freshQuery) {
      search.fields = resetFields(incomingQ);
      if (!await executeSearch(incomingQ)) return ctx.noChange;
    }

    if (ctx.reason === "mount" && search.query && !hits.length && !freshQuery) {
      if (!await executeSearch(search.query, search.extra, {offset:search.offset, keepSelection:true})) return ctx.noChange;
    }
    const { selectedIdx, errorMsg } = search;
    const activeHit = hits[selectedIdx] || null;
    const hitIsMedia = isTranscriptHit(activeHit);
    const mediaRef = hitIsMedia ? hitUnitRef(activeHit) : null;

    if (!activeHit) {
      ctx.select({ selected_file: null, page: null, passage: null });
    } else if (hitIsMedia) {
      ctx.select({ selected_file: activeHit.file ?? null, page: null, passage: activeHit.snippet ?? activeHit.text ?? null });
    } else {
      ctx.select({ selected_file: activeHit.file ?? null, page: activeHit.surface?.page ?? activeHit.page ?? null, passage: activeHit.snippet ?? null });
    }

    // Same config while the hits are unchanged, so a keystroke redraw does not rebuild the results table.
    if (memo.hits !== hits) {
      const tableRows = hits.map((h, i) => ({
        _k: String(i),
        file: h.file ?? "",
        loc: isTranscriptHit(h) ? `${ctx.formatDuration(h.t0)}–${ctx.formatDuration(h.t1)}` : `p.${h.surface?.page ?? h.page ?? 1}`,
        snippet: h.snippet ?? h.text ?? "",
      }));
      memo = {
        hits,
        tableConfig: {
          keyCol: "_k",
          height: "100%",
          layout: "fitColumns",
          columns: [
            { key: "file", label: "File", width: 160, minWidth: 96, sortable: false, resizable: false },
            { key: "loc", label: "Location", width: 88, minWidth: 64, sortable: false, resizable: false },
            { key: "snippet", label: "Match", minWidth: 120, widthGrow: 1, variableHeight: true, sortable: false, resizable: false },
          ],
          rows: tableRows,
          emptyMessage: "No results to display.",
          resetScrollTop: true,
        },
      };
    }
    const { tableConfig } = memo;

    // Two queries can pick the same passage; their match spans tell them apart, so each gets its own highlights.
    const hitKey = activeHit ? `${selectedIdx}:${activeHit.file}:${activeHit.page ?? activeHit.t0 ?? ""}:${activeHit.snippet ?? ""}:${JSON.stringify(activeHit.match_spans ?? [])}` : "";
    const shouldPlay = autoPlayNext;
    autoPlayNext = false;

    ctx.afterRender((root) => {
      const tableEl = root.querySelector("#search-results");
      if (tableEl) {
        if (hits[selectedIdx]) {
          tableEl.select([String(selectedIdx)]);
          tableEl.current = String(selectedIdx);
        } else {
          tableEl.select([]);
          tableEl.current = null;
        }
      }
      if (hitKey === lastHitKey && !shouldPlay) return;
      lastHitKey = hitKey;
      const viewer = root.querySelector("#search-viewer");
      const player = root.querySelector("#search-player");
      if (!activeHit) {
        if (viewer) { viewer.src = null; viewer.note = ""; }
        player?.pause?.();
        return;
      }
      if (hitIsMedia) {
        if (mediaRef && player) {
          const t0 = Number(activeHit.t0), t1 = Number(activeHit.t1);
          if (shouldPlay && Number.isFinite(t0) && Number.isFinite(t1)) player.playRange(t0, t1);
          else if (Number.isFinite(t0)) player.seek(t0);
        }
        return;
      }
      player?.pause?.();
      if (viewer) {
        const wordBoxes = activeHit.surface ? matchedWordBoxes(activeHit) : null;
        const needsWords = !wordBoxes && activeHit.surface && activeHit.match_spans?.length && !activeHit.words?.length && !activeHit.lines?.length;
        if (wordBoxes) {
          viewer.show({ surface: activeHit.surface, highlights: wordBoxes });
        } else if (needsWords) {
          // Show the page at once, then the matched words when they arrive, unless another hit was chosen meanwhile.
          viewer.show({ surface: activeHit.surface, highlights: [] });
          const key = hitKey;
          pageWords(activeHit).then((words) => {
            if (key !== lastHitKey) return;
            const boxes = words && matchedWordBoxes({ ...activeHit, words });
            viewer.show(boxes ? { surface: activeHit.surface, highlights: boxes } : activeHit);
          }, () => { if (key === lastHitKey) viewer.show(activeHit); });
        } else if (activeHit.surface || activeHit.cite) {
          viewer.show(activeHit);
        } else {
          const ref = hitUnitRef(activeHit);
          if (ref) viewer.src = ctx.pageUrl(ref, activeHit.file_kind === "image" ? null : activeHit.page ?? 1, 150);
          else viewer.show(activeHit);
        }
      }
    });

    const { fields } = search;
    const hasActiveFilters = FILTERS.some((name) => String(fields[name] || "").trim());

    // Every field carries a `name`; the form keeps fields in step with what the user typed or picked.
    const onFieldEdit = (e) => {
      if (!(e.target?.name in fields)) return;
      fields[e.target.name] = e.target.value;
      ctx.redraw();
    };

    const searchAndNavigate = async (q, extra) => {
      if (!await executeSearch(q, extra)) return;
      if (!ctx.root.isConnected) return;
      await ctx.navigate("search", q ? { q } : {});
    };

    const onClearFilters = () => {
      const q = String(fields.q ?? search.query ?? "").trim();
      search.fields = resetFields(q);
      return searchAndNavigate(q);
    };

    const onSearch = (e) => {
      e.preventDefault();
      fields.q = String(fields.q || "").trim();
      const extra = {};
      for (const name of FILTERS) {
        const v = String(fields[name] || "").trim();
        if (v) extra[name] = v;
      }
      return searchAndNavigate(fields.q, extra);
    };

    const turnPage = async delta => {
      const current = await executeSearch(search.query, search.extra, {
        offset: Math.max(0, search.offset + delta * SEARCH_PAGE_SIZE),
      });
      if (current && ctx.root.isConnected) await ctx.redraw();
    };

    const onOpenInBrowse = () => {
      if (!activeHit) return;
      ctx.navigate(
        "browse",
        hitIsMedia
          ? { file: activeHit.file, unit_ref: hitUnitRef(activeHit), t0: activeHit.t0, t1: activeHit.t1 }
          : { file: activeHit.file, unit_ref: hitUnitRef(activeHit), page: activeHit.surface?.page ?? activeHit.page ?? 1 },
      );
    };

    return ctx.html`
      <div id="search-view" class="v-stack">
        <form id="search-form" class="v-card v-bar" @submit=${onSearch}
          @input=${onFieldEdit}
          @change=${onFieldEdit}>
          <div class="v-bar" style="width:100%">
            <input id="search-q" name="q" class="v-input" style="flex:1" type="search" placeholder="Search across your files…" .value=${fields.q}>
            <button class="v-btn primary" type="submit">Search</button>
          </div>
          <select id="search-kind" name="kind" class="v-input" aria-label="Content type" .value=${fields.kind}>
            <option value="">All types</option>
            <option value="pages">Pages</option>
            <option value="transcripts">Transcripts</option>
          </select>
          ${moreFiles || fileQuery || filePage ? ctx.html`
            <input type="search" class="v-input" placeholder="Find a file" .value=${fileQuery}
              @input=${async e=>{e.stopPropagation();await loadNames(e.target.value,0);ctx.redraw();}}>
            <button type="button" class="v-btn" ?disabled=${!filePage} @click=${async()=>{await loadNames(fileQuery,filePage-100);ctx.redraw()}}>Previous files</button>
            <button type="button" class="v-btn" ?disabled=${!moreFiles} @click=${async()=>{await loadNames(fileQuery,filePage+100);ctx.redraw()}}>Next files</button>
          ` : ctx.nothing}
          <select id="search-file" name="file" class="v-input" aria-label="Filter by file">
            <option value="" .selected=${!fields.file}>All files</option>
            ${(fields.file && !fileNames.includes(fields.file) ? [...fileNames, fields.file] : fileNames).map((f) => ctx.html`<option value=${f} .selected=${f === fields.file}>${f}</option>`)}
          </select>
          <select id="search-table" name="table" class="v-input" aria-label="Filter by table">
            <option value="" .selected=${!fields.table}>Any table</option>
            ${userTables.map((t) => ctx.html`<option value=${t} .selected=${t === fields.table}>${t}</option>`)}
          </select>
          <input id="search-col" name="col" class="v-input" style="width:110px" type="text" placeholder="Column" .value=${fields.col}>
          <input id="search-val" name="val" class="v-input" style="width:110px" type="text" placeholder="Value" .value=${fields.val}>
          <button id="search-clear-filters" class="v-btn" type="button" ?hidden=${!hasActiveFilters} @click=${onClearFilters}>Clear filters</button>
        </form>
        <div id="search-error" class="v-banner" ?hidden=${!errorMsg}>${errorMsg}</div>
        <div class="v-muted" role="status" ?hidden=${!!errorMsg}>
          ${search.query
            ? `${search.offset ? (search.offset+1)+"–" : ""}${search.offset+hits.length}${search.hasMore ? "+" : ""} ${hits.length === 1 && !search.hasMore ? "match" : "matches"} for “${search.query}”`
            : "Enter a keyword to search across your files."}
        </div>
        <div class="v-split">
          <div class="v-stack">
            <laceleaf-table id="search-results" key="_k" selectable
              .config=${tableConfig}
              @select=${(e) => { if (!e.detail?.keys?.length) return; search.selectedIdx = Number(e.detail.keys[0]); autoPlayNext = true; ctx.redraw(); }}>
            </laceleaf-table>
            <button class="v-btn" type="button" ?hidden=${!search.offset} @click=${()=>turnPage(-1)}>Previous matches</button>
            <button id="search-load-more-btn" type="button" class="v-btn" ?hidden=${!search.hasMore} @click=${()=>turnPage(1)}>
              Next matches
            </button>
          </div>
          <div class="v-card">
            <div class="v-bar" style="justify-content:flex-end;margin-bottom:8px" ?hidden=${!activeHit}>
              <button id="search-open-browse-btn" type="button" class="v-btn" ?hidden=${!activeHit} @click=${onOpenInBrowse}>
                Open in Browse
              </button>
            </div>
            <laceleaf-page-viewer id="search-viewer" prefix="/laceleaf" ?hidden=${hitIsMedia}></laceleaf-page-viewer>
            <div id="search-media-box" ?hidden=${!hitIsMedia}>
              <laceleaf-player id="search-player" stacked
                ?audio=${hitIsMedia && activeHit.file_kind === "audio"}
                .src=${mediaRef ? ctx.fileUrl(mediaRef) : null}
                peaks-src=${mediaRef && activeHit.has_audio !== false ? ctx.peaksUrl(mediaRef) : ctx.nothing}>
              </laceleaf-player>
              <p id="search-hit-quote" class="search-hit-quote">${hitIsMedia ? (activeHit?.snippet ?? activeHit?.text ?? "") : ""}</p>
            </div>
          </div>
        </div>
      </div>`;
  }
  return { unmount, render };
}
