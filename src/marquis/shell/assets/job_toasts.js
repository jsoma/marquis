import { html, nothing, render } from "./lit-html.esm.js";

const ACTION_LABELS = {
  read_pages: "OCR pages",
  read_text: "Read text",
  transcribe: "Transcribe",
  classify: "Classify",
  extract_fields: "Extract fields",
  sample_frames: "Sample frames",
  detect_faces: "Detect faces",
  enrich: "Add column",
  find: "Find mentions",
  geocode: "Geocode addresses",
};
// Finished-job toasts clear themselves; the chat keeps the job card. Running and failed toasts stay.
const DONE_TOAST_MS = 5000;

function labelForAction(action) {
  const key = String(action || "job");
  return ACTION_LABELS[key] || key.replace(/[_-]+/g, " ");
}

export const jobId = (job) => String(job?.job_id || job?.id || "");

export function parseTsMs(val) {
  if (typeof val === "number" && Number.isFinite(val)) return val < 1e12 ? val * 1000 : val;
  if (typeof val === "string" && val.trim()) {
    const num = Number(val);
    if (Number.isFinite(num)) return num < 1e12 ? num * 1000 : num;
    return Date.parse(val);
  }
  return NaN;
}

function fmtElapsed(startedAt, finishedAt, nowMs) {
  const startMs = parseTsMs(startedAt);
  if (!Number.isFinite(startMs)) return "";
  const endMs = finishedAt != null ? parseTsMs(finishedAt) : nowMs;
  const whole = Math.max(0, Math.floor(((Number.isFinite(endMs) ? endMs : nowMs) - startMs) / 1000));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function fmtScope(files) {
  if (!Array.isArray(files) || !files.length) return "";
  return files.length === 1 ? files[0] : `${files.length} files`;
}

function unitNoun(action, phase) {
  const p = String(phase || "").toLowerCase();
  if (action === "read_pages" || action === "read_text" || p === "ocr" || p === "text") return "pages";
  if (action === "geocode" || action === "extract_fields" || action === "find") return "rows";
  if (action === "sample_frames" || action === "detect_faces") return "frames";
  if (action === "transcribe") return "files";
  return "items";
}

// Counts from a job record; finished jobs copy result counts to the top level, older records keep them in `result`.
export function jobCounts(job) {
  const p = job?.progress && typeof job.progress === "object" ? job.progress : {};
  const r = job?.result && typeof job.result === "object" ? job.result : {};
  const num = (v) => (v != null && Number.isFinite(Number(v)) ? Number(v) : null);
  const done = num(job?.done ?? p.done) ?? 0;
  const total = num(job?.total ?? p.total) ?? 0;
  return {
    done,
    total,
    pct: total > 0 ? Math.max(0, Math.min(100, Math.round((done / total) * 100))) : null,
    withResults: num(p.with_results),
    rows: num(job?.rows ?? r.rows),
    failed: num(job?.failed ?? r.failed),
    missing: Number(job?.missing ?? r.missing ?? 0) || 0,
    missingCol: job?.missing_col ?? r.missing_col,
  };
}

// Where a finished job's result opens: Map plots the output table; Table opens the source table the job added
// columns to. `table` is the table to open in `view`; `output` is the table the job wrote.
export function jobTarget(job, hasViewSlug) {
  const r = job?.result && typeof job.result === "object" ? job.result : {};
  const output = String(job?.table || r.table || "");
  const source = String(job?.open_table || r.open_table || output);
  const view = job?.open_view && hasViewSlug(job.open_view) ? String(job.open_view) : (source && hasViewSlug("table") ? "table" : "");
  return { view, table: view === "table" ? source : output, source, output };
}

function describeJob(job) {
  const status = String(job?.status || "running");
  const action = String(job?.action || "job");
  const { done, total, pct, withResults, rows, failed } = jobCounts(job);
  const noun = unitNoun(action, job?.phase || job?.progress?.phase);
  const text = (v) => (typeof v === "string" ? v.trim() : "");
  if (status === "running") {
    if (total > 0) {
      const found = withResults > 0 ? ` · ${withResults} found` : "";
      return { text: `${done} / ${total} ${noun} (${pct}%)${found}`, pct, determinate: true };
    }
    const label = text(job?.label) || text(job?.progress?.message) || (done > 0 ? `${done} ${noun} processed…` : "Working…");
    return { text: label, pct: null, determinate: false };
  }
  if (status === "done") {
    const parts = [];
    const msg = text(job?.message) || text(job?.result?.message);
    if (rows != null) parts.push(`${rows} ${rows === 1 ? "row" : "rows"}${job.table ? ` in ${job.table}` : ""}`);
    else if (job?.table) parts.push(`Ready: ${job.table}`);
    else if (done > 0) parts.push(`${done} ${noun}`);
    else if (!msg) parts.push("Done");
    if (failed > 0) parts.push(`${failed} failed`);
    if (msg) parts.push(msg);
    return { text: parts.join(" · "), pct: 100, determinate: true };
  }
  if (status === "stopped") {
    return { text: total > 0 ? `Stopped at ${done} / ${total} ${noun}` : "Stopped", pct: null, determinate: false };
  }
  return { text: String(job?.error || "Failed").trim().split("\n")[0], pct: null, determinate: false };
}

export function createJobToasts({ container, hasViewSlug, onOpen, onStop, onDismiss }) {
  let latestJobs = [];
  let tickTimer = null;
  let hovered = false;
  const stopping = new Set(); // job ids with a Stop request in flight
  const doneTimers = new Map(); // job id -> timer that dismisses its done toast

  // A done toast dismisses itself after DONE_TOAST_MS unless the pointer is over the stack.
  function scheduleDoneDismissal() {
    const shown = new Set(latestJobs.filter((j) => j?.status === "done").map(jobId));
    for (const [jid, timer] of doneTimers) {
      if (!shown.has(jid)) {
        clearTimeout(timer);
        doneTimers.delete(jid);
      }
    }
    if (hovered) return;
    for (const jid of shown) {
      if (doneTimers.has(jid)) continue;
      doneTimers.set(jid, setTimeout(() => {
        doneTimers.delete(jid);
        if (!hovered) onDismiss?.(jid);
      }, DONE_TOAST_MS));
    }
  }

  async function stop(jid) {
    stopping.add(jid);
    paint();
    try {
      await onStop?.(jid);
    } catch {
      stopping.delete(jid);
      paint();
    }
  }

  function toast(job, nowMs) {
    const id = jobId(job);
    const status = String(job.status || "running");
    const title = typeof job.title === "string" && job.title.trim() ? job.title.trim() : labelForAction(job.action);
    const scope = fmtScope(job.files);
    const info = describeJob(job);
    const elapsed = fmtElapsed(job.started_at, status === "running" ? null : job.finished_at, nowMs);
    let openBtn = nothing;
    let missingBtn = nothing;
    if (status === "done") {
      const { view, table, source } = jobTarget(job, hasViewSlug);
      const { rows, missing, missingCol } = jobCounts(job);
      // A job that produced no rows has nothing to open; its message says why.
      if (view && rows !== 0) {
        const label = view === "map" ? "Open Map" : `Open ${table || view}`;
        openBtn = html`<button type="button" class="job-open-btn" data-open-job-view=${view} data-open-job-table=${table}
          @click=${() => onOpen?.(view, table, id, "")}>${label}</button>`;
      }
      if (missing > 0 && missingCol && source && hasViewSlug("table")) {
        missingBtn = html`<button type="button" class="job-open-btn" data-open-job-view="table" data-open-job-table=${source}
          data-open-job-missing=${String(missingCol)} @click=${() => onOpen?.("table", source, id, String(missingCol))}>Show ${missing} missing</button>`;
      }
    }
    const ctrlBtn = status === "running"
      ? html`<button type="button" class="job-stop-btn" data-stop-job=${id} ?disabled=${stopping.has(id)} @click=${() => stop(id)}>${stopping.has(id) ? "Stopping…" : "Stop"}</button>`
      : html`<button type="button" class="job-dismiss-btn" data-dismiss-job=${id} aria-label="Dismiss job notice" @click=${() => onDismiss?.(id)}>×</button>`;
    const bar = status === "running"
      ? html`<div class="job-toast-track" role="progressbar" aria-valuemin="0" aria-valuemax="100"
          aria-valuenow=${info.determinate ? String(info.pct) : nothing}>
          <div class=${info.determinate ? "job-toast-fill" : "job-toast-fill is-indeterminate"} style=${info.determinate ? `width:${info.pct}%` : ""}></div>
        </div>`
      : nothing;
    return html`<div class="job-toast" data-job-id=${id} data-status=${status} data-action=${String(job.action || "")}>
      <div class="job-toast-head">
        <div class="job-toast-title-wrap">
          <span class="job-dot"></span>
          <strong class="job-toast-title">${title}</strong>
          ${scope ? html`<span class="job-toast-scope" title=${scope}>${scope}</span>` : nothing}
        </div>
        <div class="job-toast-actions">${openBtn}${missingBtn}${ctrlBtn}</div>
      </div>
      ${bar}
      <div class="job-toast-meta">
        <span class="job-toast-detail" title=${String(job.error || info.text)}>${info.text}</span>
        ${elapsed ? html`<span class="job-toast-elapsed">${elapsed}</span>` : nothing}
      </div>
    </div>`;
  }

  // Repaints every second while a job runs, so the elapsed clocks tick.
  function paint() {
    const nowMs = Date.now();
    const running = latestJobs.some((j) => j?.status === "running");
    render(latestJobs.map((job) => toast(job, nowMs)), container);
    container.hidden = !latestJobs.length;
    if (running && !tickTimer) tickTimer = setInterval(paint, 1000);
    else if (!running && tickTimer) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  }

  container.addEventListener("pointerenter", () => {
    hovered = true;
    for (const timer of doneTimers.values()) clearTimeout(timer);
    doneTimers.clear();
  });
  container.addEventListener("pointerleave", () => {
    hovered = false;
    scheduleDoneDismissal();
  });

  return {
    render(jobs) {
      latestJobs = Array.isArray(jobs) ? jobs : [];
      for (const jid of stopping) if (!latestJobs.some((j) => jobId(j) === jid && j.status === "running")) stopping.delete(jid);
      // Removing the last toast hides the stack without a pointerleave, so an empty stack is never hovered.
      if (!latestJobs.length) hovered = false;
      paint();
      scheduleDoneDismissal();
    },
  };
}
