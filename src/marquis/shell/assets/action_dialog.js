import { html, nothing, render as litRender } from "./lit-html.esm.js";
import { apiJson } from "./api.js";
import { createSecretsModal } from "./secrets_modal.js";

function matchesWhen(when, values) {
  if (!when || typeof when !== "object") return true;
  for (const [key, expected] of Object.entries(when)) {
    const actual = values[key];
    if (Array.isArray(expected)) {
      if (!expected.includes(actual)) return false;
    } else if (actual !== expected) {
      return false;
    }
  }
  return true;
}

function resolveSecretEnv(field, values) {
  if (typeof field.env === "string" && field.env.trim()) return field.env.trim();
  if (field.env_by && typeof field.env_by === "object") {
    for (const [depKey, mapping] of Object.entries(field.env_by)) {
      if (mapping && typeof mapping === "object") {
        const depVal = values[depKey];
        if (depVal != null && typeof mapping[String(depVal)] === "string") {
          return mapping[String(depVal)].trim();
        }
      }
    }
  }
  return "";
}

function normOptions(options) {
  if (!Array.isArray(options)) return [];
  return options.map((opt) =>
    typeof opt === "object" && opt !== null
      ? { value: String(opt.value ?? ""), label: String(opt.label ?? opt.value ?? "") }
      : { value: String(opt), label: String(opt) },
  );
}

const errorText = (err) => (err instanceof Error ? err.message : String(err));
const plural = (n) => (n === 1 ? "" : "s");

// A validation message for the dialog's error line; any other exception is a bug and propagates.
class FieldError extends Error {}

// The server lists the type names parse_fields accepts (and aliases onto them) on each `fields` param.
const DEFAULT_FIELD_TYPES = ["str", "int", "float", "bool", "list[str]", "list[float]"];

function fieldTypesOf(param) {
  const types = Array.isArray(param?.field_types) && param.field_types.length ? param.field_types.map(String) : DEFAULT_FIELD_TYPES;
  const rawAliases = param?.field_type_aliases && typeof param.field_type_aliases === "object" ? param.field_type_aliases : {};
  const aliases = Object.fromEntries(Object.entries(rawAliases).map(([k, v]) => [k.toLowerCase(), String(v)]));
  return { types, aliases };
}

function canonFieldType(t, { types, aliases }) {
  const raw = String(t ?? "").trim();
  if (!raw) return "str";
  const low = raw.toLowerCase();
  if (types.includes(low)) return low;
  return aliases[low] || raw;
}

// A list shown in one text box: "a, b" normally, JSON when a value has its own comma, so it reads back as the same list.
function listText(values) {
  const items = values.map((v) => String(v ?? ""));
  return items.some((v) => v.includes(",") || v.trimStart().startsWith("[")) ? JSON.stringify(items) : items.join(", ");
}

function parseListText(text) {
  const t = String(text ?? "").trim();
  if (t.startsWith("[")) {
    try {
      const arr = JSON.parse(t);
      if (Array.isArray(arr)) return arr.map((v) => String(v ?? "").trim()).filter(Boolean);
    } catch {}
  }
  return t.split(",").map((c) => c.trim()).filter(Boolean);
}

function fieldRow(name, spec, ft) {
  const row = { name: String(name ?? "").trim(), type: "str", choices: "", description: "" };
  if (typeof spec === "string") {
    row.type = canonFieldType(spec, ft);
  } else if (spec && typeof spec === "object" && !Array.isArray(spec)) {
    row.type = canonFieldType(spec.type, ft);
    if (Array.isArray(spec.choices)) row.choices = listText(spec.choices);
    if (spec.description != null) row.description = String(spec.description);
  }
  return row;
}

// Mirrors parse_fields: a mapping, or a list of names, "name:type" strings and {name|field, ...spec} objects.
function fieldRowsFrom(value, ft) {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return Object.entries(value).map(([n, spec]) => fieldRow(n, spec, ft));
  }
  if (!Array.isArray(value)) return null;
  const rows = [];
  for (const item of value) {
    if (typeof item === "string") {
      for (const part of item.split(",")) {
        const piece = part.trim();
        if (!piece) continue;
        const idx = piece.indexOf(":");
        rows.push(idx >= 0 ? fieldRow(piece.slice(0, idx), piece.slice(idx + 1), ft) : fieldRow(piece, "str", ft));
      }
    } else if (item && typeof item === "object") {
      const { name, field, ...spec } = item;
      if (spec.label === (name ?? field)) delete spec.label;
      rows.push(fieldRow(name ?? field, spec, ft));
    } else {
      return null;
    }
  }
  return rows;
}

