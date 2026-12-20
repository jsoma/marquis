function isJsonBody(body) {
  return (
    body !== undefined &&
    body !== null &&
    typeof body === "object" &&
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof ArrayBuffer) &&
    !(body instanceof URLSearchParams) &&
    !ArrayBuffer.isView(body)
  );
}

export async function apiJson(url, opts = {}) {
  const { body, headers, label, ...rest } = opts || {};
  const reqHeaders = new Headers(headers || {});
  let reqBody = body;
  if (isJsonBody(body)) {
    if (!reqHeaders.has("Content-Type")) reqHeaders.set("Content-Type", "application/json");
    reqBody = JSON.stringify(body);
  }
  const res = await fetch(url, { ...rest, headers: reqHeaders, body: reqBody });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const prefix = label ? `${label} failed` : "Request failed";
    const rawErr = data?.error;
    const msg = typeof rawErr === "string"
      ? rawErr
      : (typeof rawErr?.message === "string" && rawErr.message)
        ? rawErr.message
        : `${prefix} (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    const code = data?.code || (rawErr && typeof rawErr === "object" ? rawErr.code : null);
    if (code) err.code = code;
    if (data?.cancelled || res.status === 499) err.cancelled = true;
    if (data?.job_id) err.job_id = data.job_id;
    throw err;
  }
  return data;
}
