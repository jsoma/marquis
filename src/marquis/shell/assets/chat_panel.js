// The chat panel: every prompt in order with its live activity (thinking summaries, tool calls, the jobs it started,
// key requests) and its Markdown reply. Turn events arrive as {turn_id, seq, ts, kind, payload}, both over SSE
// (`turn_event`) and in `turn.events` from the server, so a reload replays the same timeline.
import { html, nothing, render } from "./lit-html.esm.js";
import { marked } from "./vendor/marked.esm.js";
import DOMPurify from "./vendor/purify.esm.js";
import { jobCounts, jobId, jobTarget } from "./job_toasts.js";
import { canonicalSpec } from "./pane_helpers.js";
import { isMapPreviewPane, isValidPreview, previewMapCardKey, renderPreviewCards } from "./preview_cards.js";

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    const href = node.getAttribute("href") || "";
    if (/^https?:/i.test(href)) {
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer");
    } else if (href.startsWith("#")) {
      node.classList.add("reply-deep-link");
    }
  }
});

const markdown = (text) => DOMPurify.sanitize(marked.parse(String(text || ""), { breaks: true, gfm: true }));

const short = (value, max = 120) => {
  let text;
  try {
    text = typeof value === "string" ? value : JSON.stringify(value);
  } catch {
    text = String(value);
  }
  text = String(text ?? "");
  return text.length > max ? `${text.slice(0, max)}…` : text;
};

const pretty = (value) => {
  try {
    return typeof value === "string" ? value : JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
};

function collectPreviews(turn, evs) {
  const raw = [
    ...(Array.isArray(turn.previews) ? turn.previews.filter((x) => x && typeof x === "object").map((x) => ({
      seq: x.seq ?? null, payload: x.payload && typeof x.payload === "object" ? x.payload : x,
    })) : []),
    ...evs.filter((ev) => ev.kind === "preview" && ev.payload && typeof ev.payload === "object")
      .map((ev) => ({ seq: ev.seq ?? null, payload: ev.payload })),
  ];
  const seenSeq = new Set(), seenCanon = new Set(), out = [];
  for (const { seq, payload } of raw) {
    const seqKey = seq != null ? String(seq) : null;
    const paneObj = payload.pane && typeof payload.pane === "object" ? payload.pane : payload;
    let canon = "";
    try { canon = canonicalSpec(paneObj); } catch { canon = String(paneObj); }
    if ((seqKey !== null && seenSeq.has(seqKey)) || (canon && seenCanon.has(canon))) continue;
    if (seqKey !== null) seenSeq.add(seqKey);
    if (canon) seenCanon.add(canon);
    out.push(payload);
  }
  return out;
}

// A turn's latest question, its id, and the answer to it if one was given.
function lastQuestion(turnId, evs) {
  const question = evs.filter((ev) => ev.kind === "user_question").at(-1);
  if (!question) return null;
  const qid = String(question.payload?.question_id || turnId);
  const answer = evs.filter((ev) => ev.kind === "user_answer" && String(ev.payload?.question_id || "") === qid).at(-1)?.payload;
  return { question, qid, answer };
}

// A pending job's planned settings as "key: value" pairs, empty values skipped.
const settingsSummary = (params) => {
  if (!params || typeof params !== "object") return [];
  const out = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    if (Array.isArray(value) && !value.length) continue;
    if (typeof value === "object" && !Array.isArray(value) && !Object.keys(value).length) continue;
    const text = Array.isArray(value)
      ? value.map((v) => (v !== null && typeof v === "object" ? short(v, 40) : String(v))).join(", ")
      : short(value, 40);
    out.push({ key, value: short(text, 40) });
  }
  return out;
};

