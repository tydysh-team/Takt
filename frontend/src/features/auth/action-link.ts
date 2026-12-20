export function actionToken(hash: string): string | null {
  const [token, ...duplicates] = new URLSearchParams(hash.slice(1)).getAll("token");
  return token && !duplicates.length && /^[A-Za-z0-9_-]{32,128}$/.test(token) ? token : null;
}

export function clearActionFragment(pathname: string, hash: string): void {
  if (window.location.pathname === pathname && window.location.hash === hash) {
    window.history.replaceState(window.history.state, "", pathname + window.location.search);
  }
}