function fieldsStateFrom(value, ft) {
  const rowsState = (rows) => ({ rows: rows.length ? rows : [fieldRow("", "str", ft)], raw: null });
  if (value == null || value === "") return rowsState([]);
  if (typeof value === "string") {
    try {
      const rows = fieldRowsFrom(JSON.parse(value), ft);
      if (rows) return rowsState(rows);
    } catch {
      // Not JSON: keep the text as typed in the raw fallback.
    }
    return { rows: [], raw: value };
  }
  const rows = fieldRowsFrom(value, ft);
  return rows ? rowsState(rows) : { rows: [], raw: JSON.stringify(value) };
}

function prefillValue(field, value) {
  const textual = !["boolean", "number", "select", "table", "column"].includes(field.type);
  if (!textual || value == null || typeof value !== "object") return value;
  if (Array.isArray(value) && value.every((v) => v == null || typeof v !== "object")) {
    return listText(value);
  }
  return field.type === "textarea" ? JSON.stringify(value, null, 2) : JSON.stringify(value);
}

const emptyScope = (reviewPrefill = "all", reviewChoice = "all") =>
  ({ table: "", reviewPrefill, reviewChoice, totalAll: null, totalFiltered: null, loading: false });

const newFileState = (mode, selected = []) => ({ mode, q: "", items: [], selected: new Set(selected) });

// Everything the action runner shows for one opening; replaced whole on open and on close.
function freshAction(name = "", prefills = {}, turnId = "") {
  return {
    meta: { name, title: name, summary: "", params: [] },
    prefills,
    values: {},
    secretDrafts: {}, // `${field}:${env}` -> typed key
    secretReplace: {}, // `${field}:${env}` -> replacing a configured key
    // An action without declared params edits its settings as raw JSON, starting from the ones it is reopened with.
    rawJsonText: Object.keys(prefills).length ? JSON.stringify(prefills, null, 2) : "{}",
    fields: {}, // fieldName -> { rows: [{ name, type, choices, description }], raw: string | null }
    turnId,
    cols: {}, // fieldName -> { q, items, loading }
    files: {}, // fieldName -> { mode: "all" | "pick", q, items, selected: Set, seq }
    scope: emptyScope(String(prefills.review || "all")),
    scopeSeq: 0,
    busy: false,
    error: "",
  };
}

function fieldBox(id, label, control, help) {
  return html`
    <div class="shell-field">
      <label for=${id ?? nothing}>${label}</label>
      ${control}
      ${help ? html`<span class="shell-field-help">${help}</span>` : nothing}
    </div>`;
}

