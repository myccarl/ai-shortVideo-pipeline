/** The sign-in token (an account session, or the shared WEB_ACCESS_TOKEN), kept in localStorage. */
const TOKEN_STORAGE_KEY = "web_workbench_token";
// A new login can belong to the same user, even with an identical token.
let loginGeneration = 0;
export const getLoginGeneration = () => loginGeneration;

export function getWebToken(): string {
  try {
    const stored = typeof localStorage !== "undefined" ? localStorage.getItem(TOKEN_STORAGE_KEY) : null;
    if (stored && stored.trim()) return stored.trim();
  } catch {
    // Ignore storage access failures in non-browser/test environments.
  }
  return (import.meta.env.VITE_WEB_ACCESS_TOKEN || "").trim();
}

export function setWebToken(token: string): void {
  loginGeneration++;
  try {
    if (typeof localStorage === "undefined") return;
    const trimmed = token.trim();
    if (trimmed) localStorage.setItem(TOKEN_STORAGE_KEY, trimmed);
    else localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // Ignore storage access failures.
  }
}

export function authHeaders(): Record<string, string> {
  const token = getWebToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}
