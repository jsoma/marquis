import { html } from "./lit-html.esm.js";
import { apiJson } from "./api.js";

const errorText = (err) => (err instanceof Error ? err.message : String(err));

export function createSecretsModal({ getSecrets, setSecrets, paint, isCurrent }) {
  let busy = false;
  let errorMsg = "";
  let newSecretName = "";
  let newSecretValue = "";

  // Every /api/secrets call answers with the configured names.
  async function secretsCall(path, opts) {
    const data = await apiJson(`/api/secrets${path}`, opts);
    if (Array.isArray(data.secrets)) setSecrets(data.secrets);
  }

  const refreshSecrets = () => secretsCall("", { label: "Load API keys" });
  const saveSecret = (name, value) => secretsCall("", { method: "POST", body: { name, value }, label: `Save ${name}` });

  async function open(seq, { name = "" } = {}) {
    busy = false;
    errorMsg = "";
    newSecretName = typeof name === "string" ? name : "";
    newSecretValue = "";
    paint();
    try {
      await refreshSecrets();
      if (!isCurrent(seq)) return;
    } catch (err) {
      if (!isCurrent(seq)) return;
      errorMsg = errorText(err);
    }
    paint();
  }

  async function whileBusy(work) {
    busy = true;
    errorMsg = "";
    paint();
    try {
      await work();
    } catch (err) {
      errorMsg = errorText(err);
    } finally {
      busy = false;
      paint();
    }
  }

  async function saveNewSecret(e) {
    e.preventDefault();
    if (busy) return;
    const name = newSecretName.trim().toUpperCase();
    const value = newSecretValue.trim();
    if (!name || !value) {
      errorMsg = "Both key name and value are required.";
      paint();
      return;
    }
    await whileBusy(async () => {
      await saveSecret(name, value);
      newSecretName = "";
      newSecretValue = "";
    });
  }

  async function deleteSecret(name) {
    if (busy) return;
    await whileBusy(() => secretsCall(`/${encodeURIComponent(name)}`, { method: "DELETE", label: `Remove ${name}` }));
  }

  function render() {
    const configured = getSecrets() || [];
    return {
      modal: "secrets",
      title: "API keys",
      sub: "Stored locally outside project buckets (mode 0600). Values are never shown back.",
      error: errorMsg,
      onSubmit: saveNewSecret,
      body: html`
        ${configured.length ? html`
          <div class="v-stack">
            ${configured.map((name) => html`
              <div class="shell-secret-row" data-secret-name=${name}>
                <span>${name}</span>
                <button type="button" class="v-btn" ?disabled=${busy} @click=${() => deleteSecret(name)}>Remove</button>
              </div>`)}
          </div>` : html`<p class="v-muted" style="margin:0">No API keys saved yet.</p>`}
        <div class="shell-field">
          <label for="secret-add-name">Environment variable name</label>
          <input id="secret-add-name" class="v-input" type="text" placeholder="GEOCODIO_API_KEY"
            .value=${newSecretName} @input=${(e) => { newSecretName = e.target.value; errorMsg = ""; }}>
        </div>
        <div class="shell-field">
          <label for="secret-add-value">API key value</label>
          <input id="secret-add-value" class="v-input" type="password" autocomplete="off" placeholder="Paste key…"
            .value=${newSecretValue} @input=${(e) => { newSecretValue = e.target.value; errorMsg = ""; }}>
        </div>
        <div class="v-bar" style="justify-content:flex-end">
          <button id="secret-save-btn" type="submit" class="v-btn primary" ?disabled=${busy}>Save key</button>
        </div>`,
    };
  }

  return { open, render, refreshSecrets, saveSecret };
}