export function createActionDialog({ dialogEl, getTables, getSecrets, setSecrets, runSql, onJobStarted, onError }) {
  let mode = null; // "action" | "secrets"
  let dialogSeq = 0;
  let act = freshAction();

  const close = () => {
    dialogSeq += 1;
    mode = null;
    act = freshAction();
    if (dialogEl.open) dialogEl.close();
  };

  dialogEl.addEventListener("click", (e) => {
    if (e.target === dialogEl) close();
  });
  dialogEl.addEventListener("cancel", (e) => {
    e.preventDefault();
    close();
  });

  const secretsModal = createSecretsModal({
    getSecrets,
    setSecrets,
    paint,
    isCurrent: (seq) => seq === dialogSeq && mode === "secrets",
  });

  // One frame for every mode; the root is a form so the action runner (and the secrets add form) submit through it.
  function modalFrame({ modal, actionName, title, sub, error, onSubmit, body, foot }) {
    return html`
      <form class="shell-modal-inner" data-modal=${modal} data-action-name=${actionName ?? nothing}
        @submit=${onSubmit || ((e) => e.preventDefault())}>
        <div class="shell-modal-head">
          <div>
            <h2 class="shell-modal-title">${title}</h2>
            ${sub ? html`<p class="shell-modal-sub">${sub}</p>` : nothing}
          </div>
          <button type="button" class="shell-notice-dismiss" aria-label="Close" @click=${close}>×</button>
        </div>
        <div class="shell-modal-body">
          ${error ? html`<div id="action-modal-error" class="shell-modal-error">${error}</div>` : nothing}
          ${body}
        </div>
        ${foot ? html`<div class="shell-modal-foot">${foot}</div>` : nothing}
      </form>`;
  }

  function eligibleTables(field) {
    const tables = getTables() || {};
    const allowedRoles = Array.isArray(field.roles) && field.roles.length ? new Set(field.roles) : new Set(["table", "layer"]);
    const names = Object.entries(tables)
      .filter(([, meta]) => meta?.role && meta.role !== "system" && allowedRoles.has(meta.role))
      .map(([n]) => n)
      .sort();
    const cur = act.values[field.name];
    if (cur && cur in tables && !names.includes(cur)) names.unshift(cur);
    return names;
  }

  function secretInfo(field, configured) {
    const envName = resolveSecretEnv(field, act.values);
    const sk = `${field.name}:${envName}`;
    const isSet = Boolean(envName && configured.has(envName));
    return { envName, sk, isSet, showInput: !isSet || Boolean(act.secretReplace[sk]) };
  }

  function filesMustPick(field) {
    return Boolean(field.required || (field.required_when && matchesWhen(field.required_when, act.values)));
  }

  async function loadColumnsFor(field, q = "") {
    const openSeq = dialogSeq;
    const { values } = act;
    const tableName = String(values[field.from || "table"] || "");
    const entry = (act.cols[field.name] = { q, items: tableName ? act.cols[field.name]?.items || [] : [], loading: Boolean(tableName) });
    paint();
    if (!tableName) return;
    const stale = () => openSeq !== dialogSeq || act.cols[field.name] !== entry;
    try {
      const qs = new URLSearchParams({ q, limit: "50", offset: "0" });
      const data = await apiJson(`/api/tables/${encodeURIComponent(tableName)}/columns?${qs}`);
      if (stale()) return;
      const cols = Array.isArray(data.columns) ? data.columns : [];
      entry.items = cols.map((c) => (typeof c === "string" ? { name: c, type: "" } : { name: String(c.name || ""), type: String(c.type || "") }));
      entry.loading = false;
      if (values[field.name] && !entry.items.some((c) => c.name === values[field.name]) && !q) {
        const schemaCols = (getTables()?.[tableName]?.columns || []).map((c) => (typeof c === "string" ? c : c?.name));
        if (schemaCols.includes(values[field.name])) {
          entry.items.unshift({ name: values[field.name], type: "" });
        } else {
          values[field.name] = "";
        }
      }
      if (!values[field.name] && entry.items.length && !q) {
        const preferred = entry.items.find((c) => /address|addr|location|street/i.test(c.name)) || entry.items[0];
        if (field.required && preferred) values[field.name] = preferred.name;
      }
    } catch {
      if (stale()) return;
      entry.items = [];
      entry.loading = false;
    }
    paint();
  }

  async function loadFilesFor(field, q = "") {
    const st = (act.files[field.name] ||= newFileState("all"));
    st.q = q;
    const openSeq = dialogSeq;
    const seq = (st.seq = (st.seq || 0) + 1);
    if (!("files" in (getTables() || {}))) {
      st.items = [];
      paint();
      return;
    }
    const clauses = ["error IS NULL"];
    const params = [];
    if (field.filter === "has_audio") clauses.push("has_audio = true");
    if (q.trim()) {
      clauses.push("contains(lower(file), lower(?))");
      params.push(q.trim());
    }
    let items = [];
    try {
      const res = await runSql(`SELECT file FROM files WHERE ${clauses.join(" AND ")} ORDER BY file LIMIT 200`, params);
      items = (res.rows || []).map((r) => String(r.file || "")).filter(Boolean);
    } catch {
      // A failed lookup shows an empty list.
    }
    if (openSeq !== dialogSeq || st.seq !== seq || act.files[field.name] !== st) return;
    st.items = items;
    paint();
  }

  async function refreshScope() {
    const tableField = act.meta.params.find((f) => f.type === "table" && matchesWhen(f.when, act.values));
    const tname = tableField ? String(act.values[tableField.name] || "") : "";
    if (!tname) {
      act.scope = tableField ? emptyScope(act.scope.reviewPrefill, act.scope.reviewChoice) : emptyScope();
      paint();
      return;
    }
    const openSeq = dialogSeq;
    const seq = ++act.scopeSeq;
    const prefilledTable = String(act.prefills.table || "");
    const reviewPrefill = prefilledTable && tname === prefilledTable ? String(act.prefills.review || "all") : "all";
    const supportsScope = Boolean(tableField.supports_scope);
    const prev = act.scope;
    const reviewChoice = prev.table === tname && prev.reviewPrefill === reviewPrefill
      ? prev.reviewChoice
      : (supportsScope && reviewPrefill !== "all" ? reviewPrefill : "all");
    const loading = { ...emptyScope(reviewPrefill, reviewChoice), table: tname, loading: true, countFailed: false, supportsScope };
    act.scope = loading;
    paint();
    const rowTotal = async (review) =>
      Number((await apiJson(`/api/tables/${encodeURIComponent(tname)}/rows?limit=1&review=${encodeURIComponent(review)}`))?.total_rows ?? 0);
    try {
      const totalAll = await rowTotal("all");
      const totalFiltered = reviewPrefill !== "all" ? await rowTotal(reviewPrefill) : null;
      if (openSeq !== dialogSeq || seq !== act.scopeSeq) return;
      act.scope = { ...loading, totalAll, totalFiltered, loading: false };
    } catch {
      if (openSeq !== dialogSeq || seq !== act.scopeSeq) return;
      act.scope = { ...act.scope, loading: false, countFailed: true };
    }
    paint();
  }

  async function onFieldChanged(field, nextVal) {
    act.values[field.name] = nextVal;
    act.error = "";
    const params = act.meta.params;
    if (field.type === "table") {
      for (const f of params) {
        if (f.type === "column" && (f.from || "table") === field.name) {
          act.values[f.name] = "";
          loadColumnsFor(f, "");
        }
      }
      refreshScope();
    }
    for (const f of params) {
      if (f.type === "files" && filesMustPick(f)) {
        const st = (act.files[f.name] ||= newFileState("pick"));
        if (st.mode !== "pick") {
          st.mode = "pick";
          loadFilesFor(f, st.q);
        }
      }
    }
    paint();
  }

  function readFieldsEditor(field, label) {
    const st = act.fields[field.name] || { rows: [], raw: null };
    if (st.raw != null) return st.raw.trim() || undefined;
    const out = {};
    const seen = new Set(); // column names are matched case-insensitively
    for (const row of st.rows) {
      const fname = row.name.trim();
      if (!fname) continue;
      if (seen.has(fname.toLowerCase())) throw new FieldError(`Field name "${fname}" is used more than once.`);
      seen.add(fname.toLowerCase());
      const spec = { type: row.type || "str" };
      let choices = parseListText(row.choices);
      if (choices.length && (spec.type === "int" || spec.type === "float")) {
        const nums = choices.map(Number);
        if (nums.every(Number.isFinite)) choices = nums;
      }
      if (choices.length) spec.choices = choices;
      if (row.description.trim()) spec.description = row.description.trim();
      out[fname] = spec;
    }
    if (Object.keys(out).length) return out;
    if (field.required) throw new FieldError(`${label} needs at least one named field.`);
    return undefined;
  }

  function readText(field) {
    const val = act.values[field.name];
    let clean = typeof val === "string" ? val.trim() : val;
    // A list prefill goes back as the same list when untouched, and as a list when its JSON form was edited.
    const pre = act.prefills[field.name];
    const listPrefill = Array.isArray(pre) && pre.length ? pre : null;
    if (listPrefill && typeof clean === "string") {
      if (clean === listText(listPrefill).trim()) clean = listPrefill;
      else if (clean.startsWith("[")) clean = parseListText(clean);
    }
    return clean === "" || clean == null ? undefined : clean;
  }

  // The value a visible field sends, or undefined to leave it out; throws FieldError when it cannot be sent.
  function readField(field, label, configured, secretsToSave) {
    const value = act.values[field.name];
    switch (field.type) {
      case "secret": {
        const { envName, sk, isSet, showInput } = secretInfo(field, configured);
        const draft = showInput ? String(act.secretDrafts[sk] || "").trim() : "";
        if (draft && envName) secretsToSave.push({ name: envName, value: draft });
        else if (field.required && envName && !isSet) throw new FieldError(`${field.label || envName} is required.`);
        return undefined; // Never include secret values in action params
      }
      case "files": {
        const st = act.files[field.name];
        if (st?.mode !== "pick" && !filesMustPick(field)) return undefined;
        const picked = st ? Array.from(st.selected) : [];
        if (!picked.length) throw new FieldError(`Pick at least one file for ${label}.`);
        return picked;
      }
      case "fields":
        return readFieldsEditor(field, label);
      case "boolean":
        return Boolean(value);
      case "number": {
        if (value === "" || value == null) return undefined;
        const num = Number(value);
        if (!Number.isFinite(num)) throw new FieldError(`${label} must be a valid number.`);
        return num;
      }
      default:
        return readText(field);
    }
  }

  function buildRequest() {
    const { params } = act.meta;
    if (!params.length) {
      let parsed;
      try {
        parsed = JSON.parse(act.rawJsonText.trim() || "{}");
      } catch (err) {
        throw new FieldError(err.message);
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new FieldError("Params must be a JSON object");
      return { payload: parsed, secretsToSave: [] };
    }
    const configured = new Set(getSecrets() || []);
    const payload = {};
    const secretsToSave = [];
    for (const field of params) {
      if (!matchesWhen(field.when, act.values)) continue;
      const label = field.label || field.name;
      const value = readField(field, label, configured, secretsToSave);
      if (value !== undefined) payload[field.name] = value;
      else if (field.required && field.type !== "secret") throw new FieldError(`${label} is required.`);
    }
    const { scope, prefills } = act;
    if (scope.table && scope.supportsScope) {
      const review = prefills.table && scope.table === String(prefills.table) ? (scope.reviewChoice || "all") : "all";
      if (review !== "all" && scope.totalFiltered === 0) throw new FieldError("0 matching rows in this view; nothing to run.");
      payload.review = review;
    }
    return { payload, secretsToSave };
  }

  async function submitAction(e) {
    e.preventDefault();
    if (act.busy) return;
    const seq = dialogSeq;
    act.error = "";
    let request;
    try {
      request = buildRequest();
    } catch (err) {
      if (!(err instanceof FieldError)) throw err;
      act.error = err.message;
      paint();
      return;
    }
    act.busy = true;
    paint();
    const targetAction = act.meta.name;
    const turnQs = act.turnId ? `&turn_id=${encodeURIComponent(act.turnId)}` : "";
    try {
      for (const sec of request.secretsToSave) await secretsModal.saveSecret(sec.name, sec.value);
      const data = await apiJson(`/api/actions/${encodeURIComponent(targetAction)}?background=1${turnQs}`, {
        method: "POST",
        body: { params: request.payload },
        label: "Action",
      });
      if (seq === dialogSeq) close();
      if (typeof onJobStarted === "function") onJobStarted(data, targetAction);
    } catch (err) {
      const msg = errorText(err);
      if (seq !== dialogSeq) {
        if (typeof onError === "function") onError(msg, targetAction);
        return;
      }
      act.busy = false;
      act.error = msg;
      paint();
    }
  }

  function renderFilesField(field, id, label, req) {
    const st = act.files[field.name] || newFileState("all");
    const mustPick = filesMustPick(field);
    const pickMode = (mode) => () => {
      st.mode = mode;
      act.error = "";
      if (mode === "pick") loadFilesFor(field, st.q);
      paint();
    };
    const help = st.mode === "pick" && st.selected.size === 0
      ? (mustPick ? "Pick at least one file to run." : "Pick at least one file to run, or switch to All files.")
      : "";
    return fieldBox(null, `${label}${mustPick ? " *" : req}`, html`
      <div class="v-bar">
        <label class="shell-scope-radio">
          <input type="radio" name=${`${id}-mode`} value="all" .checked=${st.mode === "all"} ?disabled=${mustPick}
            @change=${pickMode("all")}>
          All files
        </label>
        <label class="shell-scope-radio">
          <input type="radio" name=${`${id}-mode`} value="pick" .checked=${st.mode === "pick"}
            @change=${pickMode("pick")}>
          Selected files (${st.selected.size})
        </label>
      </div>
      ${st.mode === "pick" ? html`
        <input class="v-input" type="search" placeholder="Filter files…" .value=${st.q}
          @input=${(e) => loadFilesFor(field, e.target.value)}>
        <div class="shell-files-box">
          ${st.items.length ? st.items.map((fname) => html`
            <label class="shell-scope-radio">
              <input type="checkbox" .checked=${st.selected.has(fname)}
                @change=${(e) => {
                  if (e.target.checked) st.selected.add(fname);
                  else st.selected.delete(fname);
                  act.error = "";
                  paint();
                }}>
              <span>${fname}</span>
            </label>`) : html`<span class="v-muted">No matching files.</span>`}
        </div>` : nothing}`, help);
  }

  function renderFieldsEditor(field, id, label, req) {
    const ft = fieldTypesOf(field);
    const st = (act.fields[field.name] ||= fieldsStateFrom(null, ft));
    const touch = () => { act.error = ""; paint(); };
    if (st.raw != null) {
      return fieldBox(id, `${label}${req}`, html`
        <textarea id=${id} name=${field.name} class="v-input" rows="3" data-fields-raw
          .value=${st.raw} @input=${(e) => { st.raw = e.target.value; act.error = ""; }}></textarea>`,
        "Not a field list this editor can read; sent as written.");
    }
    const typeOptions = (cur) => (ft.types.includes(cur) ? ft.types : [...ft.types, cur]);
    const grid = "display:grid;grid-template-columns:minmax(0,1.1fr) 88px minmax(0,1fr) minmax(0,1.4fr) 24px;gap:4px;align-items:center";
    return fieldBox(null, `${label}${req}`, html`
      <div style=${grid} class="shell-field-help">
        <span>Name</span><span>Type</span><span>Choices</span><span>Description</span><span></span>
      </div>
      ${st.rows.map((row, i) => html`
        <div style=${grid} data-field-row=${i}>
          <input class="v-input" type="text" aria-label=${`Field ${i + 1} name`} data-part="name" .value=${row.name}
            @input=${(e) => { row.name = e.target.value; act.error = ""; }}>
          <select class="v-input" aria-label=${`Field ${i + 1} type`} data-part="type" .value=${row.type}
            @change=${(e) => { row.type = e.target.value; touch(); }}>
            ${typeOptions(row.type).map((t) => html`<option value=${t} ?selected=${row.type === t}>${t}</option>`)}
          </select>
          <input class="v-input" type="text" aria-label=${`Field ${i + 1} choices`} data-part="choices" placeholder="a, b"
            .value=${row.choices} @input=${(e) => { row.choices = e.target.value; act.error = ""; }}>
          <input class="v-input" type="text" aria-label=${`Field ${i + 1} description`} data-part="description"
            .value=${row.description} @input=${(e) => { row.description = e.target.value; act.error = ""; }}>
          <button type="button" class="shell-notice-dismiss" data-part="remove" aria-label=${`Remove field ${row.name || i + 1}`}
            title="Remove field" @click=${() => { st.rows.splice(i, 1); touch(); }}>×</button>
        </div>`)}
      <div class="v-bar">
        <button type="button" class="v-btn" data-fields-add @click=${() => { st.rows.push(fieldRow("", "str", ft)); touch(); }}>Add field</button>
      </div>`);
  }

  function renderSecretField(field, id, label, req) {
    const { envName, sk, isSet, showInput } = secretInfo(field, new Set(getSecrets() || []));
    return fieldBox(id, `${label}${envName ? ` (${envName})` : ""}${req}`, html`
      ${isSet ? html`
        <div class="v-bar">
          <span class="shell-secret-badge" data-secret-configured=${envName}>Configured</span>
          <button type="button" class="v-btn" data-secret-toggle=${envName}
            @click=${() => {
              const next = !act.secretReplace[sk];
              act.secretReplace[sk] = next;
              if (!next) act.secretDrafts[sk] = "";
              paint();
            }}>
            ${act.secretReplace[sk] ? "Keep saved key" : "Replace key"}
          </button>
        </div>` : nothing}
      ${showInput ? html`
        <input id=${id} name=${field.name} class="v-input" type="password" autocomplete="off"
          placeholder=${envName ? `Enter ${envName}` : "Enter API key"}
          .value=${act.secretDrafts[sk] || ""}
          @input=${(e) => { act.secretDrafts[sk] = e.target.value; act.error = ""; }}>` : nothing}`,
      showInput ? "Saved locally outside this project bucket (mode 0600); never passed in action logs." : "");
  }

  function renderField(field) {
    const id = `action-field-${field.name}`;
    const label = field.label || field.name;
    const req = field.required ? " *" : "";
    const value = String(act.values[field.name] ?? "");
    const onValue = (e) => onFieldChanged(field, e.target.value);
    const selectOf = (blank, options) => html`
      <select id=${id} name=${field.name} class="v-input" .value=${value} @change=${onValue}>
        ${blank}
        ${options.map((o) => html`<option value=${o.value} ?selected=${value === o.value}>${o.label}</option>`)}
      </select>`;

    switch (field.type) {
      case "boolean":
        return html`
          <div class="shell-field shell-field-inline">
            <input id=${id} name=${field.name} type="checkbox" .checked=${Boolean(act.values[field.name])}
              @change=${(e) => onFieldChanged(field, e.target.checked)}>
            <label for=${id}>${label}</label>
          </div>`;
      case "textarea":
        return fieldBox(id, `${label}${req}`, html`
          <textarea id=${id} name=${field.name} class="v-input" rows="3" placeholder=${field.placeholder || ""}
            .value=${value} @input=${onValue}></textarea>`);
      case "number":
        return fieldBox(id, `${label}${req}`, html`
          <input id=${id} name=${field.name} class="v-input" type="number"
            min=${field.min ?? nothing} max=${field.max ?? nothing} step=${field.step ?? "any"}
            placeholder=${field.placeholder || ""} .value=${value} @input=${onValue}>`);
      case "select": {
        const opts = normOptions(field.options);
        const blank = !field.required && !opts.some((o) => o.value === "") ? html`<option value="">—</option>` : nothing;
        return fieldBox(id, `${label}${req}`, selectOf(blank, opts));
      }
      case "table": {
        const names = eligibleTables(field);
        const blank = html`<option value="">${names.length ? "Choose a table…" : "No tables yet"}</option>`;
        return fieldBox(id, `${label}${req}`, selectOf(blank, names.map((n) => ({ value: n, label: n }))));
      }
      case "column": {
        const cache = act.cols[field.name] || { items: [], q: "", loading: false };
        const blank = html`<option value="">${cache.loading ? "Loading columns…" : cache.items.length ? "Choose a column…" : "No matching columns"}</option>`;
        return fieldBox(id, `${label}${req}`, html`
          <input class="v-input" type="search" placeholder="Search columns…" aria-label=${`Filter ${label}`}
            .value=${cache.q || ""} @input=${(e) => loadColumnsFor(field, e.target.value)}>
          ${selectOf(blank, cache.items.map((c) => ({ value: c.name, label: c.type ? `${c.name} (${c.type})` : c.name })))}`);
      }
      case "files":
        return renderFilesField(field, id, label, req);
      case "fields":
        return renderFieldsEditor(field, id, label, req);
      case "secret":
        return renderSecretField(field, id, label, req);
      default:
        return fieldBox(id, `${label}${req}`, html`
          <input id=${id} name=${field.name} class="v-input" type="text" placeholder=${field.placeholder || ""}
            .value=${value} @input=${onValue}>`);
    }
  }

  function renderScopeBox() {
    const { table, reviewPrefill, reviewChoice, totalAll, totalFiltered, supportsScope, countFailed, loading } = act.scope;
    if (!table) return nothing;
    const box = (content, warn = false) =>
      html`<div id="action-scope-box" class=${warn ? "shell-scope-box is-warn" : "shell-scope-box"}>${content}</div>`;
    if (loading) return box(`Checking row count for "${table}"…`);
    if (supportsScope && reviewPrefill !== "all" && (totalFiltered != null || countFailed)) {
      const emptyFiltered = !countFailed && reviewChoice !== "all" && totalFiltered === 0;
      const choice = (value, text) => html`
        <label class="shell-scope-radio">
          <input type="radio" name="__scope_review" value=${value} .checked=${reviewChoice === value}
            @change=${() => { act.scope.reviewChoice = value; act.error = ""; paint(); }}>
          ${text}
        </label>`;
      return box(html`
        <strong>Scope</strong>
        ${choice(reviewPrefill, countFailed
          ? `Run on ${reviewPrefill} rows (this view)`
          : `Run on ${totalFiltered} ${reviewPrefill} row${plural(totalFiltered)} (this view)`)}
        ${choice("all", countFailed ? "Run on whole table" : `Run on all ${totalAll ?? 0} row${plural(totalAll)} (whole table)`)}
        ${emptyFiltered ? html`<span>0 matching rows in this view; nothing will run.</span>` : nothing}`, emptyFiltered);
    }
    if (countFailed) return box(`Will process "${table}" (row count unavailable).`);
    if (!supportsScope && reviewPrefill !== "all") {
      return box(`Will process all ${totalAll ?? 0} row${plural(totalAll)} of "${table}" (current ${reviewPrefill} filter is not applied).`, true);
    }
    return box(`Will process ${totalAll ?? 0} row${plural(totalAll)} of "${table}".`);
  }

  function renderAction() {
    const { meta, scope } = act;
    const visibleFields = meta.params.filter((f) => matchesWhen(f.when, act.values));
    const emptyFiltered = Boolean(scope.supportsScope && scope.reviewChoice !== "all" && scope.totalFiltered === 0);
    const emptyFilesSelection = visibleFields.some((f) => {
      if (f.type !== "files") return false;
      const st = act.files[f.name];
      return Boolean((st && st.mode === "pick" && st.selected.size === 0) || (filesMustPick(f) && (!st || st.selected.size === 0)));
    });
    return {
      modal: "action-runner",
      actionName: meta.name || "",
      title: meta.title || meta.name || "Action",
      sub: meta.summary,
      error: act.error,
      onSubmit: submitAction,
      body: html`
        ${visibleFields.length ? visibleFields.map(renderField) : fieldBox("action-raw-params", "Parameters (JSON)", html`
          <textarea id="action-raw-params" class="v-input" rows="4"
            .value=${act.rawJsonText} @input=${(e) => { act.rawJsonText = e.target.value; act.error = ""; }}></textarea>`)}
        ${renderScopeBox()}`,
      foot: html`
        <button type="button" class="v-btn" @click=${close}>Cancel</button>
        <button id="action-run-btn" type="submit" class="v-btn primary" ?disabled=${act.busy || emptyFiltered || emptyFilesSelection}>
          ${act.busy ? "Starting…" : "Run"}
        </button>`,
    };
  }

  function paint() {
    const content = mode === "secrets" ? secretsModal.render()
      : mode === "action" ? renderAction()
      : null;
    litRender(content ? modalFrame(content) : nothing, dialogEl);
  }

  function showDialog(nextMode) {
    const seq = ++dialogSeq;
    mode = nextMode;
    if (!dialogEl.open) dialogEl.showModal();
    return seq;
  }

  async function openAction(name, prefills = {}, opts = {}) {
    const turnId = opts?.turnId != null && opts.turnId !== "" ? String(opts.turnId) : "";
    act = freshAction(name, prefills && typeof prefills === "object" ? { ...prefills } : {}, turnId);
    const seq = showDialog("action");
    paint();

    try {
      const [data] = await Promise.all([
        apiJson(`/api/actions/${encodeURIComponent(String(name))}`, { label: `Load action "${name}"` }),
        secretsModal.refreshSecrets().catch(() => {}),
      ]);
      if (seq !== dialogSeq || mode !== "action") return;
      act.meta = {
        name: String(data.name || name),
        title: String(data.title || data.name || name),
        summary: String(data.summary || ""),
        params: Array.isArray(data.params) ? data.params : [],
      };
      const { values, prefills } = act;
      for (const f of act.meta.params) {
        const pre = prefills[f.name];
        if (f.type === "files") {
          const picked = Array.isArray(pre) ? pre.map(String) : [];
          act.files[f.name] = newFileState(picked.length ? "pick" : "all", picked);
          continue;
        }
        if (f.type === "secret") continue;
        if (f.type === "fields") {
          act.fields[f.name] = fieldsStateFrom(pre ?? f.default, fieldTypesOf(f));
        } else if (pre !== undefined && pre !== null) {
          values[f.name] = prefillValue(f, pre);
        } else if (f.default !== undefined) {
          values[f.name] = f.default;
        } else if (f.type === "boolean") {
          values[f.name] = false;
        } else if (f.type === "select") {
          const opts = normOptions(f.options);
          values[f.name] = f.required && opts.length ? opts[0].value : "";
        } else if (f.type === "table") {
          const tbls = eligibleTables(f);
          values[f.name] = f.required && tbls.length === 1 ? tbls[0] : "";
        } else {
          values[f.name] = "";
        }
      }
      // Checked once every value is set, since required_when can depend on a later param.
      for (const f of act.meta.params) {
        if (f.type !== "files") continue;
        if (filesMustPick(f)) act.files[f.name].mode = "pick";
        if (act.files[f.name].mode === "pick") loadFilesFor(f, "");
      }
      paint();
      for (const f of act.meta.params) {
        if (f.type === "column") loadColumnsFor(f, "");
      }
      refreshScope();
    } catch (err) {
      if (seq !== dialogSeq || mode !== "action") return;
      act.error = errorText(err);
      paint();
    }
  }

  async function openSecretsDialog(prefill = {}) {
    await secretsModal.open(showDialog("secrets"), prefill);
  }

  return { openAction, openSecretsDialog, close };
}
