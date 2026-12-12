type Purpose = "verification" | "reset";
const tokens: Record<Purpose, string | null> = { verification: null, reset: null };

export function actionToken(purpose: Purpose): string | null {
  if (typeof window !== "undefined" && window.location.hash) {
    const raw = new URLSearchParams(window.location.hash.slice(1)).get("token");
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    if (raw && /^[A-Za-z0-9_-]{32,128}$/.test(raw)) tokens[purpose] = raw;
  }
  return tokens[purpose];
}

export function clearActionToken(purpose: Purpose): void { tokens[purpose] = null; }