export function createChatPanel({
  container, hasViewSlug, onNavigate, onStopJob, onStartJob, onOpenAction, onOpenSecrets, onRetry, onAnswer,
  getState, onOpenSide, onOpenTab, isBookmarked, onToggleBookmark,
}) {
  const turns = new Map(); // id -> turn
  const events = new Map(); // turn id -> Map(seq -> event)
  const notes = []; // messages not tied to a turn: {id, kind, text, chips, ts}
  let jobs = [];
  const launching = new Set(); // turn ids with a retry request in flight
  const pendingBusy = new Set(); // pending job ids with a Run now / Change / Cancel request in flight
  const pendingNotes = new Map(); // pending job id -> why the last Run now / Change / Cancel did nothing
  let frame = null;
  let stickToBottom = true;

  container.addEventListener("scroll", () => {
    stickToBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
  });

  const schedule = () => {
    frame ??= requestAnimationFrame(() => {
      frame = null;
      paint();
    });
  };

  // Runs one request per key at a time; the buttons it drives read `busy.has(key)` to disable themselves.
  async function withBusy(busy, key, fn) {
    if (busy.has(key)) return;
    busy.add(key);
    schedule();
    try {
      await fn();
    } finally {
      busy.delete(key);
      schedule();
    }
  }

  function upsertTurn(turn) {
    const id = String(turn?.id || turn?.turn_id || "");
    if (!id) return;
    turns.set(id, { ...(turns.get(id) || {}), ...turn, id });
    if (Array.isArray(turn.events)) for (const ev of turn.events) addEvent({ ...ev, turn_id: id }, { quiet: true });
    schedule();
  }

  function addEvent(ev, { quiet = false } = {}) {
    const id = String(ev?.turn_id || "");
    if (!id) return;
    const list = events.get(id) || new Map();
    list.set(Number(ev.seq ?? list.size), ev);
    events.set(id, list);
    if (!quiet) schedule();
  }

  function removeTurn(id) {
    turns.delete(id);
    events.delete(id);
    schedule();
  }

  function setJobs(list) {
    jobs = Array.isArray(list) ? list.slice() : [];
    schedule();
  }

  function note({ kind = "done", text = "", chips = [] }) {
    if (!text) return;
    notes.push({ id: `note_${Date.now()}_${notes.length}`, kind, text, chips, ts: Date.now() / 1000 });
    schedule();
  }

  const turnTime = (t) => Number(t.created_at ?? t.ts ?? 0) || 0;
  const sortedTurns = () => [...turns.values()].sort((a, b) => (turnTime(a) - turnTime(b)) || (Number(a.seq ?? 0) - Number(b.seq ?? 0)));
  const turnEvents = (id) => [...(events.get(id)?.values() || [])].sort((a, b) => Number(a.seq) - Number(b.seq));

  function statusOf(turn, evs) {
    const s = String(turn.status || "");
    if (s === "done" || s === "error") return s;
    if (s === "pending" && !evs.length) return "queued";
    return "working";
  }

  const toolResults = (evs) => {
    const out = new Map();
    for (const ev of evs) if (ev.kind === "tool_result") out.set(String(ev.payload?.tool_call_id || ""), ev.payload);
    return out;
  };

  function pendingJobRow(job) {
    const id = jobId(job);
    const action = String(job.action || job.name || "");
    const settings = settingsSummary(job.params);
    const busy = pendingBusy.has(id);
    // fn returns a note when the server declined (the countdown had already ended); a failed request shows its error.
    const act = (fn) => withBusy(pendingBusy, id, async () => {
      pendingNotes.delete(id);
      try {
        const note = await fn();
        if (note) pendingNotes.set(id, note);
      } catch (err) {
        pendingNotes.set(id, err instanceof Error && err.message ? err.message : String(err));
      }
    });
    const late = "It already started, so it can no longer be changed here.";
    const change = () => act(async () => {
      const res = await onStopJob(id);
      if (res?.stopped !== true) return late;
      onOpenAction?.(action, job.params || {}, { turnId: job.turn_id });
    });
    const runNow = () => act(async () => ((await onStartJob(id))?.started === true ? "" : "It already started or was stopped."));
    const cancel = () => act(async () => ((await onStopJob(id))?.stopped === true ? "" : "It already started, so it was not cancelled."));
    const note = pendingNotes.get(id);
    return html`<div class="chat-job chat-pending" data-job-id=${id} data-status="pending">
      <div class="chat-pending-line">
        <strong>${job.title || action || "Job"}</strong>
        ${settings.length ? html`<span class="chat-pending-settings" title=${settings.map((s) => `${s.key}: ${s.value}`).join("\n")}>${
          settings.map((s, i) => html`${i ? " · " : ""}<span class="chat-pending-key">${s.key}:</span> ${s.value}`)}</span>` : nothing}
      </div>
      <div class="chat-pending-bar" data-run-at=${String(Number(job.run_at) || 0)}
        data-countdown=${String(Number(job.countdown_seconds) || 3.5)}><span></span></div>
      <div class="chat-job-actions">
        <button type="button" class="chat-btn primary" ?disabled=${busy} @click=${runNow}>Run now</button>
        <button type="button" class="chat-btn" ?disabled=${busy} @click=${change}>Change settings</button>
        <button type="button" class="chat-btn" ?disabled=${busy} @click=${cancel}>Cancel</button>
      </div>
      ${note ? html`<div class="chat-job-note chat-pending-note" role="status">${note}</div>` : nothing}
    </div>`;
  }

  // Drive each countdown bar from run_at and the clock, so a re-render or a rebuilt element stays on time.
  function syncPendingBars() {
    for (const bar of container.querySelectorAll(".chat-pending-bar")) {
      const fill = bar.firstElementChild;
      if (!fill || fill.dataset.runAt === bar.dataset.runAt) continue;
      fill.dataset.runAt = bar.dataset.runAt;
      fill.getAnimations().forEach((a) => a.cancel());
      const countdown = Math.max(0.1, Number(bar.dataset.countdown) || 3.5);
      const remaining = Math.max(0, Number(bar.dataset.runAt) - Date.now() / 1000);
      const from = Math.min(1, remaining / countdown);
      fill.style.transform = "scaleX(0)";
      if (remaining > 0) {
        fill.animate([{ transform: `scaleX(${from})` }, { transform: "scaleX(0)" }], { duration: remaining * 1000, easing: "linear" });
      }
    }
  }

  function jobCard(job, { superseded = false } = {}) {
    if (job.status === "pending") return pendingJobRow(job);
    const id = jobId(job);
    const status = superseded && job.status === "needs_input" ? "superseded" : String(job.status || "running");
    const title = job.title || job.action || "Job";
    const { done, total, pct, rows, missing, missingCol } = jobCounts(job);
    const { view: openView, table: openTable, source: table } = jobTarget(job, hasViewSlug);
    const viewParams = openTable ? { table: openTable } : null;
    // A finished job that produced nothing says why (for example, no document text yet).
    const note = status === "done" && (rows === 0 || !table)
      ? String(job.result?.message || job.message || "").trim() : "";
    const detail = status === "running"
      ? (total > 0 ? `${done} / ${total}` : "Working…")
      : status === "error" ? String(job.error || "Failed")
        : status === "needs_input" ? "Waiting for a key"
          : status === "superseded" ? "Needed a key"
          : status === "stopped" ? "Stopped"
            : rows === 0 ? "Done: no rows" : (table ? `Done: ${table}` : "Done");
    return html`<div class="chat-job" data-job-id=${id} data-status=${status}>
      <div class="chat-job-head"><strong>${title}</strong><span class="chat-job-detail">${detail}</span></div>
      ${note ? html`<div class="chat-job-note">${note}</div>` : nothing}
      ${status === "running" && pct !== null
        ? html`<div class="chat-job-bar"><span style=${`width:${pct}%`}></span></div>` : nothing}
      <div class="chat-job-actions">
        ${status === "running" ? html`<button type="button" class="chat-btn" @click=${() => onStopJob(id)}>Stop</button>` : nothing}
        ${status === "done" && openView && rows !== 0
          ? html`<button type="button" class="chat-btn" @click=${() => onNavigate(openView, viewParams)}>Open ${openView === "map" ? "map" : table || openView}</button>` : nothing}
        ${status === "done" && missing > 0 && missingCol && table
          ? html`<button type="button" class="chat-btn" @click=${() => onNavigate("table", { table, missing: missingCol })}>Show ${missing} missing</button>` : nothing}
      </div>
    </div>`;
  }

  function secretCard(turn, payload, retryJob) {
    const provider = payload?.provider || "this service";
    if (retryJob) {
      // Answered: keep a one-line record; the retry's own job card follows.
      return html`<div class="chat-secret is-answered">${payload?.env_var || "A key"} was missing for ${provider}. Retried as ${retryJob.title || retryJob.action || "a new job"}.</div>`;
    }
    const busy = launching.has(turn.id);
    const alternatives = (Array.isArray(payload?.alternatives) ? payload.alternatives : [])
      .map((alt) => (typeof alt === "string" ? { provider: alt, label: alt } : alt))
      .filter((alt) => alt && typeof alt.provider === "string" && alt.provider);
    const retry = (params) => withBusy(launching, turn.id, () => onRetry({ action: payload.action, params, turnId: turn.id }));
    return html`<div class="chat-secret">
      <div><strong>${payload?.env_var || "An API key"}</strong> is needed for ${provider}.</div>
      <div class="chat-job-actions">
        <button type="button" class="chat-btn primary" @click=${() => onOpenSecrets(payload)}>Add key</button>
        ${payload?.action ? html`<button type="button" class="chat-btn" ?disabled=${busy} @click=${() => retry(payload.params || {})}>Retry</button>` : nothing}
        ${payload?.action ? alternatives.map((alt) => html`<button type="button" class="chat-btn" ?disabled=${busy}
          @click=${() => retry({ ...(payload.params || {}), provider: alt.provider })}>Use ${alt.label || alt.provider} instead</button>`) : nothing}
      </div>
    </div>`;
  }

  // The agent asked a question with choices; answering sends a normal prompt tied to the question.
  const answering = new Set(); // question ids with an answer in flight
  function questionCard(turn, payload, answer) {
    const qid = String(payload?.question_id || turn.id);
    if (answer) {
      answering.delete(qid);
      return html`<div class="chat-question is-answered"><span class="chat-question-text">${payload?.question}</span>
        <span class="chat-question-answer">Answered: ${answer.answer}</span></div>`;
    }
    // Only the newest open question takes answers; the server accepts one answer per question.
    if (qid !== openQuestionId()) {
      return html`<div class="chat-question is-answered"><span class="chat-question-text">${payload?.question}</span>
        <span class="chat-question-answer">Not answered; a later question replaced it.</span></div>`;
    }
    const busy = answering.has(qid);
    const send = async (text) => {
      const clean = String(text || "").trim();
      if (!clean || answering.has(qid)) return;
      answering.add(qid);
      schedule();
      // Stay locked after a successful send until the user_answer event collapses the card.
      let ok = false;
      try {
        ok = (await onAnswer({ questionId: qid, text: clean })) !== false;
      } finally {
        if (!ok) answering.delete(qid);
        schedule();
      }
    };
    const options = Array.isArray(payload?.options) ? payload.options.filter((o) => o && (o.label || o.id)) : [];
    return html`<div class="chat-question" data-question-id=${qid}>
      <div class="chat-question-text">${payload?.question}</div>
      <div class="chat-question-options">
        ${options.map((o) => html`<button type="button" class="chat-option" ?disabled=${busy} @click=${() => send(o.label || o.id)}>
          <span class="chat-option-label">${o.label || o.id}</span>
          ${o.description ? html`<span class="chat-option-desc">${o.description}</span>` : nothing}
        </button>`)}
      </div>
      ${payload?.allow_custom !== false ? html`<form class="chat-question-custom" @submit=${(e) => {
          e.preventDefault();
          send(e.currentTarget.elements.answer.value);
        }}>
        <input name="answer" class="chat-question-input" placeholder="Or type an answer…" ?disabled=${busy} autocomplete="off">
        <button type="submit" class="chat-btn" ?disabled=${busy}>Send</button>
      </form>` : nothing}
    </div>`;
  }

  // The newest question nobody has answered yet; a typed prompt answers it.
  function openQuestionId() {
    const ordered = sortedTurns();
    for (let i = ordered.length - 1; i >= 0; i -= 1) {
      const q = lastQuestion(ordered[i].id, turnEvents(ordered[i].id));
      if (q) return q.answer ? "" : q.qid;
    }
    return "";
  }

  function activity(turn, evs) {
    const results = toolResults(evs);
    const out = [];
    for (const ev of evs) {
      const p = ev.payload || {};
      if (ev.kind === "thinking" && p.text) {
        out.push(html`<div class="chat-thinking">${p.text}</div>`);
      } else if (ev.kind === "tool_call" && p.name !== "ask_user") {
        // ask_user ends the turn and never returns a result; its question card shows it instead.
        const res = results.get(String(p.tool_call_id || ""));
        const failed = res && res.result && typeof res.result === "object" && res.result.ok === false;
        out.push(html`<details class="chat-tool" data-state=${res ? (failed ? "error" : "done") : "running"}>
          <summary><span class="chat-tool-name">${p.name}</span> <span class="chat-tool-args">${short(p.args, 90)}</span></summary>
          <pre class="chat-tool-body">${pretty(p.args)}</pre>
          ${res ? html`<pre class="chat-tool-body">${short(pretty(res.result), 4000)}</pre>` : nothing}
        </details>`);
      }
    }
    return out;
  }

  function turnBlock(turn, { evs, turnPreviews, state, newestMapKey }) {
    const status = statusOf(turn, evs);
    const linked = jobs.filter((j) => String(j?.turn_id || "") === turn.id)
      .sort((a, b) => Number(a.started_at || 0) - Number(b.started_at || 0));
    const steps = activity(turn, evs);
    const ask = evs.filter((ev) => ev.kind === "secret_request").at(-1);
    const askJobId = String(ask?.payload?.job_id || "");
    // A job for the same action started after the job that asked is the user's retry, which answers the request.
    // A retry that hits the missing key again asks anew, so its own job becomes the latest asking job.
    const askJob = askJobId ? linked.find((j) => jobId(j) === askJobId) : null;
    const askStart = Number(askJob?.started_at ?? ask?.ts ?? 0);
    const retryJob = ask ? linked.filter((j) => j.action === ask.payload?.action
      && jobId(j) !== askJobId && Number(j.started_at || 0) > askStart).at(-1) : null;
    const asks = ask ? secretCard(turn, ask.payload || {}, retryJob) : nothing;
    // Only the job behind the current, unanswered request is still waiting; earlier ones are history.
    const jobCards = linked.map((j) => jobCard(j, { superseded: Boolean(retryJob) || (askJobId !== "" && jobId(j) !== askJobId) }));
    const reply = status === "error" ? (turn.error || turn.reply || "Error") : turn.reply;
    const replyEl = reply && (status === "done" || status === "error")
      ? html`<div class="chat-reply" data-kind=${status} ?data-superseded=${Boolean(retryJob)} .innerHTML=${markdown(reply)}></div>` : nothing;
    const previewsEl = turnPreviews.length
      ? renderPreviewCards(turnPreviews, {
          turnId: turn.id, state, newestMapKey, onOpenSide, onOpenTab, isBookmarked, onToggleBookmark, onUpdate: schedule,
        })
      : nothing;
    const q = lastQuestion(turn.id, evs);
    const questionEl = q ? questionCard(turn, q.question.payload || {}, q.answer) : nothing;
    const attachments = Array.isArray(turn.attachments) ? turn.attachments.filter((a) => a && a.name) : [];
    const head = html`<div class="chat-user">${turn.prompt}${attachments.length
        ? html`<div class="chat-attachment-chips">${attachments.map((a) => html`<span class="chat-attachment-chip" title=${a.name}>${a.name}</span>`)}</div>`
        : nothing}</div>`;
    return html`<article class="chat-turn" data-turn-id=${turn.id} data-status=${status}>
      ${head}
      ${status === "queued" ? html`<div class="chat-badge">Queued</div>` : nothing}
      ${steps.length
        ? html`<details class="chat-activity" ?open=${status === "working"}>
            <summary>${status === "working" ? "Working" : "Steps"} · ${steps.length}</summary>${steps}</details>`
        : (status === "working" ? html`<div class="chat-badge">Working…</div>` : nothing)}
      ${asks}
      ${retryJob ? nothing : jobCards}
      ${replyEl}
      ${previewsEl}
      ${questionEl}
      ${retryJob ? jobCards : nothing}
    </article>`;
  }

  function noteBlock(n) {
    return html`<article class="chat-note" data-kind=${n.kind}>
      <div class="chat-reply" .innerHTML=${markdown(n.text)}></div>
      ${(n.chips || []).map((c) => html`<button type="button" class="chat-btn" @click=${() => onNavigate(c.slug)}>Open ${c.title || c.slug}</button>`)}
    </article>`;
  }

  function paint() {
    const state = getState?.() || {};
    const projectKey = typeof state.project_key === "string" ? state.project_key : "";
    const orderedTurns = sortedTurns();
    const turnData = new Map();
    let newestMapKey = null;
    for (const t of orderedTurns) {
      const evs = turnEvents(t.id);
      const valid = collectPreviews(t, evs).filter(isValidPreview);
      turnData.set(t.id, { evs, turnPreviews: valid });
      valid.forEach((item, idx) => {
        if (isMapPreviewPane(item.pane)) newestMapKey = previewMapCardKey(projectKey, t.id, idx, item.pane);
      });
    }
    const items = orderedTurns.map((t) => ({
      t: turnTime(t),
      seq: Number(t.seq ?? 0),
      node: () => turnBlock(t, { ...turnData.get(t.id), state, newestMapKey }),
    }));
    if (notes.length) {
      items.push(...notes.map((n) => ({ t: n.ts, seq: 0, node: () => noteBlock(n) })));
      items.sort((a, b) => (a.t - b.t) || (a.seq - b.seq));
    }
    render(items.length
      ? items.map((i) => i.node())
      : html`<div class="chat-empty">Ask Marquis to filter rows, open the original, show a map, or run an action.</div>`, container);
    syncPendingBars();
    if (stickToBottom) container.scrollTop = container.scrollHeight;
  }

  paint();
  return { upsertTurn, addEvent, removeTurn, setJobs, note, turns, openQuestionId, refresh: schedule };
}
