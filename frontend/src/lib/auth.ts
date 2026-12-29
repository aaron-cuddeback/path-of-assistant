/**
 * Origin-isolated bearer token storage passed via URL fragment (#token=...).
 * Never uses cookies (RFC 6265 cookies ignore ports across localhost apps).
 */

const TOKEN_STORAGE_KEY = "poa_server_token";
export const TOKEN_HEADER_NAME = "X-POA-Token";

function stripTokenFromHash(params: URLSearchParams): void {
  params.delete("token");
  const remaining = params.toString();
  const nextUrl =
    window.location.pathname +
    window.location.search +
    (remaining ? `#${remaining}` : "");
  window.history.replaceState(null, "", nextUrl);
}

export function consumeLaunchTokenFromHash(): string | null {
  if (typeof window === "undefined") return null;
  const hash = window.location.hash || "";
  if (hash.includes("token=")) {
    const params = new URLSearchParams(hash.replace(/^#/, ""));
    const tok = (params.get("token") || "").trim();
    if (tok) {
      try {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, tok);
      } catch {
        // Ignore storage errors in restricted private browsing modes.
      }
    }
    stripTokenFromHash(params);
    if (tok) return tok;
  }
  return getServerToken();
}

export function getServerToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const val = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

export function getAuthHeaders(extra?: HeadersInit): Headers {
  const headers = new Headers(extra);
  const token = consumeLaunchTokenFromHash();
  if (token) {
    headers.set(TOKEN_HEADER_NAME, token);
  }
  return headers;
}

export async function authFetch(
  input: RequestInfo | URL,
  init: RequestInit = {}
): Promise<Response> {
  const headers = getAuthHeaders(init.headers);
  return fetch(input, { ...init, headers, credentials: "omit" });
}
