// The API token arrives in the URL fragment (never sent to the server): from
// the host when embedded behind an auth gate, or typed by the owner of a
// standalone server as /#token=... Capture it, send it as a Bearer header, and
// clear it from the URL so it doesn't linger in history. It is kept for the
// tab's lifetime so a reload keeps working.
const TOKEN_KEY = "translator.token";

function readToken() {
  const given = new URLSearchParams(location.hash.slice(1)).get("token");
  try {
    if (given) sessionStorage.setItem(TOKEN_KEY, given);
    return given || sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return given; // storage blocked: the token lasts until the next reload
  }
}

const AUTH_TOKEN = readToken();
if (location.hash.includes("token=")) {
  history.replaceState(null, "", location.pathname + location.search);
}

export async function api(path, { method = "GET", body } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (AUTH_TOKEN) headers["Authorization"] = "Bearer " + AUTH_TOKEN;
  let res;
  // Relative to the document base so the app works under a reverse-proxy prefix
  // (lncrawl injects a <base href>); the leading slash would defeat that.
  const url = path.replace(/^\/+/, "");
  try {
    res = await fetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw Object.assign(new Error("service unreachable"), { code: "network" });
  }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (data && data.error) || {};
    throw Object.assign(new Error(detail.message || `HTTP ${res.status}`), {
      code: detail.code || `http_${res.status}`,
      status: res.status,
      retryAfter: detail.retry_after_seconds,
    });
  }
  return data;
}
